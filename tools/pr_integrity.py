"""Read-only PR integrity: trusted base code, candidate Git objects as data only."""
import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import unicodedata
import urllib.request

import yaml

REPOSITORY = 'Kometa-Team/Defaults-Image-Creation'
WORKFLOW = '.github/workflows/pr-integrity.yml'
LEGACY_WORKFLOWS = frozenset({
    'catalog-reservations-validation.yml', 'default-poster-validation.yml',
    'dependency-provenance-validation.yml', 'lifecycle-m6-validation.yml',
    'lifecycle-m7-validation.yml', 'people-bulk-validation.yml',
    'people-grayscale-sweeper.yml', 'people-job-retention.yml',
    'people-storage-validation.yml', 'phase5-m2-validation.yml',
    'phase5-m3-validation.yml', 'phase5-m4-validation.yml',
    'phase5-m5-validation.yml', 'phase5-m6-validation.yml',
    'phase6-playlist-validation.yml', 'playlist-v2-validation.yml',
})
CATALOG = 'create_defaults/bulk/catalog/'
INDEX = CATALOG+'index-v1.json'
LEDGER = CATALOG+'reservations-v1.json'
MAX_BYTES = 16 * 1024**2
ART = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.bmp', '.tif', '.tiff', '.avif',
       '.ttf', '.otf', '.ttc', '.dfont', '.eot', '.woff', '.woff2', '.ico')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def exact_sha(value):
    require(isinstance(value, str) and re.fullmatch('[0-9a-f]{40}', value), 'Exact Git SHA required')
    return value


def safe_path(path):
    require(isinstance(path, str) and path and '\\' not in path and ':' not in path
            and not PurePosixPath(path).is_absolute()
            and not any(ord(c) < 32 or ord(c) == 127 for c in path)
            and all(p not in {'', '.', '..'} and not p.endswith((' ', '.')) for p in path.split('/')),
            'Unsafe repository path')
    for part in path.split('/'):
        require(part.casefold() != '.git' and not re.fullmatch(r'(?i)\.?git~[0-9]+', part),
                'Git administrative path is forbidden')
        require(not re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part),
                'Nonportable repository path')
    return path


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True,
                      allow_nan=False, separators=(',', ':')).encode()


def checksum(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def unique_pairs(rows):
    result = {}
    for key, value in rows:
        require(key not in result, 'Duplicate JSON key')
        result[key] = value
    return result


def decode(raw):
    require(len(raw) <= MAX_BYTES, 'Metadata exceeds bound')
    return json.loads(raw, object_pairs_hook=unique_pairs,
                      parse_constant=lambda _: require(False, 'Nonfinite JSON value'))


@dataclass(frozen=True)
class Entry:
    mode: str
    kind: str
    sha: str


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Unexpected API redirect')


class GitHub:
    def __init__(self, token):
        require(bool(token), 'Read-only GitHub token required')
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())
        self.blobs = {}
        self.requests = 0

    def get(self, route):
        self.requests += 1
        require(self.requests <= 128, 'PR integrity API request bound exceeded')
        require(route.startswith('/') and not any(c in route for c in '\\#\r\n'), 'Unsafe API route')
        request = urllib.request.Request('https://api.github.com/repos/'+REPOSITORY+route,
            headers={'Authorization': 'Bearer '+self.token, 'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2022-11-28'})
        with self.opener.open(request, timeout=30) as response:
            raw = response.read(MAX_BYTES+1)
        return decode(raw)

    def tree(self, commit):
        exact_sha(commit)
        value = self.get('/git/commits/'+commit)
        require(value.get('sha') == commit, 'Commit identity mismatch')
        tree_sha = exact_sha(value['tree']['sha'])
        tree = self.get('/git/trees/'+tree_sha+'?recursive=1')
        require(tree.get('sha') == tree_sha and tree.get('truncated') is False,
                'Incomplete Git tree; retained')
        rows = tree['tree']
        require(isinstance(rows, list) and len(rows) <= 50_000, 'Tree exceeds bound')
        result = {}
        for row in rows:
            if row['type'] == 'tree':
                continue
            name = safe_path(row['path'])
            require(name not in result, 'Duplicate Git tree path')
            result[name] = Entry(row['mode'], row['type'], exact_sha(row['sha']))
        return result

    def blob(self, oid):
        if oid in self.blobs:
            return self.blobs[oid]
        value = self.get('/git/blobs/'+exact_sha(oid))
        require(value.get('sha') == oid and value.get('encoding') == 'base64', 'Blob identity mismatch')
        raw = base64.b64decode(''.join(value['content'].split()), validate=True)
        require(value.get('size') == len(raw), 'Incomplete Git blob')
        raw = authenticate_blob(oid, raw)
        require(sum(map(len, self.blobs.values()))+len(raw) <= 64 * 1024**2, 'Metadata budget exceeded')
        self.blobs[oid] = raw
        return raw

    def confirm_pr(self, number, base, head):
        require(isinstance(number, int) and number > 0, 'Invalid PR number')
        value = self.get('/pulls/'+str(number))
        require(value['state'] == 'open' and value['base']['repo']['full_name'] == REPOSITORY
                and value['base']['ref'] == 'main' and value['base']['sha'] == base
                and value['head']['sha'] == head, 'PR base/head changed or repository differs')


