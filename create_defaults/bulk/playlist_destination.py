"""Independent current destination evidence for future Playlist additions."""
import hashlib
import re
import subprocess
from pathlib import Path

from .common import BulkError, fingerprint, path_key, reject_links

REPOSITORY = 'Kometa-Team/Default-Images'
MAX_TREE_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 250_000
MAX_JPEG_BYTES = 20 * 1024 * 1024


def fail(reason):
    raise BulkError('playlist_destination_' + reason, 'Current Playlist destination rejected: ' + reason)


def _git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, timeout=180)
    if result.returncode:
        fail('git')
    return result.stdout


def inspect_current(root, *, expected_head, environment, entries, requests, pending):
    """Prove current master and exact historical JPEGs, with pending paths absent.

    This does not update a ledger, grant publication, or accept caller-provided
    namespace listings. The caller must separately authenticate the ledger.
    """
    root = reject_links(root).resolve()
    if environment not in {'production', 'staging'} or not re.fullmatch('[0-9a-f]{40}', expected_head):
        fail('scope')
    origin = _git(root, 'remote', 'get-url', 'origin').decode('utf8').strip()
    if environment == 'production' and origin not in {
            'https://github.com/' + REPOSITORY + '.git', 'git@github.com:' + REPOSITORY + '.git'}:
        fail('origin')

    def check_head():
        lines = _git(root, 'ls-remote', '--refs', 'origin', 'refs/heads/master').decode('ascii').splitlines()
        if len(lines) != 1 or lines[0] != expected_head + '\trefs/heads/master':
            fail('stale_head')

    check_head()
    raw = _git(root, 'ls-tree', '-r', '-t', '-z', expected_head)
    rows = raw.split(b'\0')
    if len(raw) > MAX_TREE_BYTES or len(rows) > MAX_ENTRIES + 1 or rows[-1] != b'':
        fail('tree_bound')
    tree = {}
    for row in rows[:-1]:
        metadata, path = row.split(b'\t', 1)
        mode, kind, oid = metadata.decode('ascii').split()
        path = path.decode('utf8')
        if (mode, kind) not in {('040000', 'tree'), ('100644', 'blob'), ('100755', 'blob')}:
            fail('tree_mode')
        key = path_key(path)
        if key in tree:
            fail('tree_collision')
        tree[key] = (path, mode, oid)
    by_id = {entry['id']: entry for entry in entries}
    by_request = {row['identity']: row for row in requests}
    pending = set(pending)
    if (len(by_id) != len(entries) or len(by_request) != len(requests)
            or set(by_id) != set(by_request) or not pending or not pending <= set(by_id)):
        fail('membership')
    published = []
    for identity, entry in by_id.items():
        path = entry['names']['public_path']
        key = path_key(path)
        row = tree.get(key)
        parts = path.split('/')
        for n in range(1, len(parts)):
            parent = '/'.join(parts[:n])
            existing = tree.get(path_key(parent))
            if existing and (existing[0] != parent or existing[1] != '040000'):
                fail('path_collision')
        if identity in pending:
            if row or any(k.startswith(key + '/') for k in tree):
                fail('pending_collision')
            continue
        if row is None or row[0] != path or row[1] != '100644':
            fail('published_missing_or_mode')
        size = int(_git(root, 'cat-file', '-s', expected_head + ':' + path).strip())
        if not 0 < size <= MAX_JPEG_BYTES:
            fail('published_bound')
        body = _git(root, 'show', expected_head + ':' + path)
        if len(body) != size or hashlib.sha256(body).hexdigest() != by_request[identity]['approved_jpeg_sha256']:
            fail('published_hash')
        published.append(identity)
    check_head()
    return dict(repository=REPOSITORY, branch='master', head=expected_head,
                tree=_git(root, 'rev-parse', expected_head + '^{tree}').decode('ascii').strip(),
                published=sorted(published), pending=sorted(pending),
                namespace_sha256=fingerprint(sorted(tree.items())))
