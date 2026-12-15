"""Publish a sealed Logscan repository batch as one additive GitHub draft PR."""

import base64
import hashlib
import re

from logscan_github_publisher import (
    HEX,
    IDENT,
    KINDS,
    LEASE_TOKEN,
    LeaseGuard,
    live_expiry,
    validate_lease,
)
from logscan_publication_artifacts import ArtifactError, verify_approved_pair
from publisher_github import (
    GIT,
    MERGE_TIME,
    REPOS,
    check_destination,
    check_file_set,
    create_branch,
    find_branch_head,
    find_pr,
    get,
    git_blob,
    github_path,
    inventory,
    matches,
    name_key,
    read_blob,
    receipt,
    ref_commit,
    snapshot,
    verify_files_branch,
    verify_pr,
)
from publisher_http import MAX_IMAGE_BYTES, PublisherError, log_failure

API = "/api/people-publisher/batches"
MAX_FILES = 100
MAX_BYTES = 1_500_000_000


def validate_batch(batch):
    if (
        not isinstance(batch, dict)
        or not matches(IDENT, batch.get("id"))
        or not matches(LEASE_TOKEN, batch.get("lease"))
        or type(batch.get("sealed")) is not bool
        or batch.get("kind") not in KINDS
        or batch.get("repository") != REPOS[batch["kind"]]
        or not isinstance(batch.get("members"), list)
        or not 1 <= len(batch["members"]) <= MAX_FILES
        or not isinstance(batch.get("related"), dict)
    ):
        raise PublisherError("invalid_publication_batch")
    if not live_expiry(batch.get("expires")):
        raise PublisherError("publication_lease_lost", defer=True)
    limits = batch.get("limits")
    if (
        not isinstance(limits, dict)
        or set(limits) != {"files", "bytes"}
        or type(limits["files"]) is not int
        or not 1 <= limits["files"] <= MAX_FILES
        or type(limits["bytes"]) is not int
        or not 1 <= limits["bytes"] <= MAX_BYTES
    ):
        raise PublisherError("invalid_publication_batch_limits")
    seen, names = set(), set()
    for item in batch["members"]:
        person = item["person"]
        kind = batch["kind"]
        pub = item["publication"]
        if (
            not matches(IDENT, pub)
            or pub in seen
            or item["batch"] != batch["id"]
            or person["id"] != pub
            or item["kind"] != kind
            or not matches(HEX, item["sha256"])
            or type(item["bytes"]) is not int
            or not 1 <= item["bytes"] <= MAX_IMAGE_BYTES
            or type(item["blocked"]) is not bool
            or (batch["sealed"] and not matches(GIT, item["blob"]))
        ):
            raise PublisherError("invalid_batch_member")
        seen.add(pub)
        if not person.get("invalid"):
            paths = validate_lease(
                {
                    **person,
                    "lease": batch["lease"],
                    "expires": batch["expires"],
                    "status": "publishing",
                }
            )
            if (
                paths[kind] != item["path"]
                or person["targets"][kind]["sha256"] != item["sha256"]
                or person["sizes"][kind] != item["bytes"]
            ):
                raise PublisherError("invalid_batch_member")
            item["paths"] = paths
            key = name_key(paths[kind].rsplit("/", 1)[1].rsplit(".", 1)[0])
            if key in names:
                raise PublisherError("canonical_name_collision")
            names.add(key)


def merge_evidence(gh, current, pr):
    merge, merged_at = pr["merge_commit_sha"], pr["merged_at"]
    if (
        pr["state"] != "closed"
        or pr["merged"] is not True
        or not matches(GIT, merge)
        or not matches(MERGE_TIME, merged_at)
    ):
        raise PublisherError("invalid_merge_evidence")
    if merge != current.commit:
        history = get(gh, current.repo, f"/compare/{merge}...{current.commit}")
        if history["status"] != "ahead" or history["merge_base_commit"]["sha"] != merge:
            raise PublisherError("merge_not_in_default_branch")
    return merge, merged_at


def verified_default(gh, current, entries, path, sha256):
    check_destination(entries, path, present=True)
    blob = entries.get(path)
    if not blob or blob[0] != "100644":
        raise PublisherError("published_file_missing")
    if hashlib.sha256(read_blob(gh, current.repo, blob[1])).hexdigest() != sha256:
        raise PublisherError("published_file_conflict")


