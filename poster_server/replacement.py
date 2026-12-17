"""Inspect and bind the current canonical JPEG before replacement approval."""

import base64
from functools import lru_cache
import hashlib
from io import BytesIO
import logging
import re
from urllib.parse import quote

from PIL import Image
import requests

from create_defaults.bulk.common import BulkError, relative_path
from create_defaults.bulk.remote import GitHubError, ReadOnlyGitHub, verify_image
from create_people_posters.github_inventory_core import blob_sha

from .publication_plan import BRANCH, MAX_ARTIFACT_BYTES, REPOSITORY, collision_key, destinations
from .storage import Invalid


def read_image(github, blob, image_format='JPEG'):
    if not isinstance(blob,str) or re.fullmatch(r'[a-f0-9]{40}',blob) is None:
        raise Invalid('Invalid canonical image identity')
    value = github.blob(blob)
    if (value['sha'] != blob or value['encoding'] != 'base64'
            or type(value['size']) is not int or not 0 < value['size'] <= MAX_ARTIFACT_BYTES):
        raise Invalid('Canonical artwork has an unexpected GitHub blob')
    data = base64.b64decode(''.join(value['content'].splitlines()),validate=True)
    if len(data) != value['size'] or blob_sha(data) != blob:
        raise Invalid('Canonical artwork does not match its Git blob')
    check_image(data, image_format)
    return data


def check_image(data, image_format):
    with Image.open(BytesIO(data)) as image:
        if image.format != image_format:
            raise Invalid(f'Canonical image is not a {image_format}')
        if image_format == 'PNG' and (image.width * image.height > 24_000_000 or getattr(image, 'n_frames', 1) != 1):
            raise Invalid('Canonical PNG is not a bounded single-frame image')
        image.verify()


def current(destination):
    artwork = current_artwork([destination])[destination]
    return artwork[0] if artwork else None


def current_artwork(paths, *, max_bytes=MAX_ARTIFACT_BYTES, expected=None):
    stage = 'inventory'
    try:
        with requests.Session() as session:
            github = ReadOnlyGitHub(session=session)
            head, occupied = destinations(github, paths)
            observed = {}
            for path in paths:
                key = collision_key(path)
                entry = occupied.get(key)
                if key in occupied and (entry is None or entry['path'] != path):
                    raise Invalid(f'{path} has a case, extension or file type collision')
                if expected is not None and (entry is None or expected[path] != entry['blob']):
                    raise Invalid(f'{path} changed. Open the gallery again to review the current artwork.')
                observed[path] = entry
            stage = 'JPEG'
            result = {}
            size = 0
            for path, entry in observed.items():
                if entry is None:
                    result[path] = None
                    continue
                data = exact_image(github, session, path, entry['blob'], 'JPEG', head)
                size += len(data)
                if size > max_bytes:
                    raise Invalid('The selected artwork exceeds the batch size limit. Select fewer posters.')
                result[path] = (dict(path=path, head=head, blob=entry['blob'], size=len(data),
                                     sha256=hashlib.sha256(data).hexdigest()), data)
            return result
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError, Image.DecompressionBombError) as error:
        if isinstance(error, Invalid):
            raise
        status = error.status if isinstance(error, GitHubError) else 0
        logging.getLogger(__name__).warning('Studio canonical artwork verification failed during %s (GitHub status %s).',
                                            stage, status or 'unknown')
        if stage == 'inventory':
            raise Invalid('Cannot verify the current artwork inventory. Try again shortly.') from None
        raise Invalid('Cannot verify the current canonical JPEG. Try again shortly.') from None


def image_from(previous):
    try:
        with requests.Session() as session:
            github = ReadOnlyGitHub(session=session)
            data = exact_image(github, session, previous['path'], previous['blob'], 'JPEG', previous.get('head', BRANCH))
            if len(data) != previous['size'] or hashlib.sha256(data).hexdigest() != previous['sha256']:
                raise Invalid('Canonical JPEG differs from the reviewed preimage')
            return data
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError, Image.DecompressionBombError) as error:
        if isinstance(error,Invalid):
            raise
        raise Invalid('Cannot load the reviewed canonical JPEG. Try again later.') from None


