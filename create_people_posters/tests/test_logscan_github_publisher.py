"""Integrated publication protocol tests; all network writes are mocked."""

import base64
import copy
import hashlib
import io
from urllib.parse import parse_qs, urlsplit

import logscan_github_publisher as publisher
import pytest
from PIL import Image


def images():
    original = io.BytesIO()
    Image.new("RGB", (1000, 1500), "red").save(original, "JPEG")
    transparent = io.BytesIO()
    image = Image.new("RGBA", (1000, 1500), (10, 40, 60, 255))
    image.paste((0, 0, 0, 0), (0, 0, 250, 1500))
    image.save(transparent, "PNG")
    return {"original": original.getvalue(), "transparent": transparent.getvalue()}


class Logscan:
    def __init__(self, data):
        self.data = data
        self.lease_number = 0
        hashes = {kind: hashlib.sha256(data[kind]).hexdigest() for kind in publisher.KINDS}
        self.item = {
            "id": "a" * 32, "job_id": "b" * 32, "tmdb_id": 777, "name": "Verified Person", "revision": "c" * 64,
            "binding": {"manifest_sha256": "d" * 64, "original_source_sha256": "e" * 64, "selected_source_sha256": "f" * 64, "output_sha256": hashes},
            "targets": {kind: {"repository": publisher.REPOS[kind], "sha256": hashes[kind], "state": "pending", "receipt": None} for kind in publisher.KINDS},
        }
        self.receipts = []
        self.failure = None
        self.crash = False
        self.lease_expired = False

    def request(self, method, path, payload=None, lease=None, binary=False):
        if path.endswith("/lease"):
            self.lease_number += 1
            item = copy.deepcopy(self.item)
            item["lease"] = "lease-" + str(self.lease_number)
            return {"publication": item}
        if path.endswith("/heartbeat"):
            if self.lease_expired or lease != "lease-" + str(self.lease_number):
                raise publisher.PublisherError("remote_http_error", 409)
            return {"expires": 1000}
        if "/artifacts/" in path:
            return self.data[path.rsplit("/", 1)[1]]
        if path.endswith("/receipts"):
            if self.crash:
                self.crash = False
                raise KeyboardInterrupt()
            self.receipts.append(payload)
            for kind, receipt in payload["targets"].items():
                self.item["targets"][kind]["state"] = receipt["state"]
                self.item["targets"][kind]["receipt"] = receipt
            return {"recorded": True}
        if path.endswith("/failure"):
            self.failure = payload["code"]
            return {"recorded": True}
        raise AssertionError(path)


