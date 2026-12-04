"""Ordinary commits must not be treated as historical receipt members."""

import subprocess
from unittest.mock import patch

import pytest

from ci.phase6_playlist_maintenance import source_adapter


def test_unrelated_committed_file_does_not_change_historical_proof():
    adapter = source_adapter()
    changed = subprocess.check_output(
        ['git', 'diff', '--name-only', adapter.PEOPLE_HEAD, 'HEAD'],
        cwd=adapter.ROOT, text=True,
    ).splitlines()
    assert 'create_people_posters/people_retention_remote.py' in changed
    assert 'create_people_posters/people_retention_remote.py' not in adapter.scope_members()
    adapter.verify()


def test_protected_physical_bytes_still_fail_closed():
    adapter = source_adapter()
    member = next(iter(adapter.BSG_MEMBERS))
    regular = adapter.regular

    class TamperedFile:
        def read_bytes(self):
            return b'tampered protected bytes'

    def physical(root, name):
        return TamperedFile() if name == member else regular(root, name)

    with patch.object(adapter, 'regular', side_effect=physical):
        with pytest.raises(ValueError, match='Changed physical BSG successor'):
            adapter.verify()


def test_moving_head_during_proof_is_rejected():
    adapter = source_adapter()
    head = adapter._head(adapter.ROOT)
    with patch.object(adapter, '_head', side_effect=[head, 'f' * 40]):
        with pytest.raises(ValueError, match='HEAD moved'):
            adapter.verify()


def test_protected_git_mode_change_still_fails_closed():
    adapter = source_adapter()
    git = adapter.git

    def changed_mode(*args, **kwargs):
        result = git(*args, **kwargs)
        if args[:2] == ('diff', '--raw') and '--' in args:
            assert b' 100644 ' in result
            return result.replace(b' 100644 ', b' 100755 ', 1)
        return result

    with patch.object(adapter, 'git', side_effect=changed_mode):
        with pytest.raises(ValueError, match='Unapproved combined successor'):
            adapter.verify()
