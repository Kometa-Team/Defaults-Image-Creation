"""Catalog and canonical destination rules for the guided submission flow."""

from functools import lru_cache
import logging
from pathlib import PurePosixPath
import re
from threading import Lock
from time import monotonic
import unicodedata
from urllib.parse import quote

import requests
import yaml

from create_defaults.bulk.catalog import CATALOG, load_catalog
from create_defaults.bulk.common import BulkError, SafeLoader, _mapping, confined, relative_path
from create_defaults.bulk.config import CATEGORIES as DIC_CATEGORIES
from create_defaults.bulk.definitions import Definition, merge
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.remote import GitHubError, ReadOnlyGitHub
from create_defaults.bulk.retirement import RETIREMENT_DIRECTORIES, is_retired, read_retirements

from .adapters import NAME_ONLY_CATEGORIES
from .publication_plan import BRANCH, REPOSITORY, collision_key, destinations
from .replacement import ArtworkUnavailable
from .storage import Invalid

ACTION_LABELS = {'add': 'Add', 'replace': 'Modify', 'delete': 'Delete'}
ACTIONS = {action: f'{label} a poster' for action, label in ACTION_LABELS.items()}
PLAYLIST_CAPTIONS = ('TIMELINE ORDER', 'PROPER VIEWING ORDER')
WHITE_LOGO_CATEGORIES = frozenset({'genre', 'playlist', 'franchise', 'universe', 'seasonal'})
LOGO_COLOR_LABELS = {'white': 'Make logo white', 'original': 'Keep original colors'}
DELETE_SELECTION_LIMIT = 25
CATEGORIES = {
    'genre': {
        'name': 'Genre', 'example': 'genre/Action.jpg',
        'blob': 'e1358d6395a4a9ef133258ed3e3587aa39afa340',
        'criteria': 'Use a transparent PNG logo for the genre collection. Its English caption, font, and background come from the catalog.',
    },
    'playlist': {
        'name': 'Playlist', 'example': 'playlist/Arrowverse (Timeline Order).jpg',
        'blob': '3cfcfb0efb1745fbeccb8904819003221d2d2e5e',
        'criteria': 'Use a transparent PNG logo that fits the bounded playlist layout. The catalog sets the font. When modifying a poster, choose a caption or enter another English caption. You can choose a background color.',
    },
    'franchise': {'name': 'Franchise', 'example': 'franchise/Reacher.jpg'},
    'universe': {'name': 'Universe', 'example': 'universe/avp.jpg'},
    'seasonal': {'name': 'Seasonal', 'example': 'seasonal/aapi.jpg'},
    'studio': {'name': 'Studio', 'example': 'studio/101 Studios.jpg'},
}
DEFINITION_REQUIRED = 'This separate poster needs a catalog entry before publication.'


def published_url(path):
    return f'https://github.com/{REPOSITORY}/blob/{BRANCH}/' + quote(path)


def canonical_path(path, category):
    try:
        path = relative_path(path)
    except BulkError:
        raise Invalid('Choose an English JPEG in this category') from None
    if not re.fullmatch(re.escape(category) + r'/[^/]+[.]jpg', path):
        raise Invalid('Choose an English JPEG in this category')
    return path


def new_poster_path(category, filename, original):
    filename = unicodedata.normalize('NFC', filename.strip())
    has_jpg = filename.lower().endswith('.jpg')
    stem = filename[:-4] if has_jpg else filename
    if (not 1 <= len(stem) <= 120 or stem.startswith('.') or stem.endswith(('.', ' '))
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', stem)
            or (not has_jpg and PurePosixPath(filename).suffix)
            or stem.lower().endswith(('.jpg', '.jpeg', '.png'))):
        raise Invalid('Enter a poster filename such as Monster.jpg (no folders or other file extensions)')
    stem = re.sub(r'(^|[\s(-])([^\W\d_])', lambda part: part[1] + part[2].upper(), stem)
    path = canonical_path(f'{category}/{stem}.jpg', category)
    if original is not None and collision_key(path) == collision_key(original):
        raise Invalid('Choose a different filename or explicitly keep the original filename')
    return path


def logo_filename_stem(upload, limit):
    filename = upload.filename if upload else ''
    if not filename or not filename.lower().endswith('.png'):
        return ''
    return filename[:-4].strip()[:limit]


def named_poster_path(category, name, upload, original=None):
    name = name.strip() or logo_filename_stem(upload, 120)
    if name.lower().endswith('.jpg'):
        name = name[:-4]
    if not name:
        raise Invalid('Enter a poster name or select a transparent PNG logo.')
    return new_poster_path(category, name + '.jpg', original)


def genre_caption(path):
    return unicodedata.normalize('NFC', PurePosixPath(path).stem.upper())


