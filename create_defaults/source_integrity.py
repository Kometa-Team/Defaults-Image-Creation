"""Historical Git evidence and live source identity are separate proofs.

RETAINED_REVISION is the existing reviewed repository state before extraction.
It is historical evidence, never permission to publish or execute a transport.
"""
from functools import lru_cache
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from .regular_files import regular

ROOT = Path(__file__).resolve().parents[1]
RETAINED_REVISION = 'cd6b6329e097dfefd01691f08b172fde1649fd4c'
RENDERER_BASE = 'dcbfa072dbedcb0069dd27be920ef3103687b5a4'
SOURCE_REPOSITORY = 'Kometa-Team/Defaults-Image-Creation'
# This one original activation-inventory member is retired by the CI cutover.
# Its original object/mode/hash remain evidence, never live executable source.
HISTORICAL_WORKFLOW = '.github/workflows/default-poster-validation.yml'
# Only code whose operational CI imports are being extracted. These files have
# a live committed identity, rather than pretending to retain historical bytes.
LIVE_SOURCES = frozenset({
    'create_defaults/validation_manifest.py',
    'create_defaults/bulk/contracts/activation/protection.py',
    'create_defaults/bulk/contracts/adoption/sources.py',
    'create_defaults/bulk/contracts/logos/wash.py',
    'create_defaults/bulk/contracts/logos/comparison.py',
    'create_defaults/phase6/canonical_fixtures.py',
    'create_defaults/phase6/staging_app.py',
    'create_defaults/phase6/render_review.py',
    'create_defaults/phase6/verify_approved_transport.py',
})


def git(root, *args, data=None):
    # Candidate-controlled environment must not redirect object/index lookup or
    # inject Git configuration while authenticating a source checkout.
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith('GIT_')}
    result = subprocess.run(['git', '--no-replace-objects', '-c', 'core.fsmonitor=false',
                             '-c', 'safe.directory='+str(Path(root).resolve()), *args], cwd=root,
                            env=env, input=data, capture_output=True, timeout=180)
    if result.returncode or result.stderr:
        raise ValueError('Cannot verify Default source Git objects')
    return result.stdout


def source_path(name):
    if (not isinstance(name, str) or not name or '\\' in name
            or PurePosixPath(name).is_absolute() or ':' in name
            or any(p in {'', '.', '..'} for p in name.split('/'))):
        raise ValueError('Unsafe Default source path')
    return name


def digest(raw, text_lf=True):
    return hashlib.sha256(raw.replace(b'\r\n', b'\n') if text_lf else raw).hexdigest()


@lru_cache(maxsize=32)
def _objects(root, commit, names):
    """Batch immutable objects; never cache physical files or checkout proofs."""
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('Exact Default source commit required')
    rows = git(root, 'ls-tree', '-r', '-z', commit, '--', *names)
    entries = []
    for row in filter(None, rows.split(b'\0')):
        fields, name = row.split(b'\t', 1)
        mode, kind, oid = fields.split()
        name = name.decode('utf8')
        if mode != b'100644' or kind != b'blob' or name not in names:
            raise ValueError('Default source requires exact regular Git files: ' + name)
        entries.append((name, oid))
    if len(entries) != len(names) or {n for n, _ in entries} != set(names):
        raise ValueError('Missing or ambiguous Default source Git object')
    payload = git(root, 'cat-file', '--batch', data=b''.join(oid+b'\n' for _, oid in entries))
    offset, result = 0, []
    for name, oid in entries:
        end = payload.index(b'\n', offset)
        header = payload[offset:end].split()
        if len(header) != 3 or header[:2] != [oid, b'blob']:
            raise ValueError('Mismatched Default source Git object')
        size = int(header[2]); offset = end + 1
        if not 0 <= size <= 32 * 1024**2:
            raise ValueError('Default source object exceeds bound')
        raw = payload[offset:offset+size]
        if (len(raw) != size or payload[offset+size:offset+size+1] != b'\n'
                or hashlib.sha1(b'blob '+str(size).encode()+b'\0'+raw).hexdigest().encode() != oid):
            raise ValueError('Changed Default source Git object identity')
        offset += size + 1
        result.append((name, raw))
    if offset != len(payload):
        raise ValueError('Extra Default source object bytes')
    return tuple(result)


