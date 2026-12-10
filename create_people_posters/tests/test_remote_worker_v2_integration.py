"""Integration with Logscan's own validator; set LOGSCAN_SOURCE to its checkout."""
import contextlib
import hashlib
import io
import json
import os
import sys
import time
import types
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import pytest

from create_people_posters import remote_worker as worker
from create_people_posters import remote_worker_pipeline as pipeline


@pytest.fixture
def server(monkeypatch):
    source = os.environ.get("LOGSCAN_SOURCE")
    if not source:
        pytest.skip("Set LOGSCAN_SOURCE to the Logscan checkout for server validation")
    monkeypatch.syspath_prepend(source)
    support = types.ModuleType("logscan_web.support")
    support.PeopleAuthorizationError = type("PeopleAuthorizationError", (Exception,), {})
    support.people_cached_member = lambda *args, **kwargs: None
    support.people_job_member = lambda *args: None
    support.people_session_member = lambda *args: None
    monkeypatch.setitem(sys.modules, "logscan_web.support", support)
    from logscan_web.people_jobs import PeopleJobStore, JobError
    return PeopleJobStore, JobError


def png_jpeg_outputs(work):
    from PIL import Image
    work.mkdir(parents=True)
    Image.new("RGB", (1000, 1500), "blue").save(work / "original.jpg", "JPEG")
    im = Image.new("RGBA", (1000, 1500), "blue")
    im.paste((0, 0, 0, 0), (0, 0, 150, 1500))
    im.save(work / "transparent.png")


class ServerClient:
    def __init__(self, store_cls, lease, sources, data):
        self.token = lease["worker_id"] + "." + "b" * 43
        self.lease, self.sources, self.data = lease, sources, data
        self.results = []
        self.failures = []
        self.row = {"attempts": 1, "tmdb_id": lease["manifest"]["tmdb_id"], "input_sha": sources[0]["sha256"],
                    "manifest": worker.canonical(lease["manifest"]).decode(), "worker": lease["worker_id"],
                    "status": "leased", "result": None}
        self.store_cls = store_cls

    def json(self, path, value, **kwargs):
        if path.endswith("/heartbeat"):
            return {"lease_seconds": 300}
        if path.endswith("/failure"):
            self.failures.append(value)
            return {"recorded": True}
        raise AssertionError(path)

    def request(self, method, path, **kwargs):
        if path.endswith("/candidates"):
            return json.dumps({"sources": self.sources}).encode()
        if "/inputs/" in path:
            return self.data[int(path.rsplit("/", 1)[1])]
        if path.endswith("/result"):
            msg = BytesParser(policy=default).parsebytes(("Content-Type: " + kwargs["content_type"] + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + kwargs["body"])
            parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.iter_parts()}
            evidence = json.loads(parts["evidence"])
            outer = self
            class FakeStore:
                validate_evaluations = self.store_cls.validate_evaluations
                complete = self.store_cls.complete
                @contextlib.contextmanager
                def transaction(self, **kwargs):
                    yield self
                def leased(self, *args, **kwargs): return outer.row
                def candidates(self, *args): return outer.sources
                def save_blob(self, data): pass
                def event(self, *args): pass
                def execute(self, sql, params):
                    outer.row["status"], outer.row["result"] = params[:2]
            result = FakeStore().complete(self.lease["manifest"]["job_id"], self.token, self.lease["lease_token"],
                                          parts.get("original"), parts.get("transparent"), evidence)
            self.results.append((evidence, parts, result))
            return json.dumps({"approved": False, "published": False}).encode()
        raise AssertionError(path)


def lease_and_client(server, mode="automatic_recovery"):
    pins = json.loads(pipeline.PINS.read_text(encoding="utf-8-sig"))["files"]
    data = [b"primary"]
    sources = [{"sha256": hashlib.sha256(data[0]).hexdigest(), "bytes": len(data[0]), "format": "JPEG",
                "provenance": {"kind": "submitted", "tmdb_id": 777}}]
    manifest = {"version": 2, "job_id": "c" * 32, "tmdb_id": 777, "input": {k: v for k, v in sources[0].items() if k != "provenance"},
                "alternates": [], "contract": pipeline.CONTRACT,
                "models": {"ddcolor": pins["ddcolor/pytorch_model.bin"], "birefnet-portrait": pins["rembg/models/birefnet-portrait/birefnet-portrait.onnx"]},
                "targets": {"original": "Kometa-Team/People-Images-1500", "transparent": "Kometa-Team/People-Images-transparent-1500"},
                "required_capabilities": ["cpu", "high-memory", "people-source-only", "people-candidate-recovery-v2"],
                "processing_policy": {"mode": mode, "max_candidates": 1 if mode == "strict_source" else 13,
                                      "discovery": "tmdb_person_profiles", "qa_checks": ["alpha", "color", "face_crop", "head_chop"],
                                      "required_qa": ["alpha", "color", "head_chop"]}}
    lease = {"manifest": manifest, "manifest_sha256": hashlib.sha256(worker.canonical(manifest)).hexdigest(),
             "worker_id": "a" * 32, "lease_token": "d" * 43, "attempt": 1, "expires_at": time.time() + 300}
    return lease, ServerClient(server[0], lease, sources, data)


