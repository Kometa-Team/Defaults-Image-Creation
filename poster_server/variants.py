"""Bind a Color and White poster to the same Studio revision."""

from pathlib import PurePosixPath

from create_defaults.bulk.common import sha256
from create_defaults.bulk.poster_destinations import BRANCHED, belongs
from create_defaults.bulk.workers import _check_image
from create_defaults.regular_files import regular

WHITE = 'white_variant'


def source_path(path, branch):
    root, _, name = PurePosixPath(path).parts
    return f'{root}/{branch}/{name}'


def required(intent):
    return intent.get('category') in BRANCHED and intent.get('action') in {'add', 'replace'}


def validate_pair(request, *, required_pair=False):
    intent = request.get('guided', {})
    white = request.get(WHITE)
    if white is None:
        if required_pair and required(intent):
            raise ValueError('Save a corrected revision with both Color and White previews.')
        return
    color_path = intent.get('destination')
    white_intent = white.get('guided', {})
    category = intent.get('category')
    if (not required(intent) or white.get('kind') != 'default' or WHITE in white
            or white_intent.get('category') != category or white_intent.get('action') != intent['action']
            or white_intent.get('proposed') != intent.get('proposed')
            or not belongs(color_path, category) or color_path != source_path(color_path, 'color')
            or white_intent.get('destination') != source_path(color_path, 'white')):
        raise ValueError('The Color and White variants must use the same catalog filename.')


def verify(request, report, directory):
    from .adapters import template, template_matches
    from .artwork import check_companions

    validate_pair(request)
    variant = request.get(WHITE)
    evidence = report.get(WHITE)
    if variant is None:
        if evidence is not None:
            raise ValueError('Unexpected White artwork')
        return
    if (not evidence or evidence['artifact'] != 'poster.jpg' or evidence['publication_authorized'] is not False
            or evidence['template_hash'] != variant['template_hash']
            or sha256(regular(directory, 'white/source')) != variant['source_hash']
            or sha256(regular(directory, 'white/poster.jpg')) != evidence['artifact_hash']
            or not template_matches(variant, template(variant['kind'], variant['template']))):
        raise ValueError('The White preview or its source changed.')
    _check_image(regular(directory, 'white/poster.jpg'))
    check_companions(variant, evidence['validation'], directory / 'white')


def white_item(item):
    evidence = item['report'][WHITE]
    return dict(item, request=item['request'][WHITE], artifact='white/poster.jpg',
                artifact_hash=evidence['artifact_hash'], report=evidence['validation'])