def objects(root, commit, names):
    names = tuple(names)
    if not names:
        return {}
    return dict(_objects(str(Path(root).resolve()), commit,
                         tuple(sorted(source_path(n) for n in names))))


def historical_blob(name, commit=RETAINED_REVISION, *, expected=None, root=ROOT, text_lf=True):
    raw = objects(root, commit, [name])[name]
    if expected is not None and digest(raw, text_lf) != expected:
        raise ValueError('Historical Default source hash mismatch: ' + name)
    return raw


def retained_file(name, *, root=ROOT, text_lf=True):
    """Authenticate live protected data against its retained object, afresh."""
    head = git(root, 'rev-parse', 'HEAD').decode().strip()
    committed = objects(root, head, [source_path(name)])[name]
    raw = regular(root, source_path(name)).read_bytes()
    before = historical_blob(name, root=root)
    if digest(raw, text_lf) != digest(before, text_lf) or digest(raw, text_lf) != digest(committed, text_lf):
        raise ValueError('Changed protected Default source or artifact: ' + name)
    if git(root, 'rev-parse', 'HEAD').decode().strip() != head:
        raise ValueError('Default protected-file HEAD changed during verification')
    return raw


def renderer_history(root, current):
    name = 'create_defaults/create_poster.py'
    actual = retained_file(name, root=root)
    if digest(current) != digest(actual):
        raise ValueError('Renderer projection input differs from live source')
    return historical_blob(name, RENDERER_BASE, root=root)


def renderer_hash(root, expected):
    before = historical_blob('create_defaults/create_poster.py', RENDERER_BASE, root=root)
    # The immutable manifest keeps its original hash. Only this exact known
    # renderer baseline can select the retained Playlist renderer for validation.
    if digest(before.decode('utf-8-sig').encode()) != expected:
        return expected
    current = retained_file('create_defaults/create_poster.py', root=root)
    return digest(current.decode('utf-8-sig').encode())


def inventory_hashes(bindings, *, historical_commit, manifest_path, root=ROOT):
    """Keep original inventory evidence; check live extracted code separately.

    This read-only proof grants no operational authorization. Unchanged paths
    still require retained bytes; extracted code must match its committed tree.
    """
    names = tuple(sorted(bindings))
    original = objects(ROOT, historical_commit, names)
    retained = objects(ROOT, RETAINED_REVISION, names)
    # Some activation pins were updated before their manifest was integrated.
    # Resolve that original manifest integration from retained, immutable Git.
    mismatch = [n for n, (h, lf) in bindings.items() if digest(original[n], lf) != h]
    if mismatch:
        integration = git(ROOT, 'log', '-1', '--format=%H', RETAINED_REVISION,
                          '--', source_path(manifest_path)).decode().strip()
        original_updates = objects(ROOT, integration, mismatch)
        for name in mismatch:
            expected, lf = bindings[name]
            if digest(original_updates[name], lf) != expected:
                raise ValueError('Historical Default inventory hash mismatch: ' + name)
    live = set(names) & LIVE_SOURCES
    head = git(ROOT, 'rev-parse', 'HEAD').decode().strip()
    current_tree = objects(ROOT, head, [n for n in names if n != HISTORICAL_WORKFLOW])
    committed = {name: current_tree[name] for name in live}
    selected = {}
    for name, (expected, lf) in bindings.items():
        if name == HISTORICAL_WORKFLOW:
            # Original objects and expected hash were authenticated above. Do
            # not substitute today's source hash into immutable evidence.
            selected[name] = expected
            continue
        # Exact pins in synthetic inventories remain exact; no transition is
        # inferred merely from a path or an unknown predecessor checksum.
        selected[name] = digest(committed.get(name, retained[name]), lf)
        raw = regular(root, source_path(name)).read_bytes()
        if digest(raw, lf) != selected[name]:
            raise ValueError('Changed current Default inventory source: ' + name)
    if git(ROOT, 'rev-parse', 'HEAD').decode().strip() != head:
        raise ValueError('Default implementation HEAD changed during verification')
    return selected


