"""Publisher diagnostics are bounded to safe HTTP facts."""

import io
import json
from urllib.error import HTTPError, URLError

import pytest
from publisher_http import PublisherError, Transport, log_failure

SECRET = "synthetic credential and response marker"
BATCH = "a" * 32
ROOT = "/repos/Kometa-Team/People-Images-1500"


class Rejected:
    def __init__(self, status, headers, response):
        self.status = status
        self.headers = headers
        self.response = response

    def open(self, req, timeout):
        raise HTTPError(
            req.full_url, self.status, SECRET, self.headers, io.BytesIO(self.response)
        )


@pytest.mark.parametrize(
    "github,path,status,headers,response,endpoint,reason",
    [
        (
            True,
            ROOT + "/git/blobs",
            403,
            {},
            b'{"message":"Resource not accessible by personal access token"}',
            "github.blob_create",
            "token_access_denied",
        ),
        (
            True,
            ROOT + "/git/refs",
            422,
            {},
            b'{"message":"GH013: private details"}',
            "github.ref_create",
            "repository_rules_rejected",
        ),
        (
            True,
            ROOT + "/pulls",
            403,
            {"Retry-After": "60"},
            b"",
            "github.pr_create",
            "rate_limited",
        ),
        (
            True,
            ROOT + "/git/commits",
            502,
            {},
            b"proxy error",
            "github.commit_create",
            "upstream_error",
        ),
        (
            True,
            ROOT + "/git/trees",
            403,
            {},
            b'{"message":"' + b"x" * 5000 + b'"}',
            "github.tree_create",
            "forbidden",
        ),
        (
            True,
            "/private/not-a-publisher-route",
            404,
            {},
            b"private path",
            "github.unknown",
            "not_found",
        ),
        (
            False,
            f"/api/people-publisher/batches/{BATCH}/write-check",
            400,
            {},
            b'{"error":"Identify whether this write exposes the batch on GitHub."}',
            "logscan.batch.write_check",
            "invalid_write_check_payload",
        ),
        (
            False,
            f"/api/people-publisher/batches/{BATCH}/write-check",
            409,
            {},
            b'{"error":"A paired target needs attention before creating a new GitHub ref or PR."}',
            "logscan.batch.write_check",
            "paired_batch_needs_attention",
        ),
    ],
)
def test_safe_http_diagnostics(
    github, path, status, headers, response, endpoint, reason, capsys
):
    transport = Transport(
        "https://private-publisher.example.invalid", "test-credential", github=github
    )
    transport.opener = Rejected(status, headers, response)
    with pytest.raises(PublisherError) as raised:
        transport.request(
            "POST",
            path + "?private-query=test",
            {"body": SECRET},
            lease="test-lease-secret",
        )
    log_failure(raised.value)
    output = capsys.readouterr().err
    assert json.loads(output) == {
        "code": "remote_rate_limited"
        if reason == "rate_limited"
        else "remote_http_error",
        "method": "POST",
        "endpoint": endpoint,
        "status": status,
        "reason": reason,
    }
    for value in (
        SECRET,
        "test-credential",
        "test-lease-secret",
        "private-query",
        "example.invalid",
        BATCH,
    ):
        assert value not in output


def test_network_failure_preserves_read_category_without_url_or_error_text(capsys):
    class Offline:
        def open(self, req, timeout):
            raise URLError(SECRET)

    transport = Transport(
        "https://private-publisher.example.invalid", "test-credential", github=True
    )
    transport.opener = Offline()
    with pytest.raises(PublisherError) as raised:
        transport.request("GET", ROOT + "/git/ref/heads/logscan/sensitive-ref")
    log_failure(raised.value)
    output = capsys.readouterr().err
    assert json.loads(output) == {
        "code": "remote_unavailable",
        "method": "GET",
        "endpoint": "github.ref_read",
        "status": None,
        "reason": "network_failure",
    }
    assert "sensitive-ref" not in output and SECRET not in output