def caption_filename_stem(caption):
    # Lowercasing for title case can change uppercase text such as capital ẞ.
    lower = caption.lower()
    return lower if unicodedata.normalize('NFC', lower.upper()) == caption else caption


def caption_path(category, caption, original):
    name = CATEGORIES[category]['name']
    stem = caption_filename_stem(caption)
    try:
        destination = new_poster_path(category, stem + '.jpg', original)
    except Invalid:
        raise Invalid(f'Use a {name} caption that can form a distinct JPEG filename.') from None
    destination = unicodedata.normalize('NFC', destination)
    if genre_caption(destination) != caption:
        raise Invalid(f'Use a {name} caption that can form a JPEG filename with the same lettering.')
    return destination


def new_genre_path(caption, original):
    return caption_path('genre', caption, original)


def playlist_base_name(path, original_caption):
    stem = PurePosixPath(path).stem
    base, separator, suffix = stem.rpartition(' (')
    if separator and suffix.endswith(')') and suffix[:-1].casefold() == original_caption.casefold():
        return base
    return stem


def new_playlist_path(caption, original, name):
    stem = caption_filename_stem(caption)
    if not name.strip() or name.lower().endswith(('.jpg', '.jpeg', '.png')):
        raise Invalid('Enter a playlist name without a filename extension.')
    name = name.strip()
    try:
        destination = new_poster_path('playlist', f'{name} ({stem}).jpg', original)
    except Invalid:
        raise Invalid('Use a Playlist caption that can form a distinct JPEG filename.') from None
    if not unicodedata.normalize('NFC', PurePosixPath(destination).stem.upper()).endswith(f' ({caption})'):
        raise Invalid('Use a Playlist caption that can form a JPEG filename with the same lettering.')
    return destination


def validate_filename_choice(request):
    intent = request.get('guided', {})
    caption = request.get('caption')
    if intent.get('action') == 'replace' and intent.get('category') == 'genre':
        if not caption:
            _, caption, _ = replacement_defaults('genre', request['template'])
        if unicodedata.normalize('NFC', caption.strip().upper()) != genre_caption(intent['destination']):
            raise Invalid('The Genre caption must match the filename. Create a corrected revision before publishing.')
        return
    if intent.get('action') != 'replace' or not caption or intent.get('filename_action') in {'keep', 'new'}:
        return
    _, original, _ = replacement_defaults(intent['category'], request['template'])
    if caption.strip().upper() != original.strip().upper():
        raise Invalid('The caption changed. Create a corrected revision and confirm the filename before publishing.')


@lru_cache(maxsize=len(CATEGORIES))
def category_catalog(category):
    return tuple(load_catalog([CATEGORIES[category]['name']]))


@lru_cache(maxsize=len(CATEGORIES))
def catalog_targets(category):
    return {row.id: (row.data['display_name'], path)
            for row in category_catalog(category)
            if not row.data['dependencies'] and not row.data['generator']
            for path in [row.data['output']['remote_paths'].get('en')]
            if isinstance(path, str) and re.fullmatch(re.escape(category) + r'/[^/]+[.]jpg', path)}


@lru_cache(maxsize=len(CATEGORIES))
def catalog_backgrounds_by_path(category):
    targets = catalog_targets(category)
    return {targets[row.id][1]: row.data['composer']['base_color']
            for row in category_catalog(category) if row.id in targets}


def live_entries(category):
    try:
        with requests.Session() as session:
            return destinations(ReadOnlyGitHub(session=session, max_bytes=4*1024**2),
                                [CATEGORIES[category]['example']])[1]
    except (GitHubError, BulkError, KeyError, TypeError, ValueError):
        raise Invalid('The current artwork inventory could not be verified. Try again later.') from None


_gallery_lock = Lock()
_gallery_snapshot = None
_gallery_refresh_after = 0
_gallery_trees = {}


def gallery_snapshot(*, refresh=True):
    # Reuse the loaded commit for thumbnails and while a refresh is in flight.
    snapshot = _gallery_snapshot
    if snapshot is not None and (not refresh or _gallery_lock.locked()):
        return snapshot

    with _gallery_lock:
        if monotonic() >= _gallery_refresh_after:
            _refresh_gallery()
        if _gallery_snapshot is None:
            raise ArtworkUnavailable('The published gallery is temporarily unavailable. Try again shortly.')
        return _gallery_snapshot


def _refresh_gallery():
    global _gallery_snapshot, _gallery_refresh_after
    retry_delay = 60

    def defer_retry(delay):
        nonlocal retry_delay
        retry_delay = max(retry_delay, delay)
        raise GitHubError('Gallery inventory will retry on a later request')

    try:
        with requests.Session() as session:
            github = ReadOnlyGitHub(session=session, max_bytes=4*1024**2, sleep=defer_retry)
            paths = [policy['example'] for policy in CATEGORIES.values()]
            _gallery_snapshot = destinations(github, paths, tree_cache=_gallery_trees)
    except (GitHubError, BulkError, KeyError, TypeError, ValueError) as error:
        status = error.status if isinstance(error, GitHubError) else 'unknown'
        logging.getLogger(__name__).warning('Studio gallery refresh failed (GitHub status %s).', status or 'unknown')
        _gallery_refresh_after = monotonic() + retry_delay
    else:
        _gallery_refresh_after = monotonic() + 600