@pytest.mark.parametrize("mode,rejected", [("automatic_recovery", False), ("strict_source", True), ("automatic_recovery", True)])
def test_main_path_success_and_no_output_review(server, tmp_path, mode, rejected):
    lease, client = lease_and_client(server, mode)
    def process(sources, work, cache, **kwargs):
        if rejected:
            raise pipeline.CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed", "face_crop": "unavailable"})
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
    evidence, parts, _ = client.results[0]
    assert evidence["processing_outcome"] == ("exhausted" if rejected and mode == "strict_source" else "requires_review" if rejected else "succeeded")
    assert ("original" in parts) is not rejected and ("transparent" in parts) is not rejected


def test_invalid_evidence_rejected_by_real_server_validator(server):
    lease, client = lease_and_client(server)
    class Fake:
        candidates = lambda self, db, row: client.sources
    with pytest.raises(server[1]):
        server[0].validate_evaluations(Fake(), None, client.row, {"processing_outcome": "succeeded", "candidate_evaluations": []})


def test_explicit_head_chop_override_runs_worker_and_real_server_validator(server, tmp_path):
    lease, client = lease_and_client(server, "strict_source")
    manifest = lease["manifest"]
    manifest["processing_policy"]["head_chop_override"] = {"revision": "e" * 64, "source_sha256": manifest["input"]["sha256"]}
    manifest["required_capabilities"].append("people-headchop-review-v1")
    lease["manifest_sha256"] = hashlib.sha256(worker.canonical(manifest)).hexdigest()
    client.row["manifest"] = worker.canonical(manifest).decode()
    client.row["override_of"] = "f" * 32
    def process(sources, work, cache, **kwargs):
        assert kwargs["allow_head_chop"] is True
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": [], "edge_issues": ["top"]}
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
    evidence, parts, _ = client.results[0]
    assert evidence["candidate_evaluations"][0]["reason"] == "head_chop_override"
    assert evidence["candidate_evaluations"][0]["qa"]["head_chop"] == "failed"
    assert "original" in parts and "transparent" in parts


def test_verified_alternate_succeeds(server, tmp_path, monkeypatch):
    from create_people_posters import remote_worker_tmdb as tmdb
    lease, client = lease_and_client(server)
    image = b"alternate"
    alternate = {"sha256": hashlib.sha256(image).hexdigest(), "bytes": len(image), "format": "JPEG",
                 "provenance": {"kind": "tmdb", "tmdb_id": 777, "path": "/photo.jpg"}}
    monkeypatch.setattr(tmdb, "discover", lambda person, key: ["/photo.jpg"])
    monkeypatch.setattr(tmdb, "profile_hash", lambda path, **kwargs: alternate["sha256"])
    old_json = client.json
    def register(path, payload, **kwargs):
        if not path.endswith("/candidates"):
            return old_json(path, payload, **kwargs)
        assert payload == {"path": "/photo.jpg", "sha256": alternate["sha256"]}
        client.sources.append(alternate)
        client.data.append(image)
        return {"source": alternate}
    monkeypatch.setattr(client, "json", register)
    def process(sources, work, cache, **kwargs):
        if sources[0].read_bytes() == b"primary":
            raise pipeline.CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed", "face_crop": "unavailable"})
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process, tmdb_key="a" * 32)
    evidence, _, _ = client.results[0]
    assert [item["decision"] for item in evidence["candidate_evaluations"]] == ["rejected", "accepted"]
    assert evidence["selected_input_sha256"] == alternate["sha256"]


