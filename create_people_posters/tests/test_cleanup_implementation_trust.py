"""The cleanup revision is supplied independently and checked against GitHub."""
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from create_people_posters import people_retention_remote as remote
from create_people_posters.people_retention_state import RetentionBlocked

HEAD = 'a' * 40
TREE = 'b' * 40
ROOT = Path(remote.__file__).resolve().parents[1]


def check(*, approved=HEAD, api=None, dirty=b'', index=b'H source.py\0', ignored=b'', heads=None):
    client = object.__new__(remote.ReadOnlyGitHub)
    def get(repo, route):
        assert repo == remote.SOURCE_REPO
        assert route == '/git/commits/' + HEAD
        return api if api is not None else {'sha': HEAD, 'tree': {'sha': TREE}}
    client.get = get
    revisions = iter(heads or [HEAD, HEAD])

    def git(args, **kwargs):
        assert args[:2] == ['git', '--no-replace-objects']
        args = [args[0], *args[2:]]
        if args[1:3] == ['rev-parse', 'HEAD']:
            return (next(revisions) + '\n').encode()
        if args[1:3] == ['rev-parse', 'HEAD^{tree}']:
            return (TREE + '\n').encode()
        if args[1:3] == ['ls-files', '-v']:
            return index
        if args[1:2] == ['status']:
            return dirty
        if args[1:3] == ['ls-files', '--others']:
            return ignored
        raise AssertionError(args)

    with patch.object(remote.subprocess, 'check_output', side_effect=git):
        return client.validate_implementation(approved, ROOT)


def test_exact_independently_approved_commit_and_tree():
    assert check()['head'] == HEAD


@pytest.mark.parametrize('kwargs', [
    {'approved': None},
    {'approved': 'c' * 40},
    {'api': {'sha': 'c' * 40, 'tree': {'sha': TREE}}},
    {'api': {'sha': HEAD, 'tree': {'sha': 'c' * 40}}},
    {'dirty': b' M create_people_posters/people_verified_cleanup.py\n'},
    {'index': b'h source.py\0'},
    {'index': b'S source.py\0'},
    {'ignored': b'create_people_posters/shadow.py\0'},
    {'ignored': b'create_people_posters/__pycache__/shadow.pyc\0'},
    {'heads': [HEAD, 'c' * 40]},
])
def test_missing_stale_or_tampered_implementation_fails_closed(kwargs):
    with pytest.raises(RetentionBlocked):
        check(**kwargs)


def test_github_unavailable_fails_closed():
    client = object.__new__(remote.ReadOnlyGitHub)
    with patch.object(remote.subprocess, 'check_output', side_effect=[(HEAD+'\n').encode(), (TREE+'\n').encode()]):
        with patch.object(client, 'get', side_effect=RetentionBlocked('unavailable')):
            with pytest.raises(RetentionBlocked):
                client.validate_implementation(HEAD, ROOT)


def test_apply_without_independent_approval_never_builds_deletion_plan(tmp_path):
    from create_people_posters import people_verified_cleanup as cleanup

    client = object.__new__(remote.ReadOnlyGitHub)
    with patch.object(cleanup, 'build_jobs_plan') as planner:
        with pytest.raises(RetentionBlocked):
            cleanup.apply_plan(tmp_path, None, client, {}, None)
        planner.assert_not_called()


@pytest.mark.parametrize('marker,approved', [
    ({'unattended_reviewed': True, 'head': HEAD}, None),
    ({'unattended_reviewed': True, 'head': HEAD}, 'c' * 40),
    ({'unattended_reviewed': False, 'head': HEAD}, HEAD),
    ({'unattended_reviewed': 'true', 'head': HEAD}, HEAD),
])
def test_unattended_rejects_missing_stale_or_unreviewed_approval(tmp_path, marker, approved):
    from create_people_posters import people_verified_cleanup as cleanup
    with patch.object(cleanup, 'read_json', return_value=marker), patch.object(cleanup, 'build_jobs_plan') as planner:
        with pytest.raises(RetentionBlocked):
            cleanup.apply_unattended(tmp_path, object(), approved)
        planner.assert_not_called()


def test_unattended_passes_independent_approval_to_existing_apply(tmp_path):
    from create_people_posters import people_verified_cleanup as cleanup
    marker = {'unattended_reviewed': True, 'head': HEAD}
    plan = {'plan_digest': 'reviewed'}
    client = object()
    with patch.object(cleanup, 'read_json', return_value=marker), patch.object(cleanup, 'build_jobs_plan', return_value=(plan, {})), patch.object(cleanup, 'apply_plan', return_value={'completed': True}) as apply:
        assert cleanup.apply_unattended(tmp_path, client, HEAD)['completed'] is True
        apply.assert_called_once_with(tmp_path.resolve(), None, client, plan, HEAD)


def test_real_git_authorization_reaches_safe_empty_apply_and_rejects_dirty_source(tmp_path):
    from create_people_posters import people_verified_cleanup as cleanup

    source = tmp_path / 'checkout'
    source.mkdir()
    code = source / 'create_people_posters' / 'people_retention_remote.py'
    code.parent.mkdir()
    code.write_text('# isolated implementation fixture\n', encoding='utf8')
    (source / '.gitignore').write_text('*.pyc\n', encoding='utf8')
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=source, stderr=subprocess.DEVNULL).decode().strip()
    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')
    head, tree = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}')
    config = tmp_path / 'config'
    (config / 'state').mkdir(parents=True)
    client = object.__new__(remote.ReadOnlyGitHub)
    client.get = lambda repo, route: {'sha': head, 'tree': {'sha': tree}}
    plan = {'plan_digest': 'empty', 'eligible': [], 'skipped': []}
    with patch.object(remote, '__file__', str(code)), patch.object(cleanup, 'build_jobs_plan', return_value=(plan, {})):
        result = cleanup.apply_plan(config, None, client, plan, head, source_root=source)
        assert result['completed'] is True and result['deleted'] == []
        cache = code.parent / '__pycache__'
        cache.mkdir()
        ignored = cache / 'shadow.pyc'
        ignored.write_bytes(b'not trusted')
        with pytest.raises(RetentionBlocked, match='Ignored Python code'):
            cleanup.apply_plan(config, None, client, plan, head, source_root=source)
        ignored.unlink()
        code.write_text('# changed after approval\n', encoding='utf8')
        with pytest.raises(RetentionBlocked, match='uncommitted'):
            cleanup.apply_plan(config, None, client, plan, head, source_root=source)
