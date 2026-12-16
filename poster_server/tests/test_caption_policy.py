"""Verify the synced English resource before accepting its caption names."""

from io import BytesIO
from unittest.mock import patch

import pytest
import requests

from poster_server import caption_policy


@pytest.mark.parametrize(('status', 'data'), [
    (302, b'key_names: {comedy: Comedy}'),
    (200, b'key_names: {comedy: Comedy, comedy: Duplicate}'),
    (200, b'key_names: {title: "<<unresolved>>"}'),
    (200, b'x' * (caption_policy.MAX_RESOURCE_BYTES + 1)),
])
def test_unusable_synced_resource_is_a_retryable_lookup_failure(status, data):
    response = requests.Response()
    response.status_code = status
    response.raw = BytesIO(data)
    cache = caption_policy.SyncedNames()
    with patch.object(requests.Session, 'get', return_value=response) as fetch:
        for _ in range(2):
            with pytest.raises(caption_policy.TranslationUnavailable, match='Try again shortly'):
                cache()
    fetch.assert_called_once_with(
        caption_policy.SYNCED_ENGLISH, headers={}, timeout=(3, 5), stream=True, allow_redirects=False,
    )


def test_synced_resource_is_cached_and_conditionally_revalidated(monkeypatch):
    now = 10
    monkeypatch.setattr(caption_policy, 'monotonic', lambda: now)
    cache = caption_policy.SyncedNames()
    response, unchanged, updated = (requests.Response() for _ in range(3))
    response.status_code = updated.status_code = 200
    unchanged.status_code = 304
    unchanged.raw = BytesIO()
    response.headers['ETag'] = '"original"'
    response.raw = BytesIO(b'key_names: {comedy: Comedy, title: "<<unresolved>>"}')
    updated.raw = BytesIO(b'key_names: {comedy: Comedy, adult_mega: Adult Mega}')
    with patch.object(requests.Session, 'get', side_effect=[response, unchanged, updated]) as fetch:
        captions = {'comedy': 'COMEDY', 'title': ''}
        assert cache() == captions
        now += 299
        assert cache() == captions
        assert fetch.call_count == 1
        now += 1
        assert cache() == captions
        assert fetch.call_args.kwargs['headers'] == {'If-None-Match': '"original"'}
        now += 300
        assert cache()['adult_mega'] == 'ADULT MEGA'
        assert fetch.call_count == 3


def test_suggested_key_preserves_existing_translation():
    names = caption_policy.names({'key_names': {'adult_mega': '<<placeholder>>', 'cafe': 'Cafe\u0301'}})
    assert names['cafe'] == 'CAF\u00c9'
    issue = caption_policy.missing_translation('ADULT MEGA', names)
    assert issue.key.startswith('key_names->adult_mega_')
    assert issue.value == 'Adult Mega'
