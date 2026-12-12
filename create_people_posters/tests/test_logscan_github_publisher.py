"""Integrated publication protocol tests; all network writes are mocked."""

import base64
import copy
import hashlib
import io
import time
from urllib.parse import parse_qs, urlsplit

import logscan_github_publisher as publisher
import pytest
from PIL import Image
from publisher_github import git_blob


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
        hashes = {
            kind: hashlib.sha256(data[kind]).hexdigest() for kind in publisher.KINDS
        }
        self.item = {
            "id": "a" * 32,
            "job_id": "b" * 32,
            "tmdb_id": 777,
            "name": "Verified Person",
            "revision": "c" * 64,
            "binding": {
                "manifest_sha256": "d" * 64,
                "original_source_sha256": "e" * 64,
                "selected_source_sha256": "f" * 64,
                "output_sha256": hashes,
            },
            "targets": {
                kind: {
                    "repository": publisher.REPOS[kind],
                    "sha256": hashes[kind],
                    "state": "pending",
                    "receipt": None,
                }
                for kind in publisher.KINDS
            },
        }
        self.receipts = []
        self.failure = None
        self.crash = False
        self.lease_expired = False

    def request(self, method, path, payload=None, lease=None, binary=False):
        if path.endswith("/lease"):
            self.lease_number += 1
            item = copy.deepcopy(self.item)
            item.update(
                lease="lease-" + str(self.lease_number),
                expires=time.time() + 300,
                status="publishing",
            )
            return {"publication": item}
        if path.endswith("/heartbeat"):
            if self.lease_expired or lease != "lease-" + str(self.lease_number):
                raise publisher.PublisherError("remote_http_error", 409)
            return {"expires": time.time() + 300}
        assert lease == "lease-" + str(self.lease_number)
        if "/artifacts/" in path:
            return self.data[path.rsplit("/", 1)[1]]
        if path.endswith("/receipts"):
            if self.crash:
                self.crash = False
                raise KeyboardInterrupt()
            for kind, receipt in payload["targets"].items():
                prior = self.item["targets"][kind]["receipt"]
                if prior and prior["state"] != "pr_closed":
                    assert prior["pr"] == receipt["pr"]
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
        self.repos = {
            repo: {
                "commit": "1" * 40,
                "tree": "2" * 40,
                "refs": {},
                "pulls": {},
                "blobs": {},
                "main": {},
                "pending": None,
            }
            for repo in publisher.REPOS.values()
        }
        self.next_pr = 1
        self.pr_creations = 0
        self.calls = []
        self.collision_repo = None
        self.truncated_repo = None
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
            return {
                "full_name": repo,
                "default_branch": "main",
                "archived": False,
                "disabled": False,
            }
        if method == "GET" and suffix.startswith("/git/ref/heads/"):
            branch = suffix.removeprefix("/git/ref/heads/")
            if branch == "main":
                sha = r["commit"]
            elif branch in r["refs"]:
                sha = r["refs"][branch]["sha"]
            else:
                raise publisher.PublisherError("remote_http_error", 404)
            return {
                "ref": "refs/heads/" + branch,
                "object": {"sha": sha, "type": "commit"},
            }
        if method == "GET" and suffix.startswith("/git/commits/"):
            sha = suffix.rsplit("/", 1)[-1]
            assert sha in {r["commit"], "7" * 40}
            return {
                "sha": sha,
                "tree": {"sha": r["tree"] if sha == r["commit"] else "6" * 40},
            }
        if method == "GET" and suffix.startswith("/git/trees/"):
            sha = suffix.rsplit("/", 1)[-1]
            if sha == r["tree"]:
                entries = self.directory_entries(
                    {path: git_blob(data) for path, data in r["main"].items()},
                    "",
                    "3",
                    "4",
                )
                if self.collision_repo == repo:
                    entries.append(
                        {"path": "V", "type": "tree", "mode": "040000", "sha": "3" * 40}
                    )
                return {
                    "sha": sha,
                    "truncated": repo == self.truncated_repo,
                    "tree": entries,
                }
            if sha in {"3" * 40, "4" * 40}:
                items = {path: git_blob(data) for path, data in r["main"].items()}
                if self.collision_repo == repo:
                    items["V/Images/Ve\u0301rified  Person.webp"] = "5" * 40
                parent = ["V", "Images"][: 1 if sha == "3" * 40 else 2]
                entries = self.directory_entries(
                    items, "/".join(parent) + "/", "4", "4"
                )
            elif sha in {"6" * 40, "b" * 40, "c" * 40}:
                pending = r["pending"]
                prefix = pending["path"].split("/")[: ["6", "b", "c"].index(sha[0])]
                entries = self.directory_entries(
                    {pending["path"]: pending["sha"]},
                    "/".join(prefix) + "/" if prefix else "",
                    "b",
                    "c",
                )
            else:
                raise AssertionError(sha)
            return {"sha": sha, "truncated": False, "tree": entries}
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(payload["content"])
            sha = git_blob(data)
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
            r["refs"][branch] = {
                "sha": payload["sha"],
                "entry": copy.deepcopy(r["pending"]),
            }
            return {"ref": payload["ref"]}
        if method == "GET" and suffix.startswith("/compare/"):
            base, head = suffix.removeprefix("/compare/").split("...")
            if head == r["commit"]:
                return {"status": "ahead", "merge_base_commit": {"sha": base}}
            ref = next(ref for ref in r["refs"].values() if ref["sha"] == head)
            files = [
                {
                    "filename": ref["entry"]["path"],
                    "status": "added",
                    "sha": ref["entry"]["sha"],
                }
            ]
            return {"total_commits": 1, "commits": [{"sha": head}], "files": files}
        if method == "GET" and suffix == "/pulls":
            branch = parse_qs(parsed.query)["head"][0].split(":", 1)[1]
            return [pr for pr in r["pulls"].values() if pr["head"]["ref"] == branch]
        if method == "POST" and suffix == "/pulls":
            assert payload["draft"] is True and payload["base"] == "main"
            branch = payload["head"]
            number = self.next_pr
            self.next_pr += 1
            self.pr_creations += 1
            pr = {
                "number": number,
                "state": "open",
                "merged": False,
                "merged_at": None,
                "changed_files": 1,
                "base": {"ref": "main", "repo": {"full_name": repo}},
                "head": {
                    "ref": branch,
                    "sha": r["refs"][branch]["sha"],
                    "repo": {"full_name": repo},
                },
            }
            r["pulls"][number] = pr
            pr["entry"] = copy.deepcopy(r["refs"][branch]["entry"])
            return copy.deepcopy(pr)
        if method == "GET" and suffix.startswith("/pulls/"):
            chunks = suffix.split("/")
            pr = r["pulls"][int(chunks[2])]
            if len(chunks) == 4 and chunks[3] == "files":
                entry = pr["entry"]
                return [
                    {"filename": entry["path"], "status": "added", "sha": entry["sha"]}
                ]
            return copy.deepcopy(pr)
        if method == "GET" and suffix.startswith("/git/blobs/"):
            sha = suffix.rsplit("/", 1)[-1]
            data = r["blobs"][sha]
            return {
                "sha": sha,
                "size": len(data),
                "encoding": "base64",
                "content": base64.b64encode(data).decode(),
            }
        raise AssertionError((method, path))

    @staticmethod
    def directory_entries(items, prefix, folder_sha, subfolder_sha):
        entries = {}
        for path, sha in items.items():
            if not path.startswith(prefix):
                continue
            name, delimiter, _ = path[len(prefix) :].partition("/")
            if delimiter:
                oid = folder_sha if "/" not in prefix else subfolder_sha
                entries[name] = {
                    "path": name,
                    "type": "tree",
                    "mode": "040000",
                    "sha": oid * 40,
                }
            else:
                entries[name] = {
                    "path": name,
                    "type": "blob",
                    "mode": "100644",
                    "sha": sha,
                }
        return list(entries.values())

    def merge(self, repo):
        r = self.repos[repo]
        pr = next(pr for pr in r["pulls"].values() if pr["state"] == "open")
        pr.update(
            state="closed",
            merged=True,
            merged_at="2026-12-12T12:00:00Z",
            merge_commit_sha="9" * 40,
        )
        entry = r["refs"][pr["head"]["ref"]]["entry"]
        r["main"][entry["path"]] = r["blobs"][entry["sha"]]
        del r["refs"][pr["head"]["ref"]]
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
    assert all(
        target["state"] == "merged_verified"
        for target in logscan.item["targets"].values()
    )
    assert gh.pr_creations == 2
    assert not any(method in {"PATCH", "PUT", "DELETE"} for method, _ in gh.calls)


