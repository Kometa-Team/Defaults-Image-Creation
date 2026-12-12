"""HTTP transport for the separate Logscan and GitHub publisher credentials."""

import json
import re
import sys
import time
from contextlib import suppress
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_IMAGE_BYTES = 20 * 1024 * 1024

GITHUB_ROUTES = (
    ("GET", r"", "repository"),
    ("GET", r"/git/ref/heads/.+", "ref_read"),
    ("POST", r"/git/refs", "ref_create"),
    ("GET", r"/git/commits/[0-9a-f]{40}", "commit_read"),
    ("POST", r"/git/commits", "commit_create"),
    ("GET", r"/git/trees/[0-9a-f]{40}", "tree_read"),
    ("POST", r"/git/trees", "tree_create"),
    ("GET", r"/git/blobs/[0-9a-f]{40}", "blob_read"),
    ("POST", r"/git/blobs", "blob_create"),
    ("GET", r"/compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}", "compare"),
    ("GET", r"/pulls", "pr_list"),
    ("GET", r"/pulls/[1-9][0-9]*", "pr_read"),
    ("GET", r"/pulls/[1-9][0-9]*/files", "pr_files"),
    ("POST", r"/pulls", "pr_create"),
)
LOGSCAN_ROUTES = (
    ("POST", r"/lease", "lease"),
    ("POST", r"/[0-9a-f]{32}/heartbeat", "heartbeat"),
    (
        "GET",
        r"/[0-9a-f]{32}/artifacts/(?:[0-9a-f]{32}/)?(?:original|transparent)",
        "artifact_read",
    ),
    ("POST", r"/[0-9a-f]{32}/seal", "seal"),
    ("POST", r"/[0-9a-f]{32}/split", "split"),
    ("POST", r"/[0-9a-f]{32}/write-check", "write_check"),
    ("POST", r"/[0-9a-f]{32}/results", "results"),
    ("POST", r"/[0-9a-f]{32}/receipts", "receipts"),
    ("POST", r"/[0-9a-f]{32}/failure", "failure"),
)
STATUS_REASONS = {
    400: "bad_request",
    401: "authentication_required",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    413: "request_too_large",
    422: "validation_failed",
}
GITHUB_MESSAGES = {
    "Resource not accessible by integration": "integration_access_denied",
    "Resource not accessible by personal access token": "token_access_denied",
    "Reference already exists": "ref_already_exists",
}
LOGSCAN_MESSAGES = {
    "Publication batch lease is invalid or expired.": "lease_invalid",
    "Publication lease is invalid or expired.": "lease_invalid",
    "A paired target needs attention before creating a new GitHub ref or PR.": "paired_batch_needs_attention",
    "Only a sealed batch without a recorded PR can create GitHub objects.": "batch_not_writable",
    "Identify whether this write exposes the batch on GitHub.": "invalid_write_check_payload",
    "Publication authorization no longer matches the approved result.": "approval_binding_changed",
}


def endpoint_category(method, path, *, github):
    path = path.partition("?")[0]
    if github:
        match = re.fullmatch(
            r"/repos/Kometa-Team/People-Images(?:-transparent)?-1500(/.*)?", path
        )
        suffix = (match[1] or "") if match else None
        prefix, routes = "github", GITHUB_ROUTES
    else:
        match = re.fullmatch(r"/api/people-publisher(/batches)?(/.*)", path)
        suffix = match[2] if match else None
        prefix = "logscan.batch" if match and match[1] else "logscan.publication"
        routes = LOGSCAN_ROUTES
    if suffix is not None:
        for verb, pattern, label in routes:
            if verb == method and re.fullmatch(pattern, suffix):
                return f"{prefix}.{label}"
    return f"{prefix}.unknown"


class PublisherError(Exception):
    """A bounded, credential-safe operational failure."""

    def __init__(
        self, code, status=None, *, defer=False, method=None, endpoint=None, reason=None
    ):
        super().__init__(code)
        self.code = code
        self.status = status
        self.defer = defer
        self.method = method
        self.endpoint = endpoint
        self.reason = reason

    def reclassify(self, code, *, defer):
        return PublisherError(
            code,
            self.status,
            defer=defer,
            method=self.method,
            endpoint=self.endpoint,
            reason=self.reason,
        )