def verify_previous(
    gh, current, related, person, kind, previous, cache, *, must_merge=False
):
    batch_id = previous.get("batch_id")
    pub = person["id"]
    number = previous["pr"]
    key = (kind, number)
    if key not in cache:
        pr = get(gh, current.repo, "/pulls/" + str(number))
        branch = pr["head"]["ref"]
        if batch_id:
            if branch != f"logscan/batches/{batch_id}/{kind}":
                raise PublisherError("pull_request_identity_changed")
            scope = related[batch_id]
            if (
                not isinstance(scope, dict)
                or not 1 <= len(scope) <= MAX_FILES
                or previous["path"] not in scope
                or not all(matches(GIT, blob) for blob in scope.values())
            ):
                raise PublisherError("invalid_related_batch")
            if pr["changed_files"] != len(scope):
                raise PublisherError("pull_request_content_changed")
            check_file_set(
                get(gh, current.repo, f"/pulls/{number}/files?per_page=100"),
                scope,
                "pull_request_content_changed",
            )
        elif not re.fullmatch(rf"logscan/{pub}/{kind}(?:-r[1-9][0-9]*)?", branch):
            raise PublisherError("pull_request_identity_changed")
        verify_pr(pr, current.repo, branch, number)
        if pr["merged"] is True:
            merge_evidence(gh, current, pr)
        cache[key] = pr
    pr = cache[key]
    if previous["state"] == "pr_closed" and (
        pr["state"] != "closed"
        or pr["merged"] is not False
        or pr["merged_at"] is not None
    ):
        raise PublisherError("closed_pull_request_changed")
    if must_merge or pr["merged"] is True:
        if pr["merged"] is not True or (
            must_merge
            and (pr["merge_commit_sha"], pr["merged_at"])
            != (previous["merge_commit"], previous["merged_at"])
        ):
            raise PublisherError("previously_verified_target_changed")
        verified_default(
            gh,
            current,
            inventory(gh, current.repo, current.tree),
            previous["path"],
            person["targets"][kind]["sha256"],
        )
        return True
    return False


def preflight(gh, guard, batch, current, files, size):
    kind = batch["kind"]
    blobs, excluded, cache = {}, {}, {}
    for item in batch["members"]:
        pub = item["publication"]
        person = item["person"]
        try:
            if person.get("invalid"):
                raise PublisherError("approval_integrity_failed")
            if item["bytes"] > size:
                raise PublisherError("publisher_batch_limit")
            for target in KINDS:
                state = current[target]
                previous = person["targets"][target]["receipt"]
                if previous and verify_previous(
                    gh, state, batch["related"], person, target, previous, cache
                ):
                    continue
                check_destination(
                    inventory(gh, state.repo, state.tree), item["paths"][target]
                )
            if item["blocked"]:
                # A paired operational failure does not invalidate this member.
                # An expired lease lets Logscan revisit the same batch after retry.
                raise PublisherError("paired_batch_needs_attention", defer=True)
            data = {
                target: guard.request("GET", f"/artifacts/{pub}/{target}", binary=True)
                for target in KINDS
            }
            if any(len(data[target]) != person["sizes"][target] for target in KINDS):
                raise PublisherError("artifact_integrity_failed")
            verify_approved_pair(
                data["original"],
                data["transparent"],
                person["targets"]["original"]["sha256"],
                person["targets"]["transparent"]["sha256"],
            )
            blobs[pub] = git_blob(data[kind])
        except ArtifactError:
            excluded[pub] = "artifact_integrity_failed"
        except PublisherError as error:
            if error.defer or error.code.startswith("remote_"):
                raise
            excluded[pub] = error.code
    if (
        excluded
        or len(batch["members"]) > files
        or sum(item["bytes"] for item in batch["members"]) > size
    ):
        if batch["sealed"]:
            raise PublisherError("sealed_batch_preflight_failed")
        guard.request(
            "POST", "/split", {"files": files, "bytes": size, "exclude": excluded}
        )
        return None
    if batch["sealed"]:
        if any(item["blob"] != blobs[item["publication"]] for item in batch["members"]):
            raise PublisherError("sealed_batch_blob_changed")
    else:
        guard.request("POST", "/seal", {"blobs": blobs})
        batch["sealed"] = True
        for item in batch["members"]:
            item["blob"] = blobs[item["publication"]]
    return {item["path"]: item["blob"] for item in batch["members"]}


