"""Outbound-only, one-at-a-time People source worker. No publication authority."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import ipaddress
import json
import os
import random
import re
import secrets
import shutil
import socket
import ssl
import stat
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT.parent), str(ROOT)]
from create_people_posters.people_diagnostics import register_secret
from create_people_posters.people_workspaces import reject_links
from create_people_posters.remote_worker_pipeline import CONTRACT, PINS, run_pipeline, sha256
from create_people_posters.worker_lease_gate import lease_gate
from create_people_posters.remote_worker_v2_contract import validate_v2_lease

MAX_IMAGE = 20 * 1024 * 1024
MAX_SCRATCH = 2 * 1024**3
HEARTBEAT_INTERVAL = 60
STAGING_TUNNEL_ORIGIN = "http://127.0.0.1:18001"
SHA = re.compile(r"[0-9a-f]{64}\Z")
JOB = re.compile(r"[0-9a-f]{32}\Z")


class ProtocolError(Exception):
    """Bounded diagnostics never contain credentials or server response bodies."""

    def __init__(self, message, *, category="protocol"):
        super().__init__(message)
        self.category = category


def worker_diagnostic(job, attempt, phase, category):
    """Emit only fixed categories and a validated job identity, never exception text."""
    if (not isinstance(job, str) or not JOB.fullmatch(job) or type(attempt) is not int or not 1 <= attempt <= 3
            or phase not in {"heartbeat", "discovery", "finalization", "processing"}
            or category not in {"fenced", "unavailable", "protocol", "processing", "interrupted", "timeout", "oom", "invalid_output", "failed", "recorded", "unacknowledged"}):
        return
    print(json.dumps({"event": "people_worker_attempt", "job_id": job, "attempt": attempt,
                      "phase": phase, "category": category}, separators=(",", ":")), flush=True)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def polling_delay(response):
    """Honor the server's bounded polling delay, including held authorizations."""
    delay = response.get("retry_after")
    if type(delay) not in {int, float} or not 0 < delay <= 300:
        raise ProtocolError("Invalid polling delay")
    return delay


