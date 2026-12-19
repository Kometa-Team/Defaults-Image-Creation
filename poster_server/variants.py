"""Bind two related posters to the same Studio revision."""

from pathlib import PurePosixPath

from create_defaults.bulk.common import sha256
from create_defaults.bulk.poster_destinations import BRANCHED, DIRECTORIES, belongs, category_for
from create_defaults.bulk.workers import _check_image
from create_defaults.regular_files import regular

# Retain the persisted secondary artwork field and file paths for existing revisions.
WHITE = 'white_variant'
LANGUAGE_PAIRS = frozenset({'audiolanguage', 'subtitlelanguage'})
PAIRED = BRANCHED | LANGUAGE_PAIRS


def pair_category(category, branch):
    if category in LANGUAGE_PAIRS and branch == 'white':
        return next(iter(LANGUAGE_PAIRS - {category}))
    return category


def pair_labels(category):
    if category in LANGUAGE_PAIRS:
        labels = {'audiolanguage': 'Audio Language', 'subtitlelanguage': 'Subtitle Language'}
        return tuple(labels[pair_category(category, branch)] for branch in ('color', 'white'))
    return 'Color', 'White'


def source_path(path, branch):
    category = category_for(path)
    if category in LANGUAGE_PAIRS:
        return DIRECTORIES[pair_category(category, branch)] + '/' + PurePosixPath(path).name
    root, _, name = PurePosixPath(path).parts
    return f'{root}/{branch}/{name}'


def required(intent):
    return intent.get('category') in PAIRED and intent.get('action') in {'add', 'replace'}


def validate_pair(request, *, required_pair=False):
    intent = request.get('guided', {})
    white = request.get(WHITE)
    if white is None:
        if required_pair and required(intent):
            labels = pair_labels(intent['category'])
            raise ValueError(f'Save a corrected revision with both {labels[0]} and {labels[1]} previews.')
        return
    color_path = intent.get('destination')
    white_intent = white.get('guided', {})
    category = intent.get('category')
    if category == 'country' and (required_pair or intent.get('country_pair')):
        if (not intent.get('country_pair') or not white_intent.get('country_pair')
                or request['source_hash'] != white['source_hash']
                or intent.get('background') != white_intent.get('background')
                or intent.get('country_layout') != white_intent.get('country_layout')
                or intent.get('country_logo_stem') != white_intent.get('country_logo_stem')
                or intent.get('logo_kind') != white_intent.get('logo_kind')):
            raise ValueError('Save a corrected Country revision with one color map, layout and background for both posters.')
    if (not required(intent) or white.get('kind') != 'default' or WHITE in white
            or white_intent.get('category') != pair_category(category, 'white') or white_intent.get('action') != intent['action']
            or white_intent.get('proposed') != intent.get('proposed')
            or not belongs(color_path, category) or color_path != source_path(color_path, 'color')
            or white_intent.get('destination') != source_path(color_path, 'white')
            or (category in LANGUAGE_PAIRS and white_intent.get('background') != intent.get('background'))):
        labels = pair_labels(category)
        raise ValueError(f'The {labels[0]} and {labels[1]} posters must use the same language code and background.'
                         if category in LANGUAGE_PAIRS else
                         'The Color and White variants must use the same catalog filename.')


def verify(request, report, directory):
    from .adapters import template, template_matches
    from .artwork import check_companions

    validate_pair(request)
    variant = request.get(WHITE)
    evidence = report.get(WHITE)
    if variant is None:
        if evidence is not None:
            raise ValueError('Unexpected paired artwork')
        return
    selected = template(variant['kind'], variant['template'])
    matching = template_matches(variant, selected)
    if not matching and request.get('era_group', {}).get('kind') == 'chart':
        from .era_groups import matches_calendar_template
        row = next(row for row in request['era_group']['targets'] if row['artifact'] == 'white/poster.jpg')
        matching = matches_calendar_template(selected, row)
    if not matching and variant['guided'].get('country_settings'):
        from .country_settings import matches_updated_template

        matching = matches_updated_template(variant, selected)
    if (not evidence or evidence['artifact'] != 'poster.jpg' or evidence['publication_authorized'] is not False
            or evidence['template_hash'] != variant['template_hash']
            or sha256(regular(directory, 'white/source')) != variant['source_hash']
            or sha256(regular(directory, 'white/poster.jpg')) != evidence['artifact_hash']
            or not matching):
        raise ValueError('The paired preview or its source changed.')
    _check_image(regular(directory, 'white/poster.jpg'))
    check_companions(variant, evidence['validation'], directory / 'white')


def white_item(item):
    evidence = item['report'][WHITE]
    return dict(item, request=item['request'][WHITE], artifact='white/poster.jpg',
                artifact_hash=evidence['artifact_hash'], report=evidence['validation'])
