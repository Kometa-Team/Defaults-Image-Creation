"""Bounded exact-person TMDb discovery for a leased People job."""

import hashlib
import http.client
import json
import re
import ssl
from urllib.parse import urlencode

PATH = re.compile(r"/[A-Za-z0-9_-]+\.jpe?g\Z", re.IGNORECASE)
MAX_IMAGE = 20 * 1024 * 1024


class DiscoveryError(Exception):
    """A sanitized discovery failure; responses and credentials are not logged."""


def fetch(host, path, limit):
    connection = http.client.HTTPSConnection(host, timeout=20, context=ssl.create_default_context())
    try:
        connection.request("GET", path, headers={"Accept": "application/json" if host == "api.themoviedb.org" else "image/*"})
        response = connection.getresponse()
        if response.status != 200:
            raise DiscoveryError("TMDb request rejected")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise DiscoveryError("TMDb response exceeds limit")
        return data
    except (OSError, http.client.HTTPException):
        raise DiscoveryError("TMDb transport unavailable") from None
    finally:
        connection.close()


def discover(person_id, api_key, *, get=fetch):
    """Return deduplicated profile paths for the immutable person ID only."""
    if type(person_id) is not int or person_id <= 0 or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", api_key):
        raise DiscoveryError("Invalid TMDb identity or credential")
    path = f"/3/person/{person_id}/images?" + urlencode({"api_key": api_key})
    try:
        profiles = json.loads(get("api.themoviedb.org", path, 1024 * 1024))["profiles"]
        if not isinstance(profiles, list) or len(profiles) > 10000:
            raise ValueError
        paths = []
        for item in profiles:
            value = item.get("file_path") if isinstance(item, dict) else None
            if isinstance(value, str) and PATH.fullmatch(value) and value not in paths:
                paths.append(value)
        return paths
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise DiscoveryError("Invalid TMDb profile response") from None


def profile_hash(path, *, get=fetch):
    if not isinstance(path, str) or not PATH.fullmatch(path):
        raise DiscoveryError("Invalid TMDb profile path")
    data = get("image.tmdb.org", "/t/p/original" + path, MAX_IMAGE)
    if not data:
        raise DiscoveryError("Empty TMDb profile")
    return hashlib.sha256(data).hexdigest()


def register_and_fetch(client, lease, path, *, get=fetch):
    """Register a proposal, then retrieve only Logscan's verified source bytes."""
    job = lease["manifest"]["job_id"]
    person = lease["manifest"]["tmdb_id"]
    proposed_hash = profile_hash(path, get=get)
    root = f"/api/people-worker/jobs/{job}"
    response = client.json(root + "/candidates", {"path": path, "sha256": proposed_hash}, lease=lease)
    source = response.get("source", {})
    # A duplicate physical hash may refer to a previously registered source;
    # its durable ordering and provenance come from Logscan, not our proposal.
    if source.get("sha256") != proposed_hash:
        raise DiscoveryError("Candidate verification identity mismatch")
    try:
        candidates = json.loads(client.request("GET", root + "/candidates", lease=lease))["sources"]
        indices = [i for i, item in enumerate(candidates) if item.get("sha256") == proposed_hash]
        if len(indices) != 1 or len(candidates) > 13:
            raise ValueError
        index = indices[0]
        expected = candidates[index]
        if expected.get("provenance", {}).get("tmdb_id") != person:
            raise ValueError
        data = client.request("GET", root + f"/inputs/{index}", lease=lease, limit=MAX_IMAGE)
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != proposed_hash:
            raise ValueError
        return index, expected, data
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise DiscoveryError("Verified candidate retrieval failed") from None