class Git:
    """Local external verification of the same Git objects; no candidate checkout."""
    def __init__(self, root):
        self.root = Path(root).resolve()

    def run(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        result = subprocess.run(['git', '--no-replace-objects', '-c', 'core.fsmonitor=false',
            '-c', 'safe.directory='+str(self.root), *args], cwd=self.root,
            env=env, capture_output=True, timeout=60)
        require(result.returncode == 0 and not result.stderr, 'Cannot read exact Git objects')
        return result.stdout

    def tree(self, commit):
        raw = self.run('ls-tree', '-r', '-z', exact_sha(commit))
        result = {}
        for row in filter(None, raw.split(b'\0')):
            fields, name = row.split(b'\t', 1)
            mode, kind, oid = fields.decode().split()
            name = safe_path(name.decode('utf8'))
            require(name not in result, 'Duplicate Git tree path')
            result[name] = Entry(mode, kind, exact_sha(oid))
        return result

    def blob(self, oid):
        return authenticate_blob(oid, self.run('cat-file', 'blob', exact_sha(oid)))


def authenticate_blob(oid, raw):
    require(len(raw) <= MAX_BYTES, 'Metadata blob exceeds bound')
    actual = hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    require(actual == oid, 'Changed Git blob bytes')
    return raw


def metadata(path):
    """Retained evidence/authority records, not current executable source."""
    lower = path.lower()
    if lower in {INDEX, LEDGER} or lower.startswith(CATALOG) and lower.endswith('.yml'):
        return False
    if lower.startswith(CATALOG) and lower.endswith('.json'):
        return True
    if lower.startswith('ci/') and lower.endswith('.json'):
        return True
    if lower.endswith(('.json.gz', '.gz')):
        return True
    parts = set(PurePosixPath(lower).parts[:-1])
    if parts & {'evidence', 'fixtures', 'baselines', 'canonical', 'review', 'staging_fixtures',
                'canary', 'historical-runtime'}:
        return not lower.endswith(('.py', '.ps1', '.sh', '.js', '.cjs', '.html', '.css'))
    return lower.endswith('.json') and any(key in PurePosixPath(lower).name for key in (
        'receipt', 'approval', 'recovery', 'publication', 'pins', 'historical',
        'provenance', 'original', 'runtime-release', 'runtime-source', 'inventory', 'audit',
        'manifest', 'registry', 'authorization', 'fixture', 'canonical', 'golden',
        'acceptance', 'coverage'))


def claims_authority(value):
    pending = [value]
    nodes = 0
    while pending:
        value = pending.pop()
        nodes += 1
        require(nodes <= 100_000, 'Metadata structure exceeds bound')
        if isinstance(value, dict):
            if any(value.get(key) is True for key in ('publication_authorized', 'production_authorized',
                    'activation_authorized', 'cleanup_authorized', 'implementation_approved', 'approved')):
                return True
            if str(value.get('decision', '')).upper().startswith('APPROVED'):
                return True
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


def document(repo, tree, path):
    entry = tree.get(path)
    require(entry is not None and entry.mode == '100644' and entry.kind == 'blob', 'Missing regular metadata: '+path)
    return decode(repo.blob(entry.sha))


def sealed(value):
    require(isinstance(value, dict) and value.get('sha256') == checksum(
        {k: v for k, v in value.items() if k != 'sha256'}), 'Invalid catalog seal')
    return value


class UniqueYAML(yaml.SafeLoader):
    pass


def yaml_mapping(loader, node):
    rows = [(loader.construct_object(key), loader.construct_object(value)) for key, value in node.value]
    return unique_pairs(rows)


UniqueYAML.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, yaml_mapping)


