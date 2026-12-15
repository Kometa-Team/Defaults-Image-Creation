"""Standalone publisher for the fenced Logscan People publication API."""

import argparse
import math
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

from logscan_publication_artifacts import ArtifactError, verify_approved_pair
from publisher_github import (
    GIT,
    MERGE_TIME,
    REPOS,
    create_target,
    inspect_pending,
    matches,
    reconcile_target,
    snapshot,
)
from publisher_http import PublisherError, Transport, log_failure

KINDS = tuple(REPOS)
HEX = re.compile(r"[0-9a-f]{64}\Z")
IDENT = re.compile(r"[0-9a-f]{32}\Z")
LEASE_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
SOURCE_FIELDS = ("manifest_sha256", "original_source_sha256", "selected_source_sha256")
MERGE_FIELDS = (
    "merge_commit",
    "merged_at",
    "default_branch",
    "default_commit",
    "sha256",
)
RECEIPT_FIELDS = {"repository", "path", "pr", "state", *MERGE_FIELDS}
API = "/api/people-publisher"


def live_expiry(value):
    return (
        type(value) in (float, int)
        and time.time() < value < time.time() + 600
        and math.isfinite(value)
    )


def validate_receipt(target, path):
    old, state = target["receipt"], target["state"]
    if state == "pending" and old is None:
        return
    if (
        state == "pending"
        or not isinstance(old, dict)
        or set(old) not in (RECEIPT_FIELDS, RECEIPT_FIELDS | {"batch_id"})
        or ("batch_id" in old and not matches(IDENT, old["batch_id"]))
        or old["repository"] != target["repository"]
        or old["path"] != path
        or type(old["pr"]) is not int
        or old["pr"] < 1
        or old["state"] != state
    ):
        raise PublisherError("invalid_existing_receipt")
    if state == "merged_verified":
        if (
            old["default_branch"] != "main"
            or old["sha256"] != target["sha256"]
            or not matches(GIT, old["merge_commit"])
            or not matches(GIT, old["default_commit"])
            or not matches(MERGE_TIME, old["merged_at"])
        ):
            raise PublisherError("invalid_existing_receipt")
    elif any(old[field] is not None for field in MERGE_FIELDS):
        raise PublisherError("invalid_existing_receipt")


def validate_lease(item):
    if (
        not isinstance(item, dict)
        or not matches(IDENT, item.get("id"))
        or not matches(IDENT, item.get("job_id"))
        or type(item.get("tmdb_id")) is not int
        or item["tmdb_id"] <= 0
    ):
        raise PublisherError("invalid_publication_identity")
    if (
        not matches(HEX, item.get("revision"))
        or not matches(LEASE_TOKEN, item.get("lease"))
        or item.get("status") != "publishing"
    ):
        raise PublisherError("invalid_publication_binding")
    if not live_expiry(item.get("expires")):
        raise PublisherError("publication_lease_lost", defer=True)

    # The pinned API attests that Logscan checked the immutable inputs to the
    # revision and source hashes. Check every binding exposed by that API.
    binding, targets = item.get("binding"), item.get("targets")
    if (
        not isinstance(binding, dict)
        or set(binding) != {*SOURCE_FIELDS, "output_sha256"}
        or any(not matches(HEX, binding[key]) for key in SOURCE_FIELDS)
    ):
        raise PublisherError("invalid_source_binding")
    if (
        not isinstance(targets, dict)
        or set(targets) != set(KINDS)
        or not isinstance(binding["output_sha256"], dict)
        or set(binding["output_sha256"]) != set(KINDS)
    ):
        raise PublisherError("invalid_publication_targets")
    name = item.get("name")
    if (
        not isinstance(name, str)
        or not name
        or any(unicodedata.category(c) in {"Cc", "Cs"} for c in name)
    ):
        raise PublisherError("invalid_person_name")
    safe = re.sub(r'[\\/:*?"<>|]+', "_", unicodedata.normalize("NFC", name))
    if not safe.strip() or safe.startswith(".") or len(safe.encode("utf-8")) > 251:
        raise PublisherError("invalid_person_name")

    paths = {}
    for kind, extension in (("original", ".jpg"), ("transparent", ".png")):
        target = targets[kind]
        if (
            not isinstance(target, dict)
            or target.get("repository") != REPOS[kind]
            or not matches(HEX, target.get("sha256"))
            or binding["output_sha256"][kind] != target["sha256"]
            or target.get("state")
            not in ("pending", "pr_open", "pr_closed", "merged_verified")
            or "receipt" not in target
        ):
            raise PublisherError("invalid_publication_targets")
        paths[kind] = f"{safe[0].upper()}/Images/{safe}{extension}"
        validate_receipt(target, paths[kind])
    return paths


class LeaseGuard:
    def __init__(self, logscan, publication, *, api=API):
        self.logscan = logscan
        self.path = f"{api}/{publication['id']}"
        self.token = publication["lease"]
        self.stop = threading.Event()
        self.failure = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def request(self, method, suffix, payload=None, *, binary=False):
        try:
            return self.logscan.request(
                method, self.path + suffix, payload, lease=self.token, binary=binary
            )
        except PublisherError as error:
            if error.status == 409:
                if suffix == "/heartbeat" or error.reason == "lease_invalid":
                    code = "publication_lease_lost"
                else:
                    code = "publication_request_conflict"
                raise error.reclassify(code, defer=True) from None
            raise

    def heartbeat(self):
        try:
            value = self.request("POST", "/heartbeat")
            if not isinstance(value, dict) or not live_expiry(value.get("expires")):
                raise PublisherError("publication_lease_lost", defer=True)
        except PublisherError as error:
            self.failure = error
            raise

    def _run(self):
        while not self.stop.wait(45):
            try:
                self.heartbeat()
            except PublisherError:
                return

    def __enter__(self):
        self.check()
        self.thread.start()
        return self

    def check(self):
        if self.failure:
            raise self.failure
        self.heartbeat()
        if self.failure:
            raise self.failure

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=35)


