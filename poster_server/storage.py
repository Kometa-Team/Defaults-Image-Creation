"""Accounts, private immutable revision files and a small SQLite review log."""
from contextlib import contextmanager
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import time
import uuid
import warnings

from PIL import Image
from werkzeug.security import generate_password_hash

from create_defaults.bulk.common import atomic_bytes, reject_links, sha256
from create_defaults.regular_files import regular
from .adapters import NAME_ONLY_CATEGORIES, ROOT, fingerprint, template, template_matches

MAX_UPLOAD = 8 * 1024**2
MAX_PIXELS = 24_000_000


class Invalid(ValueError):
    pass


class Store:
    def __init__(self, directory):
        reject_links(directory)
        self.root = Path(directory).expanduser().resolve()
        if self.root.is_relative_to(ROOT) or ROOT.is_relative_to(self.root) or str(self.root).startswith('\\\\'):
            raise Invalid('Storage must be on a local filesystem outside the source checkout')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == 'posix':
            from create_people_posters.bulk_regeneration_state import require_durable_local_state
            require_durable_local_state(self.root)
            self.root.chmod(0o700)
        self.path = self.root/'submissions.sqlite'
        reject_links(self.path)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('contributor','maintainer')));
            CREATE TABLE IF NOT EXISTS submissions(id TEXT PRIMARY KEY, owner INTEGER NOT NULL,
                revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS revisions(id TEXT NOT NULL, revision INTEGER NOT NULL,
                request TEXT NOT NULL, source_hash TEXT NOT NULL, artifact TEXT, artifact_hash TEXT,
                report TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
                PRIMARY KEY(id,revision));
            CREATE UNIQUE INDEX IF NOT EXISTS one_renderer ON revisions((1)) WHERE status='processing';
            CREATE TABLE IF NOT EXISTS history(sequence INTEGER PRIMARY KEY, id TEXT NOT NULL,
                revision INTEGER NOT NULL, actor INTEGER NOT NULL, decision TEXT NOT NULL,
                reason TEXT NOT NULL, binding TEXT NOT NULL, created REAL NOT NULL);
            CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON history
                BEGIN SELECT RAISE(ABORT,'immutable review history'); END;
            CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON history
                BEGIN SELECT RAISE(ABORT,'immutable review history'); END;
            CREATE TABLE IF NOT EXISTS poster_replacements (
                id TEXT NOT NULL, revision INTEGER NOT NULL, approval INTEGER NOT NULL REFERENCES history(sequence),
                previous TEXT NOT NULL, PRIMARY KEY(id,revision,approval));
            CREATE TRIGGER IF NOT EXISTS replacement_no_update BEFORE UPDATE ON poster_replacements
                BEGIN SELECT RAISE(ABORT,'immutable replacement approval'); END;
            CREATE TRIGGER IF NOT EXISTS replacement_no_delete BEFORE DELETE ON poster_replacements
                BEGIN SELECT RAISE(ABORT,'immutable replacement approval'); END;
            CREATE TABLE IF NOT EXISTS poster_retirement_approvals (
                approval INTEGER PRIMARY KEY REFERENCES history(sequence), selection TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS retirement_approval_no_update BEFORE UPDATE ON poster_retirement_approvals
                BEGIN SELECT RAISE(ABORT,'immutable catalog retirement approval'); END;
            CREATE TRIGGER IF NOT EXISTS retirement_approval_no_delete BEFORE DELETE ON poster_retirement_approvals
                BEGIN SELECT RAISE(ABORT,'immutable catalog retirement approval'); END;
            CREATE TABLE IF NOT EXISTS poster_catalog_receipts (
                batch TEXT PRIMARY KEY REFERENCES poster_batches(id), pr INTEGER NOT NULL, head TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS login_attempts(identity TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS poster_batches (
            id TEXT PRIMARY KEY, actor INTEGER NOT NULL, approval TEXT NOT NULL,
            state TEXT NOT NULL, created REAL NOT NULL, available REAL NOT NULL,
            lease TEXT, expires REAL, pr INTEGER, pr_head TEXT, merge_head TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS poster_batch_members (
            batch TEXT NOT NULL REFERENCES poster_batches(id),
            submission TEXT NOT NULL, revision INTEGER NOT NULL, destination TEXT NOT NULL,
            state TEXT NOT NULL, verified_head TEXT,
            PRIMARY KEY(batch,submission));
        CREATE TABLE IF NOT EXISTS poster_publication_events (
            sequence INTEGER PRIMARY KEY, batch TEXT NOT NULL REFERENCES poster_batches(id),
            state TEXT NOT NULL, actor INTEGER, created REAL NOT NULL, detail TEXT);
        CREATE TRIGGER IF NOT EXISTS publication_events_no_update BEFORE UPDATE ON poster_publication_events
            BEGIN SELECT RAISE(ABORT,'immutable publication history'); END;
        CREATE TRIGGER IF NOT EXISTS publication_events_no_delete BEFORE DELETE ON poster_publication_events
            BEGIN SELECT RAISE(ABORT,'immutable publication history'); END;
        CREATE TABLE IF NOT EXISTS logscan_display_names (
            user INTEGER PRIMARY KEY REFERENCES users(id), name TEXT NOT NULL);
            ''')
        key = self.root/'session.key'
        reject_links(key)
        try:
            with key.open('xb') as out:
                os.chmod(key, 0o600)
                out.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        self.secret = regular(self.root, 'session.key').read_bytes()
        if len(self.secret) != 32:
            raise Invalid('Invalid session key')

    @contextmanager
    def db(self):
        reject_links(self.path)
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=10000')
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def create_user(self, name, password, role):
        if not re.fullmatch(r'[A-Za-z0-9_.-]{3,48}', name) or len(password) < 12 or len(password) > 256 or role not in {'contributor','maintainer'}:
            raise Invalid('Use a 3–48 character account name and a 12–256 character password')
        with self.db() as db:
            db.execute('INSERT INTO users(name,password,role) VALUES(?,?,?)',
                       (name, generate_password_hash(password), role))

    def logscan_user(self, member):
        # Local account names cannot contain a colon. This stable namespace preserves
        # ownership across Discord display-name changes or local account collisions.
        name = 'logscan:' + member['id']
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO users(name,password,role) VALUES(?,'','contributor')", (name,))
            actor = db.execute('SELECT id FROM users WHERE name=?', (name,)).fetchone()
            db.execute('''INSERT INTO logscan_display_names(user,name) VALUES(?,?)
                ON CONFLICT(user) DO UPDATE SET name=excluded.name WHERE name<>excluded.name''',
                       (actor['id'],member['name']))
        return dict(id=actor['id'], name=member['name'],
                    role='maintainer' if member['maintainer'] else 'contributor')

    def directory(self, identity, revision):
        if not re.fullmatch('[0-9a-f]{32}', identity) or type(revision) is not int or not 1 <= revision <= 1000:
            raise Invalid('Invalid submission revision')
        path = self.root/'files'/identity/str(revision)
        reject_links(path)
        return path

    def recover(self, db):
        # A restarted instance never approves unfinished work. The fixed lease
        # exceeds the rendering timeout; another live instance isn't interrupted.
        db.execute("UPDATE revisions SET status='failed',report=? WHERE status='processing' AND updated < ? - CASE WHEN json_type(request,'$.era_group') IS NULL THEN 150 ELSE 900 END",
                   (json.dumps({'error':'Processing was interrupted; create a corrected revision.'}), time.time()))

    def list(self, user, *, kind=None):
        with self.db() as db:
            self.recover(db)
            return [dict(r) for r in db.execute('''SELECT s.id,s.owner,r.*,
                COALESCE(n.name,CASE WHEN u.name LIKE 'logscan:%' THEN 'Discord contributor' ELSE u.name END) AS contributor,
                r.status<>'processing' AND NOT EXISTS (
                    SELECT 1 FROM poster_batch_members WHERE submission=s.id
                ) AS removable,
                (SELECT m.state FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
                 WHERE m.submission=s.id AND m.revision=r.revision ORDER BY CASE m.state WHEN 'needs_attention' THEN 0 WHEN 'publishing' THEN 1
                              WHEN 'pr_open' THEN 2 WHEN 'queued' THEN 3 ELSE 4 END, b.created DESC LIMIT 1) AS publication_state
                FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision
                JOIN users u ON u.id=s.owner LEFT JOIN logscan_display_names n ON n.user=u.id
                WHERE r.status<>'withdrawn' AND (?='maintainer' OR s.owner=?)
                    AND (? IS NULL OR json_extract(r.request,'$.kind')=?) ORDER BY r.updated DESC''',
                (user['role'], user['id'], kind, kind))]

    def item(self, identity, revision=None):
        with self.db() as db:
            self.recover(db)
            row = db.execute('''SELECT r.*,s.owner,
                COALESCE(n.name,CASE WHEN u.name LIKE 'logscan:%' THEN 'Discord contributor' ELSE u.name END) AS contributor
                FROM submissions s
                JOIN revisions r ON s.id=r.id JOIN users u ON s.owner=u.id
                LEFT JOIN logscan_display_names n ON n.user=u.id
                WHERE s.id=? AND r.revision=COALESCE(?,s.revision)''', (identity, revision)).fetchone()
        if row is None:
            raise Invalid('Submission not found')
        item = dict(row)
        item['request'] = json.loads(item['request'])
        item['report'] = json.loads(item['report']) if item['report'] else {}
        item['binding'] = fingerprint({k:item[k] for k in ('id','revision','request','source_hash','artifact_hash','report')})
        return item

    def inspect(self, identity, revision=None):
        item = self.item(identity, revision)
        if item['status'] in {'preview','ready_for_review','approved','superseded'} and item['artifact']:
            try:
                folder = self.directory(identity, item['revision'])
                request = item['request']
                from .artwork import check_companions
                check_companions(request, item['report'], folder)
                from .variants import verify
                verify(request, item['report'], folder)
                from .era_groups import verify as verify_era
                verify_era(request, item['report'], folder)
                intent = request.get('guided', {})
                exact = intent.get('action') == 'delete' or 'rename' in intent
                matching = (fingerprint(request['template_snapshot']) == request['template_hash']
                            if exact or request.get('era_group')
                            else template_matches(request, template(request['kind'],request['template'])))
                if not matching and intent.get('aspect_color'):
                    from .aspect_settings import matches_updated_template
                    matching = matches_updated_template(request, template(request['kind'], request['template']))
                if not matching and intent.get('country_settings'):
                    from .country_settings import matches_updated_template
                    matching = matches_updated_template(request, template(request['kind'], request['template']))
                if (json.loads(regular(folder,'request.json').read_bytes()) != item['request']
                        or sha256(regular(folder,'source')) != item['source_hash']
                        or sha256(regular(folder,item['artifact'])) != item['artifact_hash']
                        or not matching):
                    raise Invalid('Changed bytes or template')
            except (ValueError, OSError, KeyError, TypeError):
                with self.db() as db:
                    db.execute("UPDATE revisions SET status='stale' WHERE id=? AND revision=? AND status=?",
                               (identity,item['revision'],item['status']))
                item['status'] = 'stale'
        return item

    def create(self, user, metadata, upload, identity=None, *, guided=None, expected_revision=None, white=None, era_group=None):
        from .variants import WHITE, validate_pair

        request, raw = self._prepare_source(metadata, upload, guided)
        white_raw = b''
        if white is not None:
            request[WHITE], white_raw = self._prepare_source(*white)
        try:
            validate_pair(request, required_pair=True)
        except ValueError as error:
            raise Invalid(str(error)) from error
        if era_group is not None:
            request['era_group'] = era_group
        return self._save_revision(user, request, raw, identity,
                                   expected_revision=expected_revision, white_raw=white_raw)

    def _prepare_source(self, metadata, upload, guided):
        kind, selection = metadata.get('kind'), metadata.get('template')
        title, caption = metadata.get('title','').strip(), metadata.get('caption','').strip()
        if kind == 'default':
            caption = caption.upper()
            if caption and isinstance(selection, str) and selection.partition('.')[0] in NAME_ONLY_CATEGORIES:
                raise Invalid('This category uses a poster name and logo.')
        based_caption = guided and guided.get('category') == 'based' and guided.get('proposed')
        control_check = caption.replace('\n', '', 1) if based_caption else caption
        if not 1 <= len(title) <= 120 or len(caption) > 200 or any(ord(c)<32 for c in title+control_check):
            raise Invalid('Enter a title up to 120 characters and a caption up to 200 characters')
        selected = template(kind, selection)
        filename = upload.filename or ''
        if not filename or '/' in filename or '\\' in filename or ':' in filename or '\x00' in filename:
            raise Invalid('Upload a local PNG or JPEG filename')
        raw = upload.stream.read(MAX_UPLOAD+1)
        if not raw or len(raw) > MAX_UPLOAD:
            raise Invalid('Image must be at most 8 MiB')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw)) as image:
                    expected = 'PNG' if filename.lower().endswith('.png') else 'JPEG' if filename.lower().endswith(('.jpg','.jpeg')) else None
                    if image.format != expected or expected is None or image.width*image.height > MAX_PIXELS or getattr(image,'n_frames',1) != 1:
                        raise ValueError()
                    image.verify()
                with Image.open(io.BytesIO(raw)) as image:
                    image.load()
                    if guided:
                        low, high = image.convert('RGBA').getchannel('A').getextrema()
                        logo_kind = guided.get('logo_kind', 'logo')
                        if logo_kind == 'text':
                            if (image.format != 'PNG' or high != 0
                                    or selected['assets'].get('transparent.png') != hashlib.sha256(raw).hexdigest()):
                                raise Invalid('The catalog text-only asset could not be verified')
                        elif logo_kind in {'poster', 'background'}:
                            asset = selected['definition']['composer']['logo']
                            proof = guided.get('dependency', {}).get('sha256') if logo_kind == 'poster' else selected['assets'].get(asset)
                            if proof != hashlib.sha256(raw).hexdigest():
                                raise Invalid('The catalog source artwork could not be verified')
                        elif image.format != 'PNG' or low == 255 or high == 0:
                            raise Invalid('Use a transparent PNG logo with visible artwork')
        except Invalid:
            raise
        except Exception as error:
            raise Invalid('Upload a valid single-frame PNG or JPEG, at most 24 megapixels') from error
        request = dict(kind=kind,template=selection,title=title,caption=caption,
                       template_hash=fingerprint(selected),template_snapshot=selected,
                       source_hash=hashlib.sha256(raw).hexdigest())
        if guided:
            request['guided'] = guided
        return request, raw

    def create_deletion(self, user, guided, raw, identity=None):
        return self._save_revision(user, self._deletion_request(guided, raw), raw, identity, deletion=True)

    def create_rename(self, user, selection, guided, raw, identity=None, *, expected_revision=None):
        original = guided['rename']['original']
        digest = hashlib.sha256(raw).hexdigest()
        if digest != original['sha256'] or len(raw) != original['size']:
            raise Invalid('Published artwork changed while saving the rename.')
        selected = dict(kind='default', target=original['path'], action='rename')
        request = dict(kind='default', template=selection, title=Path(guided['destination']).stem, caption='',
                       template_hash=fingerprint(selected), template_snapshot=selected, source_hash=digest, guided=guided)
        return self._save_revision(user, request, raw, identity, expected_revision=expected_revision)

    def _deletion_request(self, guided, raw):
        previous = guided['previous']
        digest = hashlib.sha256(raw).hexdigest()
        if digest != previous['sha256'] or len(raw) != previous['size']:
            raise Invalid('Current artwork changed while saving the deletion target')
        selected = {'kind':'default', 'target':guided['destination'], 'action':'delete'}
        return dict(kind='default', template='delete', title=Path(guided['destination']).stem, caption='',
                    template_hash=fingerprint(selected), template_snapshot=selected,
                    source_hash=digest, guided=guided)

    def submit_deletions(self, user, targets):
        requests = [(self._deletion_request(guided, raw), raw) for guided, raw in targets]
        created, folders = [], []
        try:
            with self.db() as db:
                existing = {}
                for request, _ in requests:
                    intent = request['guided']
                    match = db.execute("""SELECT s.id FROM submissions s
                        JOIN revisions r ON r.id=s.id AND r.revision=s.revision
                        WHERE s.owner=? AND r.status IN ('ready_for_review','approved')
                        AND json_extract(r.request,'$.guided.action')='delete'
                        AND json_extract(r.request,'$.guided.destination')=?
                        AND json_extract(r.request,'$.guided.previous.blob')=?
                        AND json_extract(r.request,'$.guided.reason')=?
                        LIMIT 1""", (user['id'], intent['destination'], intent['previous']['blob'], intent['reason'])).fetchone()
                    if match:
                        existing[intent['destination']] = match['id']
                pending = [(request, raw) for request, raw in requests if request['guided']['destination'] not in existing]
                if pending:
                    self._check_capacity(sum(len(raw) for _, raw in pending), deletion=True)
                now = time.time()
                for request, raw in requests:
                    prior = existing.get(request['guided']['destination'])
                    if prior:
                        created.append(prior)
                        continue
                    identity = uuid.uuid4().hex
                    db.execute('INSERT INTO submissions VALUES(?,?,1)', (identity, user['id']))
                    folder = self.directory(identity, 1)
                    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
                    folders.append(folder)
                    self._record_revision(db, folder, identity, 1, request, raw, True, 'ready_for_review', now)
                    digest = request['source_hash']
                    binding = fingerprint(dict(id=identity, revision=1, request=request,
                                               source_hash=digest, artifact_hash=digest, report={}))
                    db.execute("""INSERT INTO history(id,revision,actor,decision,reason,binding,created)
                                  VALUES(?,1,?,'ready_for_review','',?,?)""",
                               (identity, user['id'], binding, now))
                    created.append(identity)
        except BaseException:
            for folder in folders:
                shutil.rmtree(folder, ignore_errors=True)
                try:
                    folder.parent.rmdir()
                except OSError:
                    pass
            raise
        return created

    def _check_capacity(self, size, *, deletion=False):
        if shutil.disk_usage(self.root).free - size < 256*1024**2:
            raise Invalid('The Studio host is low on free disk space. Ask the server operator to free space and retry.')
        files = self.root/'files'
        used = sum(p.stat().st_size for p in files.rglob('*') if p.is_file()) if files.exists() else 0
        reserve = 0 if deletion else 32*1024**2
        if used + size + reserve > 2*1024**3:
            if deletion:
                raise Invalid('Studio has reached its 2 GiB artwork storage limit and cannot save the review image. Ask a Studio Maintainer to free storage and retry.')
            raise Invalid('Studio has reached its 2 GiB artwork storage limit. Ask a Studio Maintainer to free storage and retry.')

    def _record_revision(self, db, folder, identity, revision, request, raw, use_source, status, now):
        atomic_bytes(folder/'source',raw)
        atomic_bytes(folder/'request.json',json.dumps(request).encode())
        artifact = 'source' if use_source else None
        artifact_hash = request['source_hash'] if use_source else None
        db.execute('INSERT INTO revisions VALUES(?,?,?,?,?,?,NULL,?,?)',
                   (identity,revision,json.dumps(request),request['source_hash'],artifact,artifact_hash,status,now))

    @staticmethod
    def _draft_backgrounds(db, identity):
        rows = db.execute('''SELECT json_extract(r.request,'$.guided.background') AS color,
                                    json_extract(r.request,'$.white_variant.guided.background') AS white_color
            FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision
            WHERE s.id<>? AND r.status<>'withdrawn' AND color IS NOT NULL''', (identity or '',))
        return {color.upper() for row in rows for color in row if color}

    def draft_backgrounds(self, identity=None):
        with self.db() as db:
            return self._draft_backgrounds(db, identity)

    @staticmethod
    def _pending_destinations(db, identity):
        rows = db.execute("""SELECT json_extract(r.request,'$.guided.destination') AS destination,
                           json_extract(r.request,'$.white_variant.guided.destination') AS white_destination
                    FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision
                    WHERE s.id<>? AND r.status NOT IN ('withdrawn','rejected','superseded')
                    AND (json_extract(r.request,'$.guided.action')='add'
                        OR json_type(r.request,'$.guided.rename') IS NOT NULL)
                    AND (NOT EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id AND m.revision=r.revision)
                        OR EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id
                                    AND m.revision=r.revision AND m.state<>'published'))
                    """, (identity or '',))
        paths = {path for row in rows for path in row if path}
        grouped = db.execute("""SELECT json_extract(target.value,'$.path') AS path
            FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision,
                 json_each(r.request,'$.era_group.targets') AS target
            WHERE s.id<>? AND r.status NOT IN ('withdrawn','rejected','superseded')
            AND json_extract(r.request,'$.guided.action')='add'
            AND (NOT EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id AND m.revision=r.revision)
                OR EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id
                            AND m.revision=r.revision AND m.state<>'published'))""", (identity or '',))
        paths.update(row['path'] for row in grouped if row['path'])
        return paths

    def pending_destinations(self, identity=None):
        with self.db() as db:
            return self._pending_destinations(db, identity)

    def _save_revision(self, user, request, raw, identity, *, deletion=False, expected_revision=None, white_raw=b''):
        with self.db() as db:
            self._check_capacity(len(raw) + len(white_raw), deletion=deletion)
            intent = request.get('guided', {})
            white = request.get('white_variant', {}).get('guided', {})
            if ((intent.get('catalog_editor') and intent.get('action') == 'add')
                    or (intent.get('category') in NAME_ONLY_CATEGORIES
                        and (intent.get('action') == 'add' or 'rename' in intent))):
                from .publication_plan import collision_key

                destination = intent['destination']
                keys = {collision_key(destination)}
                if white:
                    keys.add(collision_key(white['destination']))
                if request.get('era_group', {}).get('kind') == 'series_add':
                    keys.update(collision_key(row['path']) for row in request['era_group']['targets'])
                    scope = request['era_group']['scope']
                    if scope['new']:
                        if scope['category'] == 'awards':
                            from .poster_categories import award_family
                            if any(award_family(path) == scope['group'] for path in self._pending_destinations(db, identity)):
                                raise Invalid('This award family already has a pending creation.')
                        other = db.execute("""SELECT json_extract(r.request,'$.era_group.scope') AS scope
                            FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision
                            WHERE s.id<>? AND r.status NOT IN ('withdrawn','rejected','superseded')
                            AND json_extract(r.request,'$.era_group.kind')='series_add'
                            AND json_extract(r.request,'$.era_group.scope.category')=?
                            AND json_extract(r.request,'$.era_group.scope.new')=1
                            AND (NOT EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id AND m.revision=r.revision)
                                OR EXISTS (SELECT 1 FROM poster_batch_members m WHERE m.submission=s.id
                                           AND m.revision=r.revision AND m.state<>'published'))""",
                            (identity or '', scope['category']))
                        if any(candidate['group'] == scope['group'] or candidate['name'].casefold() == scope['name'].casefold()
                               for row in other for candidate in (json.loads(row['scope']),)):
                            raise Invalid('This family already has a pending creation.')
                if keys.intersection(collision_key(path) for path in self._pending_destinations(db, identity)):
                    raise Invalid(f'{destination} is already in another Studio submission. Choose a different poster name.')
                if family := intent.get('award_family_new'):
                    from .poster_categories import award_family
                    pending = db.execute("""SELECT json_extract(r.request,'$.guided.award_family_new.name') AS name
                        FROM submissions s JOIN revisions r ON r.id=s.id AND r.revision=s.revision
                        WHERE s.id<>? AND r.status NOT IN ('withdrawn','rejected','superseded')
                        AND json_type(r.request,'$.guided.award_family_new') IS NOT NULL
                        AND NOT EXISTS (SELECT 1 FROM poster_batch_members m
                            WHERE m.submission=s.id AND m.revision=r.revision AND m.state='published')
                        """, (identity or '',))
                    if (any(award_family(path) == family['code'] for path in self._pending_destinations(db, identity))
                            or any(row['name'].casefold() == family['name'].casefold() for row in pending)):
                        raise Invalid('This award family already has a pending addition.')
                if intent.get('rating_system', {}).get('new_mode'):
                    from .rating_editor import folder
                    if any(folder(path) == intent['rating_system']['group']
                           for path in self._pending_destinations(db, identity)):
                        raise Invalid('This rating system already has a pending addition.')
            if (intent.get('aspect_color') or intent.get('country_color_changed') or
                    (request.get('era_group', {}).get('kind') in {'award', 'chart'}
                     and request['era_group']['scope']['color_changed']) or
                    (intent.get('action') == 'add' and intent.get('logo_kind') != 'background'
                     and not intent.get('award_family_source') and not intent.get('shared_family_source')
                     and not any(intent.get('rating_system', {}).get(rule) for rule in ('inherited', 'palette_reuse'))
                     and (intent.get('proposed') or (intent.get('catalog_editor') and intent.get('base_poster'))))):
                from .guided import catalog_backgrounds, nearby_background
                occupied = set(catalog_backgrounds()) | self._draft_backgrounds(db, identity)
                from .variants import LANGUAGE_PAIRS
                distinct = white and not intent.get('series_group') and intent['category'] not in LANGUAGE_PAIRS | {'country'}
                for settings in (intent, white) if distinct else (intent,):
                    color = settings['background']
                    if not color:
                        raise Invalid('Enter a background color for each new poster.')
                    if color in occupied:
                        suggestion = nearby_background(color, occupied)
                        raise Invalid(f'Background color {color} is already used. Try {suggestion} or choose another color.')
                    occupied.add(color)
            if identity:
                old = db.execute('SELECT * FROM submissions WHERE id=?',(identity,)).fetchone()
                if old is None or old['owner'] != user['id']:
                    raise Invalid('Submission not found')
                if expected_revision is not None and old['revision'] != expected_revision:
                    raise Invalid('The submission changed. Reopen the current revision to make corrections.')
                active = db.execute('SELECT status FROM revisions WHERE id=? AND revision=?',(identity,old['revision'])).fetchone()[0]
                if active == 'withdrawn':
                    raise Invalid('This submission was removed from the queue')
                publishing = db.execute("""
                    SELECT 1 FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
                    WHERE m.submission=? AND m.revision=? AND b.state IN ('queued','publishing','pr_open')""",
                    (identity,old['revision'])).fetchone()
                if publishing:
                    raise Invalid('Wait for the current publication batch to finish before revising')
                if active == 'processing':
                    raise Invalid('Wait for processing to finish')
                revision = old['revision']+1
                db.execute("UPDATE revisions SET status='superseded' WHERE id=? AND revision=?",(identity,old['revision']))
                db.execute('UPDATE submissions SET revision=? WHERE id=?',(revision,identity))
            else:
                identity, revision = uuid.uuid4().hex, 1
                db.execute('INSERT INTO submissions VALUES(?,?,?)',(identity,user['id'],revision))
            folder = self.directory(identity,revision)
            folder.mkdir(parents=True,exist_ok=False,mode=0o700)
            exact = deletion or 'rename' in intent
            try:
                if white_raw:
                    (folder / 'white').mkdir(mode=0o700)
                    atomic_bytes(folder / 'white/source', white_raw)
                self._record_revision(db, folder, identity, revision, request, raw,
                                      exact, 'preview' if exact else 'draft', time.time())
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
        return identity

    def withdraw(self, identity, user, revision):
        self.withdraw_selected(user, [(identity, revision)])

    def withdraw_selected(self, user, selections):
        with self.db() as db:
            self.recover(db)
            for identity, revision in selections:
                self._withdraw(db, identity, user, revision)

    def _withdraw(self, db, identity, user, revision):
        row = db.execute('''SELECT s.owner,r.* FROM submissions s
            JOIN revisions r ON r.id=s.id AND r.revision=s.revision WHERE s.id=?''', (identity,)).fetchone()
        if row is None or (row['owner'] != user['id'] and user['role'] != 'maintainer'):
            raise Invalid('Submission not found')
        if row['revision'] != revision:
            raise Invalid('The revision changed. Review the current submission before removing it.')
        if row['status'] == 'withdrawn':
            return
        if row['status'] == 'processing' or db.execute('''
                SELECT 1 FROM poster_batch_members WHERE submission=?
            ''', (identity,)).fetchone():
            raise Invalid('This revision is being processed or belongs to a publication batch')
        binding = fingerprint(dict(id=identity,revision=revision,request=json.loads(row['request']),
            source_hash=row['source_hash'],artifact_hash=row['artifact_hash'],
            report=json.loads(row['report']) if row['report'] else {}))
        now = time.time()
        db.execute("UPDATE revisions SET status='withdrawn',updated=? WHERE id=? AND revision=?",
                   (now,identity,revision))
        db.execute('''INSERT INTO history(id,revision,actor,decision,reason,binding,created)
            VALUES(?,?,?,'withdrawn','Removed from Submissions',?,?)''',
                   (identity,revision,user['id'],binding,now))

    def publication_receipt(self, identity, revision):
        with self.db() as db:
            return db.execute("""
                SELECT m.state,m.verified_head,b.pr,b.error,c.pr AS catalog_pr
                FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
                LEFT JOIN poster_catalog_receipts c ON c.batch=b.id
                WHERE m.submission=? AND m.revision=? ORDER BY CASE m.state WHEN 'needs_attention' THEN 0 WHEN 'publishing' THEN 1
                              WHEN 'pr_open' THEN 2 WHEN 'queued' THEN 3 ELSE 4 END, b.created DESC LIMIT 1
            """,(identity,revision)).fetchone()

    def claim(self, identity, revision):
        try:
            with self.db() as db:
                self.recover(db)
                result = db.execute(
                    "UPDATE revisions SET status='processing',updated=? WHERE id=? AND revision=? "
                    "AND status IN ('draft','failed') AND artifact IS NULL AND artifact_hash IS NULL",
                    (time.time(),identity,revision),
                )
                if result.rowcount != 1:
                    raise Invalid('This revision has already been processed')
        except sqlite3.IntegrityError as error:
            raise Invalid('Another image is processing. Try this draft again shortly.') from error

    def finish(self, identity, revision, result=None, *, failure=None):
        with self.db() as db:
            if result:
                db.execute("UPDATE revisions SET status='preview',artifact=?,artifact_hash=?,report=?,updated=? WHERE id=? AND revision=? AND status='processing'",
                    (result['artifact'],result['artifact_hash'],json.dumps(result['validation']),time.time(),identity,revision))
            else:
                report = failure or {'error': 'Processing or validation failed. Try generating the preview again.'}
                db.execute("UPDATE revisions SET status='failed',report=?,updated=? WHERE id=? AND revision=? AND status='processing'",
                    (json.dumps(report),time.time(),identity,revision))

    def decide(self, identity, user, decision, revision, binding, reason='', *, replacement=None, retirement=None):
        item = self.inspect(identity)
        if revision != item['revision'] or not re.fullmatch('[0-9a-f]{64}',binding) or not hmac.compare_digest(binding,item['binding']):
            raise Invalid('Revision changed; refresh and inspect the current preview')
        if decision in {'submit', 'approved'}:
            from .era_groups import require_group
            require_group(item['request'])
            from .variants import validate_pair
            try:
                validate_pair(item['request'], required_pair=True)
            except ValueError as error:
                raise Invalid(str(error)) from error
        if decision == 'submit':
            if item['owner'] != user['id'] or item['status'] != 'preview':
                raise Invalid('Only the contributor can submit a validated preview')
            status = 'ready_for_review'
        elif decision in {'approved','rejected','changes_requested'}:
            revisiting = decision == 'approved' and retirement and item['status'] == 'approved'
            if user['role'] != 'maintainer' or (item['status'] != 'ready_for_review' and not revisiting):
                raise Invalid('A maintainer must review the submitted revision')
            if decision != 'approved' and not reason.strip():
                raise Invalid('A reason is required')
            status = decision
        else:
            raise Invalid('Unsupported decision')
        if len(reason) > 1000:
            raise Invalid('Keep the explanation under 1000 characters')
        with self.db() as db:
            row = db.execute('SELECT status FROM revisions WHERE id=? AND revision=?',(identity,revision)).fetchone()
            current = db.execute('SELECT revision FROM submissions WHERE id=?',(identity,)).fetchone()[0]
            if current != revision or row['status'] != item['status']:
                raise Invalid('Submission changed during review; refresh')
            if item['status'] == 'approved' and db.execute(
                'SELECT 1 FROM poster_batch_members WHERE submission=? AND revision=?', (identity, revision)
            ).fetchone():
                raise Invalid('This revision already belongs to a publication batch')
            db.execute('UPDATE revisions SET status=?,updated=? WHERE id=? AND revision=?',(status,time.time(),identity,revision))
            approval = db.execute('INSERT INTO history(id,revision,actor,decision,reason,binding,created) VALUES(?,?,?,?,?,?,?)',
                                  (identity,revision,user['id'],status,reason.strip(),binding,time.time()))
            if replacement is not None:
                if decision != 'approved' or item['request']['kind'] != 'default':
                    raise Invalid('Replacement requires a Default poster approval')
                db.execute('INSERT INTO poster_replacements VALUES(?,?,?,?)',
                           (identity,revision,approval.lastrowid,json.dumps(replacement,sort_keys=True)))
            if retirement is not None:
                if decision != 'approved' or not replacement or item['request'].get('guided', {}).get('action') != 'delete':
                    raise Invalid('Catalog retirement requires approval of the exact artwork deletion')
                db.execute('INSERT INTO poster_retirement_approvals VALUES(?,?)',
                           (approval.lastrowid, json.dumps(retirement, sort_keys=True)))
        return status

    def retirement(self, approval):
        with self.db() as db:
            row = db.execute('SELECT selection FROM poster_retirement_approvals WHERE approval=?', (approval,)).fetchone()
        return json.loads(row['selection']) if row else None

    def replacement(self, identity, revision, approval):
        with self.db() as db:
            row = db.execute('SELECT previous FROM poster_replacements WHERE id=? AND revision=? AND approval=?',
                             (identity,revision,approval)).fetchone()
        return json.loads(row['previous']) if row else None

    def history(self, identity):
        with self.db() as db:
            return [dict(r) for r in db.execute('''SELECT h.*,
                COALESCE(n.name,CASE WHEN u.name LIKE 'logscan:%' THEN 'Discord contributor' ELSE u.name END) AS actor_name
                FROM history h JOIN users u ON u.id=h.actor LEFT JOIN logscan_display_names n ON n.user=u.id
                WHERE h.id=? ORDER BY sequence''',(identity,))]
