"""Apply the English Defaults translation policy to Studio captions."""

from functools import lru_cache
import hashlib
import re
from threading import Lock
from time import monotonic
import unicodedata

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
    def __init__(self, key, value):
        super().__init__(f'TRANSLATION NOT FOUND. In Kometa Weblate, add {key} with the English value “{value}”.')
        self.key = key
        self.value = value


class TranslationUnavailable(Invalid):
    pass


def names(document):
    entries = document['key_names']
    if not isinstance(entries, dict):
        raise ValueError('Invalid English translation names')
    resolved = {}
    for key, value in entries.items():
        caption = unicodedata.normalize('NFC', value.strip().upper()) if isinstance(value, str) else ''
        if '<<' in caption or '>>' in caption or 'TRANSLATION NOT FOUND' in caption:
            caption = ''
        # Keep occupied keys even when their text cannot be rendered.
        resolved[key.lower()] = caption
    if not any(resolved.values()):
        raise ValueError('Missing English translation names')
    return resolved


@lru_cache(maxsize=1)
def bundled_names():
    return names(load_yaml(ENGLISH))


class SyncedNames:
    """Share one bounded conditional refresh across requests in this process."""

    def __init__(self):
        self.lock = Lock()
        self.entries = None
        self.etag = None
        self.refresh_at = 0
        self.available = False

    def __call__(self):
        with self.lock:
            if monotonic() >= self.refresh_at:
                try:
                    self.refresh()
                    self.available = True
                    self.refresh_at = monotonic() + 300
                except (requests.RequestException, yaml.YAMLError, BulkError, ValueError, KeyError,
                        TypeError, OSError, RecursionError):
                    self.available = False
                    self.refresh_at = monotonic() + 60
            if not self.available:
                raise TranslationUnavailable('Could not check the synced English translations. Try again shortly.')
            return self.entries

    def refresh(self):
        headers = {'If-None-Match': self.etag} if self.etag else {}
        with requests.Session() as session:
            session.trust_env = False
            with session.get(SYNCED_ENGLISH, headers=headers, timeout=(3, 5), stream=True,
                             allow_redirects=False) as response:
                if response.status_code == 304 and self.entries is not None and self.etag:
                    return
                if response.status_code != 200:
                    raise ValueError('English translation resource unavailable')
                data = bytearray()
                for chunk in response.iter_content(8192):
                    data.extend(chunk)
                    if len(data) > MAX_RESOURCE_BYTES:
                        raise ValueError('English translation resource exceeds the size limit')
                self.entries = names(yaml.load(bytes(data), Loader=SafeLoader))
                self.etag = response.headers.get('ETag')


synced_names = SyncedNames()


def missing_translation(value, occupied):
    plain = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()
    slug = re.sub('[^a-z0-9]+', '_', plain.lower()).strip('_')[:180] or 'caption'
    key = slug
    index = 0
    while key in occupied:
        index += 1
        digest = hashlib.sha256(f'{value}:{index}'.encode()).hexdigest()[:10]
        key = f'{slug}_{digest}'
    # Weblate's YAML editor uses an arrow between nested keys. The English
    # source text follows title casing while Studio renders uppercase.
    english = re.sub(r'(^|[\s(-])([^\W\d_])', lambda part: part[1] + part[2].upper(), value.lower())
    return MissingTranslation(f'key_names->{key}', english)


def validate_caption(request):
    """Require translated uppercase text at the publication boundary."""
    if request['kind'] != 'default':
        return
    intent = request.get('guided', {})
    if intent.get('action') == 'delete':
        return
    caption = request['caption']
    if intent.get('catalog_editor') and intent.get('proposed') and intent.get('category') == 'based':
        from .based_on import validate

        validate(request)
        return
    if intent.get('proposed') and intent.get('category') == 'contentrating' and intent.get('rating_system'):
        from .rating_editor import rating_code, caption_for, identity_for
        rating = intent['rating_system']
        code = rating_code(request['title'], rating['style'])
        if (caption != caption_for(code, rating['style'])
                or intent['destination'] != identity_for(rating['group'], code)):
            raise Invalid('The rating code and caption must match the selected system.')
        return
    if intent.get('proposed') and intent.get('category') == 'country' and intent.get('country_pair'):
        from pathlib import PurePosixPath
        stem = PurePosixPath(intent['destination']).stem
        if (caption != unicodedata.normalize('NFC', stem.upper()) or request['title'] != stem
                or 'TRANSLATION NOT FOUND' in caption or '<<' in caption or '>>' in caption):
            raise Invalid('The Country caption and filename must match the geographic name.')
        return
    if intent.get('proposed') and intent.get('category') == 'genre':
        caption = request['title'].upper()
    if not caption:
        return
    if (intent.get('catalog_editor') and intent.get('proposed') and intent.get('category') in {'year', 'decade'}):
        from pathlib import PurePosixPath
        from .poster_categories import valid_new_code

        if caption == PurePosixPath(intent['destination']).stem and valid_new_code(intent['category'], caption):
            return
        raise Invalid('The caption must match the year in the catalog filename.')
    if code := intent.get('iso_language_code'):
        from pathlib import PurePosixPath
        from .language_codes import LANGUAGE_CATEGORIES, english_caption, name_for

        category = intent.get('category')
        if (not intent.get('catalog_editor') or not intent.get('proposed') or category not in LANGUAGE_CATEGORIES
                or PurePosixPath(intent['destination']).stem != code
                or intent.get('caption_input') != name_for(code)
                or caption != english_caption(code, category)):
            raise Invalid('The language caption must match the selected ISO 639 code.')
        # A recognized ISO English name is authoritative for an English
        # addition. Known bundled translation keys remain attached when present.
        return
    uppercase = caption.strip().upper()
    normalized = unicodedata.normalize('NFC', intent.get('caption_input', caption).strip().upper())
    if 'TRANSLATION NOT FOUND' in normalized or '<<' in normalized or '>>' in normalized:
        raise Invalid('Replace unresolved placeholders or the missing-translation label in a corrected revision.')
    if caption != uppercase:
        raise Invalid('Create a corrected revision to render the caption in uppercase.')
    from .guided import PLAYLIST_CAPTIONS
    approved_playlist = intent.get('category') == 'playlist' and normalized in PLAYLIST_CAPTIONS
    bundled = bundled_names()
    if not approved_playlist and normalized not in bundled.values():
        definition = request['template_snapshot']['definition']
        official = ''
        if not intent.get('proposed'):
            try:
                official = Translations({'en': ENGLISH}).resolve(definition['caption'], 'en').text
            except BulkError:
                pass
        if normalized != unicodedata.normalize('NFC', official.strip().upper()):
            synced = synced_names()
            if normalized not in synced.values():
                raise missing_translation(normalized, bundled.keys() | synced.keys())