def _checkout_identity(root, expected_head):
    root = Path(root).resolve()
    head = git(root, 'rev-parse', 'HEAD').decode().strip()
    if expected_head is not None and head != expected_head:
        raise ValueError('Default expected HEAD differs from checkout')
    if any(row and row[:1] != b'H' for row in git(root, 'ls-files', '-v', '-z').split(b'\0')):
        raise ValueError('Default implementation index has hidden or unmerged entries')
    if git(root, 'status', '--porcelain', '--untracked-files=all', '--ignore-submodules=all'):
        raise ValueError('Default implementation checkout has uncommitted changes')
    if git(root, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z', '--',
           ':(glob)**/*.py', ':(glob)**/*.pyc', ':(glob)**/*.pyd', ':(glob)**/*.so',
           ':(glob)**/*.dll', ':(glob)**/*.pth'):
        raise ValueError('Ignored executable code can shadow the Default implementation')
    # Git status is insufficient for physical-byte proof (e.g. restored stat
    # metadata). Independently read executable sources and their Git objects.
    names = git(root, 'ls-tree', '-r', '--name-only', head).decode().splitlines()
    code = [n for n in names if n.endswith(('.py', '.ps1', '.sh', '.js', '.cjs',
                                           '.pyc', '.pyd', '.so', '.dll', '.pth'))]
    for name, raw in objects(root, head, code).items():
        text_lf = not name.endswith(('.pyc', '.pyd', '.so', '.dll'))
        if digest(regular(root, name).read_bytes(), text_lf) != digest(raw, text_lf):
            raise ValueError('Changed physical Default implementation: ' + name)
    # Source approval must not authorize changes to retained approved artwork,
    # canonical evidence, UUID reservations or catalog ownership.
    retained_names = git(root, 'ls-tree', '-r', '--name-only', RETAINED_REVISION, '--',
                         'create_defaults/phase6', 'create_defaults/bulk/catalog').decode().splitlines()
    protected = [n for n in retained_names if n.endswith(('.json', '.png', '.jpg', '.yml', '.yaml'))]
    objects(root, head, protected)  # Current Git modes must also be regular.
    for name, raw in objects(root, RETAINED_REVISION, protected).items():
        text_lf = not name.endswith(('.png', '.jpg'))
        if digest(regular(root, name).read_bytes(), text_lf) != digest(raw, text_lf):
            raise ValueError('Changed protected Default artifact or catalog: ' + name)
    tree = git(root, 'rev-parse', 'HEAD^{tree}').decode().strip()
    if git(root, 'rev-parse', 'HEAD').decode().strip() != head:
        raise ValueError('Default implementation HEAD changed during verification')
    return head, tree


def verify_checkout(root=ROOT, *, expected_head=None, approved_commit=None, require_approval=False):
    """Live identity, with independent operator approval for transport entrypoints."""
    if require_approval and (Path(root).resolve() != ROOT.resolve()
            or not isinstance(approved_commit, str)
            or not re.fullmatch('[0-9a-f]{40}', approved_commit)):
        raise ValueError('Independent maintainer-approved Default commit required for executing checkout')
    head, tree = _checkout_identity(root, expected_head)
    if require_approval and head != approved_commit:
        raise ValueError('Checkout differs from independently approved Default commit')
    if require_approval:
        import requests
        from create_people_posters.github_inventory_core import get_json
        token = os.getenv('GH_TOKEN') or os.getenv('GITHUB_TOKEN')
        if not token:
            raise ValueError('Authenticated GitHub API access required for approved Default source')
        with requests.Session() as session:
            session.trust_env = False
            session.headers.update({'Authorization': 'Bearer '+token,
                                    'Accept': 'application/vnd.github+json'})
            commit = get_json(session, 'https://api.github.com/repos/'+SOURCE_REPOSITORY+
                              '/git/commits/'+approved_commit)
        if commit.get('sha') != head or commit.get('tree', {}).get('sha') != tree:
            raise ValueError('Approved Default commit or tree differs from expected repository')
    if _checkout_identity(root, expected_head) != (head, tree):
        raise ValueError('Default implementation changed during verification')
    return dict(kind='default-live-source-identity', head=head, tree=tree,
                implementation_approved=require_approval, publication_authorized=False)
