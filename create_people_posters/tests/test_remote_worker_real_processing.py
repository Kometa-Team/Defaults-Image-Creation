"""Opt-in synthetic fixture through the pinned real processing stages."""
import hashlib
import io
import json
import os
import time
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import pytest

from create_people_posters import remote_worker as worker
from create_people_posters import remote_worker_pipeline as pipeline


@pytest.mark.skipif(not os.environ.get("PEOPLE_REAL_MODEL_CACHE"), reason="real model cache not configured")
@pytest.mark.parametrize("chopped", [False, True])
def test_synthetic_source_uses_real_v2_processing(tmp_path, chopped):
    from PIL import Image, ImageDraw

    picture = Image.new("RGB", (1000, 1500), (214, 225, 233))
    draw = ImageDraw.Draw(picture)
    offset = -250 if chopped else 0
    draw.ellipse((250, 200 + offset, 750, 800 + offset), fill=(165, 103, 72))
    draw.ellipse((300, 170 + offset, 700, 380 + offset), fill=(40, 28, 24))
    draw.rectangle((180, 750 + offset, 820, 1499), fill=(24, 75, 125))
    draw.ellipse((390, 440 + offset, 430, 475 + offset), fill=(15, 15, 15))
    draw.ellipse((570, 440 + offset, 610, 475 + offset), fill=(15, 15, 15))
    data_file = io.BytesIO()
    picture.save(data_file, format="JPEG")
    data = data_file.getvalue()
    source = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "format": "JPEG"}
    pins = json.loads(pipeline.PINS.read_text(encoding="utf-8-sig"))["files"]
    manifest = {"version": 2, "job_id": "c" * 32, "tmdb_id": 777, "input": source, "alternates": [],
                "contract": pipeline.CONTRACT,
                "models": {"ddcolor": pins["ddcolor/pytorch_model.bin"], "birefnet-portrait": pins["rembg/models/birefnet-portrait/birefnet-portrait.onnx"]},
                "targets": {"original": "Kometa-Team/People-Images-1500", "transparent": "Kometa-Team/People-Images-transparent-1500"},
                "required_capabilities": ["cpu", "high-memory", "people-source-only", "people-candidate-recovery-v2"],
                "processing_policy": {"mode": "strict_source", "max_candidates": 1, "discovery": "tmdb_person_profiles",
                                      "qa_checks": ["alpha", "color", "face_crop", "head_chop"],
                                      "required_qa": ["alpha", "color", "head_chop"]}}
    lease = {"manifest": manifest, "manifest_sha256": hashlib.sha256(worker.canonical(manifest)).hexdigest(),
             "worker_id": "a" * 32, "lease_token": "d" * 43, "attempt": 1, "expires_at": time.time() + 300}

    class Client:
        token = "a" * 32 + "." + "b" * 43
        result = None
        def json(self, path, value, **kwargs):
            assert path.endswith("/heartbeat")
            return {"lease_seconds": 300}
        def request(self, method, path, **kwargs):
            if path.endswith("/candidates"):
                return json.dumps({"sources": [source]}).encode()
            if path.endswith("/inputs/0"):
                return data
            assert path.endswith("/result")
            header = ("Content-Type: " + kwargs["content_type"] + "\r\nMIME-Version: 1.0\r\n\r\n").encode()
            message = BytesParser(policy=default).parsebytes(header + kwargs["body"])
            self.result = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                           for part in message.iter_parts()}
            return b'{"approved":false,"published":false}'

    client = Client()
    worker.process_lease(client, lease, tmp_path / "scratch", Path(os.environ["PEOPLE_REAL_MODEL_CACHE"]))
    evidence = json.loads(client.result["evidence"])
    print("REAL_V2_OUTCOME:", "chopped" if chopped else "clear", evidence["processing_outcome"], evidence["candidate_evaluations"])
    if chopped:
        assert evidence["processing_outcome"] == "exhausted"
        assert evidence["candidate_evaluations"][0]["reason"] == "head_chop"
    else:
        assert evidence["processing_outcome"] == "succeeded"
    if evidence["processing_outcome"] == "succeeded":
        assert set(client.result) == {"evidence", "original", "transparent"}
        for kind, mode, form in (("original", "RGB", "JPEG"), ("transparent", "RGBA", "PNG")):
            raw = client.result[kind]
            assert evidence["output_sha256"][kind] == hashlib.sha256(raw).hexdigest()
            with Image.open(io.BytesIO(raw)) as image:
                assert (image.size, image.mode, image.format) == ((1000, 1500), mode, form)
    else:
        assert evidence["processing_outcome"] in {"requires_review", "exhausted"}
        assert set(client.result) == {"evidence"}