def test_restart_after_lost_receipt_reuses_existing_pr():
    logscan, gh = Logscan(images()), Github()
    logscan.crash = True
    with pytest.raises(KeyboardInterrupt):
        publisher.process_once(logscan, gh)
    assert (
        gh.pr_creations == 1
        and logscan.item["targets"]["original"]["state"] == "pending"
    )
    assert publisher.process_once(logscan, gh)
    assert (
        gh.pr_creations == 1
        and logscan.item["targets"]["original"]["state"] == "pr_open"
    )


def test_collision_and_stale_lease_fail_without_writes():
    logscan, gh = Logscan(images()), Github()
    gh.collision_repo = publisher.REPOS["transparent"]
    with pytest.raises(publisher.PublisherError, match="canonical_name_collision"):
        publisher.process_once(logscan, gh)
    assert logscan.failure == "canonical_name_collision" and gh.pr_creations == 0
    assert all(method == "GET" for method, _ in gh.calls)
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
    original["tree"] = "d" * 40
    original["main"]["V/Images/Verified Person.jpg"] = b"changed"
    original["blobs"][git_blob(b"changed")] = b"changed"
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


def test_person_name_with_dot_bucket_is_rejected_before_github():
    logscan, gh = Logscan(images()), Github()
    logscan.item["name"] = ".Verified Person"
    with pytest.raises(publisher.PublisherError, match="invalid_person_name"):
        publisher.process_once(logscan, gh)
    assert gh.calls == []