class Github:
    def __init__(self):
        self.repos = {repo: {"commit": "1" * 40, "tree": "2" * 40, "refs": {}, "pulls": {}, "blobs": {}, "main": {}, "pending": None} for repo in publisher.REPOS.values()}
        self.next_pr = 1
        self.pr_creations = 0
        self.calls = []
        self.collision = False
        self.reject_auth = False

    def request(self, method, path, payload=None):
        self.calls.append((method, path))
        if self.reject_auth:
            raise publisher.PublisherError("remote_http_error", 401)
        parsed = urlsplit(path)
        parts = parsed.path.split("/")
        assert parts[1] == "repos"
        repo = "/".join(parts[2:4])
        r = self.repos[repo]
        suffix = "/" + "/".join(parts[4:]) if len(parts) > 4 else ""
        if method == "GET" and suffix == "":
            return {"full_name": repo, "default_branch": "main", "archived": False, "disabled": False}
        if method == "GET" and suffix == "/git/ref/heads/main":
            return {"object": {"sha": r["commit"]}}
        if method == "GET" and suffix.startswith("/git/ref/heads/"):
            branch = suffix.removeprefix("/git/ref/heads/")
            if branch not in r["refs"]:
                raise publisher.PublisherError("remote_http_error", 404)
            return {"object": {"sha": r["refs"][branch]["sha"]}}
        if method == "GET" and suffix.startswith("/git/commits/"):
            return {"tree": {"sha": r["tree"]}}
        if method == "GET" and suffix.startswith("/git/trees/"):
            sha = suffix.rsplit("/", 1)[-1]
            if sha == r["tree"]:
                entries = [{"path": "V", "type": "tree", "sha": "3" * 40}] if r["main"] or self.collision else []
            elif sha == "3" * 40:
                entries = [{"path": "Images", "type": "tree", "sha": "4" * 40}]
            elif sha == "4" * 40:
                entries = [{"path": path.rsplit("/", 1)[-1], "type": "blob", "mode": "100644", "sha": publisher.git_blob(data)} for path, data in r["main"].items()]
                if self.collision and not entries:
                    entries = [{"path": "Verified Person.jpg", "type": "blob", "mode": "100644", "sha": "5" * 40}]
            else:
                raise AssertionError(sha)
            return {"sha": sha, "truncated": False, "tree": entries}
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(payload["content"])
            sha = publisher.git_blob(data)
            r["blobs"][sha] = data
            return {"sha": sha}
        if method == "POST" and suffix == "/git/trees":
            r["pending"] = payload["tree"][0]
            return {"sha": "6" * 40}
        if method == "POST" and suffix == "/git/commits":
            return {"sha": "7" * 40}
        if method == "POST" and suffix == "/git/refs":
            branch = payload["ref"].removeprefix("refs/heads/")
            if branch in r["refs"]:
                raise publisher.PublisherError("remote_http_error", 422)
            r["refs"][branch] = {"sha": payload["sha"], "entry": copy.deepcopy(r["pending"])}
            return {"ref": payload["ref"]}
        if method == "GET" and suffix.startswith("/compare/main..."):
            from urllib.parse import unquote
            branch = unquote(suffix.removeprefix("/compare/main..."))
            ref = r["refs"][branch]
            return {"head_commit": {"sha": ref["sha"]}, "files": [{"filename": ref["entry"]["path"], "status": "added", "sha": ref["entry"]["sha"]}]}
        if method == "GET" and suffix == "/pulls":
            branch = parse_qs(parsed.query)["head"][0].split(":", 1)[1]
            return [pr for pr in r["pulls"].values() if pr["head"]["ref"] == branch]
        if method == "POST" and suffix == "/pulls":
            branch = payload["head"]
            number = self.next_pr
            self.next_pr += 1
            self.pr_creations += 1
            pr = {"number": number, "state": "open", "merged_at": None, "base": {"ref": "main", "repo": {"full_name": repo}}, "head": {"ref": branch, "sha": r["refs"][branch]["sha"], "repo": {"full_name": repo}}}
            r["pulls"][number] = pr
            return copy.deepcopy(pr)
        if method == "GET" and suffix.startswith("/pulls/"):
            chunks = suffix.split("/")
            pr = r["pulls"][int(chunks[2])]
            if len(chunks) == 4 and chunks[3] == "files":
                entry = r["refs"][pr["head"]["ref"]]["entry"]
                return [{"filename": entry["path"], "status": "added", "sha": entry["sha"]}]
            return copy.deepcopy(pr)
        if method == "GET" and suffix.startswith("/git/blobs/"):
            sha = suffix.rsplit("/", 1)[-1]
            data = r["blobs"][sha]
            return {"sha": sha, "size": len(data), "encoding": "base64", "content": base64.b64encode(data).decode()}
        raise AssertionError((method, path))

    def merge(self, repo):
        r = self.repos[repo]
        pr = next(iter(r["pulls"].values()))
        pr.update(state="closed", merged_at="2026-12-12T12:00:00Z", merge_commit_sha="8" * 40)
        entry = r["refs"][pr["head"]["ref"]]["entry"]
        r["main"][entry["path"]] = r["blobs"][entry["sha"]]
        r["commit"] = "9" * 40
        r["tree"] = "a" * 40


def test_end_to_end_exact_bytes_partial_merge_and_reconciliation():
    logscan, gh = Logscan(images()), Github()
    assert publisher.process_once(logscan, gh)
    assert publisher.process_once(logscan, gh)
    assert gh.pr_creations == 2
    assert {v["state"] for v in logscan.item["targets"].values()} == {"pr_open"}
    gh.merge(publisher.REPOS["original"])
    assert publisher.process_once(logscan, gh)
    assert logscan.item["targets"]["original"]["state"] == "merged_verified"
    assert logscan.item["targets"]["transparent"]["state"] == "pr_open"
    gh.merge(publisher.REPOS["transparent"])
    assert publisher.process_once(logscan, gh)
    assert all(target["state"] == "merged_verified" for target in logscan.item["targets"].values())
    assert gh.pr_creations == 2
    assert not any(method in {"PATCH", "PUT", "DELETE"} for method, _ in gh.calls)


