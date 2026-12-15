"""Verify worker readiness without acquiring a lease or disclosing credentials."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import sys

sys.path[:0] = ["/opt/kometa", "/opt/kometa/create_people_posters"]
from create_people_posters.remote_worker import (  # noqa: E402
    Client, MAX_SCRATCH, PublicTLS, credential_file, memory_preflight,
)
from create_people_posters.people_workspaces import reject_links  # noqa: E402
from create_people_posters.remote_worker_pipeline import verify_cache  # noqa: E402


def worker_arguments():
    candidates = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            values = [item.decode("utf-8") for item in path.read_bytes().split(b"\0") if item]
        except (OSError, UnicodeError):
            continue
        if any(item.endswith("/remote_worker.py") for item in values):
            candidates.append(values)
    if len(candidates) != 1:
        raise ValueError("Expected exactly one running worker process")
    return candidates[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--tmdb-key-file", type=Path)
    args, _ = parser.parse_known_args(worker_arguments())
    memory_preflight()
    scratch = args.scratch.absolute()
    reject_links(scratch)
    if not scratch.is_dir() or not os.access(scratch, os.W_OK | os.X_OK) or shutil.disk_usage(scratch).free < MAX_SCRATCH:
        raise ValueError("Scratch is unavailable")
    total = 0
    for item in scratch.iterdir():
        reject_links(item)
        if item.is_dir() and re.fullmatch(r"[0-9a-f]{32}-[123]-[0-9a-f]{8}", item.name):
            for path in item.rglob("*"):
                reject_links(path)
                if path.is_file():
                    total += path.stat().st_size
    if total >= MAX_SCRATCH:
        raise ValueError("Scratch budget reached")
    if args.tmdb_key_file:
        path = args.tmdb_key_file.absolute()
        reject_links(path)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512 or info.st_mode & 0o077:
            raise ValueError("TMDb credential is unavailable")
        path.read_text(encoding="ascii")
    verify_cache(args.cache)
    token = credential_file(args.credential_file)
    client = Client(args.origin, token)
    connection = PublicTLS(client.host, timeout=20, context=ssl.create_default_context())
    try:
        # This endpoint authenticates before checking the lease. A deliberately
        # impossible lease is read-only and cannot claim or alter a job.
        connection.request(
            "GET",
            "/api/people-worker/jobs/00000000000000000000000000000000/candidates",
            headers={"Authorization": "Bearer " + token, "X-People-Lease": "", "Connection": "close"},
        )
        response = connection.getresponse()
        data = response.read(65537)
        if len(data) > 65536 or response.status != 403 or json.loads(data).get("error") != "The worker does not own this processing attempt.":
            raise ValueError("Logscan did not confirm an eligible worker credential")
    finally:
        connection.close()
    print("Worker credential, model cache and Logscan connectivity verified.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never print token-bearing exceptions, response bodies or private paths.
        print("Worker readiness failed; check credential, model cache and Logscan connectivity.", file=sys.stderr)
        sys.exit(1)
