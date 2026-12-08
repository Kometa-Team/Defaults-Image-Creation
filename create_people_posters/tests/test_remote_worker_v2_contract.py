import copy
import hashlib
import json

import pytest

from create_people_posters.remote_worker_v2_contract import CAPABILITIES, validate_v2_lease


@pytest.fixture
def lease():
    manifest = {
        "version": 2, "job_id": "a" * 32, "tmdb_id": 42,
        "contract": "contract", "models": {"model": "sha"}, "targets": {"original": "target"},
        "input": {"sha256": "b" * 64, "bytes": 100, "format": "JPEG"}, "alternates": [],
        "required_capabilities": sorted(CAPABILITIES),
        "processing_policy": {"mode": "automatic_recovery", "max_candidates": 13,
                              "discovery": "tmdb_person_profiles", "qa_checks": ["alpha", "color", "face_crop", "head_chop"],
                              "required_qa": ["alpha", "color", "head_chop"]},
    }
    result = {"manifest": manifest, "worker_id": "c" * 32, "attempt": 1, "lease_token": "d" * 43}
    result["manifest_sha256"] = digest(manifest)
    return result


def digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def validate(lease):
    return validate_v2_lease(lease, "c" * 32, {"model": "sha"}, "contract", {"original": "target"})


def test_accepted_v2_and_strict_source(lease):
    assert validate(lease)["tmdb_id"] == 42
    lease["manifest"]["processing_policy"].update(mode="strict_source", max_candidates=1)
    lease["manifest_sha256"] = digest(lease["manifest"])
    assert validate(lease)["processing_policy"]["mode"] == "strict_source"


@pytest.mark.parametrize("change", ["version", "capability", "qa", "max", "strict_alternate", "identity", "digest", "source"])
def test_reject_mismatched_contract(lease, change):
    value = copy.deepcopy(lease)
    manifest = value["manifest"]
    if change == "version": manifest["version"] = 1
    if change == "capability": manifest["required_capabilities"].pop()
    if change == "qa": manifest["processing_policy"]["required_qa"].append("face_crop")
    if change == "max": manifest["processing_policy"]["max_candidates"] = 14
    if change == "strict_alternate":
        manifest["processing_policy"].update(mode="strict_source", max_candidates=1)
        manifest["alternates"] = [{"sha256": "e" * 64, "bytes": 20, "format": "PNG"}]
    if change == "identity": manifest["tmdb_id"] = True
    if change == "source": manifest["input"]["sha256"] = "wrong"
    value["manifest_sha256"] = digest(manifest) if change != "digest" else "0" * 64
    with pytest.raises(ValueError, match="Invalid v2"):
        validate(value)


@pytest.mark.parametrize("change", ["none", "capability", "revision", "source", "mode"])
def test_head_chop_exception_requires_exact_source_revision_capability_and_strict_policy(lease, change):
    manifest = lease["manifest"]
    policy = manifest["processing_policy"]
    policy.update(mode="strict_source", max_candidates=1, head_chop_override={"revision": "e" * 64, "source_sha256": manifest["input"]["sha256"]})
    manifest["required_capabilities"].append("people-headchop-review-v1")
    if change == "capability": manifest["required_capabilities"].remove("people-headchop-review-v1")
    if change == "revision": policy["head_chop_override"]["revision"] = "bad"
    if change == "source": policy["head_chop_override"]["source_sha256"] = "f" * 64
    if change == "mode": policy.update(mode="automatic_recovery", max_candidates=13)
    lease["manifest_sha256"] = digest(manifest)
    if change == "none":
        assert validate(lease)["processing_policy"]["head_chop_override"]["revision"] == "e" * 64
    else:
        with pytest.raises(ValueError): validate(lease)