def test_restart_after_lost_receipt_reuses_existing_pr():
    logscan, gh = Logscan(images()), Github()
    logscan.crash = True
    with pytest.raises(KeyboardInterrupt):
        publisher.process_once(logscan, gh)
    assert gh.pr_creations == 1 and logscan.item["targets"]["original"]["state"] == "pending"
    assert publisher.process_once(logscan, gh)
    assert gh.pr_creations == 1 and logscan.item["targets"]["original"]["state"] == "pr_open"


def test_collision_and_stale_lease_fail_without_writes():
    logscan, gh = Logscan(images()), Github()
    gh.collision = True
    with pytest.raises(publisher.PublisherError, match="canonical_name_collision"):
        publisher.process_once(logscan, gh)
    assert logscan.failure == "canonical_name_collision" and gh.pr_creations == 0
    logscan, gh = Logscan(images()), Github()
    logscan.lease_expired = True
    with pytest.raises(publisher.PublisherError):
        publisher.process_once(logscan, gh)
    assert not any(method == "POST" for method, _ in gh.calls)


def test_changed_artifacts_or_authentication_fail_closed():
    logscan, gh = Logscan(images()), Github()
    logscan.data["original"] = b"changed"
    with pytest.raises(publisher.PublisherError):
        publisher.process_once(logscan, gh)
    assert gh.pr_creations == 0
    logscan, gh = Logscan(images()), Github()
    gh.reject_auth = True
    with pytest.raises(publisher.PublisherError, match="remote_http_error"):
        publisher.process_once(logscan, gh)
    assert gh.pr_creations == 0


def test_previously_verified_side_is_rechecked_before_second_merge():
    logscan, gh = Logscan(images()), Github()
    publisher.process_once(logscan, gh)
    publisher.process_once(logscan, gh)
    gh.merge(publisher.REPOS["original"])
    publisher.process_once(logscan, gh)
    gh.merge(publisher.REPOS["transparent"])
    original = gh.repos[publisher.REPOS["original"]]
    original["tree"] = "b" * 40
    original["main"]["V/Images/Verified Person.jpg"] = b"changed"
    original["blobs"][publisher.git_blob(b"changed")] = b"changed"
    with pytest.raises(publisher.PublisherError, match="published_file_conflict"):
        publisher.process_once(logscan, gh)
    assert logscan.item["targets"]["transparent"]["state"] == "pr_open"


def test_invalid_binding_and_missing_revision_never_reach_github():
    logscan, gh = Logscan(images()), Github()
    logscan.item["binding"]["output_sha256"]["original"] = "0" * 64
    with pytest.raises(publisher.PublisherError, match="invalid_publication_targets"):
        publisher.process_once(logscan, gh)
    assert not gh.calls
    logscan, gh = Logscan(images()), Github()
    logscan.item["revision"] = ""
    with pytest.raises(publisher.PublisherError, match="invalid_publication_binding"):
        publisher.process_once(logscan, gh)
    assert not gh.calls


def test_reconciliation_refuses_changed_pull_request_content():
    logscan, gh = Logscan(images()), Github()
    publisher.process_once(logscan, gh)
    publisher.process_once(logscan, gh)
    original = gh.repos[publisher.REPOS["original"]]
    branch = next(iter(original["refs"]))
    original["refs"][branch]["entry"]["sha"] = "e" * 40
    with pytest.raises(publisher.PublisherError, match="pull_request_content_changed"):
        publisher.process_once(logscan, gh)
    assert not any(target["state"] == "merged_verified" for target in logscan.item["targets"].values())


def test_merged_pr_without_prior_receipt_stops_without_fabricating_receipt():
    logscan, gh = Logscan(images()), Github()
    logscan.crash = True
    with pytest.raises(KeyboardInterrupt):
        publisher.process_once(logscan, gh)
    gh.merge(publisher.REPOS["original"])
    with pytest.raises(publisher.PublisherError, match="canonical_name_collision"):
        publisher.process_once(logscan, gh)
    assert not logscan.receipts and gh.pr_creations == 1
