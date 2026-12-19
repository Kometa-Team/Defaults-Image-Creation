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

@pytest.mark.parametrize('category,caption,text,extra', [
    ('based', 'BASED ON A\nBIOGRAPHY', 'BASED ON A BIOGRAPHY',
     {'caption_input': 'A Biography', 'destination': 'based/Biography.jpg', 'title': 'Biography'}),
    ('country', 'NEW REGION', 'NEW REGION',
     {'country_pair': True, 'destination': 'country/color/New Region.jpg', 'title': 'New Region'}),
    ('awards', 'SPECIAL STUDIO AWARD', 'SPECIAL STUDIO AWARD', {}),
    ('chart', 'STUDIO TOP CHART', 'STUDIO TOP CHART', {}),
    ('separators', 'STUDIO SECTION COLLECTIONS', 'STUDIO SECTION', {'caption_input': 'Studio Section'}),
    ('genre', 'STUDIO GENRE', 'STUDIO GENRE', {'title': 'Studio Genre'}),
    ('playlist', 'STUDIO PLAYLIST', 'STUDIO PLAYLIST', {}),
    ('seasonal', 'STUDIO CELEBRATION', 'STUDIO CELEBRATION', {}),
])
def test_rendered_natural_language_requires_translation(monkeypatch, category, caption, text, extra):
    names = {}
    monkeypatch.setattr(caption_policy, 'synced_names', lambda: names)
    metadata = dict(kind='default', title=extra.get('title', caption), caption=caption,
                    guided=dict(category=category, proposed=True, action='add', catalog_editor=True, **extra))
    with pytest.raises(caption_policy.MissingTranslation) as error:
        caption_policy.validate_caption(metadata)
    assert caption_policy.normalized_text(error.value.value) == text
    names['new_translation'] = text
    caption_policy.validate_caption(metadata)


@pytest.mark.parametrize('category', ['audiolanguage', 'subtitlelanguage'])
def test_iso_language_name_requires_translation(monkeypatch, category):
    from poster_server.language_codes import english_caption, name_for
    code = 'ace'
    name = name_for(code)
    names = {}
    monkeypatch.setattr(caption_policy, 'synced_names', lambda: names)
    directory = 'audio_language' if category == 'audiolanguage' else 'subtitle_language'
    metadata = dict(kind='default', title=code, caption=english_caption(code, category),
                    guided=dict(category=category, catalog_editor=True, proposed=True, iso_language_code=code,
                                caption_input=name, destination=f'{directory}/{code}.jpg', action='add'))
    monkeypatch.setattr(caption_policy, 'bundled_names', dict)
    with pytest.raises(caption_policy.MissingTranslation):
        caption_policy.validate_caption(metadata)
    names['language'] = name.upper()
    caption_policy.validate_caption(metadata)


@pytest.mark.parametrize('category,caption,extra', [
    ('aspect', '', {'poster_name_only': True}),
    ('contentrating', 'AGE 18+', {'rating_system': {'group': 'cs', 'style': 'age'},
                                'destination': 'content_rating/cs/18.jpg'}),
    ('decade', '2060', {'destination': 'decade/2060.jpg'}),
    ('year', '2061', {'destination': 'year/2061.jpg'}),
    ('network', '', {'poster_name_only': True}),
    ('resolution', '', {'poster_name_only': True}),
    ('streaming', '', {'poster_name_only': True}),
    ('videoformat', '', {'poster_name_only': True}),
    ('franchise', '', {'poster_name_only': True}),
    ('universe', '', {'poster_name_only': True}),
    ('studio', '', {'poster_name_only': True}),
])
def test_structured_or_logo_only_categories_do_not_require_new_translation(monkeypatch, category, caption, extra):
    def unexpected():
        pytest.fail('Structured labels and logo-only artwork should not request a new translation')
    monkeypatch.setattr(caption_policy, 'synced_names', unexpected)
    title = '18' if category == 'contentrating' else 'Brand or code'
    metadata = dict(kind='default', title=title, caption=caption,
                    guided=dict(category=category, proposed=True, action='add', catalog_editor=True, **extra))
    caption_policy.validate_caption(metadata)


def test_inherited_caption_is_checked_without_an_override(monkeypatch):
    monkeypatch.setattr(caption_policy, 'synced_names', dict)
    metadata = dict(kind='default', title='Studio Region', caption='',
                    guided=dict(category='country', action='replace'),
                    template_snapshot={'definition': {'caption': {'mode': 'shared', 'text': 'STUDIO REGION'}}})
    with pytest.raises(caption_policy.MissingTranslation):
        caption_policy.validate_caption(metadata)
