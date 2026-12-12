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


@pytest.fixture
def pinned_publication(monkeypatch):
    """Run the actual Flask routes from the pinned source against an in-memory store."""
    import importlib.util
    import json
    import os
    import sys
    from pathlib import Path
    from types import ModuleType

    contract_path = os.environ.get("LOGSCAN_PUBLICATION_CONTRACT")
    if not contract_path:
        pytest.skip(
            "Set LOGSCAN_PUBLICATION_CONTRACT to the pinned people_publication.py"
        )
    source = Path(contract_path).read_bytes().replace(b"\r\n", b"\n")
    assert (
        hashlib.sha256(source).hexdigest()
        == "f66e173a1a76e53c928a34f9f9279b9b58de05ef469da1c4a5a7b1d47f1f33c5"
    )
    batches = (
        Path(contract_path)
        .with_name("people_publication_batch.py")
        .read_bytes()
        .replace(b"\r\n", b"\n")
    )
    assert (
        hashlib.sha256(batches).hexdigest()
        == "b6688ec4f1d1f652bdf727672630f338aa40ac8b9a28eac936e16c9b07680260"
    )

    class JobError(Exception):
        def __init__(self, message, status=409):
            super().__init__(message)
            self.status = status

    def encoded(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    # Load only the publication module. Its parent application supplies
    # authorization, verified results and blob storage at these seams.
    package = ModuleType("pinned_logscan")
    package.__path__ = [str(Path(contract_path).parent)]
    jobs = ModuleType("pinned_logscan.people_jobs")
    jobs.JobError = JobError
    jobs.MAX_IMAGE_BYTES = 20 * 1024 * 1024
    jobs.encoded = encoded
    monkeypatch.setitem(sys.modules, package.__name__, package)
    monkeypatch.setitem(sys.modules, jobs.__name__, jobs)
    spec = importlib.util.spec_from_file_location(
        "pinned_logscan.people_publication", contract_path
    )
    contract = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, contract.__name__, contract)
    spec.loader.exec_module(contract)
    batch_spec = importlib.util.spec_from_file_location(
        "pinned_logscan.people_publication_batch",
        Path(contract_path).with_name("people_publication_batch.py"),
    )
    batch_module = importlib.util.module_from_spec(batch_spec)
    monkeypatch.setitem(sys.modules, batch_spec.name, batch_module)
    batch_spec.loader.exec_module(batch_module)
    return contract, JobError, encoded


@pytest.mark.parametrize("recover_unrecorded", [False, True])
def test_pinned_logscan_routes_with_synthetic_artifacts(
    monkeypatch, tmp_path, recover_unrecorded, pinned_publication
):
    import sqlite3
    from contextlib import contextmanager
    from urllib.error import HTTPError, URLError

    from flask import Blueprint, Flask, jsonify

    contract, JobError, encoded = pinned_publication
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

    def verify(conn, job, **options):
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