def published_inventory(category):
    # Browsing can use the last good snapshot. Saving and publishing check the live branch.
    _, entries = gallery_snapshot()
    by_path = {path: (key, label) for key, (label, path) in catalog_targets(category).items()}
    fallback = template_example(category)
    candidates = []
    for entry in entries.values():
        if not entry or not entry['path'].startswith(category + '/') or not entry['path'].endswith('.jpg'):
            continue
        path = entry['path']
        key, label = by_path.get(path, (None, PurePosixPath(path).stem))
        candidates.append(dict(key=key, label=label, path=path, blob=entry['blob'],
                               base=key or fallback))
    return sorted(candidates, key=lambda item: (item['label'].casefold(), item['path']))


def replacement_inventory(category):
    return [entry for entry in published_inventory(category) if entry['key']]


def invalidate_replacement_inventory():
    global _gallery_snapshot, _gallery_refresh_after
    with _gallery_lock:
        _gallery_snapshot = None
        _gallery_refresh_after = 0
        _gallery_trees.clear()


@lru_cache(maxsize=32)
def replacement_defaults(category, selection):
    from create_defaults.bulk.translations import Translations

    definition, = load_catalog([CATEGORIES[category]['name']], posters=[selection])
    english = CATALOG.parents[1] / 'fixtures/english/en.yml'
    caption = Translations({'en': english}).resolve(definition.data['caption'], 'en').text
    composer = definition.data['composer']
    return composer['base_color'], caption, composer['logo']


def catalog_logo_color(category, selection):
    definition = next(row for row in category_catalog(category) if row.id == selection)
    return 'white' if definition.data['composer']['white_wash'] else 'original'


def mapped_logo(category, selection):
    if category in {'genre', 'playlist'}:
        return None, False
    _, _, logo = replacement_defaults(category, selection)
    if not logo or not logo.startswith(f'logos_{category}/'):
        return None, False
    shared = sum(row.data['composer']['logo'] == logo for row in category_catalog(category)) > 1
    return PurePosixPath(logo).stem, shared


def catalog_logo(category, selection):
    _, _, logo = replacement_defaults(category, selection)
    if not logo or (category not in {'genre', 'playlist'} and logo == 'transparent.png') or not logo.lower().endswith('.png'):
        return None
    try:
        return confined(CATALOG.parents[1], logo, must_exist=True)
    except (BulkError, OSError):
        return None


def targets(action, category):
    entries = live_entries(category)
    if action == 'delete':
        return [(entry['path'], PurePosixPath(entry['path']).stem)
                for entry in sorted((entry for entry in entries.values() if entry), key=lambda e: e['path'])
                if entry['path'].endswith('.jpg')]
    eligible = []
    for key, (label, path) in catalog_targets(category).items():
        lookup = collision_key(path)
        if action == 'add' and lookup not in entries:
            eligible.append((key, label))
        if action == 'replace' and (entries.get(lookup) or {}).get('path') == path:
            eligible.append((key, label))
    return sorted(eligible, key=lambda item: item[1].casefold())


def template_example(category):
    targets = catalog_targets(category)
    example = CATEGORIES[category]['example']
    return next((key for key, (_, path) in targets.items() if path == example), next(iter(targets), None))


def proposed_mapping(category, title, *, caption=''):
    title = unicodedata.normalize('NFC', title.strip())
    if not title or len(title) > 100 or '/' in title or title.casefold().endswith(('.jpg', '.jpeg', '.png')):
        raise Invalid('Enter a collection or playlist name without a filename extension')
    if category in NAME_ONLY_CATEGORIES:
        path = named_poster_path(category, title, None)
        title = PurePosixPath(path).stem
    elif category in {'genre', 'seasonal'}:
        path = caption_path(category, unicodedata.normalize('NFC', title.upper()), None)
    elif category == 'playlist' and caption:
        path = new_playlist_path(caption, None, title)
    else:
        stem = title
        if category == 'playlist' and not stem.endswith(' (Timeline Order)'):
            stem += ' (Timeline Order)'
        path = canonical_path(f'{category}/{stem}.jpg', category)
    catalog = catalog_targets(category)
    if any(collision_key(existing) == collision_key(path) for _, existing in catalog.values()):
        raise Invalid('This name is already reserved in the catalog. Choose a different name.')
    preset = template_example(category)
    if preset is None:
        raise Invalid('The catalog example for this category is unavailable')
    return preset, title, path


