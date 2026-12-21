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
from create_defaults.bulk.translations import Translations, legacy_case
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


def normalized_text(value):
    return unicodedata.normalize('NFC', ' '.join(value.split()).upper())


def names(document):
    entries = document['key_names']
    if not isinstance(entries, dict):
        raise ValueError('Invalid English translation names')
    resolved = {}
    for key, value in entries.items():
        caption = normalized_text(value) if isinstance(value, str) else ''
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


@lru_cache(maxsize=1)
def bundled_translations():
    return Translations({'en': ENGLISH})


def require_translation(value):
    normalized = normalized_text(value)
    if not normalized or any(token in normalized for token in ('TRANSLATION NOT FOUND', '<<', '>>')):
        raise Invalid('Replace unresolved placeholders or the missing-translation label in a corrected revision.')
    try:
        bundled = bundled_names()
    except (BulkError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        raise TranslationUnavailable('Could not read the bundled English translations. Try again shortly.') from error
    if normalized not in bundled.values():
        synced = synced_names()
        if normalized not in synced.values():
            raise missing_translation(normalized, bundled.keys() | synced.keys())


def validate_caption(request, *, translations=None):
    """Require translated rendered text at the publication boundary."""
    if request['kind'] != 'default':
        return
    if request.get('era_group', {}).get('kind') in {'series_add', 'chart', 'separator'}:
        from .series_groups import validate_text
        validate_text(request['era_group'])
        return
    if request.get('era_group', {}).get('kind') == 'award':
        from .award_groups import validate_text
        validate_text(request['era_group'])
        return
    intent = request.get('guided', {})
    if intent.get('action') == 'delete' or intent.get('rename'):
        return
    definition = request.get('template_snapshot', {}).get('definition', {})
    category = intent.get('category') or definition.get('category', '').lower()
    proposing = intent.get('proposed')
    caption = request.get('caption', '')
    if proposing and category == 'awards' and intent.get('award_family_new'):
        from .award_family_add import validate_new_family
        validate_new_family(request)
    if proposing and category == 'awards' and intent.get('award_year_caption'):
        from .category_add import award_year_caption
        from pathlib import PurePosixPath

        name = PurePosixPath(intent['destination']).stem
        if not re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', name):
            raise Invalid('The award year caption must match its filename.')
        spec = award_year_caption(definition, name)
        if spec != intent.get('catalog_caption'):
            raise Invalid('The award year caption must match the selected layout and filename.')
        translations = bundled_translations()
        validate_caption(dict(kind='default', template_snapshot={'definition': {'caption': spec}},
                              guided={'category': 'awards', 'action': 'replace'}), translations=translations)
        if translations.resolve(spec, 'en').text.upper() != caption:
            raise Invalid('The award year caption must match the selected layout and filename.')
        return
    if proposing and category == 'based' and intent.get('catalog_editor'):
        from .based_on import validate

        validate(request)
        # Based On catalog keys translate the entire phrase, including its
        # article. The layout-only newline must not change the lookup.
        require_translation(caption)
        return
    if proposing and category == 'contentrating' and intent.get('rating_system'):
        from .rating_editor import rating_code, caption_for, identity_for
        rating = intent['rating_system']
        code = rating_code(request['title'], rating['style'])
        if (caption != caption_for(code, rating['style'])
                or intent['destination'] != identity_for(rating['group'], code)):
            raise Invalid('The rating code and caption must match the selected system.')
        # The code is language-independent; the fixed heading is translated.
        if caption:
            require_translation('NOT RATED' if caption == 'NOT RATED' else caption.split()[0])
        return
    if proposing and category == 'country' and intent.get('country_pair'):
        from pathlib import PurePosixPath
        stem = PurePosixPath(intent['destination']).stem
        if caption != unicodedata.normalize('NFC', stem.upper()) or request['title'] != stem:
            raise Invalid('The Country caption and filename must match the geographic name.')
        require_translation(caption)
        return
    if proposing and category == 'genre':
        caption = request['title'].upper()
    if proposing and category in {'year', 'decade'} and intent.get('catalog_editor') and caption:
        from pathlib import PurePosixPath
        from .poster_categories import valid_new_code

        if caption == PurePosixPath(intent['destination']).stem and valid_new_code(category, caption):
            return
        raise Invalid('The caption must match the year in the catalog filename.')
    if code := intent.get('iso_language_code'):
        from pathlib import PurePosixPath
        from .language_codes import LANGUAGE_CATEGORIES, english_caption, name_for

        if (not intent.get('catalog_editor') or not proposing or category not in LANGUAGE_CATEGORIES
                or PurePosixPath(intent['destination']).stem != code
                or intent.get('caption_input') != name_for(code)
                or caption != english_caption(code, category)):
            raise Invalid('The language caption must match the selected ISO 639 code.')
        # The code supplies the identity; the English name is rendered text.
        require_translation(name_for(code))
        return
    if proposing and category == 'awards' and re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', caption):
        from pathlib import PurePosixPath
        if caption == PurePosixPath(intent['destination']).stem:
            return
        raise Invalid('The award year caption must match its filename.')
    if not caption and intent.get('poster_name_only'):
        return
    if not caption:
        # An empty override still renders the selected catalog caption.
        spec = definition.get('caption', {})
        if spec.get('mode') == 'translation':
            try:
                official = (translations or bundled_translations()).resolve(spec, 'en').text
            except BulkError as error:
                raise Invalid('The catalog caption translation could not be resolved. Check its translation key.') from error
            if not official or any(token in official.upper() for token in ('TRANSLATION NOT FOUND', '<<', '>>')):
                raise Invalid('The catalog caption contains an unresolved translation.')
        elif spec.get('mode') == 'shared':
            text = normalized_text(spec.get('text', ''))
            if not text:
                return
            # Existing numeric labels, fixed rating terms and the calendar
            # years are format data. Authored shared text still needs a key.
            if category in {'awards', 'year', 'decade'} and re.fullmatch(r'[0-9]+(?:-[0-9]+)?S?', text):
                return
            if category == 'contentrating' and re.fullmatch(r'(?:AGE|RATED) [A-Z0-9+.-]+', text):
                require_translation(text.split()[0])
                return
            from .guided import PLAYLIST_CAPTIONS
            if category == 'playlist' and text in PLAYLIST_CAPTIONS:
                return
            if category in {'audiolanguage', 'subtitlelanguage'}:
                text = text.removesuffix(' AUDIO').removesuffix(' SUBTITLES')
            if category == 'separators':
                text = text.removesuffix(' COLLECTIONS')
            require_translation(text)
        return
    if caption != legacy_case(caption.strip(), 'upper'):
        raise Invalid('Create a corrected revision to render the caption in uppercase.')
    if any(token in caption for token in ('TRANSLATION NOT FOUND', '<<', '>>')):
        raise Invalid('Replace unresolved placeholders or the missing-translation label in a corrected revision.')
    value = intent.get('caption_input', caption)
    from .guided import PLAYLIST_CAPTIONS
    if category == 'playlist' and normalized_text(value) in PLAYLIST_CAPTIONS:
        return
    if not proposing:
        try:
            official = bundled_translations().resolve(definition['caption'], 'en').text
        except (BulkError, KeyError):
            official = ''
        if normalized_text(value) == normalized_text(official):
            return
    require_translation(value)
