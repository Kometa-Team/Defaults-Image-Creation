"""Focused historical/live integrity boundaries; no historical suite replay."""
import hashlib
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from create_defaults import source_integrity as proof


def run(root, *args):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args],
        cwd=root, capture_output=True, check=True)
    return result.stdout.decode().strip()


def commit(root):
    run(root, 'add', '.')
    run(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-m', 'fixture')
    return run(root, 'rev-parse', 'HEAD')


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    run(tmp_path, 'init')
    run(tmp_path, 'config', 'core.autocrlf', 'false')
    (tmp_path / '.gitignore').write_text('__pycache__/\n')
    (tmp_path / 'src.py').write_bytes(b'original = True\n')
    (tmp_path / 'pins.json').write_bytes(b'{}\n')
    catalog = tmp_path / 'create_defaults/bulk/catalog/reservations-v1.json'
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b'{"entries": []}\n')
    original = commit(tmp_path)
    monkeypatch.setattr(proof, 'ROOT', tmp_path)
    monkeypatch.setattr(proof, 'RETAINED_REVISION', original)
    proof._objects.cache_clear()
    yield tmp_path, original
    proof._objects.cache_clear()


def test_original_object_and_unrelated_successor(checkout):
    root, original = checkout
    expected = hashlib.sha256(b'original = True\n').hexdigest()
    assert proof.historical_blob('src.py', original, root=root, expected=expected) == b'original = True\n'
    (root / 'README.md').write_text('unrelated documentation')
    commit(root)
    assert proof.historical_blob('src.py', original, root=root, expected=expected) == b'original = True\n'


def test_historical_hash_mismatch_rejects(checkout):
    root, original = checkout
    with pytest.raises(ValueError, match='hash mismatch'):
        proof.historical_blob('src.py', original, root=root, expected='0' * 64)


@pytest.mark.parametrize('attack', ['bytes', 'mode'])
def test_historical_object_identity_and_mode(checkout, monkeypatch, attack):
    root, original = checkout
    real_git = proof.git
    def altered(where, *args, **kwargs):
        raw = real_git(where, *args, **kwargs)
        if attack == 'bytes' and 'cat-file' in args:
            return raw.replace(b'original = True', b'original = Fals', 1)
        if attack == 'mode' and 'ls-tree' in args:
            return raw.replace(b'100644 blob', b'120000 blob', 1)
        return raw
    monkeypatch.setattr(proof, 'git', altered)
    with pytest.raises(ValueError, match='object identity|regular Git'):
        proof.historical_blob('src.py', original, root=root)


def test_inventory_history_and_live_source_are_separate(checkout, monkeypatch):
    root, original = checkout
    bindings = {'src.py': (proof.digest(b'original = True\n'), True)}
    (root / 'src.py').write_bytes(b'current = True\n')
    current = commit(root)
    monkeypatch.setattr(proof, 'LIVE_SOURCES', {'src.py'})
    selected = proof.inventory_hashes(bindings, historical_commit=original,
                                     manifest_path='pins.json', root=root)
    assert selected['src.py'] == proof.digest(b'current = True\n')
    assert bindings['src.py'][0] == proof.digest(b'original = True\n')
    assert current != original
    (root / 'src.py').write_bytes(b'unauthorized = True\n')
    with pytest.raises(ValueError, match='current Default inventory'):
        proof.inventory_hashes(bindings, historical_commit=original,
                               manifest_path='pins.json', root=root)


def test_inventory_cannot_relabel_unknown_historical_hash(checkout):
    root, original = checkout
    with pytest.raises(ValueError, match='Historical Default inventory hash mismatch'):
        proof.inventory_hashes({'src.py': ('0' * 64, True)}, historical_commit=original,
                               manifest_path='pins.json', root=root)


@pytest.mark.parametrize('attack', [None, 'hash', 'mode'])
def test_retired_workflow_remains_original_evidence_without_live_file(checkout, monkeypatch, attack):
    root, _ = checkout
    path = root/proof.HISTORICAL_WORKFLOW
    path.parent.mkdir(parents=True)
    path.write_bytes(b'name: historical workflow\n')
    if attack == 'mode':
        run(root, 'add', '.')
        run(root, 'update-index', '--chmod=+x', proof.HISTORICAL_WORKFLOW)
        run(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            'commit', '-m', 'historical executable mode')
        original = run(root, 'rev-parse', 'HEAD')
    else:
        original = commit(root)
    monkeypatch.setattr(proof, 'RETAINED_REVISION', original)
    expected = proof.digest(path.read_bytes())
    path.unlink()  # Isolated fixture only; the original object remains in Git.
    commit(root)
    with pytest.raises(ValueError) if attack else nullcontext():
        selected = proof.inventory_hashes(
            {proof.HISTORICAL_WORKFLOW: ('0'*64 if attack == 'hash' else expected, True)},
            historical_commit=original, manifest_path='pins.json', root=root)
        assert selected[proof.HISTORICAL_WORKFLOW] == expected


def test_retiring_workflow_does_not_project_current_production_source(checkout):
    root, original = checkout
    bindings = {'src.py': (proof.digest((root/'src.py').read_bytes()), True)}
    (root/'src.py').write_bytes(b'unauthorized = True\n')
    commit(root)
    with pytest.raises(ValueError, match='current Default inventory source'):
        proof.inventory_hashes(bindings, historical_commit=original,
                               manifest_path='pins.json', root=root)