def test_reconciliation_refuses_changed_pull_request_content():
    logscan, gh = Logscan(images()), Github()
    publisher.process_once(logscan, gh)
    publisher.process_once(logscan, gh)
    original = gh.repos[publisher.REPOS["original"]]
    next(iter(original["pulls"].values()))["entry"]["sha"] = "e" * 40
    with pytest.raises(publisher.PublisherError, match="pull_request_content_changed"):
        publisher.process_once(logscan, gh)
    assert not any(
        target["state"] == "merged_verified"
        for target in logscan.item["targets"].values()
    )


@pytest.mark.parametrize("terminal_state", ["pr_closed", "merged_verified"])
def test_terminal_pr_without_prior_receipt_recovers_current_observation(terminal_state):
    logscan, gh = Logscan(images()), Github()
    logscan.crash = True
    with pytest.raises(KeyboardInterrupt):
        publisher.process_once(logscan, gh)
    repo = publisher.REPOS["original"]
    if terminal_state == "merged_verified":
        gh.merge(repo)
    else:
        next(iter(gh.repos[repo]["pulls"].values()))["state"] = "closed"

    assert publisher.process_once(logscan, gh)
    assert len(logscan.receipts) == gh.pr_creations == 1
    assert logscan.receipts[0]["targets"]["original"]["state"] == terminal_state


def test_unrecorded_merge_with_wrong_main_bytes_is_rejected():
    logscan, gh = Logscan(images()), Github()
    logscan.crash = True
    with pytest.raises(KeyboardInterrupt):
        publisher.process_once(logscan, gh)
    repo = publisher.REPOS["original"]
    gh.merge(repo)
    original = gh.repos[repo]
    original["main"]["V/Images/Verified Person.jpg"] = b"changed"
    original["blobs"][git_blob(b"changed")] = b"changed"
    with pytest.raises(publisher.PublisherError, match="published_file_conflict"):
        publisher.process_once(logscan, gh)
    assert not logscan.receipts and gh.pr_creations == 1


def test_unknown_second_inventory_blocks_all_writes():
    logscan, gh = Logscan(images()), Github()
    gh.truncated_repo = publisher.REPOS["transparent"]
    with pytest.raises(publisher.PublisherError, match="incomplete_inventory"):
        publisher.process_once(logscan, gh)
    assert gh.calls
    assert all(method == "GET" for method, _ in gh.calls)


def test_closed_receipt_and_explicit_retry_keep_the_other_pr():
    logscan, gh = Logscan(images()), Github()
    publisher.process_once(logscan, gh)
    publisher.process_once(logscan, gh)
    original = gh.repos[publisher.REPOS["original"]]
    pr = next(iter(original["pulls"].values()))
    pr["state"] = "closed"

    publisher.process_once(logscan, gh)
    assert logscan.item["targets"]["original"]["state"] == "pr_closed"
    assert logscan.item["targets"]["transparent"]["state"] == "pr_open"
    assert gh.pr_creations == 2

    # This mock's next lease represents the Maintainer retry.
    publisher.process_once(logscan, gh)
    assert gh.pr_creations == 3
    assert logscan.item["targets"]["original"]["receipt"]["pr"] != pr["number"]
    assert original["pulls"][pr["number"]]["state"] == "closed"


