"""Single local rendering process. No publication, model download or cleanup."""
import json
import os
from pathlib import Path
import sys
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poster_server.adapters import render
from create_defaults.bulk.common import sha256


def main():
    import psutil
    from create_defaults.bulk.workers import WorkerLimits
    maximum = WorkerLimits().worker_memory_bytes
    def budget():
        current = psutil.Process()
        while True:
            if current.memory_info().rss > maximum:
                os._exit(70)
            time.sleep(.1)
    threading.Thread(target=budget,daemon=True).start()
    directory = Path(sys.argv[1]).resolve()
    request = json.loads((directory/'request.json').read_text())
    source = directory/'source'
    if sha256(source) != request['source_hash']:
        raise ValueError('Source changed before processing')
    result = render(request, source, directory)
    if sha256(source) != request['source_hash']:
        raise ValueError('Source changed during processing')
    (directory/'result.json').write_text(json.dumps(result), encoding='utf8')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Raw exceptions may contain private paths. The web parent exposes a
        # fixed diagnostic and retains the exact submitted source for correction.
        print('Source, lettering, resources or template validation failed.', file=sys.stderr)
        raise SystemExit(1)
