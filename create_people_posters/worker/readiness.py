"""Verify worker readiness without acquiring a lease or disclosing credentials."""

import argparse
import json
from pathlib import Path
import ssl
import sys

sys.path[:0] = ["/opt/kometa", "/opt/kometa/create_people_posters"]
from create_people_posters.remote_worker import Client, PublicTLS, credential_file  # noqa: E402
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
    args, _ = parser.parse_known_args(worker_arguments())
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
