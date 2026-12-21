"""Durable authorizations and worker leases for collection artwork batches."""

import hmac
import json
import re
import secrets
import time

from .adapters import fingerprint
from .publication_plan import approved_member, path_access
from .storage import Invalid

LEASE_SECONDS = 180
POLL_SECONDS = 90
ACTIVE = 'queued', 'publishing', 'pr_open'


def _candidate(store, member):
    # Already confirmed batches keep their exact recorded membership.
    observed = approved_member(store, store.inspect(member['id']), require_pair=False)
    if member.get('award_slice'):
        from .publication_plan import award_slices, limits
        if member not in award_slices(observed, *limits()):
            raise Invalid('The approved award family publication part changed')
        return
    if observed != member:
        raise Invalid('The current revision differs from this publication authorization')


def active_paths(db, *, except_batch=''):
    rows = db.execute("""
        SELECT approval FROM poster_batches WHERE id<>? AND state IN ('queued','publishing','pr_open')
        """, (except_batch,))
    return path_access(member for row in rows for member in json.loads(row['approval'])['members'])


def confirm(store, actor, preview, digest):
    from .publication_plan import REPOSITORY, BRANCH
    if actor['role'] != 'maintainer' or not hmac.compare_digest(preview['sha256'], digest):
        raise Invalid('Publication preview changed. Review the current batch plan again.')
    batches = preview['batches']
    if not batches:
        raise Invalid('The plan contains no eligible posters')
    planned = {fingerprint(dict(repository=REPOSITORY, branch=BRANCH, members=batch['members'])) for batch in batches}
    with store.db() as db:
        held, held_writes = active_paths(db)
        for batch in batches:
            members = batch['members']
            batch_id = fingerprint(dict(repository=REPOSITORY, branch=BRANCH, members=members))
            existing = db.execute('SELECT id FROM poster_batches WHERE id=?', (batch_id,)).fetchone()
            if existing:
                continue
            for member in members:
                row = db.execute("""
                    SELECT s.revision, r.status, r.artifact_hash
                    FROM submissions s JOIN revisions r ON r.id=s.id AND s.revision=r.revision
                    WHERE s.id=?""", (member['id'],)).fetchone()
                if (not row or row['revision'] != member['revision'] or row['status'] != 'approved'
                        or row['artifact_hash'] != member['sha256']):
                    raise Invalid('An approved revision changed after the preview')
                active = db.execute("""
                    SELECT b.id FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
                    WHERE m.submission=? AND m.revision=? AND b.state IN ('queued','publishing','pr_open','published')""",
                    (member['id'],member['revision'])).fetchall()
                if active and not (member.get('award_slice') and all(row['id'] in planned for row in active)):
                    raise Invalid('A selected revision already belongs to another publication batch')
                paths, writes = path_access([member])
                if writes & held or paths & held_writes:
                    raise Invalid('A destination belongs to another active publication batch')
                held.update(paths)
                held_writes.update(writes)
            now = time.time()
            db.execute("INSERT INTO poster_batches(id,actor,approval,state,created,available) VALUES(?,?,?,'queued',?,?)",
                       (batch_id,actor['id'],json.dumps(batch,sort_keys=True),now,now))
            event(db,batch_id,'queued',actor=actor['id'])
            db.executemany("""
                INSERT INTO poster_batch_members(batch,submission,revision,destination,state)
                VALUES(?,?,?,?,'queued')""",
                [(batch_id,m['id'],m['revision'],m['destination']) for m in members])


def event(db, batch, state, *, actor=None, detail=None):
    db.execute('INSERT INTO poster_publication_events(batch,state,actor,created,detail) VALUES(?,?,?,?,?)',
               (batch,state,actor,time.time(),detail))


