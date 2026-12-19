"""Build new destinations from the published category layouts."""

from copy import deepcopy
from pathlib import PurePosixPath
import re
import unicodedata

from create_defaults.bulk.translations import legacy_case
from . import guided, poster_categories
from .publication_plan import collision_key
from .storage import Invalid

IDENTITY_FIELDS = {
    **poster_categories.CODE_FIELDS,
    'audiolanguage': 'Language code', 'subtitlelanguage': 'Language code',
    'awards': 'Award year or variant', 'contentrating': 'Rating code',
    'resolution': 'Resolution code', 'videoformat': 'Video format code',
    'chart': 'Chart name', 'network': 'Provider name',
    'streaming': 'Provider name',
}
CAPTION_FIELDS = {
    'audiolanguage': 'English language name', 'subtitlelanguage': 'English language name',
    'awards': 'English caption', 'based': 'Based on', 'chart': 'English caption',
    'country': 'Country, continent or geographic area', 'separators': 'English caption',
}
CAPTION_FILENAMES = frozenset({'country', 'separators'})
USES_CATALOG_LOGO = frozenset({'awards'})
COMPOSED_CAPTIONS = frozenset({'audiolanguage', 'subtitlelanguage', 'separators'})
CODES = {
    'contentrating': r'[A-Za-z0-9][A-Za-z0-9+-]{0,23}',
    'resolution': r'[A-Za-z0-9][A-Za-z0-9-]{0,23}',
    'videoformat': r'[A-Za-z0-9][A-Za-z0-9_-]{0,31}',
    'awards': r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',
}


def layout_for(category, base=None, *, award_family=None):
    targets = guided.catalog_targets(category)
    if base:
        key = next((key for key, (_, path) in targets.items() if path == base), None)
        if key:
            path = PurePosixPath(base)
            if category == 'aspect' and path.stem == 'other':
                return guided.template_example(category)
            if category != 'separators' or path.parent.name:
                return key
    if category == 'awards' and award_family:
        family_paths = {path: key for key, (_, path) in targets.items()
                        if poster_categories.award_family(path) == award_family}
        # Prefer the established generic winner layout for new award variants.
        path = f'award/{award_family}/winner.jpg'
        return family_paths.get(path) or family_paths.get(poster_categories.award_sample(family_paths, award_family))
    if category == 'separators':
        return next(key for key, (_, path) in targets.items() if path == 'separators/amethyst/collectionless.jpg')
    return guided.template_example(category)


def layouts(category, *, award_family=None):
    targets = guided.catalog_targets(category)
    if category == 'streaming':
        return [('Base' if label == 'color' else label.removeprefix('color · ').title(), key)
                for label, key in poster_categories.named_variants(category, targets).items()
                if label.split(' · ')[0] == 'color']
    if category in {'year', 'decade'}:
        regular = layout_for(category)
        best = next((key for key, (_, path) in targets.items()
                     if PurePosixPath(path).parent.name == 'best'), None)
        return [('Standard', regular), ('Best Of', best)] if best else []
    if category not in {'awards', 'contentrating', 'resolution', 'separators'}:
        return []
    result = {}
    if category == 'awards' and award_family:
        targets = {key: value for key, value in targets.items() if poster_categories.award_family(value[1]) == award_family}
    preferred = layout_for(category, award_family=award_family)
    if preferred is None:
        return []
    ordered = [preferred, *(key for key in targets if key != preferred)]
    for key in ordered:
        path = PurePosixPath(targets[key][1])
        if category == 'separators' and path.parent.name == '':
            continue
        if category == 'contentrating' and poster_categories.logo_kind(poster_categories.catalog(category)[0][key]) != 'logo':
            continue
        label = '/'.join(path.parent.parts[1:]) or guided.CATEGORIES[category]['name']
        result.setdefault(label, key)
    return list(result.items())


def caption_field_for(category, definition):
    if category in CAPTION_FIELDS:
        return CAPTION_FIELDS[category]
    if category not in {'year', 'decade', 'streaming'} and definition.data['caption']['mode'] != 'none':
        return 'English caption'
    return None


