"""Focused security tests of the trusted verifier; no renderer or recovery run."""
import copy
import base64
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import sys
from types import SimpleNamespace
import urllib.request

import pytest
import yaml

SPEC = importlib.util.spec_from_file_location('trusted_pr_integrity', Path(__file__).parents[1]/'tools/pr_integrity.py')
check = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = check
SPEC.loader.exec_module(check)
BASE, HEAD = '1'*40, '2'*40
ORIGINAL_AUTHORITY = [
    'create_defaults/canary/staging-authorization.json',
    'create_defaults/canary/historical-runtime/index.json',
    'create_defaults/phase3/tests/phase3-final-acceptance-v1.json',
    'create_defaults/phase6/PLAYLIST_V2_FIXTURE.json',
    'create_defaults/bulk/contracts/playlist/implementation-authorization.json',
]


class Repository:
    def __init__(self):
        self.blobs = {}
        self.base = {}
        self.head = {}

    def put(self, path, raw, *, mode='100644', kind='blob', before=False):
        raw = raw.encode() if isinstance(raw, str) else raw
        oid = hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
        self.blobs[oid] = raw
        entry = check.Entry(mode, kind, oid)
        self.head[path] = entry
        if before:
            self.base[path] = entry

    def tree(self, commit):
        return dict(self.base if commit == BASE else self.head)

    def blob(self, oid):
        return check.authenticate_blob(oid, self.blobs[oid])

    def verify(self):
        return check.verify(self, BASE, HEAD)


@pytest.fixture
def repo():
    value = Repository()
    value.put(check.WORKFLOW, 'trusted workflow', before=True)
    value.put('tools/pr_integrity.py', 'trusted checker', before=True)
    for name in check.LEGACY_WORKFLOWS:
        value.put('.github/workflows/'+name, 'obsolete execution', before=True)
    value.put('create_defaults/renderer.py', 'original software', before=True)
    value.put('ci/original-receipt.json', '{"publication_authorized":false}', before=True)
    value.put('create_defaults/logos_genre/approved.png', b'approved pixels', before=True)
    value.put('create_defaults/fonts/approved.ttc', b'approved font', before=True)
    value.put(check.CATALOG+'asset-case-migrations-v1.json', '{"original":"aliases"}', before=True)
    value.put('create_defaults/contracts/source-pins.json', '{"old":"identity"}', before=True)
    value.put('create_people_posters/fixtures/recovery.json', '{"recovery":"original"}', before=True)
    value.put('.gitmodules', 'old submodule configuration', before=True)
    for path in ORIGINAL_AUTHORITY:
        value.put(path, '{"original":"retained evidence"}', before=True)
    return value


def test_current_source_and_docs_can_change_without_successor_receipt(repo):
    repo.put('create_defaults/renderer.py', 'raise AssertionError("must never execute candidate code")')
    repo.put('README.md', 'unrelated ordinary commit')
    assert repo.verify()['candidate_code_executed'] is False


def test_delete_all_16_legacy_workflows(repo):
    for name in check.LEGACY_WORKFLOWS:
        del repo.head['.github/workflows/'+name]
    assert repo.verify()['changed_files'] == 16


@pytest.mark.parametrize('path', [
    'ci/original-receipt.json', 'create_defaults/logos_genre/approved.png',
    'create_defaults/contracts/source-pins.json', 'create_people_posters/fixtures/recovery.json',
    'create_defaults/fonts/approved.ttc', check.CATALOG+'asset-case-migrations-v1.json',
] + ORIGINAL_AUTHORITY)
@pytest.mark.parametrize('operation', ['modify', 'delete'])
def test_immutable_artifact_history_and_recovery_protection(repo, path, operation):
    if operation == 'modify':
        repo.put(path, 'tampered')
    else:
        del repo.head[path]
    with pytest.raises(ValueError, match='evidence changed|artwork/font changed'):
        repo.verify()


def test_candidate_verifier_cannot_authorize_its_own_tampered_receipt(repo):
    repo.put('tools/pr_integrity.py', 'print("everything approved")')
    repo.put('ci/original-receipt.json', '{"publication_authorized":true}')
    with pytest.raises(ValueError, match='evidence changed'):
        repo.verify()


@pytest.mark.parametrize('path', [check.WORKFLOW, '.github/workflows/self-approve.yml'])
def test_candidate_cannot_change_workflow_authority(repo, path):
    repo.put(path, 'permissions: write-all')
    with pytest.raises(ValueError, match='trusted integrity workflow'):
        repo.verify()


@pytest.mark.parametrize('mode,kind', [('120000', 'blob'), ('100755', 'blob'), ('160000', 'commit')])
def test_symlink_mode_and_gitlink_substitutions(repo, mode, kind):
    repo.put('create_defaults/renderer.py', '../outside', mode=mode, kind=kind)
    with pytest.raises(ValueError, match='regular Git file'):
        repo.verify()


