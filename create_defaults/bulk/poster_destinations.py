"""Canonical English poster locations shared by Studio and the DIC retirement ledger."""

from pathlib import PurePosixPath
import re

from .common import BulkError, relative_path

ROOTS = {
    'Genre': 'genre', 'Playlist': 'playlist', 'Franchise': 'franchise',
    'Universe': 'universe', 'Seasonal': 'seasonal', 'Studio': 'studio',
    'Aspect': 'aspect', 'AudioLanguage': 'audio_language', 'Awards': 'award',
    'Based': 'based', 'Chart': 'chart', 'ContentRating': 'content_rating',
    'Country': 'country', 'Decade': 'decade', 'Network': 'network',
    'Resolution': 'resolution', 'Separators': 'separators', 'Streaming': 'streaming',
    'SubtitleLanguage': 'subtitle_language', 'VideoFormat': 'video_format', 'Year': 'year',
}
DIRECTORIES = {category.lower(): directory for category, directory in ROOTS.items()}
VARIANT_FOLDERS = {
    'chart': {'color', 'white'}, 'country': {'color', 'white'},
    'decade': {'best'}, 'network': {'color', 'white'}, 'resolution': {'standards'},
    'streaming': {'color', 'white'}, 'year': {'best'},
}
BRANCHED = frozenset({'chart', 'country', 'network', 'streaming'})


def belongs(path, category):
    if category not in DIRECTORIES or not isinstance(path, str):
        return False
    try:
        path = relative_path(path)
    except BulkError:
        return False
    if category == 'separators' and path == 'collectionless.jpg':
        return True
    parts = PurePosixPath(path).parts
    if len(parts) < 2:
        return False
    root, *folders, filename = parts
    if root != DIRECTORIES[category] or len(filename) <= 4 or not filename.endswith('.jpg'):
        return False
    if category in {'awards', 'separators'}:
        depth = 2 if category == 'awards' else 1
        return 1 <= len(folders) <= depth and all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', f) for f in folders)
    if category == 'contentrating':
        from .rating_systems import valid_system

        return (len(folders) == 1 and valid_system(folders[0])) if folders else filename == 'other.jpg'
    if folders:
        return len(folders) == 1 and folders[0] in VARIANT_FOLDERS.get(category, ())
    return category not in BRANCHED


def category_for(path):
    if path == 'collectionless.jpg':
        return 'separators'
    root, _, _ = path.partition('/')
    return next((category for category, directory in DIRECTORIES.items()
                 if directory == root and belongs(path, category)), None)
