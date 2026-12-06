"""Fail-closed validation of the Logscan v2 immutable processing policy.

This validator does not enable v2 polling. The worker must not accept a v2
lease until candidate processing and v2 result handling are implemented.
"""

import hashlib
import json
import re

CAPABILITIES = {"cpu", "high-memory", "people-source-only", "people-candidate-recovery-v2"}
QA = {"head_chop", "color", "alpha", "face_crop"}
REQUIRED_QA = {"head_chop", "color", "alpha"}
SHA = re.compile(r"[0-9a-f]{64}\Z")
JOB = re.compile(r"[0-9a-f]{32}\Z")


def validate_v2_lease(lease, worker_id, models, contract, targets):
    """Validate identity, canonical manifest hash, capabilities and policy."""
    try:
        manifest = lease["manifest"]
        policy = manifest["processing_policy"]
        sources = [manifest["input"], *manifest["alternates"]]
        encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        mode = policy["mode"]
        if (
            type(manifest["version"]) is not int or manifest["version"] != 2
            or lease["worker_id"] != worker_id
            or type(lease["attempt"]) is not int or not 1 <= lease["attempt"] <= 3
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", lease["lease_token"])
            or not JOB.fullmatch(manifest["job_id"])
            or type(manifest["tmdb_id"]) is not int or manifest["tmdb_id"] <= 0
            or hashlib.sha256(encoded).hexdigest() != lease["manifest_sha256"]
            or manifest["contract"] != contract or manifest["models"] != models or manifest["targets"] != targets
            or not isinstance(manifest["required_capabilities"], list)
            or len(manifest["required_capabilities"]) != len(CAPABILITIES)
            or set(manifest["required_capabilities"]) != CAPABILITIES
            or mode not in {"strict_source", "automatic_recovery"}
            or type(policy["max_candidates"]) is not int
            or policy["max_candidates"] != (1 if mode == "strict_source" else 13)
            or policy["discovery"] != "tmdb_person_profiles"
            or not isinstance(policy["qa_checks"], list) or len(policy["qa_checks"]) != len(QA)
            or set(policy["qa_checks"]) != QA
            or not isinstance(policy["required_qa"], list) or len(policy["required_qa"]) != len(REQUIRED_QA)
            or set(policy["required_qa"]) != REQUIRED_QA
            or not isinstance(manifest["alternates"], list)
            or len(sources) > min(3, policy["max_candidates"])
        ):
            raise ValueError
        hashes = []
        for source in sources:
            if (not SHA.fullmatch(source["sha256"]) or type(source["bytes"]) is not int
                    or not 0 < source["bytes"] <= 20 * 1024 * 1024 or source["format"] not in {"JPEG", "PNG"}):
                raise ValueError
            hashes.append(source["sha256"])
        if len(set(hashes)) != len(hashes):
            raise ValueError
        return manifest
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Invalid v2 lease or processing policy") from None
