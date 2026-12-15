import hashlib
import json

import pytest

from create_people_posters.remote_worker_tmdb import DiscoveryError, discover, profile_hash, register_and_fetch


def test_discovery_uses_only_exact_id_and_constrained_profiles():
    calls = []
    def get(host, path, limit):
        calls.append((host, path, limit))
        return json.dumps({"profiles": [{"file_path": "/good.jpg"}, {"file_path": "/good.jpg"},
                                       {"file_path": "/../../bad.jpg"}]}).encode()
    assert discover(456, "a" * 32, get=get) == ["/good.jpg"]
    assert calls[0][0] == "api.themoviedb.org"
    assert calls[0][1].startswith("/3/person/456/images?")


def test_profile_hash_uses_fixed_cdn_and_exact_bytes():
    calls = []
    def get(host, path, limit):
        calls.append((host, path))
        return b"image bytes"
    assert profile_hash("/good.jpg", get=get) == hashlib.sha256(b"image bytes").hexdigest()
    assert calls == [("image.tmdb.org", "/t/p/original/good.jpg")]
    with pytest.raises(DiscoveryError):
        profile_hash("/../bad.jpg", get=get)


def test_registration_uses_only_server_verified_bytes():
    image = b"registered image"
    digest = hashlib.sha256(image).hexdigest()
    source = {"sha256": digest, "bytes": len(image), "provenance": {"tmdb_id": 456}}
    lease = {"manifest": {"job_id": "a" * 32, "tmdb_id": 456}}
    class Client:
        def json(self, path, payload, *, lease):
            assert payload == {"path": "/good.jpg", "sha256": digest}
            return {"source": source}
        def request(self, method, path, **kwargs):
            if path.endswith("/candidates"):
                return json.dumps({"sources": [source]}).encode()
            assert path.endswith("/inputs/0")
            return image
    index, returned, data = register_and_fetch(Client(), lease, "/good.jpg", get=lambda *args: image)
    assert (index, returned, data) == (0, source, image)


def test_registration_rejects_changed_server_source():
    class Client:
        def json(self, *args, **kwargs):
            return {"source": {"sha256": "0" * 64}}
    with pytest.raises(DiscoveryError, match="identity"):
        register_and_fetch(Client(), {"manifest": {"job_id": "a" * 32, "tmdb_id": 456}},
                           "/good.jpg", get=lambda *args: b"image")
