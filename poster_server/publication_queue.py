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
                    SELECT 1 FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
                    WHERE m.submission=? AND m.revision=? AND b.state IN ('queued','publishing','pr_open','published')""",
                    (member['id'],member['revision'])).fetchone()
                if active:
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
        paths, writes = path_access(json.loads(row['approval'])['members'])
        held, held_writes = active_paths(db, except_batch=batch)
        if writes & held or paths & held_writes:
            raise Invalid('A destination belongs to another active publication batch')
        db.execute("UPDATE poster_batches SET state='queued',available=?,lease=NULL,expires=NULL WHERE id=?",
                   (time.time(),batch))
        event(db,batch,'retry_authorized',actor=actor['id'])


def work(store, now=None):
    now = time.time() if now is None else now
    with store.db() as db:
        row = db.execute("""
            SELECT * FROM poster_batches
            WHERE state IN ('queued','publishing','pr_open') AND available<=? AND (expires IS NULL OR expires<=?)
            ORDER BY available,created,id LIMIT 1""", (now,now)).fetchone()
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
            SELECT m.batch,m.submission,m.revision,m.destination,m.state,m.verified_head,b.state AS batch_state,b.pr,b.error,c.pr AS catalog_pr
            FROM poster_batch_members m JOIN poster_batches b ON b.id=m.batch
            LEFT JOIN poster_catalog_receipts c ON c.batch=b.id ORDER BY b.created DESC,m.destination""")]
