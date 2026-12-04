"""Regular-file checks shared by Default poster operations."""

from functools import lru_cache
import os
from pathlib import Path
import stat


@lru_cache(maxsize=256)
def _regular_plan(root, name):
    # Cache path arithmetic only; inspect the filesystem on every call.
    path = Path(root) / name
    return path, (path, *path.parents)


def regular(root, name):
    root = Path(root).absolute()
    path, parts = _regular_plan(str(root), os.fspath(name))
    for part in parts:
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Storage transition rejects links or reparse points: ' + name)
        if part == path and not stat.S_ISREG(info.st_mode):
            raise ValueError('Storage transition requires a regular file: ' + name)
        if part == root:
            return path
    raise ValueError('Storage transition path escaped root')
