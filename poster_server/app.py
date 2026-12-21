"""Server-rendered authenticated contributor and maintainer interface."""
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from io import BytesIO
import json
import logging
import os
import re
from pathlib import Path, PurePosixPath
import secrets
import sys
import time
import unicodedata
from urllib.parse import urlencode

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import NotFound, SecurityError, TooManyRequests
from werkzeug.middleware.dispatcher import DispatcherMiddleware

from create_defaults.regular_files import regular
from create_defaults.bulk.common import sha256
from create_people_posters.people_diagnostics import DiagnosticError
from create_people_posters.people_process import run_process
from .adapters import ROOT, choices
from .logscan_identity import LogscanIdentity
from .storage import Store, Invalid, MAX_UPLOAD
from .caption_policy import MissingTranslation, TranslationUnavailable, WEBLATE, validate_caption


LOGGER = logging.getLogger(__name__)
PREVIEW_FAILURES = {
    'request_integrity': 'The saved request could not be verified. Create a corrected revision.',
    'worker_unavailable': 'The preview worker could not run. Try generating the preview again.',
    'timeout': 'Preview generation timed out. Try generating the preview again.',
    'memory_limit': 'Preview generation reached the worker memory limit. Try a smaller source image.',
    'render_failed': 'The renderer could not finish this preview. Retry or revise the artwork and caption.',
    'result_integrity': 'The generated preview could not be verified. Try generating it again.',
}


def process(store, identity, *, expected_revision=None, claimed=False):
    item = store.item(identity)
    revision = item['revision']
    if expected_revision is not None and revision != expected_revision:
        raise Invalid('This revision changed. Open the current submission to preview it.')
    if not claimed:
        store.claim(identity,revision)
    folder = store.directory(identity,revision)
    # No dotenv, Python injection variables, credentials, model settings or
    # production paths are inherited by the worker. A fixed trusted script runs.
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','LANG','LC_ALL'}}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    failure = 'request_integrity'
    try:
        if json.loads(regular(folder,'request.json').read_bytes()) != item['request']:
            raise Invalid('Request identity changed')
        # The production guard treats PWD as a password alias on POSIX. Keep
        # the script argument fixed and relative to trusted source, rather than
        # weakening its credential filter to admit an absolute PWD-prefixed path.
        failure = 'worker_unavailable'
        era = item['request'].get('era_group')
        script = 'poster_server/era_worker.py' if era else 'poster_server/worker.py'
        timeout = max(90, len(era.get('preview_paths', era['targets']))*12) if era else 90
        result = run_process([os.path.abspath(sys.executable),'-I','-B',script,str(folder)],
                             cwd=ROOT,env=env,timeout=timeout)
        if result.returncode != 0:
            failure = 'memory_limit' if result.returncode == 70 else 'render_failed'
            raise Invalid('Processing failed')
        failure = 'result_integrity'
        data = regular(folder,'result.json').read_bytes()
        if len(data) > 32_768:
            raise Invalid('Unexpected processing result')
        value = json.loads(data)
        if (value['artifact'] not in {'poster.jpg','poster.png'}
                or value['template_hash'] != item['request']['template_hash']
                or value['publication_authorized'] is not False
                or sha256(regular(folder,'source')) != item['source_hash']
                or sha256(regular(folder,value['artifact'])) != value['artifact_hash']):
            raise Invalid('Processing evidence changed')
        from .artwork import check_companions
        check_companions(item['request'], value['validation'], folder)
        from .variants import verify
        verify(item['request'], value['validation'], folder)
        from .era_groups import verify as verify_era
        verify_era(item['request'], value['validation'], folder)
        store.finish(identity,revision,value)
        return
    except DiagnosticError as error:
        if failure == 'worker_unavailable' and error.diagnostic.category == 'timeout':
            failure = 'timeout'
    except Exception:
        pass
    LOGGER.warning('Poster Studio preview failed [%s].', failure)
    store.finish(identity, revision, failure={'code': failure, 'error': PREVIEW_FAILURES[failure]})


