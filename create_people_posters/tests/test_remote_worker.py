"""Focused worker transport, fencing and offline adapter tests; no model loads."""

import copy
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from create_people_posters import remote_worker as worker
from create_people_posters import remote_worker_pipeline as pipeline
from create_people_posters.people_diagnostics import DiagnosticError
from create_people_posters.people_process import run_process

TOKEN = "a" * 32 + "." + "b" * 43


@pytest.fixture
def lease():
    pins = json.loads(pipeline.PINS.read_text(encoding="utf-8-sig"))["files"]
    manifest = {
        "version": 1,
        "job_id": "c" * 32,
        "tmdb_id": 777,
        "contract": pipeline.CONTRACT,
        "models": {
            "ddcolor": pins["ddcolor/pytorch_model.bin"],
            "birefnet-portrait": pins["rembg/models/birefnet-portrait/birefnet-portrait.onnx"],
        },
        "input": {"sha256": hashlib.sha256(b"input").hexdigest(), "bytes": 5, "format": "JPEG"},
        "targets": {
            "original": "Kometa-Team/People-Images-1500",
            "transparent": "Kometa-Team/People-Images-transparent-1500",
        },
    }
    return {
        "manifest": manifest,
        "worker_id": "a" * 32,
        "attempt": 1,
        "lease_token": "d" * 43,
        "manifest_sha256": hashlib.sha256(worker.canonical(manifest)).hexdigest(),
    }


def test_exact_lease_and_manifest_are_accepted(lease):
    assert worker.validate_lease(lease, "a" * 32)["tmdb_id"] == 777


def test_held_authorization_preserves_server_poll_delay():
    assert worker.polling_delay({"lease": None, "held": "reauthorization_required", "retry_after": 60}) == 60
    for invalid in (None, 0, -1, 301, True, "60"):
        with pytest.raises(worker.ProtocolError):
            worker.polling_delay({"retry_after": invalid})