class BatchGithub:
    """In-memory GitHub trees, immutable commits and draft PR observations."""

    def __init__(self):
        self.repos = {}
        self.opens = []
        self.writes = []
        self.next_pr = 1
        for repo in publisher.REPOS.values():
            r = self.repos[repo] = {
                "trees": {},
                "commits": {},
                "refs": {},
                "blobs": {},
                "pulls": {},
            }
            r["refs"]["main"] = self.commit(r, self.tree(r, {}), None)

    @staticmethod
    def oid(value):
        import json

        return hashlib.sha1(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def tree(self, repo, files):
        sha = self.oid(files)
        repo["trees"][sha] = files.copy()
        return sha

    def commit(self, repo, tree, parent):
        sha = self.oid([tree, parent])
        repo["commits"][sha] = {"sha": sha, "tree": {"sha": tree}, "parent": parent}
        return sha

    def files(self, repo, commit):
        return repo["trees"][repo["commits"][commit]["tree"]["sha"]]

    def diff(self, repo, base, head):
        old, new = self.files(repo, base), self.files(repo, head)
        return [
            {
                "filename": name,
                "status": "modified" if name in old else "added",
                "sha": sha,
            }
            for name, sha in sorted(new.items())
            if old.get(name) != sha
        ]

    def request(self, method, path, payload=None):
        parsed = urlsplit(path)
        _, owner, repository, *parts = parsed.path.strip("/").split("/")
        name = f"{owner}/{repository}"
        repo = self.repos[name]
        suffix = "/".join(parts)
        if method == "POST":
            self.writes.append((name, suffix))
        if not suffix:
            return {"full_name": name, "default_branch": "main"}
        if suffix.startswith("git/ref/heads/"):
            branch = suffix.removeprefix("git/ref/heads/")
            if branch not in repo["refs"]:
                raise publisher.PublisherError("remote_http_error", 404)
            return {
                "ref": f"refs/heads/{branch}",
                "object": {"type": "commit", "sha": repo["refs"][branch]},
            }
        if suffix.startswith("git/commits/"):
            return repo["commits"][parts[-1]]
        if suffix.startswith("git/trees/"):
            sha = parts[-1]
            entries, directories = [], {}
            for name, oid in repo["trees"][sha].items():
                head, sep, rest = name.partition("/")
                if sep:
                    directories.setdefault(head, {})[rest] = oid
                else:
                    entries.append(
                        {"path": head, "type": "blob", "mode": "100644", "sha": oid}
                    )
            for directory, paths in directories.items():
                entries.append(
                    {
                        "path": directory,
                        "type": "tree",
                        "mode": "040000",
                        "sha": self.tree(repo, paths),
                    }
                )
            return {"sha": sha, "truncated": False, "tree": entries}
        if suffix == "git/blobs":
            data = base64.b64decode(payload["content"])
            sha = git_blob(data)
            repo["blobs"][sha] = data
            return {"sha": sha}
        if suffix.startswith("git/blobs/"):
            sha = parts[-1]
            data = repo["blobs"][sha]
            return {
                "sha": sha,
                "encoding": "base64",
                "size": len(data),
                "content": base64.b64encode(data).decode(),
            }
        if suffix == "git/trees":
            base = repo["trees"][payload["base_tree"]]
            additions = {item["path"]: item["sha"] for item in payload["tree"]}
            assert not base.keys() & additions.keys()
            return {"sha": self.tree(repo, {**base, **additions})}
        if suffix == "git/commits":
            return {"sha": self.commit(repo, payload["tree"], payload["parents"][0])}
        if suffix == "git/refs":
            branch = payload["ref"].removeprefix("refs/heads/")
            assert branch != "main" and branch not in repo["refs"]
            repo["refs"][branch] = payload["sha"]
            return {}
        if suffix.startswith("compare/"):
            base, head = parts[-1].split("...")
            current = head
            while current and current != base:
                current = repo["commits"][current]["parent"]
            if head == repo["refs"]["main"]:
                return {
                    "status": "ahead" if current == base else "diverged",
                    "merge_base_commit": {"sha": current},
                }
            return {
                "total_commits": 1,
                "commits": [{"sha": head}],
                "files": self.diff(repo, repo["commits"][head]["parent"], head),
            }
        if suffix == "pulls" and method == "GET":
            branch = parse_qs(parsed.query)["head"][0].split(":", 1)[1]
            return [pr for pr in repo["pulls"].values() if pr["head"]["ref"] == branch]
        if suffix == "pulls":
            assert payload["draft"] and payload["base"] == "main"
            branch = payload["head"]
            head = repo["refs"][branch]
            files = self.diff(repo, repo["commits"][head]["parent"], head)
            pr = {
                "number": self.next_pr,
                "state": "open",
                "merged": False,
                "merged_at": None,
                "files": files,
                "changed_files": len(files),
                "base": {"ref": "main", "repo": {"full_name": name}},
                "head": {"ref": branch, "sha": head, "repo": {"full_name": name}},
            }
            self.next_pr += 1
            self.opens.append((name, pr["number"], files))
            repo["pulls"][pr["number"]] = pr
            return copy.deepcopy(pr)
        if parts[0] == "pulls":
            pr = repo["pulls"][int(parts[1])]
            return copy.deepcopy(pr["files"] if len(parts) == 3 else pr)
        raise AssertionError((method, path))

    def merge(self, name, number):
        repo = self.repos[name]
        pr = repo["pulls"][number]
        prior = repo["refs"]["main"]
        files = self.files(repo, prior)
        updates = {file["filename"]: file["sha"] for file in pr["files"]}
        assert not files.keys() & updates.keys()
        commit = self.commit(repo, self.tree(repo, {**files, **updates}), prior)
        repo["refs"]["main"] = commit
        del repo["refs"][pr["head"]["ref"]]
        pr.update(
            state="closed",
            merged=True,
            merge_commit_sha=commit,
            merged_at="2026-12-12T12:00:00Z",
        )


@pytest.fixture
def batch_console(monkeypatch, tmp_path, pinned_publication):
    import json
    import sqlite3
    from contextlib import contextmanager
    from urllib.error import HTTPError, URLError

    from flask import Blueprint, Flask, jsonify

    contract, JobError, encoded = pinned_publication
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.row_factory = sqlite3.Row
    blobs, results = {}, {}
    with db:
        db.execute(
            "CREATE TABLE people_jobs (id TEXT, tmdb_id INTEGER, manifest TEXT, status TEXT, created INTEGER)"
        )
        db.execute(
            "CREATE TABLE people_result_approvals (job TEXT, revision TEXT, binding TEXT)"
        )
        db.execute("CREATE TABLE people_result_rejections (job TEXT)")
        for index, name in enumerate(("Ada", "Grace", "Katherine"), 1):
            data = images()
            template = Logscan(data).item
            jid = str(index) * 32
            for image in data.values():
                blobs[hashlib.sha256(image).hexdigest()] = image
            results[jid] = {
                "revision": template["revision"],
                "approval_binding": template["binding"],
                "outputs": {
                    kind: {
                        "sha256": template["targets"][kind]["sha256"],
                        "bytes": len(data[kind]),
                    }
                    for kind in publisher.KINDS
                },
            }
            manifest = {
                "name": name,
                "inventory": {
                    "primary": {"status": "missing"},
                    "transparent": {"status": "missing"},
                },
            }
            db.execute(
                "INSERT INTO people_jobs VALUES (?,?,?,'processed',?)",
                (jid, index, encoded(manifest), index),
            )
            db.execute(
                "INSERT INTO people_result_approvals VALUES (?,?,?)",
                (jid, template["revision"], encoded(template["binding"])),
            )

    class Store:
        @contextmanager
        def transaction(self, read=False):
            with db:
                yield db

        def blob(self, sha):
            return blobs[sha]

    def verify(conn, job, **options):
        return conn.execute(
            "SELECT * FROM people_jobs WHERE id=?", (job,)
        ).fetchone(), results[job]

    app = Flask(__name__)
    app.register_error_handler(
        JobError, lambda err: (jsonify(error=str(err)), err.status)
    )
    routes = Blueprint("people", __name__)
    contract.register_publication_routes(
        routes, Store(), lambda: None, lambda **_: {"id": "maintainer"}, verify
    )
    app.register_blueprint(routes)
    secret = tmp_path / "batch-token"
    secret.write_text("a" * 48)
    monkeypatch.setenv("PEOPLE_PUBLISHER_TOKEN_FILE", str(secret))
    client = app.test_client()

    class FlaskOpener:
        lose_results = False

        def open(self, req, timeout):
            if self.lose_results and req.full_url.endswith("/results"):
                self.lose_results = False
                raise URLError("batch receipt interrupted")
            reply = client.open(
                urlsplit(req.full_url).path,
                method=req.get_method(),
                data=req.data,
                headers=dict(req.header_items()),
            )
            body = io.BytesIO(reply.data)
            if reply.status_code != 200:
                raise HTTPError(
                    req.full_url,
                    reply.status_code,
                    json.dumps(reply.json),
                    reply.headers,
                    body,
                )
            return body

    logscan = publisher.Transport(
        "https://logscan.example.org", publisher.read_secret(secret)
    )
    logscan.opener = FlaskOpener()
    try:
        yield client, logscan, db
    finally:
        db.close()


def authorize_batch(client):
    selected = {"person_ids": [3, 1, 2]}
    preview = client.post("/api/people/publications/plan", json=selected)
    assert preview.status_code == 200 and preview.json["eligible"] == 3
    data = {"selection": selected, "fingerprint": preview.json["fingerprint"]}
    confirmation = client.post("/api/people/publications/confirm", json=data)
    assert confirmation.status_code == 200
    assert (
        client.post("/api/people/publications/confirm", json=data).json
        == confirmation.json
    )
    return confirmation.json


def test_shared_pr_restart_and_individual_retry(batch_console):
    from publisher_batches import process_batch

    client, logscan, db = batch_console
    assert authorize_batch(client)["pr_count"] == 2
    gh = BatchGithub()
    logscan.opener.lose_results = True
    with pytest.raises(publisher.PublisherError, match="remote_unavailable"):
        process_batch(logscan, gh)
    original, transparent = (publisher.REPOS[kind] for kind in publisher.KINDS)
    assert len(gh.opens) == 1 and len(gh.opens[0][2]) == 3
    gh.merge(original, gh.opens[0][1])
    with db:
        db.execute(
            "UPDATE people_publication_batches SET lease_until=0,observed=0 WHERE sealed=1"
        )
    assert process_batch(logscan, gh)
    assert len(gh.opens) == 1
    assert [row[0] for row in db.execute("SELECT status FROM people_publications")] == [
        "partially_merged"
    ] * 3

    assert process_batch(logscan, gh)
    assert len(gh.opens) == 2 and len(gh.opens[1][2]) == 3
    closed = gh.opens[1][1]
    gh.repos[transparent]["pulls"][closed]["state"] = "closed"
    assert process_batch(logscan, gh)
    assert [row[0] for row in db.execute("SELECT status FROM people_publications")] == [
        "needs_attention"
    ] * 3
    one = db.execute(
        "SELECT id FROM people_publications ORDER BY tmdb_id LIMIT 1"
    ).fetchone()[0]
    assert (
        client.post(
            f"/api/people/publications/{one}/retry", json={"confirmation": "retry"}
        ).status_code
        == 200
    )
    assert process_batch(logscan, gh)
    assert (
        len(gh.opens) == 3
        and gh.opens[2][0] == transparent
        and len(gh.opens[2][2]) == 1
    )
    gh.merge(transparent, gh.opens[2][1])
    assert process_batch(logscan, gh)
    assert [
        row[0]
        for row in db.execute("SELECT status FROM people_publications ORDER BY tmdb_id")
    ] == [
        "published",
        "needs_attention",
        "needs_attention",
    ]
    assert not process_batch(logscan, gh)


def test_publisher_splits_unsealed_batch_at_its_own_file_boundary(batch_console):
    from publisher_batches import process_batch

    client, logscan, db = batch_console
    assert authorize_batch(client)["pr_count"] == 2
    gh = BatchGithub()
    assert process_batch(logscan, gh, files=1)
    assert gh.writes == []
    assert (
        db.execute(
            "SELECT COUNT(*) FROM people_publication_batches WHERE status='split'"
        ).fetchone()[0]
        == 1
    )
    for _ in range(7):
        assert process_batch(logscan, gh, files=1)
    assert len(gh.opens) == 6 and all(len(files) == 1 for _, _, files in gh.opens)


def test_batch_collision_excludes_only_the_conflicting_person(batch_console):
    from publisher_batches import process_batch

    client, logscan, db = batch_console
    authorize_batch(client)
    gh = BatchGithub()
    original = publisher.REPOS["original"]
    repo = gh.repos[original]
    path = "A/Images/Ada.jpg"
    existing = git_blob(b"existing")
    repo["refs"]["main"] = gh.commit(
        repo, gh.tree(repo, {path: existing}), repo["refs"]["main"]
    )
    for _ in range(4):
        assert process_batch(logscan, gh)
    assert len(gh.opens) == 2 and all(len(files) == 2 for _, _, files in gh.opens)
    assert all(file["filename"] != path for _, _, files in gh.opens for file in files)
    assert (
        db.execute("SELECT status FROM people_publications WHERE tmdb_id=1").fetchone()[
            0
        ]
        == "needs_attention"
    )


def test_batch_fence_rejects_unsealed_writes_tampered_scope_and_expired_lease(
    batch_console,
):
    from publisher_batches import API

    client, logscan, db = batch_console
    authorize_batch(client)
    batch = logscan.request("POST", API + "/lease")["batch"]
    base = f"{API}/{batch['id']}"
    token = batch["lease"]
    with pytest.raises(publisher.PublisherError) as unauthorized:
        logscan.request("POST", base + "/write-check", {"visible": True}, lease=token)
    assert unauthorized.value.status == 409
    wrong = {member["publication"]: "f" * 40 for member in batch["members"]}
    with pytest.raises(publisher.PublisherError) as mismatch:
        logscan.request("POST", base + "/seal", {"blobs": wrong}, lease=token)
    assert mismatch.value.status == 409
    with db:
        db.execute(
            "UPDATE people_publication_batches SET lease_until=0,observed=0 WHERE id=?",
            (batch["id"],),
        )
    replacement = logscan.request("POST", API + "/lease")["batch"]
    assert replacement["id"] == batch["id"] and replacement["lease"] != token
    person = batch["members"][0]["publication"]
    with pytest.raises(publisher.PublisherError) as expired:
        logscan.request(
            "GET", f"{base}/artifacts/{person}/original", lease=token, binary=True
        )
    assert expired.value.status == 409


def pilot_batches(client, db):
    selection = {"person_ids": [1]}
    plan = client.post("/api/people/publications/plan", json=selection).json
    assert plan["eligible"] == 1
    result = client.post(
        "/api/people/publications/confirm",
        json={"selection": selection, "fingerprint": plan["fingerprint"]},
    )
    assert result.status_code == 200 and result.json["pr_count"] == 2
    person = db.execute("SELECT id FROM people_publications").fetchone()[0]
    batches = {
        row["kind"]: row["id"]
        for row in db.execute("SELECT id,kind FROM people_publication_batches")
    }
    return person, batches


@pytest.mark.parametrize("previous_split", [False, True])
def test_pilot_write_rejection_preserves_paired_batch_and_retry_history(
    batch_console, monkeypatch, previous_split
):
    from urllib.error import HTTPError

    from publisher_batches import API, process_batch

    client, logscan, db = batch_console
    person, batches = pilot_batches(client, db)
    gh = BatchGithub()
    real_request = gh.request
    original, transparent = batches["original"], batches["transparent"]

    class RulesRejection:
        def open(self, req, timeout):
            raise HTTPError(
                req.full_url,
                422,
                "synthetic provider text",
                {},
                io.BytesIO(b'{"message":"GH013: synthetic policy detail"}'),
            )

    transport = publisher.Transport(
        "https://api.github.com", "synthetic-token", github=True
    )
    transport.opener = RulesRejection()

    def reject_ref(method, path, payload=None):
        if method == "POST" and path.endswith("/git/refs"):
            return transport.request(method, path, payload)
        return real_request(method, path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(gh, "request", reject_ref)
        with pytest.raises(publisher.PublisherError) as failed:
            process_batch(logscan, gh, expected_batch=original)
    assert (failed.value.status, failed.value.endpoint, failed.value.reason) == (
        422,
        "github.ref_create",
        "repository_rules_rejected",
    )
    assert gh.opens == []
    assert (
        "logscan/batches/" + original + "/original"
        not in gh.repos[publisher.REPOS["original"]]["refs"]
    )

    if previous_split:
        batch = logscan.request("POST", API + "/lease")["batch"]
        assert batch["id"] == transparent
        # Reproduce the second transition already persisted by the old pilot image.
        logscan.request(
            "POST",
            f"{API}/{transparent}/split",
            {
                "files": 100,
                "bytes": 1_500_000_000,
                "exclude": {person: "publication_member_unavailable"},
            },
            lease=batch["lease"],
        )
    else:
        with pytest.raises(
            publisher.PublisherError, match="paired_batch_needs_attention"
        ) as blocked:
            process_batch(logscan, gh, expected_batch=transparent)
        assert blocked.value.defer
        assert (
            db.execute(
                "SELECT count(*) FROM people_publication_assignments WHERE error IS NOT NULL"
            ).fetchone()[0]
            == 1
        )
    states = {
        row["id"]: (row["status"], row["sealed"])
        for row in db.execute("SELECT id,status,sealed FROM people_publication_batches")
    }
    assert states == {
        original: ("attention", 1),
        transparent: ("split" if previous_split else "queued", 0),
    }
    events = db.execute(
        "SELECT count(*) FROM people_publication_events WHERE event='failed'"
    ).fetchone()[0]

    retried = client.post(
        f"/api/people/publications/{person}/retry", json={"confirmation": "retry"}
    )
    assert retried.status_code == 200
    assignments = dict(
        db.execute("SELECT kind,batch FROM people_publication_assignments")
    )
    assert assignments["original"] == original
    assert (assignments["transparent"] != transparent) == previous_split
    assert (
        db.execute(
            "SELECT count(*) FROM people_publication_events WHERE event='failed'"
        ).fetchone()[0]
        == events
    )
    # Simulate time passing for a blocked batch whose lease was left to expire.
    with db:
        db.execute(
            "UPDATE people_publication_batches SET lease_until=0 WHERE id=?",
            (transparent,),
        )
    assert process_batch(logscan, gh, expected_batch=original)
    assert process_batch(logscan, gh, expected_batch=assignments["transparent"])
    assert len(gh.opens) == 2
    assert (
        db.execute(
            "SELECT count(*) FROM people_publication_targets WHERE state='pr_open'"
        ).fetchone()[0]
        == 2
    )


@pytest.mark.parametrize("lost_endpoint,visible_prs", [("/git/refs", 0), ("/pulls", 1)])
def test_resume_partial_git_write_without_recreating_ref_or_pr(
    batch_console, monkeypatch, lost_endpoint, visible_prs
):
    from publisher_batches import process_batch

    client, logscan, db = batch_console
    _, batches = pilot_batches(client, db)
    batch = batches["original"]
    gh = BatchGithub()
    real_request = gh.request

    def lose_response(method, path, payload=None):
        response = real_request(method, path, payload)
        if method == "POST" and path.endswith(lost_endpoint):
            raise publisher.PublisherError("remote_unavailable", defer=True)
        return response

    with monkeypatch.context() as patch:
        patch.setattr(gh, "request", lose_response)
        with pytest.raises(publisher.PublisherError, match="remote_unavailable"):
            process_batch(logscan, gh, expected_batch=batch)
    assert len(gh.opens) == visible_prs

    with db:
        db.execute(
            "UPDATE people_publication_batches SET lease_until=0,observed=0 WHERE id=?",
            (batch,),
        )
    previous_writes = len(gh.writes)
    assert process_batch(logscan, gh, expected_batch=batch)
    assert len(gh.opens) == 1 and len(gh.writes) - previous_writes == 1 - visible_prs
    assert gh.writes.count((publisher.REPOS["original"], "git/refs")) == 1
    assert (
        db.execute(
            "SELECT state FROM people_publication_targets WHERE kind='original'"
        ).fetchone()[0]
        == "pr_open"
    )


def test_expected_batch_mismatch_stops_before_github(batch_console):
    from publisher_batches import process_batch

    client, logscan, db = batch_console
    _, batches = pilot_batches(client, db)
    gh = BatchGithub()
    with pytest.raises(
        publisher.PublisherError, match="expected_batch_not_leased"
    ) as failure:
        process_batch(logscan, gh, expected_batch=batches["transparent"])
    assert failure.value.defer and gh.writes == [] and gh.opens == []
    assert (
        db.execute(
            "SELECT count(*) FROM people_publication_batches WHERE sealed=1"
        ).fetchone()[0]
        == 0
    )


@pytest.mark.parametrize("status", [400, 409])
def test_logscan_write_check_rejection_is_diagnosed_before_github_writes(
    batch_console, monkeypatch, status
):
    from urllib.error import HTTPError

    from publisher_batches import process_batch

    client, logscan, db = batch_console
    _, batches = pilot_batches(client, db)
    original = batches["original"]
    gh = BatchGithub()
    actual_open = logscan.opener.open
    reason = (
        "invalid_write_check_payload"
        if status == 400
        else "paired_batch_needs_attention"
    )

    def reject_write_check(req, timeout):
        if req.full_url.endswith("/write-check"):
            response = {
                400: b'{"error":"Identify whether this write exposes the batch on GitHub."}',
                409: b'{"error":"A paired target needs attention before creating a new GitHub ref or PR."}',
            }[status]
            raise HTTPError(
                req.full_url, status, "synthetic rejection", {}, io.BytesIO(response)
            )
        return actual_open(req, timeout)

    monkeypatch.setattr(logscan.opener, "open", reject_write_check)
    with pytest.raises(publisher.PublisherError) as denied:
        process_batch(logscan, gh, expected_batch=original)
    assert (
        denied.value.method == "POST"
        and denied.value.endpoint == "logscan.batch.write_check"
    )
    assert denied.value.status == status and denied.value.reason == reason
    assert gh.writes == []
    batch = db.execute(
        "SELECT status,sealed FROM people_publication_batches WHERE id=?", (original,)
    ).fetchone()
    assert tuple(batch) == ("attention" if status == 400 else "queued", 1)
