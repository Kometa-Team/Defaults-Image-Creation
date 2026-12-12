"""Independent, fail-closed Logscan People publisher; never updates a default branch."""

import argparse
import base64
import hashlib
import json
import re
import sys
import threading
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from logscan_publication_artifacts import verify_approved_pair

REPOS = {"original": "Kometa-Team/People-Images-1500", "transparent": "Kometa-Team/People-Images-transparent-1500"}
KINDS = ("original", "transparent")
HEX = re.compile(r"[0-9a-f]{64}\Z")
GIT = re.compile(r"[0-9a-f]{40}\Z")
IDENT = re.compile(r"[0-9a-f]{32}\Z")
MAX_ARTIFACT = 20 * 1024 * 1024


class PublisherError(Exception):
    """A bounded, credential-safe operational failure."""

    def __init__(self, code, status=None):
        super().__init__(code)
        self.code, self.status = code, status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Transport:
    def __init__(self, origin, token):
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            raise PublisherError("invalid_https_origin")
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise PublisherError("invalid_credential")
        self.origin = origin.rstrip("/")
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, payload=None, lease=None, binary=False):
        if not path.startswith("/") or path.startswith("//") or "\\" in path or "\n" in path or "\r" in path:
            raise PublisherError("invalid_api_path")
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json", "User-Agent": "Kometa-People-Publisher/1"}
        if lease:
            headers["X-Publication-Lease"] = lease
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        try:
            with self.opener.open(Request(self.origin + path, data=body, headers=headers, method=method), timeout=30) as response:
                data = response.read((MAX_ARTIFACT if binary else 32 * 1024 * 1024) + 1)
                if len(data) > (MAX_ARTIFACT if binary else 32 * 1024 * 1024):
                    raise PublisherError("response_too_large")
                return data if binary else json.loads(data or b"{}")
        except HTTPError as error:
            raise PublisherError("remote_http_error", error.code) from None
        except (URLError, OSError, ValueError, json.JSONDecodeError):
            raise PublisherError("remote_unavailable") from None


def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def name_key(name):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)).casefold().split())


def validate_lease(item):
    if not isinstance(item, dict) or not IDENT.fullmatch(str(item.get("id", ""))) or not IDENT.fullmatch(str(item.get("job_id", ""))) or type(item.get("tmdb_id")) is not int or item["tmdb_id"] <= 0:
        raise PublisherError("invalid_publication_identity")
    if not HEX.fullmatch(str(item.get("revision", ""))) or not isinstance(item.get("lease"), str) or not item["lease"]:
        raise PublisherError("invalid_publication_binding")
    binding, targets = item.get("binding"), item.get("targets")
    if not isinstance(binding, dict) or set(binding) != {"manifest_sha256", "original_source_sha256", "selected_source_sha256", "output_sha256"} or any(not HEX.fullmatch(str(binding.get(key, ""))) for key in ("manifest_sha256", "original_source_sha256", "selected_source_sha256")):
        raise PublisherError("invalid_source_binding")
    if not isinstance(targets, dict) or set(targets) != set(KINDS) or not isinstance(binding.get("output_sha256"), dict) or set(binding["output_sha256"]) != set(KINDS):
        raise PublisherError("invalid_publication_targets")
    name = item.get("name")
    if not isinstance(name, str) or not name or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise PublisherError("invalid_person_name")
    safe = re.sub(r'[\\/:*?"<>|]+', "_", unicodedata.normalize("NFC", name))
    if safe in ("", ".", ".."):
        raise PublisherError("invalid_person_name")
    paths = {}
    for kind in KINDS:
        target = targets[kind]
        if not isinstance(target, dict) or target.get("repository") != REPOS[kind] or not HEX.fullmatch(str(target.get("sha256", ""))) or binding["output_sha256"].get(kind) != target["sha256"] or target.get("state") not in {"pending", "pr_open", "pr_closed", "merged_verified"}:
            raise PublisherError("invalid_publication_targets")
        paths[kind] = safe[:1].upper() + "/Images/" + safe + (".jpg" if kind == "original" else ".png")
        receipt = target.get("receipt")
        if receipt and (not isinstance(receipt, dict) or receipt.get("repository") != REPOS[kind] or receipt.get("path") != paths[kind] or type(receipt.get("pr")) is not int or receipt["pr"] <= 0 or receipt.get("state") != target["state"]):
            raise PublisherError("invalid_existing_receipt")
        if target["state"] != "pending" and not receipt:
            raise PublisherError("invalid_existing_receipt")
    return paths