def test_processing_budget_stops_running_subprocess(tmp_path):
    cancel = threading.Event()
    with worker.ProcessingBudget(cancel, time.monotonic() + 0.4) as budget:
        with pytest.raises(DiagnosticError):
            run_process([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path,
                        cancel_event=budget.cancel, timeout=10)
        assert budget.expired.is_set() and not cancel.is_set()


@pytest.mark.parametrize("allow_head_chop", [False, True])
@pytest.mark.parametrize("stage,reason,failed", [("ddcolor", "noncolor", "color"), ("rembg", "invalid_alpha", "alpha")])
def test_v2_quality_failure_is_candidate_rejection(tmp_path, monkeypatch, stage, reason, failed, allow_head_chop):
    from types import SimpleNamespace
    from create_people_posters import people_process
    source = tmp_path / "source.jpg"
    source.write_bytes(b"source")
    monkeypatch.setattr(pipeline, "verify_cache", lambda cache: {"files": {}})
    def fake_process(argv, **kwargs):
        operation = argv[argv.index("--stage") + 1]
        work = worker.Path(argv[argv.index("--work") + 1])
        (work / f"{operation}.json").write_text(json.dumps({"quality_failure": reason} if operation == stage else {}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(people_process, "run_process", fake_process)
    with pytest.raises(pipeline.CandidateRejected) as failure:
        pipeline.run_pipeline([source], tmp_path / "work", tmp_path / "cache", quality_evidence=True, allow_head_chop=allow_head_chop)
    assert failure.value.reason == reason and failure.value.qa[failed] == "failed"


@pytest.mark.parametrize(
    "change",
    [
        "worker_id",
        "attempt",
        "lease_token",
        "manifest_sha256",
        "tmdb_id",
        "job_id",
        "models",
        "targets",
        "bytes",
        "sha256",
    ],
)
def test_wrong_identity_contract_or_source_fails_closed(lease, change):
    altered = copy.deepcopy(lease)
    if change in altered:
        altered[change] = "wrong"
    elif change in {"bytes", "sha256"}:
        altered["manifest"]["input"][change] = -1 if change == "bytes" else "../escape"
    else:
        altered["manifest"][change] = "wrong"
    if change not in lease:
        altered["manifest_sha256"] = hashlib.sha256(worker.canonical(altered["manifest"])).hexdigest()
    with pytest.raises(worker.ProtocolError):
        worker.validate_lease(altered, "a" * 32)


@pytest.mark.parametrize(
    "origin",
    [
        "http://example.com",
        "https://127.0.0.1",
        "https://[::1]",
        "https://10.0.0.1",
        "https://u:p@example.com",
        "https://example.com/path",
        "https://example.com:444",
        "https://example.com?url=private",
    ],
)
def test_nonpublic_or_ambiguous_origins_are_rejected(origin):
    with pytest.raises(ValueError):
        worker.Client(origin, TOKEN)


def test_mixed_public_private_dns_answers_are_rejected(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in ("1.1.1.1", "192.168.1.1")
        ],
    )
    with pytest.raises(worker.ProtocolError, match="public"):
        worker.PublicTLS("example.com").connect()


@pytest.mark.parametrize("status", [301, 302, 307, 401, 403, 409, 503])
def test_redirects_revocation_stale_and_server_errors_are_not_followed(monkeypatch, status):
    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return type("Response", (), {"status": status})()

        def close(self):
            pass

    monkeypatch.setattr(worker, "PublicTLS", Connection)
    with pytest.raises(worker.ProtocolError, match=str(status)):
        worker.Client("https://example.com", TOKEN).json("/api/people-worker/lease", {})


def test_no_arbitrary_api_routes_or_urls():
    client = worker.Client("https://example.com", TOKEN)
    for route in (
        "https://evil.com",
        "/api/people-worker/jobs/../../admin",
        "/api/people/tmdb-777/claim",
        "/api/people-worker/lease?url=http://private",
    ):
        with pytest.raises(ValueError):
            client.request("GET", route)


def test_credential_is_private_regular_and_not_logged(tmp_path):
    path = tmp_path / "credential"
    path.write_text(TOKEN)
    path.chmod(0o600)
    assert worker.credential_file(path) == TOKEN
    path.write_text("invalid credential")
    with pytest.raises(ValueError):
        worker.credential_file(path)
    if os.name == "posix":
        path.write_text(TOKEN)
        path.chmod(0o644)
        with pytest.raises(ValueError):
            worker.credential_file(path)


def test_short_or_uncertain_heartbeat_never_authorizes_processing(lease):
    class Client:
        def json(self, *args, **kwargs):
            return {"lease_seconds": 10}

    with pytest.raises(worker.ProtocolError, match="lifetime"), worker.Heartbeat(Client(), lease):
        pytest.fail("An almost-expired lease started work")


def test_lease_loss_terminates_existing_guarded_subprocess(tmp_path):
    cancel = threading.Event()
    timer = threading.Timer(0.4, cancel.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(DiagnosticError):
            run_process(
                [sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, cancel_event=cancel, timeout=15
            )
    finally:
        timer.cancel()
    assert time.monotonic() - started < 8


@pytest.mark.parametrize("relative", [False, True])
def test_pipeline_cli_uses_one_guard_worker_and_rejects_missing_cache(tmp_path, relative):
    cache = tmp_path / "cache"
    cache.mkdir()
    result = subprocess.run(
        [sys.executable, "create_people_posters/remote_worker_pipeline.py" if relative else str(pipeline.ROOT / "remote_worker_pipeline.py"), "--cache", str(cache), "--check-models"],
        cwd=pipeline.ROOT.parent,
        capture_output=True,
        text=True,
        timeout=10,
        env=dict(os.environ, PEOPLE_CONFIG_DIR=str(tmp_path)),
    )
    assert result.returncode != 0
    assert "error_category=invalid_data" in result.stderr
    assert result.stderr.count("correlation_id=") == 1
    assert "ModuleNotFoundError" not in result.stderr


def test_model_environment_excludes_worker_discord_publication_and_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "private-fixture")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "private-fixture")
    monkeypatch.setenv("PEOPLE_WORKER_TOKEN", "private-fixture")
    monkeypatch.setenv("PYTHONPATH", "untrusted-import-path")
    env = pipeline.stage_environment(tmp_path, tmp_path / "cache")
    assert not any(key in env for key in ("GITHUB_TOKEN", "DISCORD_BOT_TOKEN", "PEOPLE_WORKER_TOKEN", "PYTHONPATH"))
    assert env["COLORIZE_DEVICE"] == "cpu" and env["PEOPLE_OUTPUT_CONTRACT"] == pipeline.CONTRACT


def test_cache_tamper_and_unlisted_executable_sources_rejected(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    vendor = cache / "vendor" / "DDColor"
    vendor.mkdir(parents=True)
    paths = {"vendor/DDColor/model.py": b"trusted code", "ddcolor/pytorch_model.bin": b"trusted weights"}
    for relative, content in paths.items():
        path = cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    pins = tmp_path / "pins.json"
    pins.write_text(json.dumps({"files": {key: hashlib.sha256(value).hexdigest() for key, value in paths.items()}}))
    monkeypatch.setattr(pipeline, "PINS", pins)
    pipeline.verify_cache(cache)
    (vendor / "extra.py").write_text("unreviewed")
    with pytest.raises(ValueError):
        pipeline.verify_cache(cache)
    (vendor / "extra.py").unlink()
    (vendor / "model.py").write_text("tampered")
    with pytest.raises(ValueError, match="identity"):
        pipeline.verify_cache(cache)


def test_cache_symlink_substitution_rejected(tmp_path, monkeypatch):
    target, link = tmp_path / "target", tmp_path / "link"
    target.mkdir()
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        if os.name == "nt" and getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable; native Linux exercises this case")
        raise
    with pytest.raises(ValueError, match="Symlink"):
        pipeline.verify_cache(link)


def test_small_memory_allocation_rejected(monkeypatch):
    import psutil

    monkeypatch.setattr(psutil, "virtual_memory", lambda: type("Memory", (), {"total": 4 * 1024**3})())
    with pytest.raises(ValueError, match="10 GiB"):
        worker.memory_preflight()


class FakeClient:
    token = TOKEN

    def __init__(self, lease):
        self.lease, self.uploads, self.failures = lease, [], []

    def json(self, route, value, **kwargs):
        if route.endswith("/heartbeat"):
            return {"lease_seconds": 300}
        self.failures.append(value)
        return {"recorded": True}

    def request(self, method, route, **kwargs):
        if method == "GET":
            return b"input"
        self.uploads.append(kwargs["body"])
        if len(self.uploads) == 1:
            raise worker.ProtocolError("Lost upload acknowledgement")
        return b'{"approved":false,"published":false}'


def test_upload_retry_is_identical_and_never_claims_approval(tmp_path, lease):
    client = FakeClient(lease)

    def process(sources, work, cache, **kwargs):
        assert sources[0].read_bytes() == b"input"
        work.mkdir()
        (work / "original.jpg").write_bytes(b"jpeg-fixture")
        (work / "transparent.png").write_bytes(b"png-fixture")
        return {
            "contract": pipeline.CONTRACT,
            "models": lease["manifest"]["models"],
            "selected_input_sha256": lease["manifest"]["input"]["sha256"],
        }

    assert worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process) == "c" * 32
    assert client.uploads[0] == client.uploads[1] and not client.failures
    assert len(list((tmp_path / "scratch").glob("*/acknowledged.json"))) == 1


def test_input_tamper_never_reaches_models(tmp_path, lease):
    client = FakeClient(lease)
    lease["manifest"]["input"]["sha256"] = "0" * 64
    lease["manifest_sha256"] = hashlib.sha256(worker.canonical(lease["manifest"])).hexdigest()
    with pytest.raises(ValueError, match="hash"):
        worker.process_lease(
            client,
            lease,
            tmp_path / "scratch",
            tmp_path / "cache",
            pipeline=lambda *args, **kwargs: pytest.fail("Tampered input processed"),
        )
    assert client.failures == [{"outcome": "failed"}] and not client.uploads


def test_revocation_or_failed_heartbeat_cancels_active_processing(lease, monkeypatch):
    class Client:
        calls = 0

        def json(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"lease_seconds": 300}
            raise worker.ProtocolError("Revoked or unavailable")

    monkeypatch.setattr(worker, "HEARTBEAT_INTERVAL", 0.01)
    with worker.Heartbeat(Client(), lease) as heartbeat:
        assert heartbeat.cancel.wait(2)


@pytest.mark.parametrize("outcome", ["oom", "invalid_output", "interrupted"])
def test_failure_classification_is_bounded_and_preserves_terminal_state(tmp_path, lease, outcome):
    client = FakeClient(lease)

    def fail(*args, **kwargs):
        if outcome == "interrupted":
            raise InterruptedError("fixture")
        raise pipeline.ProcessingError("rembg", -9 if outcome == "oom" else 1)

    with pytest.raises((InterruptedError, pipeline.ProcessingError)):
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=fail)
    assert client.failures == [{"outcome": outcome}]
    assert len(list((tmp_path / "scratch").glob("*/acknowledged.json"))) == 1


def test_transport_response_size_is_bounded(monkeypatch):
    class Response:
        status = 200

        def read(self, length):
            return b"x" * length

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(worker, "PublicTLS", Connection)
    with pytest.raises(worker.ProtocolError, match="bound"):
        worker.Client("https://example.com", TOKEN).request("POST", "/api/people-worker/lease", limit=100)


def test_scratch_retention_preserves_interrupted_unknown_and_latest_terminal(tmp_path):
    for index in range(5):
        run = tmp_path / (str(index) * 32 + "-1-abcdef12")
        run.mkdir()
        if index != 4:
            (run / "acknowledged.json").write_text('{"worker_owned_terminal":true}')
        os.utime(run, (index + 1, index + 1))
    (tmp_path / "operator-data").mkdir()
    worker.prepare_scratch(tmp_path)
    assert (tmp_path / ("4" * 32 + "-1-abcdef12")).is_dir()
    assert (tmp_path / "operator-data").is_dir()
    assert not (tmp_path / ("0" * 32 + "-1-abcdef12")).exists()


@pytest.mark.parametrize("recovered", [True, False])
def test_existing_edge_warnings_use_only_manifest_selected_recovery_sources(tmp_path, monkeypatch, recovered):
    from types import SimpleNamespace
    from create_people_posters import people_process

    sources = [tmp_path / "first.image", tmp_path / "second.image"]
    for index, source in enumerate(sources):
        source.write_bytes(str(index).encode())
    pins = {
        "files": {
            "ddcolor/pytorch_model.bin": "a" * 64,
            "rembg/models/birefnet-portrait/birefnet-portrait.onnx": "b" * 64,
        },
        "processing_source": "f" * 40,
    }
    monkeypatch.setattr(pipeline, "verify_cache", lambda cache: pins)
    calls = []

    def stage(argv, **kwargs):
        operation = argv[argv.index("--stage") + 1]
        work = worker.Path(argv[argv.index("--work") + 1])
        calls.append((work.name, operation))
        record = {}
        if operation == "render":
            record = {
                "edge_issues": [] if work.name == "candidate-1" and recovered else ["top"],
                "face_issues": [],
                "face_check_available": False,
            }
            for filename in ("original.jpg", "transparent.png"):
                (work / filename).write_bytes(work.name.encode())
        (work / f"{operation}.json").write_text(json.dumps(record))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(people_process, "run_process", stage)
    # The adapter's original import spelling is kept compatible with existing
    # script consumers; point both spellings at the same test double.
    import people_process as script_process

    monkeypatch.setattr(script_process, "run_process", stage)
    if recovered:
        result = pipeline.run_pipeline(sources, tmp_path / "work", tmp_path / "cache")
        assert result["selected_input_sha256"] == pipeline.sha256(sources[1])
        assert len(result["recovery"]) == 2 and not result["face_check_available"]
    else:
        with pytest.raises(ValueError, match="No source passed"):
            pipeline.run_pipeline(sources, tmp_path / "work", tmp_path / "cache")
        assert not (tmp_path / "work" / "original.jpg").exists()
        assert not (tmp_path / "work" / "transparent.png").exists()
    assert len(calls) == 8


def test_head_chop_exception_keeps_failed_qa_and_never_waives_colour_or_alpha(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from create_people_posters import people_process
    source = tmp_path / "source.jpg"
    source.write_bytes(b"source")
    pins = {"files": {"ddcolor/pytorch_model.bin": "d", "rembg/models/birefnet-portrait/birefnet-portrait.onnx": "b"}, "processing_source": "fixture"}
    monkeypatch.setattr(pipeline, "verify_cache", lambda _: pins)
    def fake_process(argv, **kwargs):
        operation = argv[argv.index("--stage") + 1]
        work = worker.Path(argv[argv.index("--work") + 1])
        record = {"edge_issues": ["top"], "face_check_available": False, "face_issues": []} if operation == "render" else {}
        (work / f"{operation}.json").write_text(json.dumps(record))
        if operation == "render":
            (work / "original.jpg").write_bytes(b"jpeg")
            (work / "transparent.png").write_bytes(b"png")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(people_process, "run_process", fake_process)
    with pytest.raises(pipeline.CandidateRejected):
        pipeline.run_pipeline([source], tmp_path / "normal", tmp_path / "cache", quality_evidence=True)
    result = pipeline.run_pipeline([source], tmp_path / "exception", tmp_path / "cache", quality_evidence=True, allow_head_chop=True)
    assert result["edge_issues"] == ["top"]
    assert (tmp_path / "exception" / "original.jpg").read_bytes() == b"jpeg"
    assert (tmp_path / "exception" / "transparent.png").read_bytes() == b"png"
