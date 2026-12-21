"""Studio form rules for the English artwork catalog."""

from functools import lru_cache
from pathlib import PurePosixPath
import re

from create_defaults.bulk.catalog import load_catalog
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.poster_destinations import ROOTS, belongs

LEGACY = frozenset({'genre', 'playlist', 'franchise', 'universe', 'seasonal', 'studio'})
# Provider names use the brand-only and media-type catalog layouts.
NAMED = frozenset({'network', 'streaming'})
CODE_FIELDS = {'aspect': 'Aspect ratio', 'decade': 'First year of the decade', 'year': 'Year'}
EXAMPLES = {
    'aspect': ('Aspect', 'aspect/1.33.jpg'), 'audiolanguage': ('Audio Language', 'audio_language/other.jpg'),
    'awards': ('Awards', 'award/pca/winner.jpg'), 'based': ('Based', 'based/Book.jpg'),
    'chart': ('Chart', 'chart/color/Plex People Watching.jpg'),
    'contentrating': ('Content Rating', 'content_rating/us/G.jpg'),
    'country': ('Country', 'country/color/Canada.jpg'), 'decade': ('Decade', 'decade/1880.jpg'),
    'network': ('Network', 'network/color/#0.jpg'), 'resolution': ('Resolution', 'resolution/4k.jpg'),
    'separators': ('Separators', 'collectionless.jpg'),
    'streaming': ('Streaming', 'streaming/color/All 4.jpg'),
    'subtitlelanguage': ('Subtitle Language', 'subtitle_language/other.jpg'),
    'videoformat': ('Video Format', 'video_format/bluray.jpg'), 'year': ('Year', 'year/1880.jpg'),
}
AWARD_FAMILY_NAMES = {
    'bafta': 'BAFTA', 'berlinale': 'Berlinale', 'cannes': 'Cannes', 'cesar': 'César',
    'choice': 'Critics Choice', 'emmys': 'Emmys', 'golden': 'Golden Globes',
    'nfr': 'National Film Registry', 'oscars': 'Oscars', 'pca': "People's Choice Awards",
    'razzie': 'Razzies', 'sag': 'Screen Actors Guild', 'spirit': 'Independent Spirit Awards',
    'sundance': 'Sundance', 'tiff': 'TIFF', 'venice': 'Venice',
}


def award_family(path):
    parts = PurePosixPath(path or '').parts
    if len(parts) >= 3 and parts[0] == 'award':
        return parts[1]
    return 'other' if len(parts) == 2 and parts[0] == 'award' else None


def award_family_name(family):
    if not family:
        return ''
    if family in AWARD_FAMILY_NAMES:
        return AWARD_FAMILY_NAMES[family]
    # The first authored entry of a new family keeps its submitted display name.
    for row in catalog('awards')[0].values():
        data = row.data
        if (award_family(data['output']['remote_paths']['en']) == family
                and data['source'].get('kind') == 'authored'
                and data['color_assignment']['origin'] == 'independent'):
            return data['display_name']
    return family.replace('_', ' ').replace('-', ' ').title()


def award_sample(paths, family):
    return min(paths, key=lambda path: (
        PurePosixPath(path).stem.casefold() != family.casefold(),
        PurePosixPath(path).stem.casefold() not in {'winner', 'all_time'},
        len(PurePosixPath(path).parts), path.casefold(),
    ), default=None)


CRITERIA = {
    'aspect': (
        'Enter an aspect ratio such as 1.78. Studio creates the correctly proportioned white television, '
        'stand and Comfortaa decimal lettering automatically. The ratio determines the filename. '
        'Choose a background color for the poster.'
    ),
    'audiolanguage': (
        'Choose an available ISO 639 language. Studio supplies its English name. Studio creates matching Audio Language and Subtitle Language posters with the same background color and their respective text captions.'
    ),
    'awards': (
        'Choose the award family and variant layout, then enter its year or variant code. '
        'Use the shared award logo and background color. Captions follow the catalog translations.'
    ),
    'based': (
        'Choose a suggested source type or enter your own, including A or AN where appropriate. '
        'Studio places the Based On heading on the first line and the source type below it in white Comfortaa. '
        'The source type determines the filename.'
    ),
    'chart': (
        'Choose a chart provider, select a Top rank range and any catalog captions you need, and enter additional English captions. All charts in the family share a background and logo pair. '
        'Studio generates both Color and White posters and their applicable companion overlays.'
    ),
    'contentrating': (
        'Choose an existing rating system or create a new provider or ISO 3166 country system. '
        'Provider ratings share one white logo and background; country ratings use their official white rating symbols.'
    ),
    'country': (
        'Upload a transparent PNG showing the geographic outline filled with its flag. '
        'Enter the English country, continent or geographic area name; it determines the caption and filename. '
        'Studio fits the map to the standard layout and creates both posters with one shared background and the appropriate overlays.'
    ),
    'decade': (
        'Enter the first year of the decade, such as 1990. Studio uses the catalog era typography. '
        'The Best Of layout uses the matching published decade poster.'
    ),
    'network': (
        'Use a transparent PNG network logo and enter the network name for the filename. '
        'Review both Color and White variants, including their applicable Standard and Bigger overlays.'
    ),
    'resolution': (
        'Choose the resolution or standards layout and enter the resolution code. '
        'Use a transparent PNG resolution icon. White logos are standard. The Other layout uses a caption.'
    ),
    'separators': (
        'Enter the English words before Collections. Studio creates the separator in every catalog color, using the existing backgrounds and typography.'
    ),
    'streaming': (
        'Use a transparent PNG streaming provider logo and enter the provider name. '
        'Choose Base, Movies, Originals or Shows. Studio creates the required Color and White pair and applicable overlays.'
    ),
    'subtitlelanguage': (
        'Choose an available ISO 639 language. Studio supplies its English name. Studio creates matching Subtitle Language and Audio Language posters with the same background color and their respective text captions.'
    ),
    'videoformat': (
        'Enter the video format code for the filename and use its transparent PNG logo. '
        'The catalog layout supports original colors and white logos.'
    ),
    'year': (
        'Enter the four-digit year. Studio uses the catalog era typography for the year caption. '
        'The Best Of layout uses the matching published year poster.'
    ),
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
        from .aspect_icon import normalize_ratio

        try:
            normalize_ratio(code)
            return True
        except ValueError:
            return False
    return (re.fullmatch(r'[12][0-9]{3}', code) is not None
            and (category != 'decade' or code.endswith('0')))


def provider_suffix(category, path):
    if category == 'streaming':
        stem = PurePosixPath(path).stem
        return next((suffix for suffix in ('_movies', '_originals', '_shows') if stem.endswith(suffix)), '')
    return ''