def definitions(repo, tree, paths):
    result = {}
    for path in paths:
        if not path.startswith(CATALOG) or not path.endswith('.yml') or path == CATALOG+'profiles.yml':
            continue
        entry = tree.get(path)
        if entry is None:
            continue
        raw = repo.blob(entry.sha)
        require(not any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(raw)), 'Catalog aliases are not allowed')
        value = yaml.load(raw, Loader=UniqueYAML)
        require(isinstance(value, dict) and isinstance(value.get('definitions'), list), 'Invalid catalog definitions')
        for row in value['definitions']:
            identity = row['id']
            require(isinstance(identity, str) and identity not in result, 'Duplicate catalog identity')
            result[identity] = (path, row)
    return result


def verify_catalog(repo, before, after):
    old_document = sealed(document(repo, before, INDEX))
    new_document = sealed(document(repo, after, INDEX))
    require({k: v for k, v in old_document.items() if k not in {'posters', 'sha256'}}
            == {k: v for k, v in new_document.items() if k not in {'posters', 'sha256'}},
            'Catalog index format changed')
    old_index, index = old_document['posters'], new_document['posters']
    old_ledger = sealed(document(repo, before, LEDGER))
    ledger = sealed(document(repo, after, LEDGER))
    require(isinstance(index, dict) and all(index.get(k) == v for k, v in old_index.items()),
            'Historical index identity changed or disappeared')
    for field in ('owner', 'kind', 'version'):
        require(ledger.get(field) == old_ledger[field], 'Catalog ownership changed')
    require(ledger.get('publication_authorized') is False, 'Reservation cannot authorize publication')
    for field in ('base_commit', 'destination_head', 'parent'):
        exact_sha(ledger[field])
    old_entries = {row['id']: row for row in old_ledger['entries']}
    entries = {row['id']: row for row in ledger['entries']}
    require(len(entries) == len(ledger['entries']) and all(entries.get(k) == v for k, v in old_entries.items()),
            'Historical reservation changed or duplicate UUID')
    changed_yaml = [p for p in before.keys() | after.keys()
                    if p.startswith(CATALOG) and p.endswith('.yml') and before.get(p) != after.get(p)]
    # Unchanged catalog members already have exact base object identity. Parse
    # only changed definition files, never replay the historical full library.
    old_definitions = definitions(repo, before, changed_yaml)
    current = definitions(repo, after, changed_yaml)
    for identity, (path, row) in old_definitions.items():
        require(identity in current and current[identity][0] == path
                and all(current[identity][1].get(k) == row.get(k)
                for k in ('id', 'category', 'source', 'color_assignment', 'output')), 'Historical definition identity changed')
    existing_definitions = {row['definition'] for row in old_index.values()}
    known = existing_definitions | set(current)
    require(all(row['definition'] in known for row in index.values()), 'Index points outside catalog')
    require(set(index)-set(old_index) == set(entries)-set(old_entries), 'New index identities require owned UUID reservations')
    new_definitions = set(current)-set(old_definitions)
    require(not new_definitions & existing_definitions
            and new_definitions == set(entries)-set(old_entries), 'New definitions require unique owned UUID reservations')
    paths = set()
    for identity, row in entries.items():
        path = safe_path(row['names']['public_path'])
        key = unicodedata.normalize('NFC', path).casefold()
        require(key not in paths, 'Publication path collision')
        paths.add(key)
        require(identity in index and identity in known, 'Reserved UUID missing from index or catalog')
        if identity in old_entries:
            continue
        require(re.fullmatch(r'playlist\.[0-9a-f]{32}', identity) and row['category'] == 'Playlist'
                and row['origin'] == 'assigned' and row['revision'] == 1
                and row['names'] == row['original_names'], 'Invalid new UUID reservation')
        require(identity in current and identity not in existing_definitions,
                'New UUID must have a new owned definition')
        definition = current[identity][1]
        require(index[identity]['definition'] == identity, 'New index UUID points at another definition')
        require(path == definition['output']['directory']+'/'+definition['output']['filename'], 'Reserved output path mismatch')
        source = row['names']['source']
        raw = repo.blob(after['create_defaults/'+safe_path(source['path'])].sha)
        require(hashlib.sha256(raw).hexdigest() == source['sha256'], 'Reservation source hash mismatch')
    old_requests = old_ledger['requests']
    require(ledger['requests'][:len(old_requests)] == old_requests, 'Historical reservation requests changed')
    requests = [r['identity'] for r in ledger['requests']]
    require(len(requests) == len(set(requests)) and set(requests) == set(entries), 'Reservation requests differ from UUIDs')


