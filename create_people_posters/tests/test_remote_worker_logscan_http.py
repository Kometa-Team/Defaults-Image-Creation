"""Controlled loopback Logscan HTTP integration; no production services."""
import http.client
import io
import os
import threading

import pytest

from create_people_posters import remote_worker as worker


@pytest.mark.skipif(not os.environ.get("LOGSCAN_SOURCE"), reason="Logscan checkout is not configured")
def test_real_logscan_worker_routes_with_synthetic_processor(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(os.environ["LOGSCAN_SOURCE"])
    from flask import Flask
    from PIL import Image
    from werkzeug.serving import make_server
    from logscan_web import people_jobs

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="local-test-only")
    availability = {key: {"status": "missing", "repository": repo} for key, repo in
                    (("primary", "People-Images-1500"), ("transparent", "People-Images-transparent-1500"))}
    app.register_blueprint(people_jobs.create_people_jobs_blueprint(tmp_path / "server", lambda _: None, lambda _: None))
    monkeypatch.setattr(people_jobs, "people_job_member", lambda _: {"id": "111", "maintainer": False})
    store = people_jobs.PeopleJobStore(tmp_path / "server")
    store.people.upsert({"key": "tmdb-777", "tmdb_id": 777, "name": "Synthetic"})
    store.people.claim("tmdb-777", {"id": "111", "name": "Owner"})
    image = io.BytesIO()
    Image.new("RGB", (120, 180), "blue").save(image, "JPEG")
    job, _ = store.admit({"id": 777, "name": "Synthetic"}, {"id": "111", "name": "Owner"}, image.getvalue(),
                         availability, grant_reference="a" * 64, processing_mode="strict_source")
    _, token = store.register("local-test", ["people-source-only", "cpu", "high-memory", "people-candidate-recovery-v2"])
    httpd = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(worker, "PublicTLS", lambda *args, **kwargs: http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10))
    client = worker.Client("https://example.com", token)
    def process(sources, work, cache, **kwargs):
        work.mkdir(parents=True)
        Image.new("RGB", (1000, 1500), "blue").save(work / "original.jpg", "JPEG")
        rgba = Image.new("RGBA", (1000, 1500), "blue")
        rgba.paste((0, 0, 0, 0), (0, 0, 150, 1500))
        rgba.save(work / "transparent.png")
        return {"face_check_available": False, "face_issues": []}
    try:
        lease = client.json("/api/people-worker/lease", {})["lease"]
        assert lease["manifest"]["job_id"] == job
        worker.process_lease(client, lease, tmp_path / "scratch", tmp_path / "cache", pipeline=process)
        assert store.status(777)[0]["status"] == "processed"

        store.people.upsert({"key": "tmdb-778", "tmdb_id": 778, "name": "Synthetic Two"})
        store.people.claim("tmdb-778", {"id": "111", "name": "Owner"})
        second, _ = store.admit({"id": 778, "name": "Synthetic Two"}, {"id": "111", "name": "Owner"}, image.getvalue(),
                                availability, grant_reference="a" * 64, processing_mode="strict_source")
        late = client.json("/api/people-worker/lease", {})["lease"]
        assert late["manifest"]["job_id"] == second
        def expire_during_processing(sources, work, cache, **kwargs):
            result = process(sources, work, cache, **kwargs)
            with store.transaction() as db:
                db.execute("UPDATE people_jobs SET expires=0 WHERE id=?", (second,))
            return result
        with pytest.raises(worker.ProtocolError, match="409"):
            worker.process_lease(client, late, tmp_path / "scratch", tmp_path / "cache", pipeline=expire_during_processing)
        assert store.status(778)[0]["result"] is None
    finally:
        httpd.shutdown()
        thread.join(timeout=5)
        httpd.server_close()