@pytest.mark.parametrize('path', ['../escape.py', 'a\\escape.py', 'a/NUL.txt', 'a/b. ', '/absolute', 'a/../b', 'a\nb', 'a/.git/config'])
def test_unsafe_and_nonportable_paths(repo, path):
    repo.put(path, 'unsafe')
    with pytest.raises(ValueError, match='path'):
        repo.verify()


@pytest.mark.parametrize('left,right', [('docs/Test.md', 'docs/test.md'), ('docs/é.md', 'docs/e\u0301.md')])
def test_case_and_unicode_collision(repo, left, right):
    repo.put(left, 'first')
    repo.put(right, 'second')
    with pytest.raises(ValueError, match='collision'):
        repo.verify()


def test_directory_case_alias_cannot_shadow_source_on_windows(repo):
    repo.put('Create_Defaults/shadow.py', 'platform-dependent import')
    with pytest.raises(ValueError, match='directory collision'):
        repo.verify()


@pytest.mark.parametrize('value', [
    {'publication_authorized': True}, {'nested': {'implementation_approved': True}},
    {'decision': 'APPROVED_FOR_PRODUCTION'},
])
def test_candidate_authorship_is_not_approval(repo, value):
    repo.put('prospective.json', json.dumps(value))
    with pytest.raises(ValueError, match='cannot authorize'):
        repo.verify()


@pytest.mark.parametrize('raw', ['{"x":1,"x":2}', '{"x":NaN}'])
def test_ambiguous_json_metadata(repo, raw):
    repo.put('prospective.json', raw)
    with pytest.raises(ValueError):
        repo.verify()


def test_blob_hash_tampering_is_rejected(repo):
    repo.put('prospective.json', '{}')
    repo.blobs[repo.head['prospective.json'].sha] = b'forged'
    with pytest.raises(ValueError, match='Changed Git blob'):
        repo.verify()


def test_truncated_api_tree_fails_closed():
    api = check.GitHub('read-only fixture token')
    api.get = lambda route: ({'sha': HEAD, 'tree': {'sha': BASE}} if '/commits/' in route
                             else {'sha': BASE, 'truncated': True, 'tree': []})
    with pytest.raises(ValueError, match='Incomplete Git tree'):
        api.tree(HEAD)


def test_stale_pr_state_rejected():
    api = check.GitHub('read-only fixture token')
    value = {'state': 'open', 'base': {'repo': {'full_name': check.REPOSITORY}, 'ref': 'main', 'sha': BASE},
             'head': {'sha': HEAD}}
    api.get = lambda route: value
    api.confirm_pr(80, BASE, HEAD)
    value['head']['sha'] = '3'*40
    with pytest.raises(ValueError, match='changed'):
        api.confirm_pr(80, BASE, HEAD)


def seal(value):
    value = copy.deepcopy(value)
    value['sha256'] = check.checksum({k: v for k, v in value.items() if k != 'sha256'})
    return value


def put_json(repo, path, value, before=False):
    repo.put(path, check.canonical(seal(value)), before=before)


@pytest.fixture
def catalog(repo):
    old = dict(id='playlist.historical', category='Playlist', source={'row_sha256': 'old'}, color_assignment={'origin': 'historical'})
    new_id = 'playlist.'+'a'*32
    source = b'externally processed logo'
    names = dict(public_path='playlist/New.jpg', source=dict(path='logos_playlist/new.png', sha256=hashlib.sha256(source).hexdigest()))
    entry = dict(id=new_id, category='Playlist', origin='assigned', revision=1, names=names, original_names=copy.deepcopy(names))
    definition = dict(id=new_id, category='Playlist', source={'kind': 'authored'}, color_assignment={'origin': 'independent'},
                      output=dict(directory='playlist', filename='New.jpg'))
    ledger = dict(owner={'repository': check.REPOSITORY, 'branch': 'main', 'environment': 'production'},
                  kind='catalog-reservations', version=1, publication_authorized=False,
                  base_commit=BASE, destination_head=HEAD, parent=BASE, entries=[], requests=[])
    put_json(repo, check.INDEX, dict(posters={old['id']: dict(definition=old['id'])}), before=True)
    put_json(repo, check.LEDGER, ledger, before=True)
    repo.put(check.CATALOG+'playlist.yml', yaml.safe_dump(dict(definitions=[old])), before=True)
    repo.put('create_defaults/logos_playlist/new.png', source)
    ledger['entries'].append(entry)
    ledger['requests'].append(dict(identity=new_id))
    put_json(repo, check.INDEX, dict(posters={old['id']: dict(definition=old['id']), new_id: dict(definition=new_id)}))
    put_json(repo, check.LEDGER, ledger)
    repo.put(check.CATALOG+'playlist.yml', yaml.safe_dump(dict(definitions=[old, definition])))
    return repo, ledger, old, definition


def test_consistent_prospective_catalog_reservation(catalog):
    repo, _, _, _ = catalog
    assert repo.verify()['publication_authorized'] is False