def create_batch_pr(gh, guard, batch, current, branch, expected, head):
    kind = batch["kind"]
    state = current[kind]

    def check(*, visible=False):
        guard.check()
        guard.request("POST", "/write-check", {"visible": visible})
        for item in current.values():
            item.check(gh)

    def write(path, value):
        check(visible=path == "/git/refs")
        return gh.request("POST", github_path(state.repo, path), value)

    if not head:
        for item in batch["members"]:
            data = guard.request(
                "GET", f"/artifacts/{item['publication']}/{kind}", binary=True
            )
            if (
                len(data) != item["bytes"]
                or hashlib.sha256(data).hexdigest() != item["sha256"]
                or git_blob(data) != item["blob"]
            ):
                raise PublisherError("artifact_integrity_failed")
            blob = write(
                "/git/blobs",
                {
                    "content": base64.b64encode(data).decode("ascii"),
                    "encoding": "base64",
                },
            )
            if blob["sha"] != item["blob"]:
                raise PublisherError("github_blob_mismatch")
        tree = write(
            "/git/trees",
            {
                "base_tree": state.tree,
                "tree": [
                    {"path": path, "mode": "100644", "type": "blob", "sha": sha}
                    for path, sha in expected.items()
                ],
            },
        )
        if not matches(GIT, tree.get("sha")):
            raise PublisherError("invalid_github_tree")
        commit = write(
            "/git/commits",
            {
                "message": "Add approved People artwork batch",
                "tree": tree["sha"],
                "parents": [state.commit],
            },
        )
        if not matches(GIT, commit.get("sha")):
            raise PublisherError("invalid_github_commit")
        head = create_branch(gh, state.repo, branch, commit["sha"], write)
    verify_files_branch(gh, state, branch, head, expected)
    check(visible=True)
    if ref_commit(gh, state.repo, branch) != head:
        raise PublisherError("publisher_branch_changed", defer=True)
    try:
        pr = gh.request(
            "POST",
            github_path(state.repo, "/pulls"),
            {
                "title": f"Add approved People artwork ({len(expected)} files)",
                "head": branch,
                "base": "main",
                "draft": True,
                "body": "Logscan publication batch. Confirm its receipts and approval status in Logscan before reviewing and merging.",
            },
        )
    except PublisherError as error:
        if error.status != 422:
            raise
        pr = find_pr(gh, state.repo, branch)
        if not pr:
            raise
    verify_pr(pr, state.repo, branch)
    number = pr["number"]
    pr = get(gh, state.repo, f"/pulls/{number}")
    verify_pr(pr, state.repo, branch, number)
    if pr["head"]["sha"] != head:
        raise PublisherError("publisher_branch_changed", defer=True)
    return pr