@pytest.mark.parametrize("registered", [False, True])
def test_recovery_registration_unavailable_preserves_rejection_for_review(server, tmp_path, monkeypatch, registered):
    from create_people_posters import remote_worker_tmdb as tmdb
    lease, client = lease_and_client(server)
    alternate_data = b"alternate"
    alternate = {"sha256": hashlib.sha256(alternate_data).hexdigest(), "bytes": len(alternate_data), "format": "JPEG",
                 "provenance": {"kind": "tmdb", "tmdb_id": 777, "path": "/photo.jpg"}}
    monkeypatch.setattr(tmdb, "discover", lambda *args: ["/photo.jpg"])
    def register(*args):
        if registered:
            client.sources.append(alternate)
            client.data.append(alternate_data)
        raise worker.ProtocolError("sensitive upstream detail", category="unavailable")
    monkeypatch.setattr(tmdb, "register_and_fetch", register)
    def reject(*args, **kwargs):
        raise pipeline.CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed", "face_crop": "unavailable"}, {"edge_issues": ["top"]})
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=reject, tmdb_key="a" * 32)
    evidence, parts, _ = client.results[0]
    assert evidence["processing_outcome"] == "requires_review"
    assert evidence["candidate_evaluations"][0]["reason"] == "head_chop"
    assert evidence["candidate_details"][0]["processing"]["edge_issues"] == ["top"]
    assert len(evidence["candidate_evaluations"]) == 1 + registered
    assert "original" not in parts and "transparent" not in parts
    assert not client.failures


def test_v2_unexpected_failure_is_recorded_without_sensitive_diagnostics(server, tmp_path, capsys):
    lease, client = lease_and_client(server)
    def fail(*args, **kwargs):
        raise RuntimeError("sensitive credential must not be printed")
    with pytest.raises(RuntimeError):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=fail)
    assert client.failures == [{"outcome": "failed"}]
    assert "sensitive credential" not in capsys.readouterr().out


def test_v2_transient_transport_failure_uses_bounded_retry(server, tmp_path):
    lease, client = lease_and_client(server)
    def fail(*args, **kwargs):
        raise worker.ProtocolError("transport unavailable", category="unavailable")
    with pytest.raises(worker.ProtocolError):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=fail)
    assert client.failures == [{"outcome": "interrupted"}]


def test_v2_fenced_attempt_never_submits_failure(server, tmp_path, monkeypatch):
    import threading
    lease, client = lease_and_client(server)
    class FencedHeartbeat:
        def __init__(self, *args): self.cancel = threading.Event()
        def __enter__(self): return self
        def __exit__(self, *args): pass
    instance = FencedHeartbeat()
    monkeypatch.setattr(worker, "Heartbeat", lambda *args: instance)
    def fail(*args, **kwargs):
        instance.cancel.set()
        raise InterruptedError("fenced")
    with pytest.raises(InterruptedError):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=fail)
    assert not client.failures and not client.results


def test_strict_source_never_discovers(server, tmp_path, monkeypatch):
    from create_people_posters import remote_worker_tmdb as tmdb
    lease, client = lease_and_client(server, "strict_source")
    monkeypatch.setattr(tmdb, "discover", lambda *args: pytest.fail("strict source attempted discovery"))
    def process(*args, **kwargs):
        raise pipeline.CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed", "face_crop": "unavailable"})
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process, tmdb_key="a" * 32)
    assert len(client.results[0][0]["candidate_evaluations"]) == 1


def test_cancellation_prevents_upload(server, tmp_path):
    lease, client = lease_and_client(server)
    def process(sources, work, cache, *, cancel_event):
        cancel_event.set()
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    with pytest.raises(InterruptedError):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
    assert not client.results


def test_all_verified_candidates_rejected_without_outputs(server, tmp_path, monkeypatch):
    from create_people_posters import remote_worker_tmdb as tmdb
    lease, client = lease_and_client(server)
    image = b"alternate"
    alternate = {"sha256": hashlib.sha256(image).hexdigest(), "bytes": len(image), "format": "JPEG",
                 "provenance": {"kind": "tmdb", "tmdb_id": 777, "path": "/photo.jpg"}}
    monkeypatch.setattr(tmdb, "discover", lambda person, key: ["/photo.jpg"])
    def register(*args):
        client.sources.append(alternate)
        client.data.append(image)
        return 1, alternate, image
    monkeypatch.setattr(tmdb, "register_and_fetch", register)
    def reject(*args, **kwargs):
        raise pipeline.CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed", "face_crop": "unavailable"})
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=reject, tmdb_key="a" * 32)
    evidence, parts, _ = client.results[0]
    assert evidence["processing_outcome"] == "exhausted"
    assert len(evidence["candidate_evaluations"]) == 2
    assert "original" not in parts and "transparent" not in parts