def caption_for(category, key, entered, fallback=''):
    from .caption_policy import ENGLISH, bundled_names
    from create_defaults.bulk.translations import Translations

    definition = poster_categories.catalog(category)[0][key]
    if category == 'based':
        from .based_on import checked_caption

        return checked_caption(entered, definition)
    field = caption_field_for(category, definition)
    if not field:
        return '', {}
    value = unicodedata.normalize('NFC', entered.strip())
    if category == 'awards' and not value and re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', fallback):
        spec = award_year_caption(definition.data, fallback)
        text = Translations({'en': ENGLISH}).resolve(spec, 'en').text
        return text.upper(), {'catalog_caption': spec, 'award_year_caption': True}
    if not value and (category in {'awards', 'chart'} or category not in CAPTION_FIELDS):
        return '', {}
    value = value or fallback
    if not value or len(value) > 160 or any(ord(char) < 32 for char in value) or any(token in value for token in ('<<', '>>')):
        raise Invalid(f"Enter {field.lower()} for the new poster.")
    template_key = definition.data['caption']['template_key'] if category in COMPOSED_CAPTIONS else None
    if category in {'audiolanguage', 'subtitlelanguage'} and not template_key:
        root = 'audio_language' if category == 'audiolanguage' else 'subtitle_language'
        template_key = f'collections.{root}.name'
    if category == 'separators' and not template_key:
        template_key = 'collections.separator.name'
    settings = {'caption_input': value}
    text = value
    if template_key:
        template = Translations({'en': ENGLISH}).lookup('en', template_key)[0]
        text = re.sub(r'<<.*?>>', lambda _: value, template)
    actual = unicodedata.normalize('NFC', legacy_case(text, 'upper'))
    translation_key = next((k for k, label in bundled_names().items() if label == value.upper()), None)
    if translation_key:
        settings['catalog_caption'] = dict(mode='translation', key=f'key_names.{translation_key}',
                                          template_key=template_key, text='', case='upper',
                                          direction='auto', fallback=None)
    return actual, settings


def award_year_caption(definition, year):
    spec = deepcopy(definition['caption'])
    path = PurePosixPath(definition['output']['remote_paths']['en'])
    if len(path.parts) == 3 or spec['mode'] == 'shared':
        return dict(mode='shared', text=year, key=None, template_key=None, case='exact',
                    direction='auto', fallback=None)
    if spec['mode'] == 'translation':
        spec['suffix'] = re.sub(r' [0-9]{4}(?:-[0-9]+)?$', '', spec.get('suffix') or '') + ' ' + year
    return spec


def destination(category, template_path, name, caption, upload):
    if category == 'based':
        from .based_on import destination as based_destination

        path = based_destination(caption)
        if name and collision_key(guided.named_poster_path(category, name, None)) != collision_key(path):
            raise Invalid('The Based On source type determines the filename.')
        return PurePosixPath(path).stem, path
    directory = PurePosixPath(template_path).parent.as_posix()
    if category == 'aspect':
        from .aspect_icon import normalize_ratio

        try:
            stem = normalize_ratio(name.strip())
        except ValueError as error:
            raise Invalid(str(error)) from error
        return stem, guided.canonical_path(f'{directory}/{stem}.jpg', category)
    stem = unicodedata.normalize('NFC', name.strip()) or guided.logo_filename_stem(upload, 120)
    if category in CAPTION_FILENAMES:
        stem = caption.strip() or stem
    if stem.lower().endswith('.jpg'):
        stem = stem[:-4]
    suffix = poster_categories.provider_suffix(category, template_path)
    if category in {'audiolanguage', 'subtitlelanguage'}:
        from .language_codes import name_for

        stem = stem.lower()
        name_for(stem)
        return stem, guided.canonical_path(f'{directory}/{stem}.jpg', category)
    if category in poster_categories.CODE_FIELDS or category in CODES:
        if category in poster_categories.CODE_FIELDS:
            valid = poster_categories.valid_new_code(category, stem)
        else:
            if category != 'awards':
                stem = stem.lower() if category != 'contentrating' else stem.upper()
            valid = re.fullmatch(CODES[category], stem) is not None
        if not valid:
            raise Invalid(f'Enter a valid {IDENTITY_FIELDS[category].lower()} using the catalog format.')
        title = stem
        path = guided.canonical_path(f'{directory}/{stem}.jpg', category)
    else:
        base = PurePosixPath(guided.named_poster_path(category, stem, None, directory=directory))
        title = base.stem
        path = str(base.with_name(title + suffix + '.jpg'))
        if suffix:
            title += f' ({suffix[1:].title()})'
    return title, path


def require_available(category, *paths):
    reserved = {collision_key(path) for _, path in guided.catalog_targets(category).values()}
    for path in paths:
        if collision_key(path) in reserved:
            raise Invalid(f'{path} already has a catalog entry. Choose another name or open that entry.')