def report_batch(gh, guard, batch, current, pr, expected, branch):
    kind = batch["kind"]
    state = current[kind]
    verify_pr(pr, state.repo, branch, batch["pr"])
    if pr["changed_files"] != len(expected):
        raise PublisherError("pull_request_content_changed")
    check_file_set(
        get(gh, state.repo, f"/pulls/{pr['number']}/files?per_page=100"),
        expected,
        "pull_request_content_changed",
    )
    merge, merged_at, default_commit = None, None, None
    if pr["state"] == "open" and pr["merged"] is False and pr["merged_at"] is None:
        observed = "pr_open"
        entries = inventory(gh, state.repo, state.tree)
        for path in expected:
            check_destination(entries, path)
        verify_files_branch(gh, state, branch, pr["head"]["sha"], expected)
    elif pr["state"] == "closed" and pr["merged"] is False and pr["merged_at"] is None:
        observed = "pr_closed"
    else:
        observed = "merged_verified"
        merge, merged_at = merge_evidence(gh, state, pr)
        default_commit = state.commit

    values, partners, issues, cache = {}, {}, {}, {}
    other = "transparent" if kind == "original" else "original"
    for item in batch["members"]:
        pub = item["publication"]
        person = item["person"]
        if person.get("invalid"):
            issues[pub] = "approval_integrity_failed"
            continue
        if observed == "merged_verified":
            try:
                verified_default(
                    gh,
                    state,
                    inventory(gh, state.repo, state.tree),
                    item["path"],
                    item["sha256"],
                )
            except PublisherError as error:
                if error.defer or error.code.startswith("remote_"):
                    raise
                issues[pub] = error.code
                continue
            prior = person["targets"][other]["receipt"]
            if (
                prior
                and prior["state"] == "merged_verified"
                and person["status"] != "published"
            ):
                try:
                    verify_previous(
                        gh,
                        current[other],
                        batch["related"],
                        person,
                        other,
                        prior,
                        cache,
                        must_merge=True,
                    )
                    partners[pub] = prior["pr"]
                except PublisherError as error:
                    if error.defer or error.code.startswith("remote_"):
                        raise
                    issues[pub] = error.code
        existing = person["targets"][kind]["receipt"]
        item_receipt = {
            **receipt(
                state.repo,
                item["path"],
                pr["number"],
                observed,
                merge_commit=merge,
                merged_at=merged_at,
                default_commit=default_commit,
                sha256=item["sha256"] if observed == "merged_verified" else None,
            ),
            "batch_id": batch["id"],
        }
        if existing and existing["state"] == "merged_verified":
            if any(
                existing[field] != item_receipt[field]
                for field in (
                    "pr",
                    "batch_id",
                    "state",
                    "merge_commit",
                    "merged_at",
                    "sha256",
                )
            ):
                raise PublisherError("previously_verified_target_changed")
            item_receipt = existing
        values[pub] = item_receipt
    if not values or (set(issues) - values.keys() and observed != "merged_verified"):
        raise PublisherError(next(iter(issues.values()), "invalid_batch_observation"))
    guard.check()
    for repo in current.values():
        repo.check(gh)
    guard.request(
        "POST", "/results", {"receipts": values, "partners": partners, "issues": issues}
    )


def work_batch(gh, guard, batch, files, size):
    current = {kind: snapshot(gh, REPOS[kind]) for kind in KINDS}
    kind = batch["kind"]
    branch = f"logscan/batches/{batch['id']}/{kind}"
    pr = find_pr(gh, batch["repository"], branch)
    expected = {item["path"]: item["blob"] for item in batch["members"]}
    if pr:
        if not batch["sealed"]:
            raise PublisherError("unsealed_batch_branch_conflict")
    else:
        if batch["pr"] is not None:
            raise PublisherError("recorded_pull_request_missing")
        head = find_branch_head(gh, batch["repository"], branch)
        if head is not None:
            if not batch["sealed"]:
                raise PublisherError("unsealed_batch_branch_conflict")
            # Reconcile a prior ref before sealing, splitting or posting Git objects.
            verify_files_branch(gh, current[kind], branch, head, expected)
        expected = preflight(gh, guard, batch, current, files, size)
        if expected is None:
            return
        pr = create_batch_pr(gh, guard, batch, current, branch, expected, head)
    report_batch(gh, guard, batch, current, pr, expected, branch)


def process_batch(logscan, gh, files=MAX_FILES, size=MAX_BYTES, *, expected_batch=None):
    response = logscan.request("POST", API + "/lease")
    if not isinstance(response, dict) or "batch" not in response:
        raise PublisherError("invalid_batch_lease_response")
    batch = response["batch"]
    if expected_batch is not None and (
        not isinstance(batch, dict) or batch.get("id") != expected_batch
    ):
        raise PublisherError("expected_batch_not_leased", defer=True)
    if batch is None:
        return False
    try:
        validate_batch(batch)
        with LeaseGuard(logscan, batch, api=API) as guard:
            work_batch(
                gh,
                guard,
                batch,
                min(files, batch["limits"]["files"]),
                min(size, batch["limits"]["bytes"]),
            )
        return True
    except (PublisherError, KeyError, TypeError, ValueError, AttributeError) as error:
        failure = (
            error
            if isinstance(error, PublisherError)
            else PublisherError("publisher_batch_validation_failed")
        )
        if (
            not failure.defer
            and isinstance(batch, dict)
            and matches(IDENT, batch.get("id"))
            and matches(LEASE_TOKEN, batch.get("lease"))
        ):
            try:
                logscan.request(
                    "POST",
                    f"{API}/{batch['id']}/results",
                    {"code": failure.code},
                    lease=batch["lease"],
                )
            except PublisherError as reporting_error:
                log_failure(reporting_error)
        raise failure from None
