"""Coordinate a future host-side drain with lease acquisition on Linux."""

from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def lease_gate(control_dir):
    """Hold the deployment lock across polling and the entire leased attempt.

    An updater must create ``drain`` before waiting for the exclusive lock and
    keep the lock while it changes the deployment. A surviving drain marker
    deliberately prevents polling after an interrupted update.
    """
    if control_dir is None:
        yield True
        return

    import fcntl  # Linux worker image; legacy Windows invocations can omit it.

    directory = Path(control_dir)
    directory.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(directory / "lease.lock", flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield not (directory / "drain").exists()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