def github_path(repo, suffix):
    if repo not in REPOS.values() or (suffix and not suffix.startswith("/")):
        raise PublisherError("repository_not_authorized")
    return "/repos/" + repo + suffix


def tree_snapshot(gh, repo):
    meta = gh.request("GET", github_path(repo, ""))
    if meta.get("full_name") != repo or meta.get("default_branch") != "main" or meta.get("archived") or meta.get("disabled"):
        raise PublisherError("repository_identity_changed")
    ref = gh.request("GET", github_path(repo, "/git/ref/heads/main"))
    commit = ref.get("object", {}).get("sha")
    if not isinstance(commit, str) or not GIT.fullmatch(commit):
        raise PublisherError("invalid_default_branch")
    obj = gh.request("GET", github_path(repo, "/git/commits/" + commit))
    tree = obj.get("tree", {}).get("sha")
    if not isinstance(tree, str) or not GIT.fullmatch(tree):
        raise PublisherError("invalid_default_tree")
    return commit, tree


@lru_cache(maxsize=2)
def inventory(gh, repo, tree):
    # GitHub can truncate recursive trees. Traverse subtrees rather than treating
    # a partial result as proof of absence.
    pending, entries, visited = [(tree, "")], [], 0
    while pending:
        sha, prefix = pending.pop()
        visited += 1
        if visited > 10000 or len(entries) > 500000:
            raise PublisherError("inventory_limit")
        body = gh.request("GET", github_path(repo, "/git/trees/" + sha))
        if body.get("sha") != sha or body.get("truncated") is not False or not isinstance(body.get("tree"), list):
            raise PublisherError("incomplete_inventory")
        for entry in body["tree"]:
            if not isinstance(entry, dict) or entry.get("type") not in {"tree", "blob"} or not isinstance(entry.get("path"), str) or "/" in entry["path"] or entry["path"] in ("", ".", "..") or not GIT.fullmatch(str(entry.get("sha", ""))):
                raise PublisherError("invalid_inventory")
            path = prefix + entry["path"]
            if entry["type"] == "tree":
                pending.append((entry["sha"], path + "/"))
            elif path.casefold().endswith((".jpg", ".jpeg", ".png")):
                if entry.get("mode") != "100644":
                    raise PublisherError("invalid_inventory")
                entries.append({"path": path, "sha": entry["sha"]})
    return entries


def read_blob(gh, repo, entry):
    blob = gh.request("GET", github_path(repo, "/git/blobs/" + entry["sha"]))
    if blob.get("sha") != entry["sha"] or blob.get("encoding") != "base64" or type(blob.get("size")) is not int or not 0 < blob["size"] <= MAX_ARTIFACT or not isinstance(blob.get("content"), str) or len(blob["content"]) > MAX_ARTIFACT * 2:
        raise PublisherError("invalid_github_blob")
    try:
        data = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
    except ValueError:
        raise PublisherError("invalid_github_blob") from None
    if len(data) != blob["size"] or git_blob(data) != entry["sha"]:
        raise PublisherError("invalid_github_blob")
    return data


def receipt(repo, path, pr, state, *, merge_commit=None, merged_at=None, default_commit=None, sha256=None):
    return {"repository": repo, "path": path, "pr": pr, "state": state, "merge_commit": merge_commit, "merged_at": merged_at, "default_branch": "main" if state == "merged_verified" else None, "default_commit": default_commit, "sha256": sha256}


