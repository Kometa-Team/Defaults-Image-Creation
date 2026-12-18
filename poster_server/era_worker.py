"""Render a related calendar group in the bounded Studio worker."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from poster_server import worker
from poster_server.era_groups import render

if __name__ == '__main__':
    # Keep the existing worker entry point and its retained template fingerprints.
    if '--full' in sys.argv[2:]:
        from functools import partial
        worker.render = partial(render, full=True)
    else:
        worker.render = render
    worker.main()
