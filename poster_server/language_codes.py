"""Canonical English language names from the bundled ISO 639-2 registry."""

from functools import lru_cache
import json
from pathlib import Path, PurePosixPath
import unicodedata

from create_defaults.bulk.poster_destinations import belongs
from create_defaults.bulk.translations import legacy_case
from .storage import Invalid

LANGUAGE_CATEGORIES = ('audiolanguage', 'subtitlelanguage')


@lru_cache(maxsize=1)
def names():
    return json.loads(Path(__file__).with_name('iso639_names.json').read_text(encoding='utf-8'))['names']


def name_for(code):
    name = names().get(code)
    if name is None:
        raise Invalid('Choose a recognized ISO 639 language from the list.')
    return name


def english_caption(code, category):
    suffix = {'audiolanguage': ' Audio', 'subtitlelanguage': ' Subtitles'}[category]
    return unicodedata.normalize('NFC', legacy_case(name_for(code) + suffix, 'upper'))


def available(store, previous=None):
    from .guided import catalog_targets

    paths = {path for category in LANGUAGE_CATEGORIES for _, path in catalog_targets(category).values()}
    paths.update(path for path in store.pending_destinations(previous)
                 if any(belongs(path, category) for category in LANGUAGE_CATEGORIES))
    occupied = {PurePosixPath(path).stem.casefold() for path in paths}
    return [(code, name) for code, name in sorted(names().items(), key=lambda row: (row[1].casefold(), row[0]))
            if code not in occupied]