def verify(repo, base, head):
    before, after = repo.tree(exact_sha(base)), repo.tree(exact_sha(head))
    require(len(after) <= 50_000, 'Candidate tree exceeds bound')
    folded, prefixes = set(), {}
    for path, entry in after.items():
        safe_path(path)
        key = unicodedata.normalize('NFC', path).casefold()
        require(key not in folded, 'Case or Unicode path collision')
        folded.add(key)
        for length in range(1, len(path.split('/'))):
            prefix = '/'.join(path.split('/')[:length])
            key = unicodedata.normalize('NFC', prefix).casefold()
            require(key not in prefixes or prefixes[key] == prefix, 'Case or Unicode directory collision')
            prefixes[key] = prefix
        if entry != before.get(path):
            require(entry.mode == '100644' and entry.kind == 'blob', 'Changed path is not a regular Git file: '+path)
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    for path in changed:
        if path.startswith('.github/workflows/'):
            require(path not in after and PurePosixPath(path).name in LEGACY_WORKFLOWS,
                    'Candidate cannot replace the trusted integrity workflow or add executable workflows')
            continue
        require(path not in {'.gitmodules', '.gitattributes'}, 'Git path/checkout authority changed')
        require(not metadata(path), 'Historical/publication/recovery evidence changed: '+path)
        require(not (path in before and path.lower().endswith(ART)), 'Approved artwork/font changed: '+path)
        if path.endswith('.json') and path in after:
            value = document(repo, after, path)
            require(not claims_authority(value),
                'Candidate metadata cannot authorize an operation')
    if any(p.startswith(CATALOG) for p in changed):
        verify_catalog(repo, before, after)
    return dict(base=base, head=head, changed_files=len(changed),
                protected_objects_unchanged=sum(metadata(p) or p.lower().endswith(ART) for p in before),
                candidate_code_executed=False, publication_authorized=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', required=True)
    parser.add_argument('--git-dir', type=Path)
    parser.add_argument('--pull-number', type=int)
    args = parser.parse_args(argv)
    base, head = exact_sha(args.base), exact_sha(args.head)
    if args.git_dir:
        repo = Git(args.git_dir)
    else:
        repo = GitHub(os.environ.get('GH_TOKEN'))
        repo.confirm_pr(args.pull_number, base, head)
    value = verify(repo, base, head)
    if not args.git_dir:
        repo.confirm_pr(args.pull_number, base, head)
    print(json.dumps(value, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'error': str(error)}))
        raise SystemExit(1)