def retry(store, actor, batch):
    if actor['role'] != 'maintainer' or re.fullmatch(r'[0-9a-f]{64}',batch) is None:
        raise Invalid('Only Maintainers can retry a recorded publication batch')
    with store.db() as db:
        row = db.execute('SELECT state,error,approval FROM poster_batches WHERE id=?',(batch,)).fetchone()
        if not row or row['state'] != 'needs_attention':
            raise Invalid('The publication batch is no longer eligible for retry')
        if row['error'] == 'Draft closed without a merge':
            raise Invalid('Create and approve a new revision after an owner closes the draft')
        if row['error'] in {'Waiting for the first award publication part', 'Waiting for the first family publication part'}:
            raise Invalid('Retry the first publication part to resume the family.')
        members = json.loads(row['approval'])['members']
        paths, writes = path_access(members)
        held, held_writes = active_paths(db, except_batch=batch)
        if writes & held or paths & held_writes:
            raise Invalid('A destination belongs to another active publication batch')
        db.execute("UPDATE poster_batches SET state='queued',available=?,lease=NULL,expires=NULL WHERE id=?",
                   (time.time(),batch))
        db.execute("UPDATE poster_batch_members SET state='queued' WHERE batch=?", (batch,))
        event(db,batch,'retry_authorized',actor=actor['id'])
        part = members[0].get('award_slice')
        if part and part['index'] == 0:
            member = members[0]
            remaining = db.execute("""SELECT b.id,b.approval FROM poster_batches b JOIN poster_batch_members m ON m.batch=b.id
                WHERE m.submission=? AND m.revision=? AND b.state='needs_attention'
                AND b.error IN ('Waiting for the first award publication part','Waiting for the first family publication part')""",
                (member['id'], member['revision'])).fetchall()
            for pending in remaining:
                paths, writes = path_access(json.loads(pending['approval'])['members'])
                if writes & held or paths & held_writes:
                    raise Invalid('A related award destination belongs to another active publication batch')
                db.execute("UPDATE poster_batches SET state='queued',error=NULL,available=?,lease=NULL,expires=NULL WHERE id=?",
                           (time.time(), pending['id']))
                db.execute("UPDATE poster_batch_members SET state='queued' WHERE batch=?", (pending['id'],))
                event(db,pending['id'],'retry_authorized',actor=actor['id'])


def work(store, now=None):
    now = time.time() if now is None else now
    with store.db() as db:
        row = db.execute("""
            SELECT b.* FROM poster_batches b
            WHERE b.state IN ('queued','publishing','pr_open') AND b.available<=? AND (b.expires IS NULL OR b.expires<=?)
            AND (b.state<>'queued' OR COALESCE(json_extract(b.approval,'$.members[0].award_slice.index'),0)=0
                 OR EXISTS (SELECT 1 FROM poster_batches first_batch
                    WHERE json_extract(first_batch.approval,'$.members[0].award_slice.index')=0
                    AND json_extract(first_batch.approval,'$.members[0].id')=json_extract(b.approval,'$.members[0].id')
                    AND json_extract(first_batch.approval,'$.members[0].revision')=json_extract(b.approval,'$.members[0].revision')
                    AND first_batch.state IN ('pr_open','published')))
            AND (b.state<>'queued' OR COALESCE(json_extract(b.approval,'$.members[0].award_slice.index'),-1)<>0
                 OR NOT EXISTS (SELECT 1 FROM poster_batches earlier
                    WHERE json_extract(earlier.approval,'$.members[0].award_slice.index')=0
                    AND earlier.created<b.created AND earlier.state IN ('queued','publishing')))
            ORDER BY b.available,b.created,b.id LIMIT 1""", (now,now)).fetchone()
        if row is None:
            return None
        lease = secrets.token_hex(32)
        db.execute("""
            UPDATE poster_batches SET lease=?,expires=?,
            state=CASE WHEN state='queued' THEN 'publishing' ELSE state END WHERE id=?""",
            (lease,now+LEASE_SECONDS,row['id']))
    return Lease(store,row,lease)


