"""HTTP transport for the separate Logscan and GitHub publisher credentials."""

import json
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_IMAGE_BYTES = 20 * 1024 * 1024


class PublisherError(Exception):
    """A bounded, credential-safe operational failure."""

    def __init__(self, code, status=None, *, defer=False):
        super().__init__(code)
        self.code = code
        self.status = status
        self.defer = defer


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
        try:
            req = Request(self.origin + path, data=body, headers=headers, method=method)
            with self.opener.open(req, timeout=30) as response:
                data = bytearray()
                while chunk := response.read1(min(65536, limit - len(data) + 1)):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise PublisherError("response_too_large")
                    if time.monotonic() >= deadline:
                        raise PublisherError("remote_unavailable", defer=True)
            return bytes(data) if binary else json.loads(data or b"{}")
        except HTTPError as error:
            status = error.code
            rate_limited = status == 429 or (
                status == 403
                and (
                    error.headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in error.headers
                )
            )
            error.close()
            code = "remote_rate_limited" if rate_limited else "remote_http_error"
            raise PublisherError(
                code, status, defer=rate_limited or status >= 500
            ) from None
        except (HTTPException, URLError, OSError, ValueError):
            raise PublisherError("remote_unavailable", defer=True) from None