def render_inputs(action, category, files, background, *, based_on_published=False, reuse_source=False):
    if set(files) - {'source'} or len(files.getlist('source')) > 1:
        raise Invalid('Choose one transparent PNG logo')
    upload = files.get('source')
    if (upload and not upload.filename.lower().endswith('.png')) or (not upload and action != 'replace' and not reuse_source):
        raise Invalid('Upload one transparent PNG logo')
    if action != 'replace' and category != 'playlist' and background and not based_on_published:
        raise Invalid(f"{CATEGORIES[category]['name']} additions use the catalog background color")
    if background and not re.fullmatch(r'#[0-9A-Fa-f]{6}', background):
        raise Invalid('Enter a background color in #RRGGBB format')
    return upload if upload else None, background.upper()


class CatalogMetadataLoader(getattr(yaml,'CSafeLoader',SafeLoader)):
    """Load trusted catalog metadata without constructing or rendering artwork."""


CatalogMetadataLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,_mapping)


def catalog_records(read=None):
    if read is None:
        read = lambda name: (CATALOG/name).read_bytes()
    def load(name):
        return yaml.load(read(name), Loader=CatalogMetadataLoader)

    profiles = load('profiles.yml')['profiles']
    for category in DIC_CATEGORIES:
        if category != 'Overlays':
            document = load(category.lower()+'.yml')
            if document['schema_version'] != 1 or document['category'] != category:
                raise Invalid('Unexpected DIC catalog metadata')
            for raw in document['definitions']:
                profile = profiles[raw['extends']] if 'extends' in raw else {}
                yield merge(profile,{key:value for key,value in raw.items() if key != 'extends'})


@lru_cache(maxsize=1)
def catalog_backgrounds():
    colors = set()
    for row in catalog_records():
        for variant in [row, *(merge(row, override['changes']) for override in row['overrides'])]:
            color = variant['composer'].get('base_color')
            if isinstance(color, str):
                colors.add(color.upper())
    return frozenset(colors)


def nearby_background(color, occupied):
    channels = bytes.fromhex(color.removeprefix('#'))
    for distance in range(1, 256):
        for channel in (2, 1, 0):
            for direction in (1, -1):
                value = channels[channel] + direction * distance
                if 0 <= value <= 255:
                    candidate = '#' + (channels[:channel] + bytes([value]) + channels[channel+1:]).hex().upper()
                    if candidate not in occupied:
                        return candidate
    raise Invalid('Choose a different starting background color.')


@lru_cache(maxsize=1)
def artwork_references():
    retired = read_retirements()
    return references_for(row for row in catalog_records() if not is_retired(row, retired))


def references_for(records):
    references = {}

    def record(data, label):
        variants = [data,*(merge(data,row['changes']) for row in data['overrides'])]
        for variant in variants:
            paths = list(variant['output']['remote_paths'].values())
            logo = variant['composer']['logo']
            if isinstance(logo,str) and logo.startswith('defaults-en/'):
                paths.append(logo.removeprefix('defaults-en/'))
            for path in paths:
                if (isinstance(path,str) and path.partition('/')[0] in RETIREMENT_DIRECTORIES
                        and path.lower().endswith(('.jpg', '.jpeg', '.png'))):
                    references.setdefault(collision_key(path), set()).add(label)

    generators = []
    for data in records:
        record(data,'catalog definition '+data['id'])
        if data['generator'] is not None:
            generators.append(Definition.create(data))
    expanded, families, _ = Planner(generators=GENERATORS).expand(generators)
    for parent, children in families.items():
        for identity in children:
            record(expanded[identity].data,'generator '+parent)
    return references


def deletion_blocker(path):
    try:
        references = artwork_references().get(collision_key(path), ())
    except (BulkError, OSError, TypeError, ValueError, KeyError, yaml.YAMLError, RecursionError):
        return dict(unavailable=True)
    if references:
        catalog = 'https://github.com/Kometa-Team/Defaults-Image-Creation/blob/main/create_defaults/bulk/catalog/'
        categories = {category.lower() for category in DIC_CATEGORIES if category != 'Overlays'}
        entries = []
        for label in sorted(references):
            category = label.rsplit(' ', 1)[-1].split('.', 1)[0]
            url = catalog + category + '.yml' if category in categories else catalog.replace('/blob/', '/tree/')
            entries.append(dict(label=label, url=url))
        return dict(references=entries)
    return None


def deletion_dependency(path):
    blocker = deletion_blocker(path)
    if not blocker:
        return None
    if blocker.get('unavailable'):
        return 'DIC catalog and generator references could not be verified. Publication is blocked.'
    names = ', '.join(entry['label'] for entry in blocker['references'])
    return f'Catalog change required before publishing this deletion. Remove the reference from DIC and update Studio. References: {names}'