def ensure_main_unchanged(gh, repo, commit):
    current = gh.request("GET", github_path(repo, "/git/ref/heads/main")).get("object", {}).get("sha")
    if current != commit:
        raise PublisherError("default_branch_changed")


def find_pr(gh, repo, branch):
    query = "/pulls?state=all&head=" + quote("Kometa-Team:" + branch, safe="") + "&per_page=100"
    pulls = gh.request("GET", github_path(repo, query))
    if not isinstance(pulls, list) or len(pulls) >= 100 or len(pulls) > 1:
        raise PublisherError("ambiguous_pull_request")
    return pulls[0] if pulls else None


def verify_pr(pr, repo, branch, number=None):
    if not isinstance(pr, dict) or type(pr.get("number")) is not int or pr["number"] < 1 or (number is not None and pr["number"] != number):
        raise PublisherError("invalid_pull_request")
    if not isinstance(pr.get("head", {}).get("sha"), str) or not GIT.fullmatch(pr["head"]["sha"]):
        raise PublisherError("invalid_pull_request_head")
    if pr.get("base", {}).get("ref") != "main" or pr.get("base", {}).get("repo", {}).get("full_name") != repo or pr.get("head", {}).get("ref") != branch or pr.get("head", {}).get("repo", {}).get("full_name") != repo:
        raise PublisherError("pull_request_identity_changed")
    return pr


def verify_branch(gh, repo, branch, path, data, expected_head=None):
    ref_path = github_path(repo, "/git/ref/heads/" + quote(branch, safe="/"))
    head = gh.request("GET", ref_path).get("object", {}).get("sha")
    if not isinstance(head, str) or not GIT.fullmatch(head) or (expected_head is not None and head != expected_head):
        raise PublisherError("publisher_branch_conflict")
    compare = gh.request("GET", github_path(repo, "/compare/main..." + quote(branch, safe="")))
    files = compare.get("files")
    if not isinstance(files, list) or len(files) != 1 or files[0].get("filename") != path or files[0].get("status") != "added" or files[0].get("sha") != git_blob(data):
        raise PublisherError("publisher_branch_conflict")
    if gh.request("GET", ref_path).get("object", {}).get("sha") != head:
        raise PublisherError("publisher_branch_changed")