def log_failure(error):
    event = {"code": error.code}
    if error.endpoint:
        event.update(
            method=error.method,
            endpoint=error.endpoint,
            status=error.status,
            reason=error.reason,
        )
    print(json.dumps(event, separators=(",", ":")), file=sys.stderr, flush=True)


def http_reason(error, *, github, rate_limited):
    status = error.code
    if rate_limited:
        return "rate_limited"
    if 300 <= status < 400:
        return "redirect_refused"
    if status >= 500:
        return "upstream_error"
    # Only fixed labels may leave this function. Provider text is never logged.
    try:
        raw = error.read(4097)
        data = json.loads(raw) if len(raw) <= 4096 else None
        message = (
            data.get("message" if github else "error")
            if isinstance(data, dict)
            else None
        )
        if isinstance(message, str):
            known = (GITHUB_MESSAGES if github else LOGSCAN_MESSAGES).get(message)
            if known:
                return known
            if (
                github
                and status == 403
                and message.startswith(
                    (
                        "API rate limit exceeded",
                        "You have exceeded a secondary rate limit",
                    )
                )
            ):
                return "rate_limited"
            if github and message.startswith(("GH013:", "GH006:")):
                return "repository_rules_rejected"
    except (HTTPException, OSError, ValueError):
        pass
    return STATUS_REASONS.get(status, "http_error")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Transport:
    def __init__(self, origin, token, *, github=False):
        try:
            parsed = urlsplit(origin)
            valid = (
                parsed.scheme == "https"
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and parsed.port in {None, 443}
                and parsed.path in {"", "/"}
                and not any(c in origin for c in "?#\\")
                and all(33 <= ord(c) <= 126 for c in origin)
            )
        except ValueError:
            valid = False
        if not valid:
            raise PublisherError("invalid_https_origin")
        if not token or any(not 33 <= ord(c) <= 126 for c in token):
            raise PublisherError("invalid_credential")
        self.origin = origin.rstrip("/")
        self.token = token
        self.github = github
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, payload=None, lease=None, binary=False):
        if (
            not path.startswith("/")
            or path.startswith("//")
            or any(c in path for c in "\\\r\n")
        ):
            raise PublisherError("invalid_api_path")
        context = {
            "method": method if method in ("GET", "POST") else "OTHER",
            "endpoint": endpoint_category(method, path, github=self.github),
        }
        headers = {
            "Authorization": "Bearer " + self.token,
            "User-Agent": "Kometa-People-Publisher/1",
            "Accept": "image/jpeg, image/png" if binary else "application/json",
        }
        if self.github:
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        if lease:
            headers["X-Publication-Lease"] = lease
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        limit = MAX_IMAGE_BYTES if binary else 32 * 1024 * 1024
        deadline = time.monotonic() + 45
        status = None
        try:
            req = Request(self.origin + path, data=body, headers=headers, method=method)
            with self.opener.open(req, timeout=30) as response:
                status = getattr(response, "status", None)
                data = bytearray()
                while chunk := response.read1(min(65536, limit - len(data) + 1)):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise PublisherError(
                            "response_too_large",
                            status,
                            reason="response_limit_exceeded",
                            **context,
                        )
                    if time.monotonic() >= deadline:
                        raise PublisherError(
                            "remote_unavailable",
                            status,
                            defer=True,
                            reason="response_timeout",
                            **context,
                        )
            return bytes(data) if binary else json.loads(data or b"{}")
        except HTTPError as error:
            status = error.code
            headers = error.headers or {}
            rate_limited = status == 429 or (
                status == 403
                and (
                    headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in headers
                )
            )
            try:
                reason = http_reason(
                    error, github=self.github, rate_limited=rate_limited
                )
            finally:
                with suppress(HTTPException, OSError):
                    error.close()
            rate_limited = reason == "rate_limited"
            code = "remote_rate_limited" if rate_limited else "remote_http_error"
            raise PublisherError(
                code,
                status,
                defer=rate_limited or status >= 500,
                reason=reason,
                **context,
            ) from None
        except (HTTPException, URLError, OSError, ValueError) as error:
            reason = (
                "invalid_response_json"
                if isinstance(error, (json.JSONDecodeError, UnicodeError))
                else "network_failure"
            )
            raise PublisherError(
                "remote_unavailable", status, defer=True, reason=reason, **context
            ) from None
