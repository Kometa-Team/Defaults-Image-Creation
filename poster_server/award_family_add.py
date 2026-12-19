"""Create a new shared-logo award family and its first catalog poster."""

from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
import unicodedata

from flask import g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage

from create_defaults.regular_files import regular
from . import category_add, guided, poster_categories
from .artwork import identity as artwork_identity, paths as companion_paths
from .replacement import companion_blobs, current
from .storage import Invalid

CATEGORY = 'awards'
LAYOUTS = {
    'winner': ('Winners', 'award/pca/winner.jpg'),
    'nomination': ('Nominations', 'award/pca/nomination.jpg'),
    'year': ('Award year', 'award/pca/1975.jpg'),
}
RESERVED = {'logos', 'standard', 'bigger', 'color', 'white', 'other'}


def family_name(value):
    name = unicodedata.normalize('NFC', value.strip())
    if not 1 <= len(name) <= 100 or any(ord(character) < 32 for character in name):
        raise Invalid('Enter an award family name up to 100 characters.')
    return name


def family_code(name, entered=''):
    code = entered.strip().lower()
    if not code:
        ascii_name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode('ascii')
        code = re.sub(r'[^a-z0-9]+', '-', ascii_name.lower()).strip('-')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,39}', code) or code in RESERVED or code.endswith('-'):
        raise Invalid('Choose a family code using up to 40 letters, digits or hyphens, starting with a letter or digit.')
    return code


def first_destination(code, layout, year):
    if layout not in LAYOUTS:
        raise Invalid('Choose a first poster layout.')
    if layout == 'year':
        if not re.fullmatch(r'[0-9]{4}', year):
            raise Invalid('Enter a four-digit award year.')
        stem = year
    else:
        if year:
            raise Invalid('Choose the Award year layout to create a year poster.')
        stem = layout
    return guided.canonical_path(f'award/{code}/{stem}.jpg', CATEGORY)


def layout_key(layout):
    if layout not in LAYOUTS:
        raise Invalid('Choose a first poster layout.')
    path = LAYOUTS[layout][1]
    available = guided.catalog_targets(CATEGORY)
    key = next((key for key, (_, target) in available.items() if target == path), None)
    if key is None:
        # Every award uses the same catalog layouts. Keep creation available
        # even if the original example award is retired.
        key = next((key for key, (_, target) in available.items()
                    if len(PurePosixPath(target).parts) == 3
                    and (PurePosixPath(target).stem == layout or
                         (layout == 'year' and re.fullmatch(r'[0-9]{4}', PurePosixPath(target).stem)))), None)
    if key is None:
        raise Invalid('The award layout is unavailable. Try another layout.')
    return key


def available_families():
    return {poster_categories.award_family(path) for _, path in guided.catalog_targets(CATEGORY).values()}


def validate_new_family(request_):
    intent = request_['guided']
    family = intent['award_family_new']
    name = family_name(family['name'])
    code = family_code(name, family['code'] if family.get('custom_code') else '')
    layout, year = family['layout'], family['year']
    if (name != request_['title'] or code != family['code']
            or intent.get('action') != 'add' or not intent.get('proposed')
            or first_destination(code, layout, year) != intent['destination']
            or intent.get('companion_logo_stem') != code
            or request_['template'] != layout_key(layout)
            or intent.get('award_family_source')):
        raise Invalid('The award family and first poster settings changed. Create a corrected revision.')
    if layout == 'year' and not intent.get('award_year_caption'):
        raise Invalid('The award year caption must match the first poster.')
    if layout != 'year' and request_['caption']:
        raise Invalid('The first poster uses the selected award layout caption.')


def editor(store, previous, prior_item):
    saved_request = prior_item['request'] if prior_item else {}
    saved = saved_request.get('guided', {})
    family = saved.get('award_family_new', {})
    if prior_item and not family:
        raise Invalid('Create a new submission to add an award family.')
    layout = family.get('layout', 'winner')
    if request.method in {'GET', 'HEAD'}:
        key = layout_key(layout)
        color, _, _ = guided.replacement_defaults(CATEGORY, key)
        color = saved.get('background') or guided.nearby_background(
            color, guided.catalog_backgrounds() | store.draft_backgrounds(previous))
        return render_template('award_family_add.html', category=CATEGORY, policy=guided.CATEGORIES[CATEGORY],
                               key=key, layouts=LAYOUTS, family=family, layout=layout, color=color,
                               previous=previous, revision=prior_item['revision'] if prior_item else None)
    allowed = {'csrf', 'expected_revision', 'family_name', 'family_code', 'layout', 'year', 'background'}
    if (set(request.form) - allowed or set(request.files) - {'source'}
            or any(len(request.form.getlist(name)) != 1 for name in request.form)
            or len(request.files.getlist('source')) > 1):
        raise Invalid('One or more inputs are unavailable for a new award family.')
    revision = request.form.get('expected_revision', type=int)
    if previous and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    upload = request.files.get('source') or None
    name = family_name(request.form.get('family_name', '') or guided.logo_filename_stem(upload, 100))
    entered_code = request.form.get('family_code', '').strip()
    code = family_code(name, entered_code)
    layout = request.form.get('layout', '')
    year = request.form.get('year', '').strip()
    destination = first_destination(code, layout, year)
    key = layout_key(layout)
    existing = available_families()
    if code in {value.casefold() for value in existing if value} or name.casefold() in {
            poster_categories.award_family_name(value).casefold() for value in existing}:
        raise Invalid('This award family already exists. Select it to add another poster.')
    if any(poster_categories.award_family(path) == code for path in store.pending_destinations(previous)):
        raise Invalid('This award family already has a pending addition.')
    inventory = guided.category_snapshot(CATEGORY)[1]
    if any(poster_categories.award_family(entry['path']).casefold() == code
           for entry in inventory.values() if entry and poster_categories.award_family(entry['path'])):
        raise Invalid('This award family already has published artwork. Select the existing family.')
    if current(destination):
        raise Invalid('This first award poster already exists.')
    color = request.form.get('background', '').upper()
    if not re.fullmatch(r'#[0-9A-F]{6}', color):
        raise Invalid('Enter a background color in #RRGGBB format.')
    if not upload and prior_item:
        raw = regular(store.directory(previous, prior_item['revision']), 'source').read_bytes()
        if sha256(raw).hexdigest() != prior_item['source_hash']:
            raise Invalid('The saved award logo changed. Upload it again.')
        upload = FileStorage(BytesIO(raw), filename='award-logo.png')
    if not upload or not upload.filename.lower().endswith('.png'):
        raise Invalid('Upload a transparent PNG award logo.')
    images = companion_paths(destination, logo_stem=code)
    proofs = companion_blobs(images)
    if any(proofs.values()):
        raise Invalid('This award logo or overlay filename is already in use. Choose another family code.')
    details = dict(catalog_editor=True, action='add', category=CATEGORY, destination=destination,
                   previous=None, proposed=True, background=color, logo_kind='logo', logo_source='upload',
                   companions=proofs, companion_logo_stem=code, reuse_companions=False,
                   artwork_identity=artwork_identity(),
                   award_family_new=dict(name=name, code=code, custom_code=bool(entered_code), layout=layout, year=year))
    caption = ''
    if layout == 'year':
        caption, settings = category_add.caption_for(CATEGORY, key, '', year)
        details.update(settings)
    metadata = dict(kind='default', template=key, title=name, caption=caption)
    identity = store.create(g.user, metadata, upload, previous, guided=details, expected_revision=revision)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)