def reconcile_target(gh, target, kind, path, publication_id, data):
    repo, old = REPOS[kind], target["receipt"]
    pr = gh.request("GET", github_path(repo, "/pulls/" + str(old["pr"])))
    branch = pr.get("head", {}).get("ref", "")
    verify_pr(pr, repo, branch, old["pr"])
    if not re.fullmatch(r"logscan/" + re.escape(publication_id) + "/" + kind + r"(?:-r[0-9]+)?", branch):
        raise PublisherError("pull_request_identity_changed")
    files = gh.request("GET", github_path(repo, "/pulls/" + str(old["pr"]) + "/files?per_page=100"))
    if not isinstance(files, list) or len(files) != 1 or files[0].get("filename") != path or files[0].get("status") != "added" or files[0].get("sha") != git_blob(data):
        raise PublisherError("pull_request_content_changed")
    if pr.get("state") == "open" and not pr.get("merged_at"):
        verify_branch(gh, repo, branch, path, data, pr.get("head", {}).get("sha"))
        return None
    if pr.get("state") != "closed":
        raise PublisherError("invalid_pull_request_state")
    if not pr.get("merged_at"):
        return receipt(repo, path, old["pr"], "pr_closed")
    merge_commit, merged_at = pr.get("merge_commit_sha"), pr.get("merged_at")
    if not isinstance(merge_commit, str) or not GIT.fullmatch(merge_commit) or not isinstance(merged_at, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", merged_at):
        raise PublisherError("invalid_merge_evidence")
    commit, tree = tree_snapshot(gh, repo)
    entries = inventory(gh, repo, tree)
    found = [entry for entry in entries if entry["path"] == path]
    if len(found) != 1:
        raise PublisherError("published_file_missing")
    data = read_blob(gh, repo, found[0])
    sha = hashlib.sha256(data).hexdigest()
    if sha != target["sha256"]:
        raise PublisherError("published_file_conflict")
    ensure_main_unchanged(gh, repo, commit)
    return receipt(repo, path, old["pr"], "merged_verified", merge_commit=merge_commit, merged_at=merged_at, default_commit=commit, sha256=sha)


def create_target(gh, guard, publication, kind, path, data):
    target, repo = publication["targets"][kind], REPOS[kind]
    previous = target.get("receipt")
    branch = "logscan/" + publication["id"] + "/" + kind
    if previous and previous["state"] == "pr_closed":
        branch += "-r" + str(previous["pr"])
    commit, tree = tree_snapshot(gh, repo)
    entries = inventory(gh, repo, tree)
    wanted = name_key(Path(path).stem)
    if any(name_key(Path(entry["path"]).stem) == wanted for entry in entries if entry["path"].lower().endswith((".jpg", ".jpeg", ".png"))):
        raise PublisherError("canonical_name_collision")
    ensure_main_unchanged(gh, repo, commit)
    existing = find_pr(gh, repo, branch)
    if existing:
        pr = gh.request("GET", github_path(repo, "/pulls/" + str(existing["number"])))
        verify_pr(pr, repo, branch)
        if pr.get("state") != "open" or pr.get("merged_at"):
            # Logscan requires an earlier open receipt before it accepts merge
            # evidence; do not fabricate one after a lost response.
            raise PublisherError("unrecorded_pr_closed_or_merged")
        verify_branch(gh, repo, branch, path, data, pr.get("head", {}).get("sha"))
        ensure_main_unchanged(gh, repo, commit)
        return receipt(repo, path, pr["number"], "pr_open")
    try:

        branch_ref = gh.request("GET", github_path(repo, "/git/ref/heads/" + quote(branch, safe="/")))
    except PublisherError as error:
        if error.status != 404:
            raise
        branch_ref = None
    if branch_ref:
        verify_branch(gh, repo, branch, path, data)
    else:
        guard.check()
        blob = gh.request("POST", github_path(repo, "/git/blobs"), {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})
        if blob.get("sha") != git_blob(data):
            raise PublisherError("github_blob_mismatch")
        guard.check()
        newtree = gh.request("POST", github_path(repo, "/git/trees"), {"base_tree": tree, "tree": [{"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]}]})
        if not GIT.fullmatch(str(newtree.get("sha", ""))):
            raise PublisherError("invalid_github_tree")
        guard.check()
        newcommit = gh.request("POST", github_path(repo, "/git/commits"), {"message": "Add approved People artwork", "tree": newtree["sha"], "parents": [commit]})
        if not GIT.fullmatch(str(newcommit.get("sha", ""))):
            raise PublisherError("invalid_github_commit")
        ensure_main_unchanged(gh, repo, commit)
        guard.check()
        try:
            gh.request("POST", github_path(repo, "/git/refs"), {"ref": "refs/heads/" + branch, "sha": newcommit["sha"]})
        except PublisherError as error:
            if error.status != 422:
                raise
        verify_branch(gh, repo, branch, path, data)
    ensure_main_unchanged(gh, repo, commit)
    guard.check()
    try:
        result = gh.request("POST", github_path(repo, "/pulls"), {"title": "Add approved People artwork", "head": branch, "base": "main", "body": "Approved artwork from Logscan. Review and merge manually."})
    except PublisherError as error:
        if error.status != 422:
            raise
        result = find_pr(gh, repo, branch)
    verify_pr(result, repo, branch)
    if result.get("state") != "open" or result.get("merged_at"):
        raise PublisherError("unrecorded_pr_closed_or_merged")
    verify_branch(gh, repo, branch, path, data, result.get("head", {}).get("sha"))
    ensure_main_unchanged(gh, repo, commit)
    return receipt(repo, path, result["number"], "pr_open")


class LeaseGuard:
    def __init__(self, logscan, publication):
        self.logscan = logscan
        self.publication = publication
        self.stop = threading.Event()
        self.failed = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def heartbeat(self):
        self.logscan.request("POST", f"/api/people-publisher/{self.publication['id']}/heartbeat", {}, self.publication["lease"])

    def _run(self):
        while not self.stop.wait(45):
            try:
                self.heartbeat()
            except Exception:  # noqa: BLE001 - stop writes on every heartbeat failure
                self.failed.set()
                return

    def __enter__(self):
        self.heartbeat()
        self.thread.start()
        return self

    def check(self):
        if self.failed.is_set():
            raise PublisherError("publication_lease_lost")
        self.heartbeat()
        if self.failed.is_set():
            raise PublisherError("publication_lease_lost")

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=35)


def process_once(logscan, gh):
    response = logscan.request("POST", "/api/people-publisher/lease", {})
    publication = response.get("publication")
    if publication is None:
        return False
    try:
        paths = validate_lease(publication)
        with LeaseGuard(logscan, publication) as guard:
            guard.check()
            data = {kind: logscan.request("GET", f"/api/people-publisher/{publication['id']}/artifacts/{kind}", lease=publication["lease"], binary=True) for kind in KINDS}
            verify_approved_pair(data["original"], data["transparent"], publication["targets"]["original"]["sha256"], publication["targets"]["transparent"]["sha256"])
            targets = publication["targets"]
            changed = {}
            for kind in KINDS:
                if targets[kind]["state"] == "merged_verified":
                    observed = reconcile_target(gh, targets[kind], kind, paths[kind], publication["id"], data[kind])
                    if not observed or observed["sha256"] != targets[kind]["sha256"]:
                        raise PublisherError("previously_verified_target_changed")
            pending = next((kind for kind in KINDS if targets[kind]["state"] in {"pending", "pr_closed"}), None)
            if pending:
                changed[pending] = create_target(gh, guard, publication, pending, paths[pending], data[pending])
            else:
                for kind in KINDS:
                    if targets[kind]["state"] == "pr_open":
                        observed = reconcile_target(gh, targets[kind], kind, paths[kind], publication["id"], data[kind])
                        changed[kind] = observed or targets[kind]["receipt"]
            if not changed:
                raise PublisherError("invalid_publication_state")
            guard.check()
            logscan.request("POST", f"/api/people-publisher/{publication['id']}/receipts", {"targets": changed}, publication["lease"])
        return True
    except Exception as error:  # noqa: BLE001 - never leak secrets via a traceback
        code = error.code if isinstance(error, PublisherError) else "publisher_validation_failed"
        if isinstance(publication, dict) and IDENT.fullmatch(str(publication.get("id", ""))) and isinstance(publication.get("lease"), str):
            try:
                logscan.request("POST", f"/api/people-publisher/{publication['id']}/failure", {"code": code}, publication["lease"])
            except PublisherError:
                pass
        raise PublisherError(code) from None


def read_secret(path):
    try:
        with Path(path).open(encoding="utf-8") as handle:
            value = handle.read(513).strip()
    except OSError:
        raise PublisherError("credential_file_unavailable") from None
    if not 32 <= len(value) <= 512:
        raise PublisherError("invalid_credential")
    return value


def main():
    parser = argparse.ArgumentParser(description="Publish approved Logscan People artwork via GitHub PRs")
    parser.add_argument("--logscan-origin", required=True)
    parser.add_argument("--logscan-token-file", required=True)
    parser.add_argument("--github-token-file", required=True)
    parser.add_argument("--poll-seconds", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not 10 <= args.poll_seconds <= 3600:
        parser.error("poll-seconds must be between 10 and 3600")
    try:
        logscan = Transport(args.logscan_origin, read_secret(args.logscan_token_file))
        github = Transport("https://api.github.com", read_secret(args.github_token_file))
    except PublisherError as error:
        print(error.code, file=sys.stderr, flush=True)
        return 2
    while True:
        try:
            worked = process_once(logscan, github)
            if worked:
                print("publication_checked", flush=True)
        except PublisherError as error:
            print(error.code, file=sys.stderr, flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