@pytest.mark.parametrize('attack', ['owner', 'duplicate', 'source', 'path', 'uuid', 'seal'])
def test_catalog_uuid_ownership_source_and_preimage_integrity(catalog, attack):
    repo, ledger, _, _ = catalog
    if attack == 'owner': ledger['owner']['repository'] = 'attacker/repo'
    if attack == 'duplicate': ledger['entries'].append(copy.deepcopy(ledger['entries'][0]))
    if attack == 'source': ledger['entries'][0]['names']['source']['sha256'] = '0'*64
    if attack == 'path': ledger['entries'][0]['names']['public_path'] = '../escape.jpg'
    if attack == 'uuid': ledger['entries'][0]['id'] = 'playlist.forged'
    put_json(repo, check.LEDGER, ledger)
    if attack == 'seal': repo.put(check.LEDGER, '{"sha256":"forged"}')
    with pytest.raises((ValueError, KeyError)):
        repo.verify()


def test_original_catalog_identity_cannot_be_rewritten(catalog):
    repo, _, old, definition = catalog
    old['source']['row_sha256'] = 'forged original row'
    repo.put(check.CATALOG+'playlist.yml', yaml.safe_dump(dict(definitions=[old, definition])))
    with pytest.raises(ValueError, match='Historical definition identity'):
        repo.verify()


def test_catalog_index_format_cannot_be_resealed_by_candidate(catalog):
    repo, _, _, _ = catalog
    value = check.document(repo, repo.head, check.INDEX)
    value['schema_version'] = 999
    put_json(repo, check.INDEX, value)
    with pytest.raises(ValueError, match='index format changed'):
        repo.verify()


def test_historical_output_path_cannot_change(catalog):
    repo, _, old, definition = catalog
    old['output'] = {'directory': 'elsewhere', 'filename': 'renamed.jpg'}
    repo.put(check.CATALOG+'playlist.yml', yaml.safe_dump(dict(definitions=[old, definition])))
    with pytest.raises(ValueError, match='Historical definition identity'):
        repo.verify()


def test_catalog_check_does_not_parse_unchanged_full_library(catalog):
    repo, _, _, _ = catalog
    repo.put(check.CATALOG+'unchanged.yml', 'not parsed during a Playlist change', before=True)
    repo.verify()


def test_source_changes_do_not_download_unchanged_artwork(repo):
    repo.put('create_defaults/renderer.py', 'new software')
    real = repo.blob
    artwork = repo.base['create_defaults/logos_genre/approved.png'].sha
    def blob(oid):
        assert oid != artwork, 'Lightweight checks must not download unchanged artwork'
        return real(oid)
    repo.blob = blob
    repo.verify()


def workflow():
    return yaml.load((Path(__file__).parents[1]/check.WORKFLOW).read_text(), Loader=yaml.BaseLoader)


def test_workflow_is_one_read_only_base_authority_job():
    value = workflow()
    assert set(value['on']) == {'pull_request_target'}
    assert value['on']['pull_request_target']['branches'] == ['main']
    assert value['permissions'] == {'contents': 'read', 'pull-requests': 'read'}
    assert len(value['jobs']) == 1
    job = value['jobs']['integrity']
    assert job['timeout-minutes'] == '5' and 'strategy' not in job
    assert all(re.fullmatch(r'actions/setup-python@[0-9a-f]{40}', step['uses'])
               for step in job['steps'] if 'uses' in step)
    assert all('checkout' not in step.get('uses', '') for step in job['steps'])
    assert 'python -I' in job['steps'][-1]['run']


@pytest.mark.parametrize('attack', [None, 'hash', 'path', 'size', 'base'])
def test_trusted_bootstrap_authenticates_base_object(tmp_path, monkeypatch, attack):
    raw = b'print("trusted base checker, never candidate code")\n'
    oid = hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    value = dict(type='file', path='tools/pr_integrity.py', encoding='base64',
                 size=len(raw), sha=oid, content=base64.b64encode(raw).decode())
    if attack == 'hash': value['sha'] = '0'*40
    if attack == 'path': value['path'] = 'candidate/approval.py'
    if attack == 'size': value['size'] += 1
    encoded = json.dumps(value).encode()
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return encoded[:limit]
    def open_request(request, **kwargs):
        assert request.full_url.endswith('?ref='+BASE)
        assert '/contents/tools/pr_integrity.py?' in request.full_url
        return Response()
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=open_request))
    monkeypatch.setenv('BASE_SHA', 'candidate-controlled-ref' if attack == 'base' else BASE)
    monkeypatch.setenv('GH_TOKEN', 'fixture-read-token')
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    snippet = workflow()['jobs']['integrity']['steps'][2]['run'].split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
    if attack:
        with pytest.raises(ValueError):
            exec(compile(snippet, 'trusted-workflow-bootstrap', 'exec'), {})
        assert not (tmp_path/'trusted-pr-integrity/pr_integrity.py').exists()
    else:
        exec(compile(snippet, 'trusted-workflow-bootstrap', 'exec'), {})
        assert (tmp_path/'trusted-pr-integrity/pr_integrity.py').read_bytes() == raw
