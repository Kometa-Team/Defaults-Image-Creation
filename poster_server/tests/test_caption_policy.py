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
    with patch.object(requests.Session, 'get', return_value=response) as fetch:
        with pytest.raises(caption_policy.TranslationUnavailable, match='Try again shortly'):
            caption_policy.synced_names(1000)
    fetch.assert_called_once_with(
        caption_policy.SYNCED_ENGLISH, timeout=(3, 5), stream=True, allow_redirects=False,
    )


def test_synced_resource_names_are_cached_for_the_current_window():
    response = requests.Response()
    response.status_code = 200
    response.raw = BytesIO(b'key_names: {comedy: Comedy, title: "<<unresolved>>"}')
    caption_policy.synced_names.cache_clear()
    try:
        with patch.object(requests.Session, 'get', return_value=response) as fetch:
            assert caption_policy.synced_names(1000) == {'COMEDY'}
            assert caption_policy.synced_names(1000) == {'COMEDY'}
        assert fetch.call_count == 1
    finally:
        caption_policy.synced_names.cache_clear()
