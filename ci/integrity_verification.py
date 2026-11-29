"""Invocation-local evidence; metadata never authorizes unread physical state."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
from pathlib import Path
from threading import get_ident

from ci.people_storage_maintenance import regular
from ci.people_collection_maintenance import _head

ROOT = Path(__file__).resolve().parents[1]
_ACTIVE = ContextVar('integrity_qualification', default=None)


def _sha(raw, text_lf=True):
    return hashlib.sha256(raw.replace(b'\r\n', b'\n') if text_lf else raw).hexdigest()


def _authenticate(root, scope):
    # The existing independent owner checks this module before it is loaded.
    # Bootstrap reads Git/receipt evidence directly; it never calls this core.
    from ci.phase6_playlist_maintenance import integrity_evidence
    return integrity_evidence(root, scope)


class _Witness:
    __slots__ = ('root', 'scope', 'head', 'manifest', 'rows', 'predecessors', 'thread', 'alive')

    def __init__(self, root, scope, evidence):
        values = (root, scope, *evidence, get_ident(), True)
        for name, value in zip(self.__slots__, values):
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError('Integrity evidence is immutable')

    def _read(self, name):
        row = next((row for row in self.rows if row[0] == name), None)
        if row is None:
            raise ValueError('Integrity scope widening: '+str(name))
        path = regular(self.root, name)
        before = path.lstat()
        raw = path.read_bytes()
        after = regular(self.root, name).lstat()
        if (before.st_mode & 0o111 or after.st_mode & 0o111
                or (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
                or _sha(raw, row[2]) != row[1]):
            raise ValueError('Changed integrity input: '+name)
        return raw

    def _live(self):
        if (not self.alive or self.thread != get_ident() or _ACTIVE.get() is not self
                or _head(self.root) != self.head):
            raise ValueError('Expired, foreign or moved integrity owner')
        from ci.phase6_playlist_maintenance import CORE_RECEIPT, OWNER
        self._read(CORE_RECEIPT)
        self._read(OWNER)
        if _head(self.root) != self.head:
            raise ValueError('Changed integrity HEAD')

    def expected_hashes(self, paths):
        """Return metadata only. Call check_many() before accepting file state."""
        self._live()
        paths = tuple(paths)
        expected = {name: digest for name, digest, _ in self.rows}
        if len(paths) != len(set(paths)) or not set(paths) <= expected.keys():
            raise ValueError('Integrity scope widening or duplicate path')
        return {name: expected[name] for name in paths}

    def check_many(self, paths):
        self.expected_hashes(paths := tuple(paths))
        current = {name: self._read(name) for name in paths}
        self._live()
        return current

    def project(self, name, current, *, historical='baseline'):
        physical = self.check_many((name,))[name]
        if historical != 'baseline' or _sha(current) != _sha(physical):
            raise ValueError('Forged integrity historical input or view')
        before = dict(self.predecessors).get(name)
        if before is None:
            raise ValueError('No integrity predecessor: '+name)
        return before


@contextmanager
def qualify(root=ROOT, scope='core'):
    root = Path(root).absolute()
    if root != ROOT.absolute():
        raise ValueError('Foreign integrity checkout')
    active = _ACTIVE.get()
    if active is not None:
        active._live()
        if active.root != root or active.scope != scope:
            raise ValueError('Integrity scope widening')
        yield active
        return
    evidence = _authenticate(root, scope)
    owner = _Witness(root, scope, evidence)
    token = _ACTIVE.set(owner)
    try:
        owner.check_many(name for name, _, _ in owner.rows)
        try:
            yield owner
        finally:
            # Closing is mandatory even when the caller raises an exception.
            owner.check_many(name for name, _, _ in owner.rows)
    finally:
        object.__setattr__(owner, 'alive', False)
        _ACTIVE.reset(token)
