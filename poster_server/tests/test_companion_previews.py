"""Preview transport only serves bytes matching the revision's recorded blob."""

import base64
import hashlib
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image
import pytest
import requests

from create_people_posters.github_inventory_core import GitHubError, blob_sha
from poster_server import replacement


PATH = 'genre/overlays/standard/Adult Cartoons.png'
URL = 'https://raw.githubusercontent.com/Kometa-Team/Default-Images/master/genre/overlays/standard/Adult%20Cartoons.png'


def png(color):
    with Image.new('RGBA', (40, 20), color) as image, BytesIO() as buffer:
        image.save(buffer, 'PNG')
        return buffer.getvalue()


def response(status, data):
    value = requests.Response()
    value.status_code = status
    value.raw = BytesIO(data)
    return value


@pytest.fixture(autouse=True)
def clear_preview_cache():
    replacement.companion_image.cache_clear()
    yield
    replacement.companion_image.cache_clear()


def test_exact_public_png_avoids_the_github_api():
    data = png('green')
    with patch.object(requests.Session, 'get', return_value=response(200, data)) as fetch:
        with patch.object(replacement, 'ReadOnlyGitHub') as api:
            assert replacement.companion_image(blob_sha(data), PATH) == data
            assert replacement.companion_image(blob_sha(data), PATH) == data
            api.return_value.blob.assert_not_called()
    fetch.assert_called_once_with(URL, timeout=(3, 5), stream=True, allow_redirects=False)


@pytest.mark.parametrize('status', [200, 403])
def test_changed_or_unavailable_public_png_uses_the_bound_historical_blob(status):
    data = png('green')
    blob = blob_sha(data)
    remote = Mock()
    remote.blob.return_value = {
        'sha': blob, 'size': len(data), 'encoding': 'base64',
        'content': base64.b64encode(data).decode(),
    }
    with patch.object(requests.Session, 'get', return_value=response(status, png('red'))):
        with patch.object(replacement, 'ReadOnlyGitHub', return_value=remote):
            assert replacement.companion_image(blob, PATH) == data
    remote.blob.assert_called_once_with(blob)


def test_unavailable_exact_preview_can_be_retried():
    data = png('green')
    blob = blob_sha(data)
    remote = Mock()
    remote.blob.side_effect = GitHubError('rate limited', status=403)
    with patch.object(requests.Session, 'get', side_effect=[response(200, png('red')), response(200, data)]):
        with patch.object(replacement, 'ReadOnlyGitHub', return_value=remote):
            with pytest.raises(replacement.ArtworkUnavailable):
                replacement.companion_image(blob, PATH)
            assert replacement.companion_image(blob, PATH) == data


@pytest.mark.parametrize('raw_matches', [True, False])
def test_playlist_preimage_uses_verified_bytes_from_the_observed_commit(raw_matches):
    path = 'playlist/Alien & Predator (Timeline Order).jpg'
    head = 'f' * 40
    with Image.new('RGB', (40, 60), 'green') as image, BytesIO() as buffer:
        image.save(buffer, 'JPEG')
        data = buffer.getvalue()
    digest = blob_sha(data)
    remote = Mock()
    remote.blob.return_value = {
        'sha': digest, 'size': len(data), 'encoding': 'base64',
        'content': base64.b64encode(data).decode(),
    }
    if raw_matches:
        remote.blob.side_effect = GitHubError('rate limited', status=403)
    observed = {replacement.collision_key(path): {'path': path, 'blob': digest}}
    with patch.object(replacement, 'ReadOnlyGitHub', return_value=remote), \
            patch.object(replacement, 'destinations', return_value=(head, observed)), \
            patch.object(requests.Session, 'get', return_value=response(200, data if raw_matches else png('red'))) as fetch:
        preimage = replacement.current(path)
    assert preimage == {'path': path, 'head': head, 'blob': digest, 'size': len(data),
                        'sha256': hashlib.sha256(data).hexdigest()}
    fetch.assert_called_once_with(
        f'https://raw.githubusercontent.com/Kometa-Team/Default-Images/{head}/'
        'playlist/Alien%20%26%20Predator%20%28Timeline%20Order%29.jpg',
        timeout=(3, 5), stream=True, allow_redirects=False,
    )
    if raw_matches:
        remote.blob.assert_not_called()
    else:
        remote.blob.assert_called_once_with(digest)