def credential_file(path):
    path = Path(path).absolute()
    reject_links(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 512 or (os.name == "posix" and info.st_mode & 0o077):
        raise ValueError("Worker credential must be a private regular file")
    token = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{32}\.[A-Za-z0-9_-]{43}", token):
        raise ValueError("Invalid worker credential format")
    register_secret(token)
    return token


class PublicTLS(http.client.HTTPSConnection):
    def connect(self):
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
            raise ProtocolError("Logscan must resolve exclusively to public addresses")
        # Resolve once, validate every answer, then connect to that exact address.
        # TLS still authenticates the operator-configured DNS hostname.
        family, kind, protocol, _, address = addresses[0]
        raw = socket.socket(family, kind, protocol)
        try:
            raw.settimeout(self.timeout)
            raw.connect(address)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class Client:
    def __init__(self, origin, token, *, staging_ssh_tunnel=False):
        self.staging_ssh_tunnel = staging_ssh_tunnel
        if staging_ssh_tunnel:
            if origin != STAGING_TUNNEL_ORIGIN:
                raise ValueError("Staging SSH tunnel requires the exact loopback origin")
            self.host, self.token = "127.0.0.1", token
            return
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.port not in {None, 443}
        ):
            raise ValueError("Provide only the public HTTPS Logscan origin on port 443")
        try:
            if not ipaddress.ip_address(parsed.hostname).is_global:
                raise ValueError("Private Logscan origin is not allowed")
        except ValueError as error:
            if str(error) == "Private Logscan origin is not allowed":
                raise
        self.host, self.token = parsed.hostname, token

    def check_staging_tunnel(self):
        """Probe the fixed loopback endpoint without sending worker credentials."""
        if not self.staging_ssh_tunnel:
            raise ValueError("Staging SSH tunnel mode is not enabled")
        connection = http.client.HTTPConnection("127.0.0.1", 18001, timeout=5)
        try:
            connection.request("GET", "/", headers={"Connection": "close"})
            if connection.getresponse().status != 200:
                raise ProtocolError("Staging SSH tunnel health check failed")
        except (OSError, http.client.HTTPException):
            raise ProtocolError("Staging SSH tunnel unavailable") from None
        finally:
            connection.close()

    def request(self, method, suffix, *, lease=None, body=None, content_type="application/json", limit=65536):
        if not re.fullmatch(
            r"/api/people-worker/(?:lease|jobs/[0-9a-f]{32}/(?:heartbeat|failure|result|candidates|inputs/(?:[0-9]|1[0-2])))", suffix
        ):
            raise ValueError("Only fixed People worker routes are permitted")
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": content_type, "Accept": "application/json"}
        if lease:
            headers["X-People-Lease"] = lease["lease_token"]
        connection = (http.client.HTTPConnection("127.0.0.1", 18001, timeout=20)
                      if self.staging_ssh_tunnel else PublicTLS(self.host, timeout=20, context=ssl.create_default_context()))
        try:
            connection.request(method, suffix, body=body, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                # Never follow redirects or propagate untrusted diagnostics.
                category = "unavailable" if response.status == 429 or 500 <= response.status <= 599 else "protocol"
                raise ProtocolError(f"Logscan request rejected (HTTP {response.status})", category=category)
            value = response.read(limit + 1)
            if len(value) > limit:
                raise ProtocolError("Logscan response exceeds its bound")
            return value
        except (OSError, http.client.HTTPException):
            raise ProtocolError("Logscan TLS/transport unavailable", category="unavailable") from None
        finally:
            connection.close()

    def json(self, suffix, value, *, lease=None):
        try:
            return json.loads(self.request("POST", suffix, lease=lease, body=canonical(value)))
        except (ValueError, UnicodeError):
            raise ProtocolError("Invalid bounded Logscan response") from None


def validate_lease(lease, worker_id):
    pins = json.loads(PINS.read_text(encoding="utf-8-sig"))["files"]
    models = {
        "ddcolor": pins["ddcolor/pytorch_model.bin"],
        "birefnet-portrait": pins["rembg/models/birefnet-portrait/birefnet-portrait.onnx"],
    }
    try:
        manifest = lease["manifest"]
        sources = [manifest["input"], *manifest.get("alternates", [])]
        if (
            lease["worker_id"] != worker_id
            or type(lease["attempt"]) is not int
            or not 1 <= lease["attempt"] <= 3
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", lease["lease_token"])
            or not JOB.fullmatch(manifest["job_id"])
            or manifest["version"] != 1
            or type(manifest["tmdb_id"]) is not int
            or manifest["tmdb_id"] <= 0
            or hashlib.sha256(canonical(manifest)).hexdigest() != lease["manifest_sha256"]
            or manifest["contract"] != CONTRACT
            or manifest["models"] != models
            or manifest["targets"]
            != {
                "original": "Kometa-Team/People-Images-1500",
                "transparent": "Kometa-Team/People-Images-transparent-1500",
            }
            or not 1 <= len(sources) <= 3
            or len({source["sha256"] for source in sources}) != len(sources)
        ):
            raise ValueError()
        for source in sources:
            if (
                not SHA.fullmatch(source["sha256"])
                or type(source["bytes"]) is not int
                or not 0 < source["bytes"] <= MAX_IMAGE
                or source["format"] not in {"JPEG", "PNG"}
            ):
                raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ProtocolError("Lease identity, source or processing contract mismatch") from None
    register_secret(lease["lease_token"])
    return manifest


class Heartbeat:
    """Stop model processes before lease uncertainty could permit reassignment."""

    def __init__(self, client, lease):
        self.client, self.lease = client, lease
        self.cancel, self.stop = threading.Event(), threading.Event()
        self.deadline = 0.0

    def renew(self):
        sent = time.monotonic()
        value = self.client.json(
            f"/api/people-worker/jobs/{self.lease['manifest']['job_id']}/heartbeat", {}, lease=self.lease
        )
        remaining = value.get("lease_seconds")
        if type(remaining) not in {int, float} or not 0 < remaining <= 300:
            raise ProtocolError("Invalid lease renewal")
        # Network time is conservatively charged against the server's TTL.
        self.deadline = sent + remaining - 30
        if time.monotonic() >= self.deadline:
            raise ProtocolError("Insufficient lease lifetime")

    def __enter__(self):
        self.renew()

        def maintain():
            next_renewal = time.monotonic() + HEARTBEAT_INTERVAL
            while not self.stop.wait(0.25):
                if time.monotonic() >= self.deadline:
                    worker_diagnostic(self.lease["manifest"]["job_id"], self.lease["attempt"], "heartbeat", "fenced")
                    self.cancel.set()
                    return
                if time.monotonic() >= next_renewal:
                    try:
                        self.renew()
                    except Exception:  # noqa: BLE001 - any ambiguity fences the model process
                        worker_diagnostic(self.lease["manifest"]["job_id"], self.lease["attempt"], "heartbeat", "fenced")
                        self.cancel.set()
                        return
                    next_renewal = time.monotonic() + HEARTBEAT_INTERVAL

        self.thread = threading.Thread(target=maintain, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=25)


class ProcessingBudget:
    """Stop a model subprocess early while preserving time for a review result."""

    def __init__(self, heartbeat_cancel, deadline):
        self.heartbeat_cancel, self.deadline = heartbeat_cancel, deadline
        self.cancel, self.expired, self.stop = threading.Event(), threading.Event(), threading.Event()

    def __enter__(self):
        def watch():
            while not self.stop.wait(0.1):
                if self.heartbeat_cancel.is_set():
                    self.cancel.set()
                    return
                if time.monotonic() >= self.deadline:
                    self.expired.set()
                    self.cancel.set()
                    return
        self.thread = threading.Thread(target=watch, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=1)


def memory_preflight():
    import psutil

    limits = [psutil.virtual_memory().total]
    for path in (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")):
        if path.is_file():
            value = path.read_text().strip()
            if value.isdigit():
                limits.append(int(value))
    if min(limits) < 10 * 1024**3:
        raise ValueError("Unchanged CPU models require at least the measured 10 GiB allocation; 16 GiB recommended")


def prepare_scratch(root):
    root = Path(root).absolute()
    reject_links(root)
    root.mkdir(parents=True, exist_ok=True)
    # Delete only our acknowledged terminal runs, never interrupted or unknown data.
    terminal = []
    total = 0
    for item in root.iterdir():
        reject_links(item)
        if item.is_dir() and re.fullmatch(r"[0-9a-f]{32}-[123]-[0-9a-f]{8}", item.name):
            for path in item.rglob("*"):
                reject_links(path)
                if path.is_file():
                    total += path.stat().st_size
            marker = item / "acknowledged.json"
            if marker.is_file() and json.loads(marker.read_text()).get("worker_owned_terminal") is True:
                terminal.append(item)
    for old in sorted(terminal, key=lambda path: path.stat().st_mtime, reverse=True)[3:]:
        shutil.rmtree(old)
    if total >= MAX_SCRATCH:
        raise ValueError("Worker scratch budget reached; operator review required")
    free = shutil.disk_usage(root).free
    if free < MAX_SCRATCH:
        raise ValueError("At least 2 GiB free scratch space is required")
    return root


def multipart(outputs, evidence):
    boundary = "people-" + secrets.token_hex(16)
    parts = []
    for kind, path in outputs.items():
        data = path.read_bytes()
        if len(data) > MAX_IMAGE:
            raise ValueError("Output exceeds transfer bound")
        parts.extend(
            [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{kind}"; filename="{path.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode(),
                data,
                b"\r\n",
            ]
        )
    encoded = canonical(evidence)
    if len(encoded) > 65536:
        raise ValueError("Processing evidence exceeds transfer bound")
    parts.extend(
        [
            f'--{boundary}\r\nContent-Disposition: form-data; name="evidence"\r\n\r\n'.encode(),
            encoded,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


def process_v2_lease(client, lease, scratch, cache, *, pipeline=run_pipeline, tmdb_key=None):
    from create_people_posters.remote_worker_pipeline import CandidateRejected
    from create_people_posters.remote_worker_tmdb import DiscoveryError, discover, register_and_fetch

    pins = json.loads(PINS.read_text(encoding="utf-8-sig"))["files"]
    models = {"ddcolor": pins["ddcolor/pytorch_model.bin"],
              "birefnet-portrait": pins["rembg/models/birefnet-portrait/birefnet-portrait.onnx"]}
    targets = {"original": "Kometa-Team/People-Images-1500", "transparent": "Kometa-Team/People-Images-transparent-1500"}
    try:
        manifest = validate_v2_lease(lease, client.token.split(".")[0], models, CONTRACT, targets)
    except ValueError:
        raise ProtocolError("Lease identity, source or processing contract mismatch") from None
    register_secret(lease["lease_token"])
    job = manifest["job_id"]
    root = f"/api/people-worker/jobs/{job}"
    run = prepare_scratch(scratch) / f"{job}-{lease['attempt']}-{secrets.token_hex(4)}"
    run.mkdir(mode=0o700)
    expires = lease.get("expires_at")
    if type(expires) not in (int, float) or not 0 < expires - time.time() <= 300:
        raise ProtocolError("Invalid or expired initial lease")
    # Logscan sets the initial expiry to attempt start + 300 s. Reserve four
    # minutes for terminating a subprocess, bounded in-flight discovery,
    # collecting evidence and retrying the result upload.
    end = time.monotonic() + min(300, expires - time.time()) + 1260
    acknowledged = False
    with Heartbeat(client, lease) as heartbeat:
        def check():
            if heartbeat.cancel.is_set():
                raise InterruptedError("Lease was fenced")

        try:
            check()
            sources = json.loads(client.request("GET", root + "/candidates", lease=lease))["sources"]
            initial = [manifest["input"], *manifest["alternates"]]
            if (not isinstance(sources, list) or not len(initial) <= len(sources) <= manifest["processing_policy"]["max_candidates"]
                    or any(sources[i].get("sha256") != item["sha256"] for i, item in enumerate(initial))):
                raise ProtocolError("Candidate list mismatch")
            evaluations, candidate_details, selected, outputs = [], [], None, {}
            index = 0
            discovery_paths = None
            incomplete = False
            while True:
                check()
                if index >= len(sources):
                    if manifest["processing_policy"]["mode"] == "strict_source":
                        break
                    if len(sources) >= manifest["processing_policy"]["max_candidates"]:
                        # Hitting the protocol limit does not establish that TMDb
                        # has no further photos. Preserve that uncertainty.
                        incomplete = True
                        break
                    if not tmdb_key or time.monotonic() >= end:
                        incomplete = True
                        break
                    try:
                        if discovery_paths is None:
                            discovery_paths = iter(discover(manifest["tmdb_id"], tmdb_key))
                        path = next(discovery_paths, None)
                        if path is None:
                            break
                        check()
                        found, source, _ = register_and_fetch(client, lease, path)
                        check()
                        if found < len(sources):
                            continue
                        if found != len(sources):
                            raise ProtocolError("Candidate order mismatch")
                        sources.append(source)
                    except (DiscoveryError, ProtocolError):
                        # Registration may have committed even if its response or
                        # subsequent fetch was lost. Re-read the authoritative
                        # order before reporting incomplete recovery.
                        worker_diagnostic(job, lease["attempt"], "discovery", "unavailable")
                        check()
                        current = json.loads(client.request("GET", root + "/candidates", lease=lease))["sources"]
                        if (not isinstance(current, list) or not len(sources) <= len(current) <= manifest["processing_policy"]["max_candidates"]
                                or any(current[i].get("sha256") != source["sha256"] for i, source in enumerate(sources))):
                            raise ProtocolError("Candidate list changed unexpectedly")
                        for source in current[index:]:
                            evaluations.append({"source_sha256": source["sha256"], "decision": "rejected", "reason": "qa_unavailable",
                                                "qa": dict.fromkeys(("head_chop", "color", "alpha", "face_crop"), "unavailable")})
                            candidate_details.append({"source_sha256": source["sha256"], "detail": "discovery_unavailable"})
                        sources = current
                        incomplete = True
                        break
                source = sources[index]
                check()
                if time.monotonic() >= end:
                    evaluations.append({"source_sha256": source["sha256"], "decision": "rejected", "reason": "qa_unavailable",
                                        "qa": dict.fromkeys(("head_chop", "color", "alpha", "face_crop"), "unavailable")})
                    candidate_details.append({"source_sha256": source["sha256"], "detail": "deadline"})
                    incomplete = True
                    index += 1
                    continue
                data = client.request("GET", root + f"/inputs/{index}", lease=lease, limit=MAX_IMAGE)
                if len(data) != source["bytes"] or hashlib.sha256(data).hexdigest() != source["sha256"]:
                    raise ProtocolError("Immutable input hash mismatch")
                path = run / f"input-{index}.image"
                path.write_bytes(data)
                work = run / f"processing-{index}"
                try:
                    from create_people_posters.people_diagnostics import DiagnosticError
                    with ProcessingBudget(heartbeat.cancel, end) as budget:
                        options = {"cancel_event": budget.cancel}
                        if pipeline is run_pipeline:
                            options["quality_evidence"] = True
                        if manifest["processing_policy"].get("head_chop_override"):
                            options["allow_head_chop"] = True
                        try:
                            result = pipeline([path], work, cache, **options)
                        except DiagnosticError:
                            if not budget.expired.is_set() or heartbeat.cancel.is_set():
                                raise
                            result = None
                        if budget.cancel.is_set() and not budget.expired.is_set():
                            raise InterruptedError("Lease was fenced")
                        if budget.expired.is_set() or time.monotonic() >= end:
                            result = None
                    check()
                    if result is None:
                        evaluations.append({"source_sha256": source["sha256"], "decision": "rejected", "reason": "qa_unavailable",
                                            "qa": dict.fromkeys(("head_chop", "color", "alpha", "face_crop"), "unavailable")})
                        candidate_details.append({"source_sha256": source["sha256"], "detail": "deadline"})
                        incomplete = True
                        index += 1
                        continue
                    face = "unavailable" if not result["face_check_available"] else ("failed" if result["face_issues"] else "passed")
                    head_chop = bool(result.get("edge_issues"))
                    if head_chop and not manifest["processing_policy"].get("head_chop_override"):
                        raise ProtocolError("Unapproved head-chop output")
                    qa = {"head_chop": "failed" if head_chop else "passed", "color": "passed", "alpha": "passed", "face_crop": face}
                    evaluations.append({"source_sha256": source["sha256"], "decision": "accepted", "reason": "head_chop_override" if head_chop else "qa_passed", "qa": qa})
                    candidate_details.append({"source_sha256": source["sha256"], "processing": result})
                    selected = source["sha256"]
                    outputs = {kind: work / filename for kind, filename in (("original", "original.jpg"), ("transparent", "transparent.png"))}
                    break
                except CandidateRejected as rejected:
                    evaluations.append({"source_sha256": source["sha256"], "decision": "rejected", "reason": rejected.reason, "qa": rejected.qa})
                    candidate_details.append({"source_sha256": source["sha256"], "processing": rejected.details})
                index += 1
            check()
            evidence = {"job_id": job, "attempt": lease["attempt"], "tmdb_id": manifest["tmdb_id"],
                        "input_sha256": manifest["input"]["sha256"], "manifest_sha256": lease["manifest_sha256"],
                        "contract": CONTRACT, "models": models, "selected_input_sha256": selected,
                        "processing_outcome": "succeeded" if selected else ("requires_review" if incomplete else "exhausted"),
                        "candidate_evaluations": evaluations, "candidate_details": candidate_details,
                        "output_sha256": {key: sha256(value) for key, value in outputs.items()}}
            body, content_type = multipart(outputs, evidence)
            for attempt in range(2):
                check()
                try:
                    response = json.loads(client.request("POST", root + "/result", lease=lease, body=body, content_type=content_type))
                    if response.get("approved") is not False or response.get("published") is not False:
                        raise ProtocolError("Unexpected publication authority in result")
                    acknowledged = True
                    break
                except ProtocolError:
                    check()
                    if attempt:
                        raise
        except BaseException as error:
            from create_people_posters.people_diagnostics import DiagnosticError
            from create_people_posters.remote_worker_pipeline import ProcessingError

            outcome = "interrupted" if isinstance(error, (KeyboardInterrupt, InterruptedError)) else "failed"
            if isinstance(error, ProcessingError):
                outcome = error.outcome
            elif isinstance(error, MemoryError):
                outcome = "oom"
            elif isinstance(error, DiagnosticError) and error.diagnostic.category == "timeout":
                outcome = "timeout"
            elif isinstance(error, ProtocolError) and error.category == "unavailable":
                outcome = "interrupted"
            worker_diagnostic(job, lease["attempt"], "processing", outcome)
            if not heartbeat.cancel.is_set():
                try:
                    response = client.json(root + "/failure", {"outcome": outcome}, lease=lease)
                    if response.get("recorded") is not True:
                        raise ProtocolError("Invalid failure acknowledgement")
                    acknowledged = True
                    worker_diagnostic(job, lease["attempt"], "finalization", "recorded")
                except Exception:  # noqa: BLE001 - failure is ambiguous; retain scratch and preserve the original exception
                    worker_diagnostic(job, lease["attempt"], "finalization", "unacknowledged")
            raise
        finally:
            if acknowledged:
                (run / "acknowledged.json").write_bytes(canonical({"worker_owned_terminal": True, "job_id": job, "attempt": lease["attempt"]}))
    return job


def process_lease(client, lease, scratch, cache, *, pipeline=run_pipeline, tmdb_key=None):
    if lease.get("manifest", {}).get("version") == 2:
        return process_v2_lease(client, lease, scratch, cache, pipeline=pipeline, tmdb_key=tmdb_key)
    manifest = validate_lease(lease, client.token.split(".")[0])
    job = manifest["job_id"]
    run = prepare_scratch(scratch) / f"{job}-{lease['attempt']}-{secrets.token_hex(4)}"
    run.mkdir(mode=0o700)
    acknowledged = False
    with Heartbeat(client, lease) as heartbeat:
        try:
            sources = []
            for index, expected in enumerate([manifest["input"], *manifest.get("alternates", [])]):
                data = client.request(
                    "GET", f"/api/people-worker/jobs/{job}/inputs/{index}", lease=lease, limit=MAX_IMAGE
                )
                if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
                    raise ValueError("Immutable input hash mismatch")
                source = run / f"input-{index}.image"
                source.write_bytes(data)
                sources.append(source)
            evidence = pipeline(sources, run / "processing", cache, cancel_event=heartbeat.cancel)
            if heartbeat.cancel.is_set():
                raise InterruptedError("Lease was fenced")
            outputs = {
                kind: run / "processing" / filename
                for kind, filename in (("original", "original.jpg"), ("transparent", "transparent.png"))
            }
            evidence.update(
                job_id=job,
                attempt=lease["attempt"],
                tmdb_id=manifest["tmdb_id"],
                input_sha256=manifest["input"]["sha256"],
                manifest_sha256=lease["manifest_sha256"],
                output_sha256={key: sha256(path) for key, path in outputs.items()},
            )
            body, content_type = multipart(outputs, evidence)
            # Reuse the identical upload once after a lost acknowledgement. The
            # server's immutable revision and lease fencing provide idempotency.
            for attempt in range(2):
                try:
                    response = json.loads(
                        client.request(
                            "POST",
                            f"/api/people-worker/jobs/{job}/result",
                            lease=lease,
                            body=body,
                            content_type=content_type,
                        )
                    )
                    if response.get("approved") is not False or response.get("published") is not False:
                        raise ProtocolError("Unexpected publication authority in result")
                    acknowledged = True
                    break
                except ProtocolError:
                    if heartbeat.cancel.is_set() or attempt:
                        raise
        except BaseException as error:
            if not heartbeat.cancel.is_set():
                try:
                    from create_people_posters.people_diagnostics import DiagnosticError
                    from create_people_posters.remote_worker_pipeline import ProcessingError

                    outcome = "interrupted" if isinstance(error, (KeyboardInterrupt, InterruptedError)) else "failed"
                    if isinstance(error, ProcessingError):
                        outcome = error.outcome
                    if isinstance(error, MemoryError):
                        outcome = "oom"
                    if isinstance(error, DiagnosticError) and error.diagnostic.category == "timeout":
                        outcome = "timeout"
                    client.json(f"/api/people-worker/jobs/{job}/failure", {"outcome": outcome}, lease=lease)
                    acknowledged = True
                except Exception:  # noqa: BLE001, S110 - preserve ambiguity, never log token-bearing exceptions
                    pass  # Preserve ambiguous work and let the server lease expire.
            raise
        finally:
            if acknowledged:
                (run / "acknowledged.json").write_bytes(
                    canonical({"worker_owned_terminal": True, "job_id": job, "attempt": lease["attempt"]})
                )
    return job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--staging-ssh-tunnel", action="store_true",
                        help="Qualification only: allow the fixed SSH tunnel at http://127.0.0.1:18001")
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--control-dir", type=Path)
    parser.add_argument("--tmdb-key-file", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.staging_ssh_tunnel and args.tmdb_key_file:
        parser.error("Staging SSH tunnel qualification does not allow a TMDb credential")
    memory_preflight()
    from create_people_posters.remote_worker_pipeline import verify_cache

    verify_cache(args.cache)
    token = credential_file(args.credential_file)
    tmdb_key = None
    if args.tmdb_key_file:
        path = args.tmdb_key_file.absolute()
        reject_links(path)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512 or (os.name == "posix" and info.st_mode & 0o077):
            raise ValueError("TMDb credential must be a private regular file")
        tmdb_key = path.read_text(encoding="ascii").strip()
        register_secret(tmdb_key)
    client = Client(args.origin, token, staging_ssh_tunnel=args.staging_ssh_tunnel)
    if args.staging_ssh_tunnel:
        client.check_staging_tunnel()
    failures = 0
    while True:
        delay = 15
        try:
            prepare_scratch(args.scratch)
            with lease_gate(args.control_dir) as may_poll:
                if may_poll:
                    response = client.json("/api/people-worker/lease", {})
                    delay = polling_delay(response)
                    if response.get("lease") is not None:
                        process_lease(client, response["lease"], args.scratch, args.cache, tmdb_key=tmdb_key)
                        print("People processing recorded; not approved or published", flush=True)
            failures = 0
        except KeyboardInterrupt:
            return
        except Exception:  # noqa: BLE001 - bounded fail-closed supervisor; no raw exception disclosure
            # Native diagnostics are already sanitized by the shared subprocess
            # guard. Do not print token-bearing HTTP exceptions or server bodies.
            failures += 1
            delay = min(300, 15 * 2**failures)
            print("People worker attempt stopped; inspect server job state", flush=True)
            if failures >= 5:
                raise SystemExit("Worker stopped after bounded failures") from None
        if args.once:
            return
        time.sleep(delay + random.uniform(0, 5))


if __name__ == "__main__":
    # Unlike model CLIs, do not wrap this process in a second token-bearing parent.
    main()
