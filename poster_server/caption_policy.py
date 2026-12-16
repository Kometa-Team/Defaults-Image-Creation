"""Apply the English Defaults translation policy to Studio captions."""

from functools import lru_cache
from time import monotonic

import requests
import yaml

from create_defaults.bulk.common import BulkError, SafeLoader, load_yaml
from create_defaults.bulk.languages import CONTRIBUTION
from create_defaults.bulk.translations import Translations
from .adapters import ROOT
from .storage import Invalid

ENGLISH = ROOT / 'create_defaults/fixtures/english/en.yml'
SYNCED_ENGLISH = 'https://raw.githubusercontent.com/Kometa-Team/Translations/master/defaults/en.yml'
WEBLATE = CONTRIBUTION['url']
MAX_RESOURCE_BYTES = 256 * 1024


class MissingTranslation(Invalid):
    pass


class TranslationUnavailable(Invalid):
    pass


def names(document):
    entries = document['key_names']
    if not isinstance(entries, dict):
        raise ValueError('Invalid English translation names')
    resolved = frozenset(value.strip().upper() for value in entries.values()
                         if isinstance(value, str) and value.strip() and '<<' not in value and '>>' not in value)
    if not resolved:
        raise ValueError('Missing English translation names')
    return resolved


@lru_cache(maxsize=1)
def bundled_names():
    return names(load_yaml(ENGLISH))


@lru_cache(maxsize=1)
def synced_names(cache_window):
    # Only captions absent from the bundled catalog need a network request.
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(SYNCED_ENGLISH, timeout=(3, 5), stream=True, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError('English translation resource unavailable')
                data = bytearray()
                for chunk in response.iter_content(8192):
                    data.extend(chunk)
                    if len(data) > MAX_RESOURCE_BYTES:
                        raise ValueError('English translation resource exceeds the size limit')
        return names(yaml.load(bytes(data), Loader=SafeLoader))
    except (requests.RequestException, yaml.YAMLError, BulkError, ValueError, KeyError, TypeError, OSError, RecursionError):
        raise TranslationUnavailable('Could not check the synced English translations. Try again shortly.') from None


def validate_caption(request):
    """Block unresolved captions before rendering or accepting an existing preview."""
    if request['kind'] != 'default':
        return
    intent = request.get('guided', {})
    if intent.get('action') == 'delete':
        return
    caption = request['caption']
    if intent.get('proposed') and intent.get('category') == 'genre':
        caption = request['title'].upper()
    if not caption:
        return
    normalized = caption.strip().upper()
    missing = f'TRANSLATION NOT FOUND for “{normalized}”. Add the English caption in Kometa Weblate and wait for it to sync.'
    if 'TRANSLATION NOT FOUND' in normalized or '<<' in normalized or '>>' in normalized:
        raise MissingTranslation(missing)
    if caption != normalized:
        raise Invalid('Create a corrected revision to render the caption in uppercase.')
    from .guided import PLAYLIST_CAPTIONS
    approved_playlist = intent.get('category') == 'playlist' and normalized in PLAYLIST_CAPTIONS
    if not approved_playlist and normalized not in bundled_names():
        definition = request['template_snapshot']['definition']
        official = ''
        if not intent.get('proposed'):
            try:
                official = Translations({'en': ENGLISH}).resolve(definition['caption'], 'en').text
            except BulkError:
                pass
        if normalized != official.strip().upper() and normalized not in synced_names(int(monotonic() // 300)):
            raise MissingTranslation(missing)
