import sys
from types import SimpleNamespace

import pytest

from create_people_posters.worker_lease_gate import lease_gate


@pytest.fixture
def locks(monkeypatch):
    calls = []
    module = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, LOCK_UN=4)
    module.flock = lambda fd, operation: calls.append(operation)
    monkeypatch.setitem(sys.modules, "fcntl", module)
    return calls


def test_gate_releases_lock_after_attempt(tmp_path, locks):
    with lease_gate(tmp_path) as may_poll:
        assert may_poll
        assert locks == [3]
    assert locks == [3, 4]


def test_drain_marker_blocks_new_lease(tmp_path, locks):
    (tmp_path / "drain").touch()
    with lease_gate(tmp_path) as may_poll:
        assert not may_poll
    assert locks == [3, 4]


def test_lock_is_released_on_failure(tmp_path, locks):
    with pytest.raises(RuntimeError):
        with lease_gate(tmp_path):
            raise RuntimeError("attempt failed")
    assert locks == [3, 4]


def test_busy_update_blocks_polling(tmp_path, monkeypatch):
    def busy(fd, operation):
        raise BlockingIOError()

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=1, LOCK_NB=2, LOCK_UN=4, flock=busy))
    with lease_gate(tmp_path) as may_poll:
        assert not may_poll
