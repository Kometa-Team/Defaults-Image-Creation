"""Loopback-only qualification transport; never contacts a real Logscan."""
import http.server
import json
import sys
import threading

import pytest

from create_people_posters import remote_worker as worker


TOKEN = "a" * 32 + "." + "b" * 43
ORIGIN = "http://127.0.0.1:18001"


def test_production_rejects_tunnel_origin():
    with pytest.raises(ValueError):
        worker.Client(ORIGIN, TOKEN)


def test_staging_cli_rejects_tmdb_credential(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["worker", "--origin", ORIGIN, "--staging-ssh-tunnel", "--credential-file", "credential",
                                      "--cache", "models", "--scratch", "scratch", "--tmdb-key-file", "tmdb"])
    with pytest.raises(SystemExit) as error:
        worker.main()
    assert error.value.code == 2


@pytest.mark.parametrize("origin", [
    "https://logscan.example.org", "http://localhost:18001", "http://127.0.0.1:18002",
    "http://127.0.0.1:18001/", "http://127.0.0.1:18001/path", "http://127.0.0.1:18001?x=1",
    "http://127.0.0.1:18001@evil.example", "http://192.168.1.2:18001", "http://[::1]:18001",
])
def test_staging_rejects_every_other_origin(origin):
    with pytest.raises(ValueError):
        worker.Client(origin, TOKEN, staging_ssh_tunnel=True)


def test_staging_fixed_connection_and_routes(monkeypatch):
    calls = []

    class FakeConnection:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port, timeout))

        def request(self, method, path, body=None, headers=None):
            calls.append(("request", method, path, headers))

        def getresponse(self):
            return type("Response", (), {"status": 200, "read": lambda self, limit: b'{}'})()

        def close(self):
            pass

    monkeypatch.setattr(worker.http.client, "HTTPConnection", FakeConnection)
    client = worker.Client(ORIGIN, TOKEN, staging_ssh_tunnel=True)
    client.check_staging_tunnel()
    assert "Authorization" not in calls[1][3]
    assert client.json("/api/people-worker/lease", {}) == {}
    assert [call[1:3] for call in calls if call[0] == "connect"] == [("127.0.0.1", 18001)] * 2
    assert calls[3][3]["Authorization"] == "Bearer " + TOKEN
    for path in ("http://production.example", "/api/people-worker/lease?url=http://evil", "/api/admin"):
        with pytest.raises(ValueError):
            client.request("GET", path)


def test_tunnel_probe_failure_does_not_send_credentials(monkeypatch):
    calls = []

    class Unavailable:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, method, path, headers):
            calls.append((method, path, headers))
            raise OSError("untrusted remote details")
        def close(self):
            pass

    monkeypatch.setattr(worker.http.client, "HTTPConnection", Unavailable)
    client = worker.Client(ORIGIN, TOKEN, staging_ssh_tunnel=True)
    with pytest.raises(worker.ProtocolError, match="unavailable"):
        client.check_staging_tunnel()
    assert calls == [("GET", "/", {"Connection": "close"})]


def test_tunnel_health_redirect_is_not_followed(monkeypatch):
    class Redirect:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return type("Response", (), {"status": 302})()
        def close(self):
            pass
    monkeypatch.setattr(worker.http.client, "HTTPConnection", Redirect)
    with pytest.raises(worker.ProtocolError, match="health check failed"):
        worker.Client(ORIGIN, TOKEN, staging_ssh_tunnel=True).check_staging_tunnel()


def test_real_loopback_http_round_trip():
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
        def do_POST(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"lease": None}).encode())
        def log_message(self, *args):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", 18001), Handler)
    except OSError:
        pytest.skip("local test port 18001 unavailable")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = worker.Client(ORIGIN, TOKEN, staging_ssh_tunnel=True)
        client.check_staging_tunnel()
        assert client.json("/api/people-worker/lease", {}) == {"lease": None}
        assert requests == [("/", None), ("/api/people-worker/lease", "Bearer " + TOKEN)]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