def test_ambiguous_create_recovers_without_reposting(monkeypatch):
    logscan, gh = Logscan(images()), Github()
    request = gh.request

    def lose_create_response(method, path, payload=None):
        result = request(method, path, payload)
        if method == "POST" and path.endswith("/pulls"):
            raise publisher.PublisherError("remote_unavailable", defer=True)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(gh, "request", lose_create_response)
        with pytest.raises(publisher.PublisherError, match="remote_unavailable"):
            publisher.process_once(logscan, gh)
    assert not logscan.receipts and logscan.failure is None
    assert publisher.process_once(logscan, gh)
    assert gh.pr_creations == 1
    assert logscan.item["targets"]["original"]["state"] == "pr_open"


def test_default_branch_update_before_first_write_abandons_lease(monkeypatch):
    logscan, gh = Logscan(images()), Github()
    request = gh.request

    def move_original_main(method, path, payload=None):
        result = request(method, path, payload)
        if method == "GET" and path.startswith(
            "/repos/" + publisher.REPOS["transparent"] + "/pulls?"
        ):
            gh.repos[publisher.REPOS["original"]]["commit"] = "f" * 40
        return result

    monkeypatch.setattr(gh, "request", move_original_main)
    with pytest.raises(publisher.PublisherError, match="default_branch_changed"):
        publisher.process_once(logscan, gh)
    assert logscan.failure is None
    assert not any(method == "POST" for method, _ in gh.calls)


def test_merge_can_be_verified_after_main_advances():
    logscan, gh = Logscan(images()), Github()
    publisher.process_once(logscan, gh)
    publisher.process_once(logscan, gh)
    repo = publisher.REPOS["original"]
    gh.merge(repo)
    gh.repos[repo]["commit"] = "e" * 40
    publisher.process_once(logscan, gh)
    recorded = logscan.item["targets"]["original"]["receipt"]
    assert recorded["merge_commit"] == "9" * 40
    assert recorded["default_commit"] == "e" * 40