def work_publication(gh, guard, publication, paths):
    targets = publication["targets"]
    data = {
        kind: guard.request("GET", "/artifacts/" + kind, binary=True) for kind in KINDS
    }
    try:
        verify_approved_pair(
            data["original"],
            data["transparent"],
            targets["original"]["sha256"],
            targets["transparent"]["sha256"],
        )
    except ArtifactError:
        raise PublisherError("artifact_integrity_failed") from None

    current = {kind: snapshot(gh, REPOS[kind]) for kind in KINDS}

    def check():
        guard.check()
        for state in current.values():
            state.check(gh)

    changed = {}
    for kind in KINDS:
        target = targets[kind]
        if target["state"] in {"pr_open", "merged_verified"}:
            observed = reconcile_target(
                gh,
                current[kind],
                target,
                kind,
                paths[kind],
                publication["id"],
                data[kind],
            )
            if target["state"] == "pr_open":
                changed[kind] = observed

    if not any(item["state"] == "pr_closed" for item in changed.values()):
        plans = {
            kind: inspect_pending(
                gh,
                current[kind],
                publication["id"],
                targets[kind],
                kind,
                paths[kind],
                data[kind],
            )
            for kind in KINDS
            if targets[kind]["state"] in {"pending", "pr_closed"}
        }
        recovered = {
            kind: plan[2]
            for kind, plan in plans.items()
            if plan[2] is not None and plan[2]["state"] != "pr_open"
        }
        changed.update(recovered)
        # Persist recovered terminal observations and each new PR before
        # attempting a write for the other target.
        if plans and not recovered:
            kind = next(iter(plans))
            changed[kind] = create_target(
                gh, check, current[kind], plans[kind], paths[kind], data[kind]
            )

    if not changed:
        raise PublisherError("invalid_publication_state")
    check()
    guard.request("POST", "/receipts", {"targets": changed})


def process_once(logscan, gh):
    response = logscan.request("POST", API + "/lease")
    if not isinstance(response, dict) or "publication" not in response:
        raise PublisherError("invalid_lease_response")
    publication = response["publication"]
    if publication is None:
        if response.get("attention") == "approval_integrity_failed":
            raise PublisherError("approval_integrity_failed")
        return False
    try:
        paths = validate_lease(publication)
        with LeaseGuard(logscan, publication) as guard:
            work_publication(gh, guard, publication, paths)
        return True
    except (PublisherError, KeyError, TypeError, ValueError, AttributeError) as error:
        failure = (
            error
            if isinstance(error, PublisherError)
            else PublisherError("publisher_validation_failed")
        )
        # A timed-out write may have succeeded, and a stale lease cannot report
        # results. Let Logscan reissue the lease so the new holder can observe it.
        if (
            not failure.defer
            and isinstance(publication, dict)
            and matches(IDENT, publication.get("id"))
            and matches(LEASE_TOKEN, publication.get("lease"))
        ):
            try:
                logscan.request(
                    "POST",
                    f"{API}/{publication['id']}/failure",
                    {"code": failure.code},
                    publication["lease"],
                )
            except PublisherError as reporting_error:
                log_failure(reporting_error)
        raise failure from None


def read_secret(path):
    try:
        with Path(path).open(encoding="utf-8") as handle:
            raw = handle.read(515)
    except (OSError, ValueError):
        raise PublisherError("credential_file_unavailable") from None
    value = raw.strip()
    if len(raw) > 514 or not 32 <= len(value) <= 512:
        raise PublisherError("invalid_credential")
    return value


def main():
    from publisher_batches import MAX_BYTES, MAX_FILES, process_batch

    parser = argparse.ArgumentParser(
        description="Publish approved Logscan People artwork via GitHub draft PRs"
    )
    parser.add_argument("--logscan-origin", required=True)
    parser.add_argument("--logscan-token-file", required=True)
    parser.add_argument("--github-token-file", required=True)
    parser.add_argument("--poll-seconds", type=int, default=60)
    parser.add_argument("--max-batch-files", type=int, default=MAX_FILES)
    parser.add_argument("--max-batch-bytes", type=int, default=MAX_BYTES)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--expected-batch",
        help="Process only if the next lease is this exact batch (requires --once)",
    )
    args = parser.parse_args()
    if args.expected_batch is not None and (
        not args.once or not matches(IDENT, args.expected_batch)
    ):
        parser.error(
            "--expected-batch requires --once and an exact 32-character batch ID"
        )
    if not 10 <= args.poll_seconds <= 3600:
        parser.error("poll-seconds must be between 10 and 3600")
    if (
        not 1 <= args.max_batch_files <= MAX_FILES
        or not 1 <= args.max_batch_bytes <= MAX_BYTES
    ):
        parser.error(
            f"batch limits must be 1 to {MAX_FILES} files and 1 to {MAX_BYTES} bytes"
        )
    try:
        logscan = Transport(args.logscan_origin, read_secret(args.logscan_token_file))
        github = Transport(
            "https://api.github.com", read_secret(args.github_token_file), github=True
        )
    except PublisherError as error:
        log_failure(error)
        return 2
    while True:
        try:
            worked = process_batch(
                logscan,
                github,
                args.max_batch_files,
                args.max_batch_bytes,
                expected_batch=args.expected_batch,
            )
            if worked or (
                args.expected_batch is None and process_once(logscan, github)
            ):
                print("publication_checked", flush=True)
        except PublisherError as error:
            log_failure(error)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