def test_stage_budget_exhaustion_yields_review_before_lease_expiry(server, tmp_path, monkeypatch):
    import threading
    lease, client = lease_and_client(server)
    class ImmediateBudget:
        def __init__(self, *args):
            self.expired, self.cancel = threading.Event(), threading.Event()
            self.expired.set()
            self.cancel.set()
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setattr(worker, "ProcessingBudget", ImmediateBudget)
    def processing(sources, work, cache, **kwargs):
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=processing)
    evidence, parts, _ = client.results[0]
    assert evidence["processing_outcome"] == "requires_review"
    assert evidence["candidate_evaluations"][0]["reason"] == "qa_unavailable"
    assert "original" not in parts and "transparent" not in parts


def test_expired_initial_lease_cannot_process_or_upload(server, tmp_path):
    lease, client = lease_and_client(server)
    lease["expires_at"] = time.time() - 1
    with pytest.raises(worker.ProtocolError, match="expired"):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache",
                             pipeline=lambda *args, **kwargs: pytest.fail("expired lease processed"))
    assert not client.results


def test_result_retry_is_identical_after_lost_acknowledgement(server, tmp_path, monkeypatch):
    lease, client = lease_and_client(server)
    real = client.request
    payloads = []
    def request(method, path, **kwargs):
        if path.endswith("/result"):
            payloads.append(kwargs["body"])
            if len(payloads) == 1:
                real(method, path, **kwargs)  # Server commits; only the acknowledgement is lost.
                raise worker.ProtocolError("simulated transport loss")
        return real(method, path, **kwargs)
    monkeypatch.setattr(client, "request", request)
    def process(sources, work, cache, **kwargs):
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
    assert len(payloads) == 2 and payloads[0] == payloads[1] and len(client.results) == 2
    assert client.results[0][2]["revision"] == client.results[1][2]["revision"]


def test_real_server_fences_expired_attempt(server):
    store_cls, error = server
    token = "d" * 43
    row = {"worker": "a" * 32, "token": hashlib.sha256(token.encode()).hexdigest(),
           "status": "leased", "expires": time.time() - 1, "started": time.time() - 301}
    class Cursor:
        def fetchone(self): return row
    class DB:
        def execute(self, *args): return Cursor()
    class Store:
        def worker(self, db, credential): return {"id": "a" * 32}
    with pytest.raises(error, match="stale"):
        store_cls.leased(Store(), DB(), "c" * 32, "credential", token)


def test_v2_worker_through_local_http_to_logscan_validator(server, tmp_path, monkeypatch):
    import http.client
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    lease, backend = lease_and_client(server)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            body = backend.request("GET", self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            content = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.endswith("/heartbeat"):
                body = json.dumps(backend.json(self.path, {})).encode()
            else:
                body = backend.request("POST", self.path, body=content, content_type=self.headers["Content-Type"])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(worker, "PublicTLS", lambda *args, **kwargs: http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5))
    client = worker.Client("https://example.com", backend.token)
    def process(sources, work, cache, **kwargs):
        png_jpeg_outputs(work)
        return {"face_check_available": False, "face_issues": []}
    try:
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
        assert backend.results[0][2]["outcome"] == "succeeded"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_candidate_limit_does_not_claim_all_tmdb_photos_exhausted(server, tmp_path, monkeypatch):
    from create_people_posters import remote_worker_tmdb as tmdb
    lease, client = lease_and_client(server)
    paths = [f"/candidate{i}.jpg" for i in range(20)]
    monkeypatch.setattr(tmdb, "discover", lambda person, key: paths)
    def register(_client, _lease, path):
        image = path.encode()
        source = {"sha256": hashlib.sha256(image).hexdigest(), "bytes": len(image), "format": "JPEG",
                  "provenance": {"kind": "tmdb", "tmdb_id": 777, "path": path}}
        client.sources.append(source)
        client.data.append(image)
        return len(client.sources) - 1, source, image
    monkeypatch.setattr(tmdb, "register_and_fetch", register)
    def reject(*args, **kwargs):
        raise pipeline.CandidateRejected("noncolor", {"head_chop": "unavailable", "color": "failed", "alpha": "unavailable", "face_crop": "unavailable"})
    worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=reject, tmdb_key="a" * 32)
    evidence, parts, _ = client.results[0]
    assert len(evidence["candidate_evaluations"]) == 13
    assert evidence["processing_outcome"] == "requires_review"
    assert "original" not in parts and "transparent" not in parts
