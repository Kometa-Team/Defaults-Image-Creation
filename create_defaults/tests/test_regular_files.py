"""The production guard must inspect paths afresh, including their parents."""

import pytest

from create_defaults.regular_files import regular


def test_regular_file_is_checked_on_every_call(tmp_path):
    path = tmp_path / 'source.py'
    path.write_text('source')
    assert regular(tmp_path, path.name) == path
    path.unlink()
    path.mkdir()
    with pytest.raises(ValueError, match='regular file'):
        regular(tmp_path, path.name)


@pytest.mark.parametrize('link_parent', [False, True])
def test_rejects_symlink_substitution(tmp_path, link_parent):
    target = tmp_path / 'target'
    target.mkdir()
    (target / 'source.py').write_text('source')
    link = tmp_path / 'link'
    try:
        link.symlink_to(target if link_parent else target / 'source.py',
                        target_is_directory=link_parent)
    except OSError as error:
        pytest.skip('Symlinks unavailable: ' + str(error))
    name = 'link/source.py' if link_parent else 'link'
    with pytest.raises(ValueError, match='links or reparse'):
        regular(tmp_path, name)


def test_rejects_path_outside_root(tmp_path):
    other = tmp_path.parent / (tmp_path.name + '-outside')
    other.write_text('source')
    with pytest.raises(ValueError, match='escaped root'):
        regular(tmp_path, str(other))