def approve(monkeypatch, root, head, *, mutate=None, wrong_tree=False):
    from create_people_posters import github_inventory_core
    tree = run(root, 'rev-parse', 'HEAD^{tree}')
    monkeypatch.setenv('GH_TOKEN', 'fixture-token')
    def get(session, url):
        assert url == 'https://api.github.com/repos/'+proof.SOURCE_REPOSITORY+'/git/commits/'+head
        assert session.headers['Authorization'] == 'Bearer fixture-token'
        if mutate:
            mutate()
        return dict(sha=head, tree=dict(sha='0' * 40 if wrong_tree else tree))
    monkeypatch.setattr(github_inventory_core, 'get_json', get)


def test_live_checkout_needs_no_approval_for_read_only_validation(checkout):
    root, head = checkout
    value = proof.verify_checkout(root, expected_head=head)
    assert not value['implementation_approved'] and not value['publication_authorized']


def test_independent_approved_commit_positive(checkout, monkeypatch):
    root, head = checkout
    approve(monkeypatch, root, head)
    value = proof.verify_checkout(root, approved_commit=head, require_approval=True)
    assert value['head'] == head and value['implementation_approved']
    assert not value['publication_authorized']


@pytest.mark.parametrize('approved', [None, '', '0' * 40])
def test_missing_or_stale_approval(checkout, approved):
    root, _ = checkout
    with pytest.raises(ValueError, match='approved'):
        proof.verify_checkout(root, approved_commit=approved, require_approval=True)


def test_repository_identity_mismatch(checkout, monkeypatch):
    root, head = checkout
    approve(monkeypatch, root, head, wrong_tree=True)
    with pytest.raises(ValueError, match='expected repository'):
        proof.verify_checkout(root, approved_commit=head, require_approval=True)


def test_missing_authenticated_access(checkout, monkeypatch):
    root, head = checkout
    monkeypatch.delenv('GH_TOKEN', raising=False)
    monkeypatch.delenv('GITHUB_TOKEN', raising=False)
    with pytest.raises(ValueError, match='Authenticated GitHub'):
        proof.verify_checkout(root, approved_commit=head, require_approval=True)


@pytest.mark.parametrize('attack', ['dirty', 'index', 'ignored'])
def test_live_modifications_fail_closed(checkout, attack):
    root, head = checkout
    if attack == 'dirty':
        (root / 'src.py').write_bytes(b'unauthorized = True\n')
    elif attack == 'index':
        run(root, 'update-index', '--assume-unchanged', 'src.py')
    else:
        (root / '__pycache__').mkdir()
        (root / '__pycache__' / 'shadow.pyc').write_bytes(b'shadow')
    with pytest.raises(ValueError, match='uncommitted|hidden|Ignored executable'):
        proof.verify_checkout(root, expected_head=head)


def test_closing_check_rejects_modification_during_remote_proof(checkout, monkeypatch):
    root, head = checkout
    approve(monkeypatch, root, head, mutate=lambda: (root/'src.py').write_bytes(b'modified = True\n'))
    with pytest.raises(ValueError, match='uncommitted'):
        proof.verify_checkout(root, approved_commit=head, require_approval=True)


def test_forged_clean_status_does_not_hide_changed_physical_source(checkout, monkeypatch):
    root, head = checkout
    real_git = proof.git
    (root / 'src.py').write_bytes(b'modified = True\n')
    def forged(where, *args, **kwargs):
        return b'' if args[0] == 'status' else real_git(where, *args, **kwargs)
    monkeypatch.setattr(proof, 'git', forged)
    with pytest.raises(ValueError, match='physical Default implementation'):
        proof.verify_checkout(root, expected_head=head)


def test_approved_source_cannot_change_catalog_ownership(checkout, monkeypatch):
    root, _ = checkout
    (root/'create_defaults/bulk/catalog/reservations-v1.json').write_bytes(b'{"entries": ["forged"]}\n')
    head = commit(root)
    approve(monkeypatch, root, head)
    with pytest.raises(ValueError, match='protected Default artifact or catalog'):
        proof.verify_checkout(root, approved_commit=head, require_approval=True)


def test_git_environment_cannot_redirect_source_identity(checkout, monkeypatch):
    root, head = checkout
    monkeypatch.setenv('GIT_DIR', str(root/'missing-git-directory'))
    monkeypatch.setenv('GIT_INDEX_FILE', str(root/'missing-index'))
    assert proof.verify_checkout(root, expected_head=head)['head'] == head


def test_incomplete_git_filesystem_scan_fails_closed(checkout, monkeypatch):
    root, _ = checkout
    monkeypatch.setattr(proof.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout=b'', stderr=b'warning: unreadable directory'))
    with pytest.raises(ValueError, match='Cannot verify Default source'):
        proof.git(root, 'status', '--porcelain')


def test_current_git_mode_change_is_rejected(checkout):
    root, _ = checkout
    run(root, 'update-index', '--chmod=+x', 'src.py')
    (root/'src.py').chmod((root/'src.py').stat().st_mode | 0o111)
    run(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-m', 'changed mode')
    with pytest.raises(ValueError, match='regular Git files'):
        proof.verify_checkout(root)


def test_native_code_requires_physical_bytes_without_text_normalization(checkout, monkeypatch):
    root, _ = checkout
    (root/'native.so').write_bytes(b'\x80\r\n')
    head = commit(root)
    (root/'native.so').write_bytes(b'\x80\n')
    real_git = proof.git
    def forged(where, *args, **kwargs):
        return b'' if args[0] == 'status' else real_git(where, *args, **kwargs)
    monkeypatch.setattr(proof, 'git', forged)
    with pytest.raises(ValueError, match='physical Default implementation'):
        proof.verify_checkout(root, expected_head=head)


@pytest.mark.parametrize('name', ['../src.py', '/src.py', 'a/../src.py', 'C:/src.py', 'a\\src.py'])
def test_source_path_substitutions_reject(name):
    with pytest.raises(ValueError, match='Unsafe'):
        proof.source_path(name)
