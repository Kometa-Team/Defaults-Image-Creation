"""Studio form rules for the English artwork catalog."""

from functools import lru_cache
from pathlib import PurePosixPath
import re

from create_defaults.bulk.catalog import load_catalog
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.poster_destinations import ROOTS, belongs

LEGACY = frozenset({'genre', 'playlist', 'franchise', 'universe', 'seasonal', 'studio'})
# These categories can define a new identity directly. The rest use a
# catalog identity so a free-form caption cannot create a bogus code or family.
NAMED = frozenset({'network', 'streaming'})
CODE_FIELDS = {'aspect': 'Aspect ratio', 'decade': 'First year of the decade', 'year': 'Year'}
EXAMPLES = {
    'aspect': ('Aspect', 'aspect/1.33.jpg'), 'audiolanguage': ('Audio Language', 'audio_language/other.jpg'),
    'awards': ('Awards', 'award/pca/winner.jpg'), 'based': ('Based', 'based/Book.jpg'),
    'chart': ('Chart', 'chart/color/Simkl Trending Today.jpg'),
    'contentrating': ('Content Rating', 'content_rating/us/G.jpg'),
    'country': ('Country', 'country/color/Afghanistan.jpg'), 'decade': ('Decade', 'decade/1880.jpg'),
    'network': ('Network', 'network/color/#0.jpg'), 'resolution': ('Resolution', 'resolution/4k.jpg'),
    'separators': ('Separators', 'collectionless.jpg'),
    'streaming': ('Streaming', 'streaming/color/All 4.jpg'),
    'subtitlelanguage': ('Subtitle Language', 'subtitle_language/other.jpg'),
    'videoformat': ('Video Format', 'video_format/bluray.jpg'), 'year': ('Year', 'year/1880.jpg'),
}
DISPLAY = {category.lower(): category for category in ROOTS}


@lru_cache(maxsize=len(ROOTS))
def catalog(category):
    definitions = load_catalog([DISPLAY[category]])
    expanded, families, _ = Planner(generators=GENERATORS).expand(definitions)
    # Private inputs have no public poster destination.
    public = {key: row for key, row in expanded.items()
              if belongs(row.data['output']['remote_paths'].get('en'), category)}
    return public, {key: tuple(child for child in ids if child in public) for key, ids in families.items()}


@lru_cache(maxsize=len(ROOTS))
def families_by_poster(category):
    definitions, families = catalog(category)
    return {definitions[child].data['output']['remote_paths']['en']: parent
            for parent, children in families.items() for child in children}


def family_label(category, family):
    row = next((item for item in load_catalog([DISPLAY[category]], posters=[family]) if item.id == family), None)
    return row.data['display_name'] if row is not None else family


def logo_kind(definition):
    logo = definition.data['composer']['logo']
    if definition.data['dependencies']:
        return 'poster'
    if logo == 'transparent.png':
        return 'text'
    if logo.startswith('@base/') and definition.category == 'Separators':
        return 'background'
    return 'logo'


def overlay_group(path):
    parts = PurePosixPath(path).parts
    if len(parts) < 2:
        return None
    root, *folders, _ = parts
    if folders and folders[0] == 'white':
        if root == 'country':
            return None
        if root in {'network', 'streaming', 'chart'}:
            return root + '/white'
    return root


def named_variants(category, targets):
    if category not in NAMED:
        return {}
    result = {}
    for key, (_, path) in targets.items():
        style = PurePosixPath(path).parent.name
        suffix = provider_suffix(category, path)
        label = f'{style} · {suffix[1:]}' if suffix else style
        result.setdefault(label, key)
    return result


def valid_new_code(category, code):
    if category == 'aspect':
        return re.fullmatch(r'[1-9][0-9]?[.][0-9]{1,2}', code) is not None
    return (re.fullmatch(r'[12][0-9]{3}', code) is not None
            and (category != 'decade' or code.endswith('0')))


def provider_suffix(category, path):
    if category == 'streaming':
        stem = PurePosixPath(path).stem
        return next((suffix for suffix in ('_movies', '_originals', '_shows') if stem.endswith(suffix)), '')
    return ''