def same_image(old, current):
    return bool(current and all(old[key] == current[key] for key in ('path','blob','size','sha256')))


@lru_cache(maxsize=2)
def published_example(blob, path):
    try:
        with requests.Session() as session:
            return exact_image(ReadOnlyGitHub(session=session), session, path, blob, 'JPEG', BRANCH)
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError, Image.DecompressionBombError):
        raise ArtworkUnavailable('Published example is temporarily unavailable') from None


@lru_cache(maxsize=512)
def published_thumbnail(blob, path, head):
    try:
        # The gallery has already bound the path and blob to an immutable commit.
        with requests.Session() as session:
            session.trust_env = False
            data = raw_image(session, path, blob, 'JPEG', head)
        if data is None:
            raise ArtworkUnavailable('This thumbnail is temporarily unavailable')
        with Image.open(BytesIO(data)) as image, BytesIO() as out:
            image.thumbnail((360, 540))
            image.convert('RGB').save(out, format='JPEG', quality=82)
            return out.getvalue()
    except (requests.RequestException, BulkError, OSError, TypeError, ValueError, Image.DecompressionBombError):
        raise ArtworkUnavailable('This thumbnail is temporarily unavailable') from None


def companion_blobs(paths):
    try:
        with requests.Session() as session:
            _, occupied = destinations(ReadOnlyGitHub(session=session, max_bytes=4 * 1024**2), list(paths.values()))
        result = {}
        for asset, path in paths.items():
            key = collision_key(path)
            entry = occupied.get(key)
            if key in occupied and (entry is None or entry['path'] != path):
                raise Invalid(f'{path} has a case, extension or file type collision')
            result[asset] = entry['blob'] if entry else None
        return result
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError) as error:
        if isinstance(error, Invalid):
            raise
        raise Invalid('Cannot verify the current logo and overlays. Try again later.') from None


class ArtworkUnavailable(Invalid):
    """An exact remote preview could not be fetched."""


def raw_image(session, path, blob, image_format, ref):
    path = relative_path(path)
    suffix = '.png' if image_format == 'PNG' else '.jpg'
    if not path.endswith(suffix) or (ref != BRANCH and re.fullmatch(r'[a-f0-9]{40}', ref) is None):
        raise Invalid('Invalid canonical image path or revision')
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{ref}/{quote(path, safe='/')}"
    with session.get(url, timeout=(3, 5), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            return None
        data = bytearray()
        for chunk in response.iter_content(32768):
            data.extend(chunk)
            if len(data) > MAX_ARTIFACT_BYTES:
                return None
    if blob_sha(data) != blob:
        return None
    if image_format == 'PNG':
        verify_image(data, MAX_ARTIFACT_BYTES, suffix)
    else:
        check_image(data, image_format)
    return bytes(data)


def exact_image(github, session, path, blob, image_format, ref):
    if not isinstance(blob, str) or re.fullmatch(r'[a-f0-9]{40}', blob) is None:
        raise Invalid('Invalid canonical image identity')
    try:
        data = raw_image(session, path, blob, image_format, ref)
        if data is not None:
            return data
    except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError):
        pass
    # The blob endpoint can still supply the exact bytes when raw cannot.
    return read_image(github, blob, image_format)


@lru_cache(maxsize=12)
def companion_image(blob, path):
    with requests.Session() as session:
        try:
            return exact_image(ReadOnlyGitHub(session=session), session, path, blob, 'PNG', BRANCH)
        except (GitHubError, OSError, TypeError, ValueError, KeyError, Image.DecompressionBombError) as error:
            status = error.status if isinstance(error, GitHubError) else None
            logging.getLogger(__name__).warning('Studio companion preview unavailable (GitHub blob status %s).',
                                                status if isinstance(status, int) else 'unknown')
            raise ArtworkUnavailable('Cannot load the reviewed PNG. Try again shortly.') from None