def create_app(storage=None, *, secure_cookie=None, url_prefix=None, logscan_origin=None):
    if url_prefix is None:
        url_prefix = os.environ.get('POSTER_URL_PREFIX', '')
    if url_prefix and not re.fullmatch(r'(?:/[a-zA-Z0-9_-]+)+', url_prefix):
        raise Invalid('Poster URL prefix must be an absolute path without a trailing slash')
    if secure_cookie is None:
        secure_cookie = os.environ.get('POSTER_SECURE_COOKIE') == '1'
    if logscan_origin is None:
        logscan_origin = os.environ.get('POSTER_LOGSCAN_ORIGIN', '')
    if logscan_origin and (not url_prefix or not secure_cookie):
        raise Invalid('Logscan sign-in requires a URL prefix and secure cookies')
    authority = LogscanIdentity(logscan_origin) if logscan_origin else None
    publish_enabled = bool(authority and os.environ.get('POSTER_PUBLICATION_ENABLED') == '1')
    if any(os.environ.get(k) for k in ('PEOPLE_OUTPUT_CONTRACT','POSTER_FONT_DIR','POSTER_ASSET_DIR')):
        raise Invalid('Clear production People output/resource overrides before starting this staging server')
    store = Store(storage or os.environ.get('POSTER_STORAGE',str(Path.home()/'.kometa-posters')))
    app = Flask(__name__)
    # Werkzeug's multipart decoder buffers 64 KiB reads plus boundary fragments.
    app.config.update(SECRET_KEY=store.secret,MAX_CONTENT_LENGTH=MAX_UPLOAD+64*1024,
        MAX_FORM_MEMORY_SIZE=128*1024,MAX_FORM_PARTS=12,
        SESSION_COOKIE_NAME='kometa_poster_session',SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',SESSION_COOKIE_SECURE=secure_cookie,
        APPLICATION_ROOT=url_prefix or '/', POSTER_LOGSCAN_SIGN_IN=bool(authority),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        TRUSTED_HOSTS=os.environ.get('POSTER_HOSTS','localhost,127.0.0.1,[::1]').split(','))
    app.extensions['poster_store'] = store
    app.jinja_env.filters['fromjson'] = json.loads
    app.jinja_env.filters['timestamp'] = lambda t: datetime.fromtimestamp(t,timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    dummy = generate_password_hash(secrets.token_urlsafe(24))

    @app.before_request
    def authenticate():
        g.user = None
        if request.routing_exception is not None:
            raise request.routing_exception
        if authority and request.endpoint == 'static':
            return None
        if authority and request.endpoint == 'login':
            return None
        if authority:
            # Logscan reuses recent Discord verification for the session.
            # Studio still authorizes each action against its own rules.
            status, result = authority.actor(request.cookies.get('session'), read_only=True)
            if status == 401:
                session.clear()
                if request.method == 'GET':
                    return redirect(url_for('login'))
                abort(401)
            if status in {429, 503}:
                g.logscan_verification_unavailable = True
            if status == 429:
                raise TooManyRequests(retry_after=result)
            if status != 200:
                abort(status)
            member = result
            if session.get('logscan_actor') != member['id']:
                session.clear()
                session['logscan_actor'] = member['id']
            g.user = store.logscan_user(member)
        session.setdefault('csrf',secrets.token_urlsafe(32))
        if not authority and 'user' in session:
            with store.db() as db:
                row = db.execute('SELECT id,name,role FROM users WHERE id=?',(session['user'],)).fetchone()
            g.user = dict(row) if row else None
        if request.method == 'POST':
            from create_defaults.bulk.poster_destinations import BRANCHED

            if (authority and request.endpoint == 'new' and request.args.get('category') in BRANCHED
                    and request.args.get('action') in {'add', 'replace'}):
                request.max_content_length = 2 * MAX_UPLOAD + 64 * 1024
            if (authority and request.endpoint == 'new' and request.args.get('action') == 'add'
                    and request.args.get('category') in {'chart', 'awards'}):
                # Family forms can submit the full catalog checkbox selection.
                request.max_form_parts = 128
            if not hmac.compare_digest(request.form.get('csrf','').encode(),session['csrf'].encode()):
                abort(400,description='The form expired. Reload and try again.')
        if request.endpoint not in {'login','static'} and g.user is None:
            return redirect(url_for('login'))

    @app.after_request
    def headers(response):
        cache_control = ('private, max-age=86400, immutable'
                         if request.endpoint == 'replacement_thumbnail' and response.status_code == 200
                         else 'no-store')
        response.headers.update({'Cache-Control':cache_control,'X-Content-Type-Options':'nosniff',
            'X-Frame-Options':'DENY','Referrer-Policy':'same-origin',
            'Content-Security-Policy':"default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"})
        return response

    def wants_artwork_json():
        editing = request.endpoint == 'new' and request.args.get('action') in {'add', 'replace'}
        return (request.method == 'POST' and (editing or request.endpoint == 'rename_poster')
                and request.accept_mimetypes.best == 'application/json')

    from .replacement import ArtworkUnavailable

    @app.errorhandler(ArtworkUnavailable)
    def artwork_unavailable(error):
        if wants_artwork_json():
            return jsonify(error=str(error)), 503
        return render_template('error.html', message=str(error)), 503

    @app.errorhandler(Invalid)
    def invalid(error):
        if wants_artwork_json():
            return jsonify(error=str(error)), 409
        return render_template('error.html', message=str(error),
                               translation_url=WEBLATE if isinstance(error, MissingTranslation) else None),409

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(429)
    @app.errorhandler(503)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(500)
    def error_page(error):
        if isinstance(error,SecurityError):
            # An invalid Host has no trusted URL adapter. Do not build links or
            # redirects from that request while rendering its rejection.
            return 'Invalid host.',400
        headers = {}
        if isinstance(error, TooManyRequests):
            delay = error.retry_after
            retry = f'Try again in {delay} seconds.' if delay else 'Try again shortly.'
            message = f'Discord membership verification is rate limited. {retry}'
            headers = {key: value for key, value in error.get_headers() if key.lower() != 'content-type'}
        elif error.code == 413:
            limit = request.max_content_length
            if request.content_length is not None and limit is not None and request.content_length > limit:
                message = ('The upload request is too large. Choose PNG images up to 8 MiB each.'
                           if limit > app.config['MAX_CONTENT_LENGTH']
                           else 'The upload request is too large. Choose one image up to 8 MiB.')
            else:
                message = 'The form exceeds a size or field-count limit. Reload the form and try again.'
        else:
            messages = {400:'Invalid or expired request.',401:'Sign in again to continue.',
                        403:'This account cannot access this workspace or submission.',
                        503:'Logscan could not verify your Discord membership. Try again shortly.',
                        404:'Submission not found.',
                        500:'The request could not be completed. Contact the maintainer.'}
            message = messages[error.code]
        if wants_artwork_json():
            return jsonify(error=message), error.code, headers
        return render_template('error.html', message=message), error.code, headers

    def accessible(identity, revision=None, *, inspect=True):
        item = store.item(identity,revision)
        if authority and item['request']['kind'] != 'default':
            abort(404)
        if g.user['role'] != 'maintainer' and item['owner'] != g.user['id']:
            abort(403)
        return store.inspect(identity,revision) if inspect else item

    @app.route('/login',methods=['GET','POST'])
    def login():
        if authority:
            if request.method != 'GET':
                abort(405)
            return redirect('/support/authorize?' + urlencode({'next': url_for('index')}))
        error = None
        if request.method == 'POST':
            name = request.form.get('name','')[:48]
            identity = hashlib.sha256((request.remote_addr or '').encode()).hexdigest()
            with store.db() as db:
                db.execute('DELETE FROM login_attempts WHERE created<?',(time.time()-900,))
                count = db.execute('SELECT COUNT(*) FROM login_attempts WHERE identity=?',(identity,)).fetchone()[0]
                row = db.execute('SELECT * FROM users WHERE name=?',(name,)).fetchone()
            password = request.form.get('password','')
            if count < 5 and len(password) <= 256 and check_password_hash(row['password'] if row else dummy,password) and row:
                session.clear()
                session.update(user=row['id'],csrf=secrets.token_urlsafe(32))
                session.permanent = True
                with store.db() as db:
                    db.execute('DELETE FROM login_attempts WHERE identity=?',(identity,))
                return redirect(url_for('index'))
            with store.db() as db:
                db.execute('INSERT INTO login_attempts VALUES(?,?)',(identity,time.time()))
            error = 'Sign-in failed or temporarily rate limited. Try again later.'
        return render_template('login.html',error=error)

    @app.post('/logout')
    def logout():
        if authority:
            abort(405)
        session.clear()
        return redirect(url_for('login'))

    from .variants import pair_labels
    from create_defaults.bulk.rating_systems import system_name as rating_system_name
    app.jinja_env.globals['rating_system_name'] = rating_system_name
    from .guided import ACTION_LABELS, CATEGORIES, LOGO_COLOR_LABELS, NAME_ONLY_CATEGORIES, WHITE_LOGO_CATEGORIES
    app.jinja_env.globals.update(action_labels=ACTION_LABELS, white_logo_categories=WHITE_LOGO_CATEGORIES,
                                 logo_color_labels=LOGO_COLOR_LABELS, name_only_categories=NAME_ONLY_CATEGORIES, pair_labels=pair_labels)
    submission_actions = {'all': 'All actions', **ACTION_LABELS}
    category_groups = {'calendar': ('decade', 'year'), 'language': ('audiolanguage', 'subtitlelanguage')}
    group_labels = {'calendar': 'Decade / Year', 'language': 'Audio / Subtitle Language'}

    def grouped_category(category):
        return next((group for group, members in category_groups.items() if category in members), category)

    category_choices = {}
    for category, policy in CATEGORIES.items():
        group = grouped_category(category)
        category_choices[group] = group_labels.get(group, policy['name'])
    submission_categories = {'all': 'All categories', **category_choices}
    app.jinja_env.globals.update(category_choices=category_choices, category_groups=category_groups,
                                 grouped_category=grouped_category, group_labels=group_labels)

    def submission_category(metadata):
        intent = metadata.get('guided', {})
        template_category = metadata.get('template_snapshot', {}).get('definition', {}).get('category', '')
        category = intent.get('category') or template_category.lower()
        return category if category in CATEGORIES else None

    def submission_category_label(metadata):
        category = submission_category(metadata)
        label = submission_categories.get(grouped_category(category))
        if category == 'contentrating':
            from create_defaults.bulk.rating_systems import system_name
            from .rating_editor import folder
            group = folder(metadata.get('guided', {}).get('destination', ''))
            if group:
                return f'{label} · {system_name(group)}'
        return label

    def submission_action(metadata):
        intent = metadata.get('guided', {})
        action = intent.get('action')
        if action == 'replace' and intent.get('filename_action') == 'new':
            return 'add'
        return action if action in {'add', 'replace', 'delete'} else 'add'

    def logo_color_exception(metadata):
        return (submission_category(metadata) in WHITE_LOGO_CATEGORIES
                and metadata.get('guided', {}).get('logo_color') == 'original')

    issue_filters = {
        'all': 'All checks', 'ready': 'Ready for approval', 'none': 'No issues',
        'attention': 'Needs attention', 'translation': 'Translation issues',
        'color': 'Color exceptions', 'validation': 'Validation issues', 'catalog': 'Catalog issues',
        'publication': 'Publication issues',
    }

    def submission_issues(metadata, status, report, publication_state):
        from .variants import WHITE, required
        from .era_groups import required as era_required
        from .guided import DEFINITION_REQUIRED

        issues = []
        if logo_color_exception(metadata):
            issues.append(('color', 'Color exception'))
        if publication_state == 'published':
            return issues
        translation = caption_issue(metadata)
        if translation:
            issues.append(('translation', {
                'missing': 'Missing translation', 'unavailable': 'Translation check unavailable',
                'invalid': 'Caption issue',
            }[translation['state']]))
        intent = metadata.get('guided', {})
        if required(intent) and WHITE not in metadata:
            issues.append(('validation', 'Missing paired artwork'))
        if era_required(intent) and not metadata.get('era_group'):
            issues.append(('validation', 'Missing grouped artwork'))
        white_report = report.get(WHITE, {}).get('validation', {})
        if status == 'failed' or report.get('error') or white_report.get('error'):
            issues.append(('validation', 'Preview failed'))
        if status == 'stale':
            issues.append(('validation', 'Stale revision'))
        if report.get('warnings') or white_report.get('warnings'):
            issues.append(('validation', 'Validation warning'))
        if intent.get('proposed') and intent.get('action') != 'add' and DEFINITION_REQUIRED:
            issues.append(('catalog', 'Catalog mapping required'))
        if publication_state == 'needs_attention':
            issues.append(('publication', 'Publication needs attention'))
        return issues

    def submission_filters():
        view = request.args.get('action', 'all')
        category = grouped_category(request.args.get('category', 'all'))
        issue = request.args.get('issue', 'all')
        if view not in submission_actions or category not in submission_categories or issue not in issue_filters:
            abort(400)
        return view, category, issue

    @app.get('/')
    def index():
        view, category, issue = submission_filters()
        from . import poster_categories

        items = store.list(g.user, kind='default' if authority else None)
        family = request.args.get('family', '')
        if family and not re.fullmatch(r'[a-z0-9.-]{1,160}', family):
            abort(400)
        action_counts, category_counts, issue_counts = Counter(), Counter(), Counter()
        matching = []
        for item in items:
            item['metadata'] = json.loads(item['request'])
            item['action'] = submission_action(item['metadata'])
            item['category'] = submission_category(item['metadata'])
            item['category_label'] = submission_category_label(item['metadata'])
            item['family'] = item['metadata'].get('guided', {}).get('catalog_family')
            group = grouped_category(item['category'])
            action_matches = view == 'all' or item['action'] == view
            category_matches = category == 'all' or group == category
            in_scope = action_matches and category_matches and (not family or item['family'] == family)

            # Checks are needed for visible candidates and alternative filters
            # when a check filter is active. Count each submission once per check.
            issue_kinds = set()
            if in_scope or (issue != 'all' and (action_matches or category_matches)):
                item['issues'] = submission_issues(item['metadata'], item['status'],
                                                   json.loads(item['report']) if item['report'] else {},
                                                   item['publication_state'])
                issue_kinds = {kind for kind, _ in item['issues']}
                if issue_kinds:
                    issue_kinds.add('attention')
                else:
                    issue_kinds.add('none')
                    if item['status'] == 'ready_for_review':
                        issue_kinds.add('ready')
            issue_matches = issue == 'all' or issue in issue_kinds

            # Action and category links clear the family filter, as before.
            if category_matches and issue_matches:
                action_counts.update(('all', item['action']))
            if action_matches and issue_matches:
                category_counts.update(('all', group))
            if in_scope:
                issue_counts.update(issue_kinds)
                issue_counts['all'] += 1
                if issue_matches:
                    matching.append(item)
        page_size = 25
        pages = max(1, (len(matching) + page_size - 1) // page_size)
        page = max(1, min(pages, request.args.get('page', 1, type=int)))
        start = (page - 1) * page_size
        family_label = None
        if family and matching:
            family_label = poster_categories.family_label(matching[0]['category'], family)
        return render_template('index.html', items=matching[start:start+page_size], page=page, pages=pages,
                               view=view, category=category, family=family, family_label=family_label,
                               issue=issue, issue_filters=issue_filters,
                               action_counts=action_counts, category_counts=category_counts, issue_counts=issue_counts,
                               submission_actions=submission_actions,
                               submission_categories=submission_categories)

    @app.post('/submissions/selection')
    def submission_selection():
        view, category, issue = submission_filters()
        filters = dict(action=view, category=category, issue=issue if issue != 'all' else None, family=request.args.get('family') or None,
                       page=request.args.get('page', 1, type=int))
        back_url = url_for('index', **filters)
        action = request.form.get('operation')
        selected = request.form.getlist('submission')
        if action not in {'review', 'withdraw', 'confirm_withdraw'} or not 1 <= len(selected) <= 100:
            raise Invalid('Select between 1 and 100 submissions and choose an action.')
        items = []
        seen = set()
        for token in selected:
            identity, revision = token.split(':', 1) if ':' in token else ('', '')
            if not re.fullmatch('[a-f0-9]{32}', identity) or not re.fullmatch('[1-9][0-9]{0,6}', revision) or identity in seen:
                raise Invalid('Choose each current submission once.')
            seen.add(identity)
            item = accessible(identity, inspect=False)
            if item['revision'] != int(revision):
                raise Invalid('A selected submission changed. Refresh the queue and select it again.')
            item['action'] = submission_action(item['request'])
            item['category'] = submission_category(item['request'])
            item['category_label'] = submission_category_label(item['request'])
            if action != 'confirm_withdraw':
                receipt = store.publication_receipt(item['id'], item['revision'])
                item['issues'] = submission_issues(item['request'], item['status'], item['report'],
                                                   receipt['state'] if receipt else None)
            items.append(item)
        if action == 'confirm_withdraw':
            store.withdraw_selected(g.user, [(item['id'], item['revision']) for item in items])
            return redirect(back_url)
        return render_template('submission_selection.html', items=items, operation=action,
                               back_url=back_url, selection_url=url_for('submission_selection', **filters),
                               submission_actions=submission_actions, submission_categories=submission_categories)

    @app.post('/submissions/<identity>/withdraw')
    def withdraw_submission(identity):
        item = store.item(identity)
        if authority and item['request']['kind'] != 'default':
            abort(404)
        if item['owner'] != g.user['id'] and g.user['role'] != 'maintainer':
            abort(403)
        store.withdraw(identity, g.user, request.form.get('revision', type=int))
        return redirect(url_for('index'))

    def bulk_decide(tokens, decision, reason):
        from .bulk_review import expected_artwork, verify_artwork
        from .catalog_retirement import plan as catalog_plan
        from .guided import validate_filename_choice
        from .publication_plan import collision_key, live_inventory

        if decision not in {'approved', 'changes_requested', 'rejected'}:
            raise Invalid('Choose a bulk review decision.')
        if decision != 'approved' and not reason.strip():
            raise Invalid('A shared reason is required for Request changes or Reject.')
        if len(reason) > 1000:
            raise Invalid('Keep the explanation under 1000 characters.')

        selected = {}
        for value in tokens:
            identity, separator, token = value.partition(':')
            if not separator or not re.fullmatch('[a-f0-9]{32}', identity) or identity in selected:
                raise Invalid('Choose each current submission once.')
            selected[identity] = token
        if not selected:
            raise Invalid('Select submissions to review.')

        failures, candidates, decided = [], [], []
        for identity, token in selected.items():
            title = 'Submission'
            try:
                item = store.item(identity)
                title = item['request']['title']
                if item['request']['kind'] != 'default' or item['status'] != 'ready_for_review':
                    raise Invalid('This submission is no longer awaiting approval.')
                target = reviewed_destination(item, token)
                if decision != 'approved':
                    store.decide(item['id'], g.user, decision, item['revision'], item['binding'], reason)
                    decided.append(item['id'])
                    continue
                intent = item['request'].get('guided', {})
                if 'previous' not in intent or target['previous'] != intent['previous']:
                    raise Invalid('Review the exact destination on the submission.')
                if submission_issues(item['request'], item['status'], item['report'], None):
                    raise Invalid('This submission needs individual review because it has flagged issues.')
                validate_filename_choice(item['request'])
                catalog = catalog_plan(intent['destination']) if intent.get('action') == 'delete' else None
                if catalog != target['catalog']:
                    raise Invalid('The catalog scope changed. Review the deletion again.')
                checks = expected_artwork(item)
                candidates.append((item, catalog, checks))
            except Invalid as error:
                failures.append(dict(id=identity, title=title, reason=str(error)))

        duplicates = Counter(collision_key(item['request']['guided']['destination']) for item, _, _ in candidates)
        if candidates:
            _, occupied = live_inventory(list(dict.fromkeys(
                check['destination'] for _, _, checks in candidates for check in checks)))
            for item, catalog, checks in candidates:
                try:
                    if duplicates[collision_key(item['request']['guided']['destination'])] > 1:
                        raise Invalid('Multiple selected submissions target this poster. Select one revision to approve.')
                    verify_artwork(checks, occupied)
                    store.decide(item['id'], g.user, decision, item['revision'], item['binding'], reason,
                                 replacement=item['request']['guided']['previous'], retirement=catalog)
                    decided.append(item['id'])
                except Invalid as error:
                    failures.append(dict(id=item['id'], title=item['request']['title'], reason=str(error)))
        return dict(decided=decided, decision=decision, failures=failures)

    @app.route('/publication', methods=['GET', 'POST'])
    def publication():
        if not authority:
            abort(404)
        if g.user['role'] != 'maintainer':
            abort(403)
        from .publication_plan import catalog_operation, checked_approved_member, limits, local_publication_blocker, preview
        from .publication_queue import confirm, receipts, retry

        result = None
        plan_error = None
        approval_outcome = None
        inline_feedback = None
        bulk_reason = ''
        bulk_error = None
        retry_selection = {}
        retry_approval = {}
        if request.method == 'POST':
            if 'retry' in request.form:
                if not publish_enabled:
                    abort(403)
                retry(store, g.user, request.form['retry'])
                return redirect(url_for('publication'))
            if 'decision' in request.form:
                identity = request.form.get('review_id', '')
                if not re.fullmatch('[a-f0-9]{32}', identity):
                    raise Invalid('Select a current submission to review.')
                item = accessible(identity)
                decision = request.form.get('decision')
                reason = request.form.get('reason', '')
                inline_feedback = dict(id=identity, title=item['request']['title'], reason=reason,
                                       decision=decision)
                try:
                    if len(request.form.getlist('decision')) != 1 or decision not in {'approved', 'changes_requested', 'rejected'}:
                        raise Invalid('Choose exactly one review decision.')
                    revision = request.form.get('revision', type=int)
                    if revision is None:
                        raise Invalid('An exact revision is required.')
                    record_decision(item, decision, revision, request.form.get('binding', ''),
                                    reason, request.form.get('target', ''))
                except Invalid as error:
                    inline_feedback['error'] = str(error)
            elif 'approval' in request.form:
                mode = request.form.get('approval')
                approving = mode in {'approve', 'preview'}
                tokens = request.form.getlist('approve_selection' if approving else 'review_selection')
                reason = request.form.get('reason', '')
                retry_selection = dict(value.split(':', 1) for value in request.form.getlist('review_selection') if ':' in value)
                retry_approval = dict(value.split(':', 1) for value in request.form.getlist('approve_selection') if ':' in value)
                try:
                    if len(request.form.getlist('approval')) != 1 or mode not in {'approve', 'preview', 'changes_requested', 'rejected'}:
                        raise Invalid('Choose a bulk review decision.')
                    if approving and not tokens:
                        raise Invalid('Expand each submission and mark it reviewed for approval before approving the batch.')
                    decision = 'approved' if approving else mode
                    approval_outcome = bulk_decide(tokens, decision, reason)
                    if mode == 'preview' and approval_outcome['decided']:
                        result = preview(store, g.user, approval_outcome['decided'])
                except Invalid as error:
                    plan_error = str(error)
                    if approval_outcome is None:
                        bulk_reason = reason
                        bulk_error = str(error)
            else:
                scope = request.form.get('scope')
                if scope not in {'all', 'selected'}:
                    raise Invalid('Choose Preview selected or Preview all eligible')
                selected = None if scope == 'all' else request.form.getlist('poster')
                try:
                    if selected is not None and 'confirm' not in request.form:
                        pending = {item['id'] for item in store.list(g.user, kind='default')
                                   if item['status'] == 'approved' and item['publication_state'] is None}
                        if set(selected) - pending:
                            raise Invalid('A selected submission is no longer waiting for publication. Review the current queue.')
                    result = preview(store, g.user, selected)
                    if 'confirm' in request.form:
                        if not publish_enabled:
                            abort(403)
                        confirm(store, g.user, result['plan'], request.form['confirm'])
                        return redirect(url_for('publication'))
                except Invalid as error:
                    plan_error = str(error)

        approved, ready, review_attention = [], [], []
        for item in store.list(g.user, kind='default'):
            if item['status'] not in {'ready_for_review', 'approved'} or item['publication_state'] is not None:
                continue
            item['metadata'] = json.loads(item['request'])
            item['action'] = submission_action(item['metadata'])
            item['category_label'] = submission_category_label(item['metadata'])
            item['issues'] = submission_issues(item['metadata'], item['status'],
                                               json.loads(item['report']) if item['report'] else {}, None)
            if item['status'] == 'ready_for_review':
                from .catalog_retirement import plan as catalog_plan

                intent = item['metadata'].get('guided', {})
                current = store.item(item['id'], item['revision'])
                item['binding'] = current['binding']
                item['settings'] = artwork_settings(item['metadata'])
                if white := item['metadata'].get('white_variant'):
                    item['white_background'] = artwork_settings(white)['background']
                    item['original_white_background'] = catalog_background(published_source(white.get('guided', {})).get('path'))
                item['validation_warnings'] = current['report'].get('warnings', []) + current['report'].get('white_variant', {}).get('validation', {}).get('warnings', [])
                item['original_background'] = catalog_background(published_source(intent).get('path'))
                item['translation_issue'] = caption_issue(item['metadata'])
                if 'previous' in intent:
                    item['catalog_retirement'] = catalog_plan(intent['destination']) if intent.get('action') == 'delete' else None
                    item['review_token'] = review_target(current, intent['previous'], item['catalog_retirement'])
                item['bulk_eligible'] = bool(item.get('review_token') and not item['issues'])
                item['selection_token'] = item.get('review_token') or review_target(current, None, None)
                for tokens, key in ((retry_selection, 'selected'), (retry_approval, 'reviewed')):
                    if item['id'] in tokens:
                        try:
                            reviewed_destination(current, tokens[item['id']])
                            item[key] = True
                        except Invalid:
                            pass
                (review_attention if item['issues'] else ready).append(item)
            else:
                try:
                    # The queue is read from local approvals. Full artifact and
                    # live destination checks run when preparing the actual plan.
                    member = checked_approved_member(store, store.item(item['id'], item['revision']))
                    item['blocker'] = local_publication_blocker(member, *limits())
                except Invalid as error:
                    item['blocker'] = str(error)
                except (ValueError, OSError, KeyError, TypeError):
                    app.logger.warning('Unable to read approved artwork for %s', item['id'], exc_info=True)
                    item['blocker'] = 'Approved artwork or metadata is unavailable. Open the submission to review it.'
                approved.append(item)

        # Group history by publication batch, with a single PR/retry control.
        batches = {}
        for receipt in receipts(store):
            batch = batches.setdefault(receipt['batch'], dict(receipt, members=[]))
            batch['members'].append(receipt)
        active = [batch for batch in batches.values() if batch['batch_state'] in {'queued', 'publishing', 'pr_open'}]
        attention = [batch for batch in batches.values() if batch['batch_state'] == 'needs_attention']
        published = [batch for batch in batches.values() if batch['batch_state'] == 'published']
        eligible_count = sum(not item['blocker'] for item in approved)
        bulk_ready_count = sum(item['bulk_eligible'] for item in ready)
        catalog_drafts = sum(any(catalog_operation(member) and member.get('award_slice', {}).get('index', 0) == 0
                                  for member in batch['members'])
                             for batch in result['plan']['batches']) if result else 0
        return render_template('publication.html', items=approved, ready=ready, review_attention=review_attention,
                               active=active, attention=attention, published=published, eligible_count=eligible_count,
                               result=result, plan_error=plan_error, catalog_drafts=catalog_drafts,
                               approval_outcome=approval_outcome, bulk_ready_count=bulk_ready_count,
                               inline_feedback=inline_feedback, weblate=WEBLATE, bulk_reason=bulk_reason, bulk_error=bulk_error,
                               submission_actions=submission_actions, publish_enabled=publish_enabled,
                               approved_titles={item['id']: item['metadata']['title'] for item in approved}), 409 if plan_error or (inline_feedback and inline_feedback.get('error')) else 200

    @app.route('/new',methods=['GET','POST'])
    def new():
        previous = request.args.get('revise')
        item = accessible(previous) if previous else None
        if item and item['owner'] != g.user['id']:
            abort(403)
        if item and item['status'] == 'withdrawn':
            raise Invalid('This submission was removed from the queue')
        if authority:
            intent = item['request'].get('guided', {}) if item else {}
            if intent.get('action') == 'delete':
                if request.method == 'POST':
                    raise Invalid('Withdraw the deletion request to cancel it.')
                return redirect(url_for('detail', identity=previous))
            if item and request.method in {'GET', 'HEAD'} and 'action' not in request.args:
                saved = item['request']
                category = submission_category(saved)
                if intent.get('action') == 'replace':
                    return redirect(url_for('new', revise=previous, action='replace',
                                            category=category, poster=saved['template']))
                if category:
                    if intent.get('base_poster'):
                        options = {'base': intent['base_poster']}
                    elif intent.get('proposed'):
                        options = {'propose': 1}
                    else:
                        options = {'catalog': 1}
                    if recipe := intent.get('series_recipe'):
                        family_option = {'award_family' if category == 'awards' else 'chart_family': recipe.get('family')}
                        return redirect(url_for('new', revise=previous, action='add', category=category, series=1, **family_option))
                    if intent.get('award_family_new'):
                        return redirect(url_for('new', revise=previous, action='add', category=category,
                                                award_new=1, propose=1))
                    if intent.get('catalog_editor'):
                        options = {'catalog': 1, 'poster': saved['template']}
                        if intent.get('base_poster'):
                            options['base'] = intent['base_poster']
                        if intent.get('proposed'):
                            options['propose'] = 1
                    return redirect(url_for('new', revise=previous, action='add', category=category, **options))
            return guided_submission(previous, item)
        if request.method == 'POST':
            parts = request.form.get('selection','').split(':',1)
            if len(parts) != 2 or 'source' not in request.files:
                raise Invalid('Choose an existing template and source image')
            metadata = dict(kind=parts[0],template=parts[1],title=request.form.get('title',''),caption=request.form.get('caption',''))
            try:
                identity = store.create(g.user,metadata,request.files['source'],previous)
            except (ValueError,OSError) as error:
                if isinstance(error,Invalid):
                    raise
                raise Invalid('That selection or its required resources are unavailable') from error
            return redirect(url_for('detail',identity=identity))
        return render_template('new.html',choices=choices(),item=item)

    def guided_submission(previous, prior_item):
        from . import guided
        from .artwork import identity as artwork_identity, paths as companion_paths
        from .replacement import companion_blobs, companion_image, current, image_from

        prior_request = prior_item['request'] if prior_item else {}
        prior_intent = prior_request.get('guided', {})
        action = request.args.get('action')
        category = request.args.get('category')
        if category in category_groups:
            if request.method not in {'GET', 'HEAD'} or action not in guided.ACTIONS:
                abort(404)
            return redirect(url_for('new', action=action, category=category_groups[category][0],
                                    revise=previous, per_page=request.args.get('per_page')))
        reset = action == 'replace' and request.args.get('reset') == '1'
        base = request.args.get('base')
        if (action is not None and action not in guided.ACTIONS) or (
                category is not None and (not action or category not in guided.CATEGORIES)):
            abort(404)
        proposing = request.args.get('propose') == '1'
        from . import poster_categories

        extended = category in poster_categories.EXAMPLES
        if proposing and (action != 'add' or category is None or (base is not None and not extended)):
            abort(404)
        if base is not None and (action != 'add' or category is None):
            abort(404)
        catalog_destinations = action == 'add' and request.args.get('catalog') == '1'
        if category == 'separators' and action in {'add', 'replace'}:
            from .separator_groups import editor as separator_editor
            return separator_editor(store, action, previous, prior_item)
        if category in {'awards', 'chart'} and action in {'add', 'replace'} and (
                request.args.get('series') == '1' or prior_intent.get('series_recipe')
                or (category == 'chart' and (base or (action == 'replace' and request.args.get('poster'))
                    or (proposing and request.args.get('chart_family'))))):
            from .series_editor import editor as series_editor
            return series_editor(store, category, action, previous, prior_item,
                                 key=request.args.get('poster'), base=base)
        if (category == 'chart' and request.method in {'GET', 'HEAD'} and not request.args.get('chart_family')
                and not request.args.get('poster') and not catalog_destinations):
            return chart_family_page(guided, action, previous)
        if category == 'awards' and (request.args.get('award_new') == '1' or prior_intent.get('award_family_new')):
            if action != 'add' or base or request.args.get('award_family'):
                abort(404)
            from .award_family_add import editor
            return editor(store, previous, prior_item)
        if (category == 'awards' and request.method in {'GET', 'HEAD'} and not request.args.get('award_family')
                and not request.args.get('poster') and base is None):
            return award_family_page(guided, action, previous, proposing, catalog_destinations)
        if extended and action in {'add', 'replace'}:
            key = request.args.get('poster')
            if key or (action == 'add' and (proposing or catalog_destinations or base is not None)):
                return category_editor(guided, action, category, key, previous, prior_item, base, proposing)
        if request.method in {'GET', 'HEAD'} and category and not proposing and not catalog_destinations:
            return gallery_page(guided, action, category, previous, prior_request,
                                prior_item['revision'] if prior_item else None)
        if request.method in {'GET', 'HEAD'}:
            correcting = bool(prior_item and action == 'add' and category == submission_category(prior_request)
                              and prior_intent.get('action', 'add') == 'add'
                              and not prior_intent.get('base_poster')
                              and proposing == bool(prior_intent.get('proposed')))
            if correcting and not proposing:
                eligible = [(prior_request['template'], prior_request['title'])]
            else:
                eligible = guided.targets(action, category) if category and not proposing else ()
            color = None
            if proposing:
                color = fresh_background(guided, category, previous, prior_intent.get('background') if correcting else None)
            return render_template('guided.html', actions=guided.ACTIONS, categories=guided.CATEGORIES,
                                   action=action, category=category, previous=previous, proposing=proposing,
                                   eligible=eligible, correcting=correcting, prior_request=prior_request,
                                   logo_color=prior_intent.get('logo_color', artwork_logo_default(guided, category)),
                                   revision=prior_item['revision'] if prior_item else None,
                                   color=color, captions=guided.PLAYLIST_CAPTIONS)
        if action is None or category is None:
            raise Invalid('Choose an action and category before submitting')
        selection = request.form.get('selection','')
        reason = request.form.get('reason','').strip()
        proposed = base is not None or (proposing and selection == 'unmapped')
        if proposing and not proposed:
            raise Invalid('Select a valid proposal')
        fields = {'csrf','selection'}
        if action == 'delete':
            fields.add('reason')
        elif proposing:
            fields.update(('proposed_title', 'background'))
            if category == 'playlist':
                fields.add('caption')
        elif base is not None:
            fields.add('background')
            fields.add('poster_name' if category in NAME_ONLY_CATEGORIES else 'caption')
            if category == 'playlist':
                fields.add('playlist_name')
        if action != 'delete' and category == 'playlist':
            fields.add('background')
        if action == 'replace':
            fields.update(('published_blob', 'background', 'filename_action', 'new_filename'))
            if category not in NAME_ONLY_CATEGORIES:
                fields.add('caption')
            if category == 'playlist':
                fields.add('custom_caption')
        if action != 'delete':
            fields.add('logo_color')
        logo_color = request.form.get('logo_color')
        if proposed and category in WHITE_LOGO_CATEGORIES and logo_color is None:
            logo_color = 'white'
        if logo_color is not None and logo_color not in LOGO_COLOR_LABELS:
            raise Invalid('Choose a logo color treatment.')
        same_template = (proposing and prior_intent.get('proposed') and not prior_intent.get('base_poster')
                         or prior_request.get('template') == selection)
        correcting = bool(previous and action != 'delete' and prior_intent.get('action', 'add') == action
                          and submission_category(prior_request) == category
                          and prior_intent.get('base_poster') == base and same_template
                          and (action == 'replace' or bool(prior_intent.get('proposed')) == proposed))
        versioned_edit = bool(previous and action != 'delete')
        if versioned_edit:
            fields.add('expected_revision')
        expected_revision = request.form.get('expected_revision', type=int)
        if versioned_edit and expected_revision != prior_item['revision']:
            raise Invalid('The submission changed. Reopen the current revision to make corrections.')
        if set(request.form) - fields or any(len(request.form.getlist(k)) != 1 for k in request.form):
            raise Invalid('One or more inputs are unavailable for this action or category')
        source = request.files.get('source')
        caption_choice = request.form.get('caption', '')
        playlist_proposal = proposing and category == 'playlist' and 'caption' in request.form
        if (base is not None and category not in NAME_ONLY_CATEGORIES) or playlist_proposal:
            caption_choice = caption_choice.strip() or guided.logo_filename_stem(source, 200)
        if playlist_proposal and not caption_choice:
            raise Invalid('Enter an English caption for the new playlist.')
        caption = unicodedata.normalize('NFC', caption_choice.strip().upper())
        if action == 'delete':
            if request.files or not 1 <= len(reason) <= 1000:
                raise Invalid('Enter a reason for deleting the selected published poster')
            path = guided.canonical_path(selection,category)
        elif base is not None:
            guided.canonical_path(base, category)
            if not correcting:
                selected = next((entry for entry in guided.published_inventory(category) if entry['path'] == base), None)
                if selected is None or not selected['base'] or selection != selected['base']:
                    raise Invalid('Choose a published poster as the base from this category.')
            if category in NAME_ONLY_CATEGORIES:
                path = guided.named_poster_path(category, request.form.get('poster_name', ''), source, base)
                title = Path(path).stem
            else:
                if not caption:
                    raise Invalid('Enter an English caption for the new poster.')
                if category == 'playlist':
                    title = request.form.get('playlist_name', '').strip()
                    path = guided.new_playlist_path(caption, base, title)
                else:
                    path = guided.caption_path(category, caption, base)
                    title = caption
        elif proposing:
            proposed_title = request.form.get('proposed_title', '').strip()
            if not proposed_title and not playlist_proposal:
                proposed_title = guided.logo_filename_stem(source, 100)
            if category in NAME_ONLY_CATEGORIES:
                proposed_title = Path(guided.named_poster_path(category, proposed_title, None)).stem
            selection, title, path = guided.proposed_mapping(category, proposed_title, caption=caption)
        else:
            target = guided.catalog_targets(category).get(selection)
            if target is None:
                raise Invalid('Choose an eligible collection or playlist from this category')
            title,path = target

        if proposing and category not in (NAME_ONLY_CATEGORIES | {'genre', 'playlist'}):
            caption = unicodedata.normalize('NFC', title.upper())
        custom_playlist = category == 'playlist' and caption_choice == 'other'
        if action == 'replace' and category == 'playlist':
            _, original, _ = guided.replacement_defaults(category, selection)
            catalog_caption = unicodedata.normalize('NFC', original.strip().upper())
            choices = (*guided.PLAYLIST_CAPTIONS, catalog_caption)
            custom_caption = unicodedata.normalize('NFC', request.form.get('custom_caption', '').strip().upper())
            if custom_playlist:
                if not custom_caption or len(custom_caption) > 200:
                    raise Invalid('Enter an English Playlist caption up to 200 characters.')
                if custom_caption in choices:
                    raise Invalid('Select the matching Playlist caption from the dropdown.')
                if request.form.get('filename_action') or request.form.get('new_filename'):
                    raise Invalid('Studio determines the filename for a custom Playlist caption.')
                caption = custom_caption
            elif custom_caption or (caption and caption not in choices):
                raise Invalid('Choose an approved playlist caption or select Other.')

        observed = current(path)
        if action == 'add' and observed is not None:
            raise Invalid('The destination already exists. Use Modify a poster.')
        if base is not None:
            require_unmapped_destination(guided, category, path)
        if action == 'replace' and (observed is None or observed['blob'] != request.form.get('published_blob')):
            guided.invalidate_replacement_inventory()
            raise Invalid('The published poster changed. Select it again to review the latest artwork.')
        if action == 'delete' and observed is None:
            raise Invalid('The selected poster is no longer published. Review the current inventory.')
        details = dict(action=action,category=category,destination=path,previous=observed,proposed=proposed)
        if proposed and category in NAME_ONLY_CATEGORIES:
            details['poster_name_only'] = True
        if base is not None:
            details['base_poster'] = base
        if logo_color is not None:
            details['logo_color'] = logo_color
        if action == 'replace':
            if category == 'genre':
                catalog_caption = guided.genre_caption(path)
                caption = caption or catalog_caption
                changed_caption = caption != catalog_caption
                filename_action = 'new' if changed_caption else ''
                new_filename = ''
            elif custom_playlist:
                changed_caption = True
                filename_action = 'new'
            elif category == 'playlist':
                filename_action = request.form.get('filename_action', '')
                changed_caption = caption and caption != catalog_caption
                if changed_caption and filename_action not in {'keep', 'new'}:
                    raise Invalid('The caption changed. Choose whether to keep the original filename or create a separate poster.')
                new_filename = request.form.get('new_filename', '')
                if filename_action == 'new' and not changed_caption:
                    raise Invalid('Change the caption before choosing a separate filename.')
                if new_filename and filename_action != 'new':
                    raise Invalid('Choose a separate poster before entering a new filename.')
            else:
                if request.form.get('filename_action', '') not in {'', 'keep'} or request.form.get('new_filename'):
                    raise Invalid('This category uses the original catalog filename.')
                filename_action = 'keep'
                changed_caption = bool(caption)
            if filename_action == 'new':
                if category == 'genre':
                    destination = guided.new_genre_path(caption, path)
                elif custom_playlist:
                    destination = guided.new_playlist_path(caption, path, guided.playlist_base_name(path, catalog_caption))
                else:
                    destination = guided.new_poster_path(category, new_filename, path)
                if current(destination) is not None:
                    raise Invalid(f'{destination} already exists. Select it directly in Modify if you intend to update it.')
                require_unmapped_destination(guided, category, destination)
                details.update(destination=destination, previous=None, reference=observed, proposed=True,
                               filename_action='new')
                # Proposed Genre renders use the reviewed caption as their title.
                title = caption or catalog_caption
            elif changed_caption:
                details['filename_action'] = 'keep'
        if action == 'delete':
            details['reason'] = reason
            identity = store.create_deletion(g.user,details,image_from(observed),previous)
        else:
            mapped = not details['proposed']
            catalog_add = action == 'add' and mapped and category not in {'genre', 'playlist'}
            background = request.form.get('background', '')
            if proposing and not background:
                background = fresh_background(guided, category, previous, prior_intent.get('background') if correcting else None)
            upload, details['background'] = guided.render_inputs(
                action, category, request.files, background,
                based_on_published=base is not None or proposing, reuse_source=correcting or catalog_add,
            )
            metadata = dict(kind='default',template=selection,title=title,caption=caption)
            keep_logo = upload is None and correcting and not reset
            logo_stem, shared_logo = guided.mapped_logo(category, selection) if mapped else (None, False)
            try:
                with ExitStack() as sources:
                    if keep_logo:
                        try:
                            folder = store.directory(previous, prior_item['revision'])
                            with regular(folder, 'source').open('rb') as stream:
                                raw = stream.read(MAX_UPLOAD + 1)
                        except (ValueError, OSError):
                            raise Invalid('The saved logo could not be verified. Upload it again.') from None
                        if len(raw) > MAX_UPLOAD or hashlib.sha256(raw).hexdigest() != prior_item['source_hash']:
                            raise Invalid('The saved logo could not be verified. Upload it again.')
                        upload = FileStorage(BytesIO(raw), filename='previous-logo.png')
                        if prior_intent.get('logo_source') in {'catalog', 'published'}:
                            details['logo_source'] = prior_intent['logo_source']
                    if upload is None:
                        logo = guided.catalog_logo(category, selection)
                        if logo is None:
                            raise Invalid('The catalog logo is unavailable. Upload a transparent PNG instead.')
                        upload = FileStorage(sources.enter_context(logo.open('rb')), filename=logo.name)
                        details['logo_source'] = 'catalog'
                    paths = companion_paths(details['destination'], logo_stem=logo_stem)
                    original_paths = companion_paths(path, logo_stem=logo_stem)
                    reuse = bool(details.get('logo_source') in {'catalog', 'published'} and paths == original_paths)
                    companions = companion_blobs(paths) if not shared_logo or reuse else {}
                    if reuse:
                        published_logo = companions['logo']
                        if keep_logo:
                            from create_people_posters.github_inventory_core import blob_sha
                            if ((published_logo and published_logo != blob_sha(raw))
                                    or (not published_logo and details['logo_source'] == 'published')):
                                raise Invalid('The published logo changed. Reset to the current artwork or upload an icon.')
                        elif published_logo:
                            data = companion_image(published_logo, paths['logo'])
                            upload = FileStorage(BytesIO(data), filename='published-logo.png')
                            details['logo_source'] = 'published'
                    if shared_logo:
                        details['shared_catalog_logo'] = True
                    else:
                        if details['previous'] is None and any(companions.values()):
                            if (category != 'playlist' and not catalog_add) or not reuse:
                                raise Invalid('A logo or overlay already exists for this filename. Choose a different destination or replace the existing artwork.')
                        details['companions'] = companions
                        details['reuse_companions'] = reuse and logo_color != 'white'
                        if logo_stem:
                            details['companion_logo_stem'] = logo_stem
                        details['artwork_identity'] = artwork_identity()
                    if (category == 'genre' and not details.get('logo_source')
                            and (not keep_logo or prior_intent.get('genre_frame'))):
                        # Saved logos from before frame support may already include the bezel.
                        from .genre_frame import frame_identity
                        details['genre_frame'] = frame_identity()
                    identity = store.create(g.user,metadata,upload,previous,guided=details,
                                            expected_revision=expected_revision)
            except Invalid:
                raise
            except (ValueError,OSError):
                raise Invalid('That collection or its rendering resources are unavailable') from None
        location = url_for('detail', identity=identity)
        if wants_artwork_json():
            return jsonify(location=location), 201
        return redirect(location)

    def category_editor(guided, action, category, key, previous, prior_item, base, proposing):
        from . import category_add, poster_categories
        from .artwork import identity as artwork_identity, paths as companion_paths
        from .publication_plan import collision_key
        from .replacement import companion_blobs, companion_image, current, current_artwork

        if (category == 'contentrating' and action == 'add' and (proposing or base or key)
                and not (key and not proposing and not base and guided.catalog_targets(category).get(key, ('', ''))[1] == 'content_rating/other.jpg')):
            from .rating_editor import add
            return add(store, key, previous, prior_item, base, proposing)
        if category == 'contentrating' and action == 'replace' and key:
            from .rating_editor import folder
            if folder(guided.catalog_targets(category).get(key, ('', ''))[1]):
                from .rating_groups import editor
                return editor(store, key, previous, prior_item)
        if base:
            guided.canonical_path(base, category)
        targets = guided.catalog_targets(category)
        award_family = None
        if category == 'awards':
            candidate = poster_categories.award_family(targets[key][1]) if key in targets else None
            base_family = poster_categories.award_family(base) if base else None
            award_family = request.args.get('award_family') or base_family or candidate
            if not award_family or (candidate and candidate != award_family) or (base_family and base_family != award_family):
                abort(404)
            targets = {key: value for key, value in targets.items()
                       if poster_categories.award_family(value[1]) == award_family}
            if not targets:
                abort(404)
        if (key is None and (base or proposing) and request.args.get('catalog') != '1'
                and request.method in {'GET', 'HEAD'}):
            return redirect(url_for('new', action='add', category=category, base=base, propose=1,
                                    poster=category_add.layout_for(category, base, award_family=award_family),
                                    award_family=award_family, revise=previous))
        definitions, _ = poster_categories.catalog(category)
        aspect = category == 'aspect'
        if aspect and proposing and key in definitions and poster_categories.logo_kind(definitions[key]) == 'text':
            key = guided.template_example(category)
        resetting = request.args.get('reset') == '1'
        prior = prior_item['request'] if prior_item else {}
        saved = prior.get('guided', {})
        correcting = bool(prior_item and saved.get('catalog_editor') and saved.get('action') == action
                          and (prior['template'] == key or (aspect and proposing and saved.get('category') == category))
                          and saved.get('base_poster') == base and saved.get('proposed') == proposing)
        from .variants import PAIRED

        paired = category in PAIRED
        if action == 'replace' and category == 'awards' and key in targets:
            from .award_groups import editor as award_editor
            return award_editor(store, key, previous, prior_item)
        if action == 'replace' and category in {'year', 'decade'} and key in targets:
            from .era_groups import base_path, editor as era_editor

            if base_path(targets[key][1]):
                return era_editor(store, category, key, previous, prior_item)
        if paired and key is not None:
            from .variant_editor import editor

            return editor(store, action=action, category=category, key=key, previous=previous,
                          prior_item=prior_item, base=base, proposing=proposing, json_response=wants_artwork_json())
        if key is None:
            if request.method == 'POST':
                raise Invalid('Choose a catalog poster or layout.')
            query = request.args.get('q', '').strip()[:120]
            page = max(1, request.args.get('page', 1, type=int))
            unavailable = False
            try:
                occupied = guided.category_snapshot(category)[1]
            except ArtworkUnavailable:
                if base:
                    raise
                occupied, unavailable = {}, True
            if base and (occupied.get(collision_key(base)) or {}).get('path') != base:
                abort(404)
            folders = sorted({PurePosixPath(path).parent.as_posix() for _, path in targets.values()})
            origin_folder = PurePosixPath(base).parent.as_posix() if base else ''
            folder = request.args.get('folder', origin_folder if origin_folder in folders else '')
            if folder and folder not in folders:
                abort(404)
            options = [
                (code, title, path) for code, (title, path) in targets.items()
                if not unavailable and collision_key(path) not in occupied
                and (not folder or str(PurePosixPath(path).parent) == folder)
                and query.casefold() in f'{title} {path}'.casefold()
            ]
            options.sort(key=lambda row: (query.casefold() not in {row[1].casefold(), row[2].casefold(),
                                                                  PurePosixPath(row[2]).stem.casefold()},
                                          row[2].casefold(), row[0]))
            return render_template(
                'category_editor.html', category=category, policy=guided.CATEGORIES[category],
                action=action, base=base, previous=previous, options=options[(page-1)*30:page*30],
                query=query, folder=folder, folders=folders, page=page, more=len(options)>page*30,
                unavailable=unavailable, award_family=award_family, award_label=poster_categories.award_family_name(award_family),
            )

        if key not in targets or (proposing and action != 'add'):
            abort(404)
        title, path = targets[key]
        if not correcting and previous and request.method == 'POST':
            raise Invalid('Start a new submission to change its catalog identity.')
        definition = definitions[key]
        caption_field = category_add.caption_field_for(category, definition)
        logo_kind = poster_categories.logo_kind(definition)
        fixed_background = logo_kind == 'background' or category == 'awards'
        if proposing and category == 'separators' and not fixed_background:
            raise Invalid('Choose a named separator color for the new poster.')
        original_color, caption, catalog_asset = guided.replacement_defaults(category, key)
        inventory = guided.category_snapshot(category)[1] if not proposing or base else {}
        source = inventory.get(collision_key(path))
        if source and source['path'] != path:
            raise Invalid('The catalog filename conflicts with published artwork.')
        if action == 'replace' and not source:
            abort(404)
        if action == 'add' and source and not proposing:
            raise Invalid('This poster is already published. Open it in Modify.')
        if base and base != saved.get('base_poster') and (inventory.get(collision_key(base)) or {}).get('path') != base:
            abort(404)
        color_default = None if aspect or category == 'awards' else artwork_logo_default(guided, category, key)
        stem, shared = guided.mapped_logo(category, key) if not proposing and logo_kind == 'logo' else (None, False)
        family = poster_categories.families_by_poster(category).get(path)
        declared = {'csrf', 'expected_revision', 'published_blob'}
        if not fixed_background:
            declared.add('background')
        if logo_kind == 'logo' and not aspect and category != 'awards':
            declared.add('logo_color')
        if proposing:
            declared.add('poster_name')
            if caption_field:
                declared.add('caption')
        if request.method in {'GET', 'HEAD'}:
            aspect_choices = ()
            if aspect and proposing:
                from .aspect_icon import suggestions
                aspect_choices = suggestions(store, previous)
            color = saved.get('background') if correcting and not resetting else None
            if (proposing or base) and not fixed_background:
                seed = (guided.catalog_backgrounds_by_path(category).get(base) if base else None) or original_color
                occupied = guided.catalog_backgrounds() | store.draft_backgrounds(previous)
                if not color or color in occupied:
                    color = guided.nearby_background(seed, occupied | {seed})
            based_choices = ()
            based_input = saved.get('caption_input', '') if correcting else ''
            if category == 'based' and proposing:
                from .based_on import source_phrase, suggestions
                based_choices = suggestions(store, previous)
                if based_input:
                    try:
                        based_input = source_phrase(based_input)
                    except Invalid:
                        pass
            return render_template(
                'category_editor.html', category=category, policy=guided.CATEGORIES[category],
                key=key, source=source, action=action, previous=previous, title=title, path=path,
                base=base, reference=inventory.get(collision_key(base)) if base else None,
                reference_background=catalog_background(base), proposing=proposing,
                original_background=catalog_background(path), caption=caption, logo_kind=logo_kind,
                color=color or original_color,
                logo_color=saved.get('logo_color', color_default) if correcting and not resetting else color_default,
                fixed_background=fixed_background, shared=shared, family=family,
                identity_field=category_add.IDENTITY_FIELDS.get(category),
                caption_field=caption_field, aspect_choices=aspect_choices,
                caption_value=saved.get('caption_input', '') if correcting else '',
                poster_name=PurePosixPath(saved['destination']).stem if proposing and correcting else '',
                correcting=correcting and not resetting, revision=prior_item['revision'] if prior_item else None,
                layouts=category_add.layouts(category, award_family=award_family) if proposing and not base and not previous else (),
                award_family=award_family, award_label=poster_categories.award_family_name(award_family),
                based_input=based_input, based_choices=based_choices,
            )

        if category == 'awards' and (request.files or 'logo_color' in request.form):
            raise Invalid('New awards use the family logo and background. Modify the family to change them.')
        if aspect and (request.files or 'logo_color' in request.form or 'caption' in request.form):
            raise Invalid('Studio generates the Aspect artwork automatically. Choose the ratio and background color.')
        if (set(request.form) - declared or any(len(request.form.getlist(k)) != 1 for k in request.form)
                or set(request.files) - {'source'} or len(request.files.getlist('source')) > 1):
            raise Invalid('One or more inputs are unavailable for this poster.')
        revision = request.form.get('expected_revision', type=int)
        if previous and revision != prior_item['revision']:
            raise Invalid('The submission changed. Reopen the current revision.')
        upload = request.files.get('source') or None
        if upload and (logo_kind != 'logo' or not upload.filename.lower().endswith('.png')):
            raise Invalid('Select a transparent PNG for a poster that uses a logo.')
        background = request.form.get('background', original_color).upper()
        if not re.fullmatch(r'#[0-9A-Fa-f]{6}', background):
            raise Invalid('Enter a background color in #RRGGBB format.')
        color_mode = request.form.get('logo_color', color_default)
        if color_mode is not None and color_mode not in LOGO_COLOR_LABELS:
            raise Invalid('Choose a logo color treatment.')
        proposed_caption = ''
        caption_settings = {}
        dependency_id = None
        if proposing:
            entered_caption = request.form.get('caption', '')
            title, path = category_add.destination(category, path, request.form.get('poster_name', ''),
                                                   entered_caption, upload)
            if aspect:
                from .aspect_icon import reserved_ratios
                if title in reserved_ratios(store, previous):
                    raise Invalid(f'Aspect ratio {title} already has a catalog entry or pending submission.')
            category_add.require_available(category, path)
            proposed_caption, caption_settings = category_add.caption_for(category, key, entered_caption, title)
            if category in {'year', 'decade'}:
                if logo_kind == 'poster':
                    parent_path = f'{category}/{title}.jpg'
                    dependency_id = next((key for key, (_, target) in targets.items() if target == parent_path), None)
                    if dependency_id is None:
                        raise Invalid(f'Add the base poster {parent_path} before creating its Best Of variant.')
                    catalog_asset = 'defaults-en/' + parent_path
                else:
                    proposed_caption = title
            if fixed_background:
                background = original_color
        observed = current(path)
        if action == 'add' and observed is not None:
            raise Invalid('The destination already exists. Open it in Modify.')
        if action == 'replace' and (observed is None or observed['blob'] != request.form.get('published_blob')):
            raise Invalid('The published poster changed. Reopen it in Modify.')
        details = dict(catalog_editor=True, action=action, category=category, destination=path, previous=observed,
                       proposed=proposing, background=background, logo_kind=logo_kind)
        if aspect and action == 'replace' and background != original_color.upper():
            details['aspect_color'] = True
        if base:
            details['base_poster'] = base
        if color_mode is not None and logo_kind == 'logo':
            details['logo_color'] = color_mode
        if family:
            details['catalog_family'] = family
        if proposing:
            details.update(caption_settings)
            details['poster_name_only'] = not (
                proposed_caption or caption_field or dependency_id
            )
            if dependency_id:
                details['catalog_dependency_id'] = dependency_id
        if category == 'awards':
            details['award_family_source'] = True
            stem = PurePosixPath(definition.data['composer']['logo']).stem
        images = companion_paths(path, logo_stem=stem, logo_kind=logo_kind)
        try:
            with ExitStack() as sources:
                keep_logo = category != 'awards' and not aspect and not upload and correcting and not resetting and logo_kind == 'logo'
                if keep_logo:
                    folder = store.directory(previous, prior_item['revision'])
                    with regular(folder, 'source').open('rb') as stream:
                        raw = stream.read(MAX_UPLOAD + 1)
                    if len(raw) > MAX_UPLOAD or hashlib.sha256(raw).hexdigest() != prior_item['source_hash']:
                        raise Invalid('The saved logo changed. Upload it again.')
                    upload = FileStorage(BytesIO(raw), filename='previous-logo.png')
                    if saved.get('logo_source'):
                        details['logo_source'] = saved['logo_source']
                proofs = companion_blobs(images) if images else {}
                if proposing and proofs.get('logo') and not aspect and category != 'awards':
                    if upload and not keep_logo:
                        raise Invalid('This provider already has a logo. Leave the upload blank to use it.')
                    raw = companion_image(proofs['logo'], images['logo'])
                    upload = FileStorage(BytesIO(raw), filename='published-logo.png')
                    details['logo_source'] = 'published'
                    details['reuse_assets'] = ['standard', 'bigger']
                    details.pop('logo_color', None)
                if aspect and proposing:
                    from .aspect_icon import render as render_aspect
                    if proofs.get('logo'):
                        raise Invalid('The aspect ratio already has published logo artwork. Open its existing entry.')
                    upload = FileStorage(BytesIO(render_aspect(title)), filename=f'{title}.png')
                    details['logo_source'] = 'generated'
                if not upload:
                    if proposing and logo_kind == 'logo' and not (base or category in category_add.USES_CATALOG_LOGO):
                        raise Invalid('Upload a transparent PNG logo for the new poster.')
                    if proposing and base and logo_kind == 'logo' and category != 'awards':
                        base_key = next((key for key, (_, path) in targets.items() if path == base), None)
                        if base_key:
                            base_stem, _ = guided.mapped_logo(category, base_key)
                            logo_path = companion_paths(base, logo_stem=base_stem).get('logo')
                            existing = companion_blobs({'logo': logo_path})['logo'] if logo_path else None
                            if existing:
                                raw = companion_image(existing, logo_path)
                                upload = FileStorage(BytesIO(raw), filename='reference-logo.png')
                    if logo_kind == 'poster':
                        if not catalog_asset.startswith('defaults-en/'):
                            raise Invalid('This catalog input cannot be loaded as a published poster.')
                        dependency = catalog_asset.removeprefix('defaults-en/')
                        parent = current_artwork([dependency])[dependency]
                        if not parent:
                            raise Invalid('Publish the source poster before editing this variant.')
                        details['dependency'], raw = parent
                        upload = FileStorage(BytesIO(raw), filename=PurePosixPath(dependency).name)
                    elif not upload:
                        asset = guided.catalog_logo(category, key)
                        if asset is None:
                            raise Invalid('The catalog artwork is unavailable.')
                        upload = FileStorage(sources.enter_context(asset.open('rb')), filename=asset.name)
                        details['logo_source'] = 'catalog'
                if images:
                    if category != 'awards' and proposing and not proofs.get('logo') and any(proofs.values()):
                        raise Invalid('This provider has overlays but its logo is unavailable.')
                    if category != 'awards' and not keep_logo and details.get('logo_source') == 'catalog' and proofs.get('logo'):
                        raw = companion_image(proofs['logo'], images['logo'])
                        upload = FileStorage(BytesIO(raw), filename='published-logo.png')
                        details['logo_source'] = 'published'
                    if keep_logo and details.get('logo_source') == 'published':
                        from create_people_posters.github_inventory_core import blob_sha
                        if not proofs.get('logo') or blob_sha(raw) != proofs['logo']:
                            raise Invalid('The published logo changed. Reset the artwork or upload a logo.')
                    if not shared or not any(proofs.values()) or details.get('logo_source'):
                        details.update(companions=proofs, reuse_companions=(not proposing or category == 'awards')
                                       and bool(details.get('logo_source')) and (shared or color_mode in {None, 'original'}),
                                       artwork_identity=artwork_identity())
                        if stem:
                            details['companion_logo_stem'] = stem
                    else:
                        details['shared_catalog_logo'] = True
                metadata = dict(kind='default', template=key, title=title, caption=proposed_caption)
                identity = store.create(g.user, metadata, upload, previous, guided=details, expected_revision=revision)
        except (OSError, ValueError) as error:
            if isinstance(error, Invalid):
                raise
            raise Invalid('The catalog artwork or rendering resources are unavailable.') from error
        location = url_for('detail', identity=identity)
        return (jsonify(location=location), 201) if wants_artwork_json() else redirect(location)

    @app.post('/rename/<category>')
    def rename_poster(category):
        if not authority or category not in NAME_ONLY_CATEGORIES:
            abort(404)
        from . import guided
        from .artwork import paths
        from .catalog_rename import installed_records, plan
        from .replacement import companion_image, current_artwork

        selection = request.form.get('selection', '')
        target = guided.catalog_targets(category).get(selection)
        if not target or request.files:
            raise Invalid('Choose a published poster and enter its new name.')
        _, source = target
        name = request.form.get('poster_name', '')
        destination = guided.named_poster_path(category, name, None, source)
        previous = request.form.get('revise')
        expected_revision = request.form.get('expected_revision', type=int)
        if previous:
            item = accessible(previous)
            if item['owner'] != g.user['id']:
                abort(403)
            if item['request']['template'] != selection or item['revision'] != expected_revision:
                raise Invalid('The submission changed. Reopen the current revision to rename the poster.')
        require_unmapped_destination(guided, category, destination)
        catalog = plan(source, destination)
        records = installed_records()
        record = next(row for row in records if row['id'] == catalog['id'])
        current = current_artwork([source, destination])
        if current[destination] is not None:
            raise Invalid('The new filename already exists. Choose a different poster name.')
        if not current[source] or current[source][0]['blob'] != request.form.get('published_blob'):
            raise Invalid('The published artwork changed. Reopen it in Modify.')
        original, raw = current[source]
        logo_stem, shared = guided.mapped_logo(category, selection)
        old_paths, new_paths = paths(source, logo_stem=logo_stem), paths(destination)
        companions = {}
        for kind, old in old_paths.items():
            after = new_paths[kind]
            if old != after:
                companions[kind] = dict(source=old, destination=after, shared=shared)

        observed = rename_companions(companions)
        for kind, row in companions.items():
            blob = observed.get(kind)
            row['blob'] = blob
            if blob:
                data = companion_image(blob, row['source'])
                row.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        intent = dict(action='replace', category=category, destination=destination, previous=None, proposed=False,
                      background='',
                      rename=dict(original=original, catalog=catalog, catalog_logo=record['composer']['logo'],
                                  companions=companions))
        identity = store.create_rename(g.user, selection, intent, raw, previous, expected_revision=expected_revision)
        location = url_for('detail', identity=identity)
        if wants_artwork_json():
            return jsonify(location=location), 201
        return redirect(location)

    def rename_companions(companions):
        from .replacement import companion_blobs

        old = {kind: row['source'] for kind, row in companions.items()}
        new = {'new-' + kind: row['destination'] for kind, row in companions.items()}
        if not old:
            return {}
        observed = companion_blobs(old | new)
        for kind, path in new.items():
            if observed.pop(kind):
                raise Invalid(f'{path} already exists. Choose a different poster name.')
        return observed

    def require_unmapped_destination(guided, category, destination):
        from .publication_plan import collision_key
        if any(collision_key(mapped) == collision_key(destination)
               for _, mapped in guided.catalog_targets(category).values()):
            raise Invalid(f'{destination} is already reserved in the catalog. Choose a different name.')

    def artwork_logo_default(guided, category, selection=None):
        if category in WHITE_LOGO_CATEGORIES:
            return 'white'
        return guided.catalog_logo_color(category, selection) if selection else 'original'

    def fresh_background(guided, category, previous, saved):
        default, _, _ = guided.replacement_defaults(category, guided.template_example(category))
        occupied = guided.catalog_backgrounds() | store.draft_backgrounds(previous)
        if saved and saved not in occupied:
            return saved
        return guided.nearby_background(saved or default, occupied | {default})

    def award_family_page(guided, action, previous, proposing, catalog_destinations):
        from .poster_categories import award_family, award_family_name, award_sample

        inventory = []
        error = None
        try:
            inventory = guided.replacement_inventory('awards') if action == 'replace' else guided.published_inventory('awards')
        except ArtworkUnavailable as exc:
            error = str(exc)
            if action != 'add':
                return render_template('award_families.html', action=action, previous=previous, families=[], error=error,
                                       proposing=proposing, catalog_destinations=catalog_destinations)
        groups = {}
        if action == 'add':
            for _, path in guided.catalog_targets('awards').values():
                groups.setdefault(award_family(path), {})
        for row in inventory:
            family = award_family(row['path'])
            if action == 'add' and family not in groups:
                continue
            groups.setdefault(family, {})[row['path']] = row
        families = [dict(code=code, label=award_family_name(code), count=len(rows),
                         sample=rows.get(award_sample(rows, code))) for code, rows in groups.items()]
        families.sort(key=lambda row: row['label'].casefold())
        return render_template('award_families.html', action=action, previous=previous, families=families, error=error,
                               proposing=proposing, catalog_destinations=catalog_destinations)

    def chart_family_page(guided, action, previous):
        from .series_groups import chart_families, chart_family, chart_name
        groups = {name: [] for name in chart_families()} if action == 'add' else {}
        try:
            inventory = guided.replacement_inventory('chart') if action == 'replace' else guided.published_inventory('chart')
        except ArtworkUnavailable as error:
            return render_template('chart_families.html', action=action, previous=previous, families=[], error=str(error))
        for poster in inventory:
            group = chart_family(poster['path'])
            if group is None:
                if action == 'delete':
                    group = 'other'
                else:
                    continue
            groups.setdefault(group, []).append(poster)
        families = []
        for code, rows in groups.items():
            sample = min(rows, key=lambda row: (not row['path'].startswith('chart/color/'),
                         not row['path'].endswith(('Plex People Watching.jpg', '_top_10.jpg')), row['path']), default=None)
            families.append(dict(code=code, label=chart_name(code), count=len(rows), sample=sample))
        return render_template('chart_families.html', action=action, previous=previous,
                               families=sorted(families, key=lambda row: row['label'].casefold()))

    def gallery_page(guided, action, category, previous, prior_request, revision):
        query = request.args.get('q', '').strip()[:120]
        requested_page = request.args.get('page', 1, type=int)
        page_sizes = (5, 10, 25, 50, 100)
        page_size = request.args.get('per_page', 10, type=int)
        if page_size not in page_sizes:
            page_size = 10
        base = request.args.get('base')
        if action == 'add' and base is not None:
            guided.canonical_path(base, category)
            intent = prior_request.get('guided', {})
            correcting = (intent.get('action') == 'add' and intent.get('category') == category
                          and intent.get('base_poster') == base)
            if correcting:
                selected = {'base': prior_request['template'], 'label': prior_request['title'], 'path': base}
            else:
                selected = next((item for item in guided.published_inventory(category) if item['path'] == base), None)
                if selected is None or not selected['base']:
                    abort(404)
            color, _, _ = guided.replacement_defaults(category, selected['base'])
            occupied = guided.catalog_backgrounds() | store.draft_backgrounds(previous)
            saved_color = intent.get('background') if correcting else None
            color = (saved_color if saved_color and saved_color not in occupied
                     else guided.nearby_background(saved_color or color, occupied | {color}))
            return render_template('add_from_poster.html', category=category, selected=selected, previous=previous,
                                   original_background=catalog_background(selected['path']) if not correcting else None,
                                   query=query, page=requested_page, page_size=page_size, correcting=correcting,
                                   revision=revision, color=color, caption=prior_request['caption'] if correcting else '',
                                   logo_color=(intent.get('logo_color') if correcting else None)
                                   or artwork_logo_default(guided, category, selected['base']),
                                   poster_name=Path(intent['destination']).stem if correcting and category in NAME_ONLY_CATEGORIES else '',
                                   playlist_name=prior_request['title'] if correcting and category == 'playlist' else '',
                                   captions=guided.PLAYLIST_CAPTIONS)
        gallery_error = None
        try:
            inventory = guided.replacement_inventory(category) if action == 'replace' else guided.published_inventory(category)
        except ArtworkUnavailable as error:
            if action != 'add':
                raise
            inventory = []
            gallery_error = str(error)
        key = request.args.get('poster')
        if action == 'replace' and key is not None:
            selected = next((item for item in inventory if item['key'] == key), None)
            if selected is None:
                abort(404, description='Published poster is unavailable for replacement.')
            color, caption, _ = guided.replacement_defaults(category, key)
            if category == 'genre':
                caption = guided.genre_caption(selected['path'])
            original_caption = unicodedata.normalize('NFC', caption.strip().upper())
            _, shared_logo = guided.mapped_logo(category, key)
            caption = original_caption
            logo_color = artwork_logo_default(guided, category, key)
            filename_action, new_filename = '', ''
            correcting = (prior_request.get('template') == key
                          and prior_request.get('guided', {}).get('action') == 'replace')
            reset = request.args.get('reset') == '1'
            if correcting and not reset:
                color = prior_request['guided']['background'] or color
                caption = prior_request['caption'] or caption
                logo_color = prior_request['guided'].get('logo_color', logo_color)
                filename_action = prior_request['guided'].get('filename_action', '')
                if filename_action == 'new':
                    new_filename = prior_request['guided']['destination'].rsplit('/', 1)[1]
            rename = prior_request['guided'].get('rename') if correcting and not reset else None
            return render_template('replace.html', category=category, policy=guided.CATEGORIES[category],
                                   rename_name=Path(prior_request['guided']['destination']).stem if rename else '',
                                   previous=previous, query=query, page=requested_page, page_size=page_size,
                                   selected=selected, color=color, logo_color=logo_color,
                                   original_background=catalog_background(selected['path']),
                                   caption=caption, captions=tuple(dict.fromkeys((*guided.PLAYLIST_CAPTIONS, original_caption))),
                                   original_caption=original_caption, filename_action=filename_action,
                                   new_filename=new_filename,
                                   playlist_base=guided.playlist_base_name(selected['path'], original_caption) if category == 'playlist' else None,
                                   correcting=correcting, revision=revision, reset=reset, shared_logo=shared_logo,
                                   catalog_logo=(not correcting or reset) and guided.catalog_logo(category, key) is not None)
        from .poster_categories import EXAMPLES, award_family, award_family_name
        family = request.args.get('award_family') if category == 'awards' else None
        if category == 'awards':
            available = {award_family(item['path']) for item in inventory}
            if action == 'add':
                available.update(award_family(path) for _, path in guided.catalog_targets(category).values())
            if not family or family not in available:
                abort(404)
            inventory = [item for item in inventory if award_family(item['path']) == family]
        chart = request.args.get('chart_family') if category == 'chart' else None
        chart_label = None
        if category == 'chart':
            from .series_groups import chart_family, chart_families, chart_name
            if chart not in chart_families() and not (action == 'delete' and chart == 'other'):
                abort(404)
            inventory = [item for item in inventory if (chart_family(item['path']) or 'other') == chart]
            chart_label = chart_name(chart)
            if action != 'delete':
                # One card for each chart pair. The editor reviews both variants.
                color_names = {PurePosixPath(item['path']).name for item in inventory if item['path'].startswith('chart/color/')}
                inventory = [item for item in inventory if item['path'].startswith('chart/color/')
                             or PurePosixPath(item['path']).name not in color_names]
        folders = sorted({PurePosixPath(item['path']).parent.as_posix() for item in inventory}) if category in EXAMPLES and not chart else []
        folder = request.args.get('folder', '')
        if folder and folder not in folders:
            abort(404)
        matches = [item for item in inventory
                   if (not folder or PurePosixPath(item['path']).parent.as_posix() == folder)
                   and query.casefold() in (item['label'] + ' ' + item['path']).casefold()]
        pages = max(1, (len(matches) + page_size - 1) // page_size)
        page = max(1, min(pages, requested_page))
        start = (page - 1) * page_size
        return render_template('poster_gallery.html', action=action, category=category, policy=guided.CATEGORIES[category],
                               previous=previous, query=query, matches=matches[start:start+page_size],
                               count=len(matches), page=page, pages=pages, page_size=page_size, page_sizes=page_sizes,
                               gallery_error=gallery_error, folders=folders, folder=folder,
                               award_family=family, award_label=award_family_name(family), chart_family=chart, chart_label=chart_label,
                               delete_limit=guided.DELETE_SELECTION_LIMIT)

    @app.post('/delete/<category>/selection')
    def deletion_selection(category):
        from . import guided
        from .publication_plan import collision_key
        from .replacement import current_artwork

        if not authority or category not in guided.CATEGORIES:
            abort(404)
        if request.files:
            raise Invalid('Deletion requests use the selected published artwork.')
        gallery_options = dict(q=request.args.get('q', '')[:120], folder=request.args.get('folder') or None,
                               award_family=request.args.get('award_family') if category == 'awards' else None,
                               chart_family=request.args.get('chart_family') if category == 'chart' else None,
                               page=request.args.get('page', 1, type=int),
                               per_page=request.args.get('per_page', 10, type=int))
        back_url = url_for('new', action='delete', category=category, **gallery_options)
        step = request.form.get('step')
        values = request.form.getlist('target')
        if step not in {'review', 'submit'} or not 1 <= len(values) <= guided.DELETE_SELECTION_LIMIT:
            raise Invalid(f'Select between 1 and {guided.DELETE_SELECTION_LIMIT} posters.')
        selection = {}
        keys = set()
        for value in values:
            blob, separator, path = value.partition(':')
            if not separator or not re.fullmatch('[a-f0-9]{40}', blob):
                raise Invalid('Select the exact published artwork from the gallery.')
            path = guided.canonical_path(path, category)
            if gallery_options['award_family']:
                from .poster_categories import award_family
                if award_family(path) != gallery_options['award_family']:
                    raise Invalid('Select posters from the chosen award family.')
            if gallery_options['chart_family']:
                from .series_groups import chart_family
                if (chart_family(path) or 'other') != gallery_options['chart_family']:
                    raise Invalid('Select posters from the chosen chart family.')
            key = collision_key(path)
            if key in keys:
                raise Invalid('Select each destination only once.')
            keys.add(key)
            selection[path] = blob

        def review_page(error=None, shared='', individual=()):
            inventory = {item['path']: item for item in guided.published_inventory(category)}
            rows = []
            for index, (path, blob) in enumerate(selection.items()):
                item = inventory.get(path)
                if not item or item['blob'] != blob:
                    raise Invalid('The gallery has changed. Go back and select the current artwork again.')
                rows.append(dict(item, reason=individual[index] if individual else '',
                                 background=catalog_background(path)))
            return render_template('delete_selection.html', category=category, rows=rows, back_url=back_url,
                                   error=error, shared=shared,
                                   submit_url=url_for('deletion_selection', category=category, **gallery_options)), 409 if error else 200

        if step == 'review':
            return review_page()
        fields = {'csrf', 'step', 'target', 'reason', *(f'reason_{i}' for i in range(len(values)))}
        if set(request.form) - fields or any(len(request.form.getlist(key)) != 1 for key in request.form if key != 'target'):
            raise Invalid('Enter one reason for each poster or a shared reason.')
        shared = request.form.get('reason', '').strip()
        individual = [request.form.get(f'reason_{i}', '').strip() for i in range(len(values))]
        reasons = [reason or shared for reason in individual]
        if len(shared) > 1000 or any(not 1 <= len(reason) <= 1000 for reason in reasons):
            return review_page('Enter a deletion reason for every poster. You can use one shared reason.', shared, individual)
        try:
            artwork = current_artwork(list(selection), expected=selection, max_bytes=48 * 1024**2)
            targets = []
            from .poster_categories import EXAMPLES, families_by_poster

            families = families_by_poster(category) if category in EXAMPLES else {}
            for path, reason in zip(selection, reasons, strict=True):
                observed, raw = artwork[path]
                intent = dict(action='delete', category=category, destination=path,
                              previous=observed, proposed=False, reason=reason)
                if family := families.get(path):
                    intent['catalog_family'] = family
                targets.append((intent, raw))
            created = store.submit_deletions(g.user, targets)
        except Invalid as error:
            return review_page(str(error), shared, individual)
        return render_template('delete_selection.html', category=category, back_url=back_url,
                               submitted=list(zip(created, selection, strict=True)), award_family=gallery_options['award_family'],
                               chart_family=gallery_options['chart_family']), 201

    @app.get('/published/<category>/<blob>.jpg')
    def replacement_thumbnail(category, blob):
        from . import guided
        from .replacement import published_thumbnail

        if not authority or category not in guided.CATEGORIES or not re.fullmatch('[a-f0-9]{40}', blob):
            abort(404)
        from create_defaults.bulk.poster_destinations import belongs

        head, entries = guided.category_snapshot(category, refresh=False)
        path = next((entry['path'] for entry in entries.values()
                     if entry and entry['blob'] == blob and belongs(entry['path'], category)), None)
        if path is None:
            abort(404)
        return send_file(BytesIO(published_thumbnail(blob, path, head)), mimetype='image/jpeg', conditional=False, etag=False)

    @app.get('/replacement-logo/<category>/<selection>.png')
    def replacement_logo(category, selection):
        from . import guided

        if not authority or category not in guided.CATEGORIES or selection not in guided.catalog_targets(category):
            abort(404)
        logo = guided.catalog_logo(category, selection)
        if logo is None:
            abort(404)
        return send_file(logo, mimetype='image/png', conditional=False, etag=False)

    def example_locations(category, layout=None):
        from . import guided
        from .variants import PAIRED, source_path

        policy = guided.CATEGORIES[category]
        path = policy['example']
        if layout:
            selected = guided.catalog_targets(category).get(layout)
            if selected is None:
                abort(404)
            path = selected[1]
        if category in PAIRED:
            return {branch: source_path(path, branch) for branch in ('color', 'white')}
        return {'poster': path}

    @app.get('/examples/<category>.jpg')
    def example(category):
        from . import guided
        from .publication_plan import collision_key
        from .replacement import published_example

        if not authority or category not in guided.CATEGORIES:
            abort(404)
        policy = guided.CATEGORIES[category]
        locations = example_locations(category, request.args.get('layout'))
        variant = request.args.get('variant', next(iter(locations)))
        path = locations.get(variant)
        if path is None:
            abort(404)
        if 'blob' in policy and path == policy['example']:
            raw = published_example(policy['blob'], path)
            return send_file(BytesIO(raw), mimetype='image/jpeg', conditional=False, etag=False)
        from create_defaults.bulk.poster_destinations import category_for

        example_category = category_for(path)
        _, entries = guided.category_snapshot(example_category, refresh=False)
        entry = entries.get(collision_key(path))
        if not entry or entry['path'] != path:
            abort(404)
        return redirect(url_for('replacement_thumbnail', category=example_category, blob=entry['blob']))

    @app.template_global()
    def background_details(color, label):
        if isinstance(color, str) and re.fullmatch(r'#[0-9A-Fa-f]{6}', color):
            return dict(hex=color.upper(), rgb=tuple(bytes.fromhex(color[1:])), label=label)
        return None

    @app.template_global()
    def catalog_background(path):
        from .guided import catalog_backgrounds_by_path

        from create_defaults.bulk.poster_destinations import category_for

        category = category_for(path) if path else None
        if category in CATEGORIES:
            return background_details(catalog_backgrounds_by_path(category).get(path), 'Background color (catalog)')
        return None

    @app.template_global()
    def category_examples(category, layout=None):
        from .guided import published_url

        labels = dict(zip(('color', 'white'), pair_labels(category)))
        return [dict(path=path, label=labels.get(branch, ''),
                     background=catalog_background(path), published_url=published_url(path),
                     image_url=url_for('example', category=category, layout=layout,
                                       variant=branch if branch != 'poster' else None))
                for branch, path in example_locations(category, layout).items()]

    def published_source(intent):
        original = (intent.get('rename') or {}).get('original')
        return original or intent.get('reference') or intent.get('previous') or {}

    def artwork_settings(submission):
        intent = submission.get('guided', {})
        composer = submission['template_snapshot'].get('definition', {}).get('composer', {})
        color = intent.get('background') or composer.get('base_color')
        background = background_details(color, 'Background color')
        if not composer and (intent.get('rename') or intent.get('action') == 'delete'):
            background = catalog_background(published_source(intent).get('path'))
        logo_color = intent.get('logo_color')
        return dict(
            background=background,
            logo_color=LOGO_COLOR_LABELS.get(logo_color),
            color_exception=logo_color_exception(submission),
            caption=submission.get('caption'),
        )

    @app.get('/submissions/<identity>')
    def detail(identity):
        number = request.args.get('revision',type=int)
        return render_detail(accessible(identity, number))

    def render_detail(item, *, review_error=None):
        identity = item['id']
        from .guided import DEFINITION_REQUIRED, deletion_blocker
        intent = item['request'].get('guided', {})
        receipt = store.publication_receipt(identity,item['revision'])
        reviewing = g.user['role'] == 'maintainer'
        retirement = (deletion_blocker(intent['destination']) if reviewing and intent.get('action') == 'delete'
                      and (not receipt or receipt['state'] != 'published') else None)
        from .catalog_retirement import plan as catalog_plan
        catalog = (catalog_plan(intent['destination']) if reviewing and intent.get('action') == 'delete'
                   and (not receipt or receipt['state'] != 'published') else None)
        can_review = reviewing and (item['status'] == 'ready_for_review' or
                                    (item['status'] == 'approved' and catalog and not receipt))
        target = canonical_previous = None
        if authority and can_review:
            if 'previous' in intent:
                # The detail page shows this immutable preimage. Approval checks
                # the live destination and all related assets before recording it.
                target = review_target(item, intent['previous'], catalog)
            else:
                from .publication_plan import destination_for
                try:
                    canonical_previous = target_for_review(item, destination_for(item))
                    target = review_target(item, canonical_previous, catalog)
                except Invalid as error:
                    review_error = str(error)
        dependency = DEFINITION_REQUIRED if intent.get('proposed') and intent.get('action') != 'add' else None
        issue = caption_issue(item['request']) if not receipt or receipt['state'] != 'published' else None
        from .artwork import companion_rows, poster_change
        companions = companion_rows(item) if item['status'] != 'stale' else {}
        from .variants import WHITE, required, white_item

        from .era_groups import required as era_required
        era_needed = era_required(intent) and not item['request'].get('era_group')
        white = item['request'].get(WHITE)
        white_companions = companion_rows(white_item(item)) if white and WHITE in item['report'] and item['status'] != 'stale' else {}
        return render_template('detail.html', white=white, era_needed=era_needed, pairing_needed=required(intent) and not white,
                               white_companions=white_companions,
                               white_poster_change=poster_change(white_item(item))
                               if white and WHITE in item['report'] and item['status'] != 'stale' else None,
                               white_background=artwork_settings(white)['background'] if white else None,item=item,history=store.history(identity), intent=intent,
                               settings=artwork_settings(item['request']),
                               original_background=catalog_background((canonical_previous or published_source(intent)).get('path')),
                               auto_preview=item['status'] == 'draft' and item['owner'] == g.user['id'],
                               companions=companions, poster_change=poster_change(item),
                               dependency=dependency, reviewing=reviewing, retirement=retirement, catalog=catalog,
                               receipt=receipt, translation_issue=issue, weblate=WEBLATE,
                               target=target, canonical_previous=canonical_previous, review_error=review_error, can_review=can_review,
                               action_label=ACTION_LABELS[submission_action(item['request'])],
                               category_label=submission_category_label(item['request']))

    def caption_issue(submission):
        try:
            from .variants import WHITE

            validate_caption(submission)
            if WHITE in submission:
                validate_caption(submission[WHITE])
        except MissingTranslation as error:
            return dict(state='missing', key=error.key, value=error.value)
        except TranslationUnavailable as error:
            return dict(state='unavailable', message=str(error))
        except Invalid as error:
            return dict(state='invalid', message=str(error))
        return None

    @app.get('/submissions/<identity>/<int:revision>/caption-status')
    def caption_status(identity, revision):
        item = accessible(identity, revision, inspect=False)
        return jsonify(caption_issue(item['request']) or {'state': 'ready'})

    @app.post('/submissions/<identity>/process')
    def generate(identity):
        item = accessible(identity)
        if item['owner'] != g.user['id']:
            abort(403)
        revision = request.form.get('revision', type=int)
        if 'revision' in request.form and revision is None:
            raise Invalid('An exact revision is required.')
        if item['request'].get('era_group'):
            from threading import Thread

            if revision is not None and revision != item['revision']:
                raise Invalid('This revision changed. Open the current submission to preview it.')
            store.claim(identity, item['revision'])
            Thread(target=process, args=(store, identity),
                   kwargs={'expected_revision': item['revision'], 'claimed': True}, daemon=True).start()
        else:
            process(store,identity,expected_revision=revision)
        return redirect(url_for('detail',identity=identity))

    def review_target(item, previous, catalog):
        signer = URLSafeTimedSerializer(store.secret, salt='poster-studio-destination')
        return signer.dumps(dict(id=item['id'], revision=item['revision'], binding=item['binding'],
                                 previous=previous, catalog=catalog))

    def reviewed_destination(item, token):
        signer = URLSafeTimedSerializer(store.secret, salt='poster-studio-destination')
        try:
            value = signer.loads(token,max_age=900)
        except BadData:
            raise Invalid('Review the current destination again') from None
        if (value['id'],value['revision'],value['binding']) != (item['id'],item['revision'],item['binding']):
            raise Invalid('The revision changed after destination review')
        return value

    @app.get('/submissions/<identity>/destination')
    def destination_review(identity):
        if not authority or g.user['role'] != 'maintainer':
            abort(403)
        item = accessible(identity)
        from .catalog_retirement import plan as catalog_plan
        from .publication_plan import destination_for
        path = destination_for(item)
        intent = item['request'].get('guided', {})
        catalog = catalog_plan(path) if intent.get('action') == 'delete' else None
        eligible = item['status'] == 'ready_for_review' or (
            item['status'] == 'approved' and catalog and not store.publication_receipt(item['id'], item['revision']))
        if not eligible:
            raise Invalid('A Maintainer must review a submitted revision')
        previous = target_for_review(item,path)
        target = review_target(item, previous, catalog)
        from .guided import DEFINITION_REQUIRED, deletion_blocker
        dependency = DEFINITION_REQUIRED if intent.get('proposed') and intent.get('action') != 'add' else None
        retirement = deletion_blocker(path) if intent.get('action') == 'delete' else None
        from .artwork import companion_rows, poster_change
        from .variants import WHITE, white_item
        white = item['request'].get(WHITE)
        return render_template('destination.html', white=white,
                               white_companions=companion_rows(white_item(item)) if white else {},
                               white_poster_change=poster_change(white_item(item)) if white else None,
                               white_background=artwork_settings(white)['background'] if white else None,
                               item=item,path=path,previous=previous,target=target,
                               settings=artwork_settings(item['request']),
                               original_background=catalog_background(published_source(intent).get('path')),
                               companions=companion_rows(item), poster_change=poster_change(item),
                               intent=intent,dependency=dependency,retirement=retirement,catalog=catalog,
                               translation_issue=caption_issue(item['request']), weblate=WEBLATE)

    def target_for_review(item, path):
        from .variants import WHITE, validate_pair
        from .era_groups import require_group

        require_group(item['request'])
        try:
            validate_pair(item['request'], required_pair=True)
        except ValueError as error:
            raise Invalid(str(error)) from error
        if item['request'].get('era_group'):
            from .era_groups import review_preimages

            return review_preimages(item['request'])
        if WHITE in item['request']:
            from .variant_editor import review_preimages

            return review_preimages(item['request'])
        return reviewed_preimage(item, path)

    def reviewed_preimage(item, path):
        from .replacement import current, same_image

        observed = current(path)
        intent = item['request'].get('guided')
        if not intent:
            return observed
        previous = intent['previous']
        if rename := intent.get('rename'):
            from .catalog_rename import plan

            original = rename['original']
            if (plan(original['path'], path) != rename['catalog']
                    or not same_image(original, current(original['path']))
                    or rename_companions(rename['companions']) != {
                        kind: row['blob'] for kind, row in rename['companions'].items()}):
                raise Invalid('The catalog or published artwork changed. Create a fresh rename request.')
        if (previous is None and observed is not None) or (previous and not same_image(previous,observed)):
            raise Invalid('The canonical destination changed. Create and submit a fresh revision.')
        if dependency := intent.get('dependency'):
            if not same_image(dependency, current(dependency['path'])):
                raise Invalid('The source poster changed. Create and submit a fresh revision.')
        if 'companions' in intent:
            from .artwork import paths
            from .replacement import companion_blobs
            companion_paths = paths(intent['destination'], logo_stem=intent.get('companion_logo_stem'),
                                    logo_kind=intent.get('logo_kind', 'logo'))
            if companion_blobs(companion_paths) != intent['companions']:
                raise Invalid('A published logo or overlay changed. Create and submit a fresh revision.')
        return previous

    @app.get('/submissions/<identity>/canonical')
    def canonical_preview(identity):
        if not authority or g.user['role'] != 'maintainer':
            abort(403)
        item = accessible(identity)
        previous = reviewed_destination(item,request.args.get('target',''))['previous']
        if previous is None:
            abort(404)
        from .replacement import image_from
        return send_file(BytesIO(image_from(previous)),mimetype='image/jpeg',conditional=False,etag=False)

    @app.post('/submissions/<identity>/decide')
    def decide(identity):
        item = accessible(identity)
        try:
            revision = int(request.form.get('revision',''))
        except ValueError:
            raise Invalid('An exact revision is required')
        decisions = request.form.getlist('decision')
        if len(decisions) != 1:
            raise Invalid('Choose exactly one review decision')
        decision, = decisions
        reason = request.form.get('reason', '')
        if (decision in {'changes_requested', 'rejected'} and not reason.strip()
                and g.user['role'] == 'maintainer' and item['status'] == 'ready_for_review'
                and revision == item['revision']
                and request.form.get('binding', '') == item['binding']):
            return render_detail(item, review_error='A reason is required for Request changes or Reject.'), 409
        record_decision(item, decision, revision, request.form.get('binding', ''),
                        reason, request.form.get('target', ''))
        return redirect(url_for('detail',identity=identity))

    def record_decision(item, decision, revision, binding, reason, token):
        replacement = catalog = None
        if authority and decision == 'approved':
            if g.user['role'] != 'maintainer':
                abort(403)
            from .publication_plan import destination_for
            from .replacement import same_image
            from .catalog_retirement import plan as catalog_plan
            target = reviewed_destination(item, token)
            replacement = target['previous']
            path = destination_for(item)
            observed = target_for_review(item,path)
            if item['request'].get('guided', {}).get('action') == 'delete':
                catalog = catalog_plan(path)
                if catalog != target.get('catalog'):
                    raise Invalid('The catalog scope changed. Review the deletion again.')
            if (replacement is None and observed is not None) or (replacement and not same_image(replacement,observed)):
                raise Invalid('The canonical destination changed. Review it again.')
        store.decide(item['id'],g.user,decision,revision,binding,
                     reason,replacement=replacement,retirement=catalog)

    @app.get('/submissions/<identity>/<int:revision>/<asset>')
    def image(identity,revision,asset):
        era_asset = re.fullmatch(r'era-([0-9]{1,4})(-prior)?', asset)
        item = accessible(identity,revision,inspect=not era_asset)
        if era_asset:
            group = item['request'].get('era_group')
            if not group or item['status'] in {'stale', 'failed', 'processing'} or not item['artifact']:
                abort(404)
            index = int(era_asset[1])
            if index >= len(group['targets']):
                abort(404)
            row = group['targets'][index]
            proof = next((proof for proof in item['report']['era_group'] if proof['path'] == row['path']), None)
            if not proof:
                abort(404)
            if era_asset[2]:
                from .replacement import image_from
                if not row['previous']:
                    abort(404)
                return send_file(BytesIO(image_from(row['previous'])), mimetype='image/jpeg',
                                 conditional=False, etag=False)
            path = regular(store.directory(identity,revision), row['artifact'])
            if sha256(path) != proof['sha256']:
                abort(404)
            return send_file(path, mimetype='image/jpeg', conditional=False, etag=False)
        from .artwork import COMPANIONS, companion_rows
        from .variants import WHITE, white_item

        prefix = ''
        if asset.startswith('white-'):
            if (WHITE not in item['request'] or WHITE not in item['report']
                    or item['status'] in {'stale', 'failed', 'processing'}):
                abort(404)
            item = white_item(item)
            asset = asset.removeprefix('white-')
            prefix = 'white/'
        if asset in COMPANIONS and item['status'] not in {'stale','failed','processing'}:
            row = companion_rows(item).get(asset)
            if row is None:
                abort(404)
            if 'sha256' not in row or request.args.get('version') == 'current':
                from .replacement import companion_image
                if not row['previous']:
                    abort(404)
                previous = row['previous']
                return send_file(BytesIO(companion_image(previous['blob'], previous['path'])), mimetype='image/png',
                                 conditional=False, etag=False)
            name = prefix + COMPANIONS[asset]
        elif asset == 'source':
            name = prefix + 'source'
        elif asset == 'prior':
            intent = item['request'].get('guided', {})
            previous = intent.get('reference') or intent.get('previous')
            if not previous:
                abort(404)
            from .replacement import image_from
            return send_file(BytesIO(image_from(previous)),mimetype='image/jpeg',conditional=False,etag=False)
        elif asset == 'poster' and item['artifact'] and item['status'] not in {'stale','failed','processing'}:
            name = item['artifact']
        else:
            abort(404)
        path = regular(store.directory(identity,revision),name)
        # Input format is decoded again, not chosen from a client MIME header.
        from PIL import Image
        with Image.open(path) as img:
            mime = 'image/png' if img.format == 'PNG' else 'image/jpeg'
        return send_file(path,mimetype=mime,conditional=False,etag=False)

    if url_prefix:
        app.wsgi_app = DispatcherMiddleware(NotFound(), {url_prefix: app.wsgi_app})
    return app
