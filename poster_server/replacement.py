"""Inspect and bind the current canonical JPEG before replacement approval."""

import base64
from functools import lru_cache
import hashlib
from io import BytesIO
import re

from PIL import Image
import requests

from create_defaults.bulk.common import BulkError
from create_defaults.bulk.remote import GitHubError, ReadOnlyGitHub
from create_people_posters.github_inventory_core import blob_sha

from .publication_plan import MAX_ARTIFACT_BYTES, collision_key, destinations
from .storage import Invalid


def read_image(github, blob):
    if not isinstance(blob,str) or re.fullmatch(r'[a-f0-9]{40}',blob) is None:
        raise Invalid('Invalid canonical image identity')
    value = github.blob(blob)
    if (value['sha'] != blob or value['encoding'] != 'base64'
            or type(value['size']) is not int or not 0 < value['size'] <= MAX_ARTIFACT_BYTES):
        raise Invalid('Canonical JPEG has an unexpected GitHub blob')
    data = base64.b64decode(''.join(value['content'].splitlines()),validate=True)
    if len(data) != value['size'] or blob_sha(data) != blob:
        raise Invalid('Canonical JPEG does not match its Git blob')
    with Image.open(BytesIO(data)) as image:
        if image.format != 'JPEG':
            raise Invalid('Canonical image is not a JPEG')
        image.verify()
    return data


def current(destination):
    try:
        with requests.Session() as session:
            github = ReadOnlyGitHub(session=session)
            head,occupied = destinations(github,[destination])
            key = collision_key(destination)
            if key not in occupied:
                return None
            entry = occupied[key]
            if not entry or entry['path'] != destination:
                raise Invalid('The destination has a case, extension or file type collision')
            data = read_image(github,entry['blob'])
            return dict(path=destination,head=head,blob=entry['blob'],size=len(data),
                        sha256=hashlib.sha256(data).hexdigest())
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError) as error:
        if isinstance(error,Invalid):
            raise
        raise Invalid('Cannot verify the current canonical JPEG. Try again later.') from None


def image_from(previous):
    try:
        with requests.Session() as session:
            data = read_image(ReadOnlyGitHub(session=session),previous['blob'])
            if len(data) != previous['size'] or hashlib.sha256(data).hexdigest() != previous['sha256']:
                raise Invalid('Canonical JPEG differs from the reviewed preimage')
            return data
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError) as error:
        if isinstance(error,Invalid):
            raise
        raise Invalid('Cannot load the reviewed canonical JPEG. Try again later.') from None


def same_image(old, current):
    return bool(current and all(old[key] == current[key] for key in ('path','blob','size','sha256')))


@lru_cache(maxsize=2)
def published_example(blob):
    try:
        with requests.Session() as session:
            return read_image(ReadOnlyGitHub(session=session),blob)
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError):
        raise Invalid('Published example is temporarily unavailable') from None


@lru_cache(maxsize=160)
def published_thumbnail(blob):
    try:
        with requests.Session() as session:
            data = read_image(ReadOnlyGitHub(session=session), blob)
        with Image.open(BytesIO(data)) as image, BytesIO() as out:
            image.thumbnail((360, 540))
            image.convert('RGB').save(out, format='JPEG', quality=82)
            return out.getvalue()
    except (GitHubError, BulkError, OSError, TypeError, ValueError, KeyError):
        raise Invalid('This thumbnail is temporarily unavailable') from None