@pytest.mark.parametrize("recover_unrecorded", [False, True])
def test_pinned_logscan_routes_with_synthetic_artifacts(
    monkeypatch, tmp_path, recover_unrecorded
):
    """Run the actual Flask routes from the pinned source against an in-memory store."""
    import importlib.util
    import json
    import os
    import sqlite3
    import sys
    from contextlib import contextmanager
    from pathlib import Path
    from types import ModuleType
    from urllib.error import HTTPError, URLError

    contract_path = os.environ.get("LOGSCAN_PUBLICATION_CONTRACT")
    if not contract_path:
        pytest.skip(
            "Set LOGSCAN_PUBLICATION_CONTRACT to the pinned people_publication.py"
        )
    source = Path(contract_path).read_bytes().replace(b"\r\n", b"\n")
    assert (
        hashlib.sha256(source).hexdigest()
        == "1c4ee70e0a56eb523601ac242b286a6d6cc708c1ff1197ec7138f0ae07fef2d0"
    )
    from flask import Blueprint, Flask, jsonify

    class JobError(Exception):
        def __init__(self, message, status=409):
            super().__init__(message)
            self.status = status

    def encoded(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    # Load only the publication module. Its parent application supplies
    # authorization, verified results and blob storage at these seams.
    package = ModuleType("pinned_logscan")
    package.__path__ = []
    jobs = ModuleType("pinned_logscan.people_jobs")
    jobs.JobError = JobError
    jobs.encoded = encoded
    monkeypatch.setitem(sys.modules, package.__name__, package)
    monkeypatch.setitem(sys.modules, jobs.__name__, jobs)
    spec = importlib.util.spec_from_file_location(
        "pinned_logscan.people_publication", contract_path
    )
    contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contract)

    data = images()
    item = Logscan(data).item
    result = {
        "revision": item["revision"],
        "approval_binding": item["binding"],
        "outputs": {
            kind: {"sha256": value["sha256"]} for kind, value in item["targets"].items()
        },
    }
    manifest = {
        "name": item["name"],
        "inventory": {
            "primary": {"status": "missing"},
            "transparent": {"status": "missing"},
        },
    }
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    with db:
        db.execute("CREATE TABLE people_jobs (id TEXT, tmdb_id INTEGER, manifest TEXT)")
        db.execute(
            "INSERT INTO people_jobs VALUES (?,?,?)",
            (item["job_id"], item["tmdb_id"], encoded(manifest)),
        )
        db.execute(
            "CREATE TABLE people_result_approvals (job TEXT, revision TEXT, binding TEXT)"
        )
        db.execute(
            "INSERT INTO people_result_approvals VALUES (?,?,?)",
            (item["job_id"], item["revision"], encoded(item["binding"])),
        )

    class Store:
        @contextmanager
        def transaction(self, read=False):
            with db:
                yield db

        def blob(self, sha):
            return next(
                data[kind]
                for kind, value in result["outputs"].items()
                if value["sha256"] == sha
            )

    def verify(conn, job):
        return conn.execute(
            "SELECT * FROM people_jobs WHERE id=?", (job,)
        ).fetchone(), result

    app = Flask(__name__)
    app.register_error_handler(
        JobError, lambda err: (jsonify(error=str(err)), err.status)
    )
    routes = Blueprint("people", __name__)
    contract.register_publication_routes(
        routes, Store(), lambda: None, lambda **_: {"id": "maintainer"}, verify
    )
    app.register_blueprint(routes)
    secret = tmp_path / "logscan-token"
    secret.write_text("  " + "a" * 48 + "\n")
    monkeypatch.setenv("PEOPLE_PUBLISHER_TOKEN_FILE", str(secret))
    client = app.test_client()

    class FlaskOpener:
        lose_receipt = False

        def open(self, req, timeout):
            assert req.full_url.startswith("https://logscan.example.org/")
            if self.lose_receipt and req.full_url.endswith("/receipts"):
                self.lose_receipt = False
                raise URLError("receipt request interrupted")
            reply = client.open(
                urlsplit(req.full_url).path,
                method=req.get_method(),
                data=req.data,
                headers=dict(req.header_items()),
            )
            data = io.BytesIO(reply.data)
            if reply.status_code != 200:
                raise HTTPError(
                    req.full_url,
                    reply.status_code,
                    "test response",
                    reply.headers,
                    data,
                )
            return data

    def status():
        response = client.get(f"/api/people/jobs/{item['job_id']}/publication")
        return response.json["publication"]["status"]

    def interrupt_receipt(logscan, gh, pub):
        logscan.opener.lose_receipt = True
        with pytest.raises(publisher.PublisherError, match="remote_unavailable"):
            publisher.process_once(logscan, gh)
        assert status() == "publishing"
        with db:
            db.execute(
                "UPDATE people_publications SET lease_until=0 WHERE id=?", (pub,)
            )

    try:
        response = client.post(
            "/api/people/publications",
            json={
                "jobs": [{"job_id": item["job_id"], "revision": item["revision"]}],
                "confirmation": "publish",
            },
        )
        assert response.status_code == 200
        assert status() == "queued"
        pub = response.json["publications"][0]["id"]
        gh = Github()
        logscan = publisher.Transport(
            "https://logscan.example.org", publisher.read_secret(secret)
        )
        logscan.opener = FlaskOpener()
        transparent = gh.repos[publisher.REPOS["transparent"]]

        if recover_unrecorded:
            interrupt_receipt(logscan, gh, pub)
            gh.merge(publisher.REPOS["original"])
            publisher.process_once(logscan, gh)
            assert status() == "partially_merged"
            assert gh.pr_creations == 1
            interrupt_receipt(logscan, gh, pub)
        else:
            publisher.process_once(logscan, gh)
            assert status() == "queued"
            publisher.process_once(logscan, gh)
            assert status() == "awaiting_merge"
            gh.merge(publisher.REPOS["original"])
            publisher.process_once(logscan, gh)
            assert status() == "partially_merged"

        next(iter(transparent["pulls"].values()))["state"] = "closed"
        publisher.process_once(logscan, gh)
        assert status() == "needs_attention"
        assert gh.pr_creations == 2
        assert not publisher.process_once(logscan, gh)
        retry = client.post(
            f"/api/people/publications/{pub}/retry", json={"confirmation": "retry"}
        )
        assert retry.status_code == 200
        publisher.process_once(logscan, gh)
        assert status() == "partially_merged"
        gh.merge(publisher.REPOS["transparent"])
        publisher.process_once(logscan, gh)
        assert status() == "published"
        assert gh.pr_creations == 3
        assert not publisher.process_once(logscan, gh)
    finally:
        db.close()