class Lease:
    def __init__(self, store, row, token):
        self.store, self.id, self.token = store,row['id'],token
        self.pr, self.pr_head = row['pr'],row['pr_head']
        self.batch = json.loads(row['approval'])

    def _check(self, db, now):
        row = db.execute('SELECT state,lease,expires FROM poster_batches WHERE id=?', (self.id,)).fetchone()
        if (not row or row['state'] not in ACTIVE or not row['lease']
                or not hmac.compare_digest(row['lease'], self.token) or row['expires'] <= now):
            raise Invalid('Publication lease ended')
        db.execute('UPDATE poster_batches SET expires=? WHERE id=?', (now+LEASE_SECONDS,self.id))

    def guard(self):
        with self.store.db() as db:
            self._check(db,time.time())
            expected = {m['id']: m for m in self.batch['members']}
            rows = db.execute("""
                SELECT m.submission,m.revision,m.destination,s.revision AS current,r.status,r.artifact_hash
                FROM poster_batch_members m JOIN submissions s ON s.id=m.submission
                JOIN revisions r ON r.id=m.submission AND r.revision=m.revision WHERE m.batch=?""", (self.id,)).fetchall()
            if len(rows) != len(expected):
                raise Invalid('Publication member inventory changed')
            for row in rows:
                member = expected.get(row['submission'])
                if (not member or row['destination'] != member['destination']
                        or row['current'] != member['revision'] or row['revision'] != member['revision']
                        or row['artifact_hash'] != member['sha256'] or row['status'] != 'approved'):
                    raise Invalid('An approved revision changed during publication')

    def validate(self):
        self.guard()
        for member in self.batch['members']:
            with self.store.db() as db:
                self._check(db,time.time())
            _candidate(self.store,member)
        self.guard()

    def catalog_receipt(self):
        with self.store.db() as db:
            row = db.execute('SELECT pr,head FROM poster_catalog_receipts WHERE batch=?', (self.id,)).fetchone()
        return dict(row) if row else None

    def record_catalog(self, pr, head):
        with self.store.db() as db:
            self._check(db, time.time())
            previous = db.execute('SELECT pr,head FROM poster_catalog_receipts WHERE batch=?', (self.id,)).fetchone()
            if previous and (previous['pr'], previous['head']) != (pr, head):
                raise Invalid('Catalog pull request changed after it was recorded')
            if not previous:
                db.execute('INSERT INTO poster_catalog_receipts VALUES(?,?,?)', (self.id, pr, head))
                event(db, self.id, 'catalog_pr_open', detail=str(pr))

    def finish(self, state, *, pr=None, head=None, merge=None, verified=None, error=None):
        now = time.time()
        with self.store.db() as db:
            self._check(db,now)
            db.execute("""
                UPDATE poster_batches SET state=?,pr=COALESCE(?,pr),pr_head=COALESCE(?,pr_head),
                merge_head=?,error=?,available=?,lease=NULL,expires=NULL WHERE id=?""",
                (state,pr,head,merge,error,now+POLL_SECONDS,self.id))
            if state != 'pr_open' or self.pr is None:
                event(db,self.id,state,detail=error)
            part = self.batch['members'][0].get('award_slice')
            if part and part['index'] == 0 and state == 'needs_attention':
                sibling_error = error if error == 'Draft closed without a merge' else 'Waiting for the first family publication part'
                member = self.batch['members'][0]
                remaining = db.execute("""SELECT b.id FROM poster_batches b JOIN poster_batch_members m ON m.batch=b.id
                    WHERE m.submission=? AND m.revision=? AND b.state='queued'
                    AND json_extract(b.approval,'$.members[0].award_slice.index')>0""",
                    (member['id'], member['revision'])).fetchall()
                for row in remaining:
                    db.execute("UPDATE poster_batches SET state='needs_attention',error=? WHERE id=?", (sibling_error, row['id']))
                    db.execute("UPDATE poster_batch_members SET state='needs_attention' WHERE batch=?", (row['id'],))
                    event(db,row['id'],'needs_attention',detail=sibling_error)
            if not verified:
                db.execute("UPDATE poster_batch_members SET state=? WHERE batch=? AND state<>'published'", (state,self.id))
            else:
                db.execute("UPDATE poster_batch_members SET state='needs_attention' WHERE batch=? AND state<>'published'", (self.id,))
                db.executemany("""
                    UPDATE poster_batch_members SET state='published',verified_head=? WHERE batch=? AND submission=?""",
                    [(verified_head,self.id,identity) for identity,verified_head in verified.items()])


def receipts(store):
    with store.db() as db:
        return [dict(row) for row in db.execute("""
            SELECT m.batch,m.submission,m.revision,m.destination,m.state,m.verified_head,b.state AS batch_state,b.pr,b.error,c.pr AS catalog_pr,
                   json_extract(b.approval,'$.members[0].award_slice.index') AS award_part,
                   json_extract(b.approval,'$.members[0].award_slice.total') AS award_parts,
                   COALESCE(json_extract(b.approval,'$.members[0].series_add.scope.category'),
                            json_extract(b.approval,'$.members[0].chart_settings.scope.category'), json_extract(b.approval,'$.members[0].separator_settings.scope.category'),'awards') AS family_category
            FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
            LEFT JOIN poster_catalog_receipts c ON c.batch=b.id ORDER BY b.created DESC,m.destination""")]
