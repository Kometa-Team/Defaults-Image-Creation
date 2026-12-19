"""Structured Add forms for country and shared-logo content rating systems."""

from io import BytesIO
from pathlib import PurePosixPath
import re

from flask import abort, g, jsonify, redirect, render_template, request, url_for
from PIL import Image
from werkzeug.datastructures import FileStorage

from create_defaults.bulk.rating_systems import COUNTRIES, country_system, provider_system, system_name
from . import guided, poster_categories
from .artwork import identity as artwork_identity, paths as companion_paths
from .publication_plan import collision_key
from .replacement import companion_blobs, current
from .storage import Invalid, MAX_PIXELS, MAX_UPLOAD

CATEGORY = 'contentrating'
ROOT = 'content_rating'


def records():
    return {row.data['output']['remote_paths']['en']: row
            for row in poster_categories.catalog(CATEGORY)[0].values()}


def folder(path):
    if not isinstance(path, str):
        return None
    parts = PurePosixPath(path).parts
    return parts[1] if len(parts) == 3 and parts[0] == ROOT else None


def systems():
    result = {}
    for path, definition in records().items():
        code = folder(path)
        if code:
            if code not in result or PurePosixPath(path).stem == 'NR':
                result[code] = definition.id
    return result


def style_for(group):
    if country_system(group):
        return 'country'
    if group == 'cs':
        return 'age'
    if group == 'mal':
        return 'rated'
    for path, row in records().items():
        if folder(path) != group:
            continue
        _, caption, _ = guided.replacement_defaults(CATEGORY, row.id)
        if caption.startswith('AGE '):
            return 'age'
        if caption.upper().startswith('RATED '):
            return 'rated'
    raise Invalid('This rating system has no established caption pattern.')


def shared_settings(record):
    composer = record['composer']
    return {key: composer[key] for key in ('logo', 'base_color', 'logo_resize', 'logo_offset',
                                            'font', 'font_size', 'font_color', 'text_offset', 'white_wash')}


def rating_code(value, style):
    value = value.strip().upper()
    if value == 'NR':
        return value
    if style == 'age':
        if not re.fullmatch(r'(?:0|[1-9][0-9]?)', value):
            raise Invalid('Enter an age from 0 to 99 or NR for Not Rated.')
    elif not re.fullmatch(r'[A-Z0-9][A-Z0-9+-]{0,23}', value):
        raise Invalid('Enter a rating code such as PG-13, 18+ or NR.')
    return value


def caption_for(code, style):
    if style == 'country':
        return ''
    if code == 'NR':
        return 'NOT RATED'
    return f'AGE {code}+' if style == 'age' else f'RATED {code}'


def white_logo(upload, *, shared=False):
    if not upload or not upload.filename.lower().endswith('.png'):
        raise Invalid('Upload a transparent PNG rating logo.')
    raw = upload.stream.read(MAX_UPLOAD + 1)
    if not raw or len(raw) > MAX_UPLOAD:
        raise Invalid('The rating logo must be at most 8 MiB.')
    try:
        with Image.open(BytesIO(raw)) as image:
            if (image.format != 'PNG' or image.width * image.height > MAX_PIXELS
                    or getattr(image, 'n_frames', 1) != 1):
                raise ValueError()
            alpha = image.convert('RGBA').getchannel('A')
            if alpha.getextrema()[0] != 0 or alpha.getextrema()[1] == 0:
                raise ValueError()
            white = Image.new('RGBA', alpha.size, 'white')
            white.putalpha(alpha)
            width, height = (1800, 1000) if shared else (1500, 1800)
            white.thumbnail((width, height), Image.Resampling.LANCZOS)
            canvas_width = max(white.width, (white.height * width + height - 1) // height)
            if canvas_width != white.width:
                canvas = Image.new('RGBA', (canvas_width, white.height))
                canvas.alpha_composite(white, ((canvas_width - white.width) // 2, 0))
                white = canvas
            result = BytesIO()
            white.save(result, format='PNG')
            return result.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise Invalid('Use a single transparent PNG logo with visible artwork.') from error


def identity_for(group, code):
    return guided.canonical_path(f'{ROOT}/{group}/{code}.jpg', CATEGORY)


def add(store, key, previous, prior_item, base, proposing):
    available = systems()
    saved = prior_item['request'].get('guided', {}) if prior_item else {}
    if previous and (saved.get('action') != 'add' or saved.get('category') != CATEGORY):
        raise Invalid('Reopen the original rating addition to correct this revision.')
    correction = saved.get('rating_system', {})
    legacy_upload = bool(prior_item and not correction and saved.get('action') == 'add'
                         and saved.get('category') == CATEGORY
                         and saved.get('logo_source') not in {'catalog', 'published'})
    new_mode = request.args.get('rating_new') or correction.get('new_mode', '')
    if new_mode not in {'', 'provider', 'country'}:
        abort(404)
    targets = guided.catalog_targets(CATEGORY)
    if base:
        guided.canonical_path(base, CATEGORY)
        base_key = next((selection for selection, (_, path) in targets.items() if path == base), None)
        if not base_key:
            abort(404)
        key = key or base_key
    if not key and not new_mode or key in targets and folder(targets[key][1]) is None and not new_mode:
        if request.method == 'POST':
            raise Invalid('Choose the rating system first.')
        return render_template('rating_system_choice.html', category=CATEGORY, system_keys=available,
                               system_name=system_name, previous=previous)
    new_system = bool(new_mode)
    if new_system:
        group = request.form.get('system', correction.get('group', '')).strip().lower()
        style = 'country' if new_mode == 'country' else request.form.get('style', correction.get('style', 'rated'))
        if style not in ({'country'} if new_mode == 'country' else {'age', 'rated'}):
            raise Invalid('Choose the caption pattern for the rating system.')
        key = available['us' if style == 'country' else 'cs' if style == 'age' else 'mal']
        proposing = True
    else:
        if key not in targets:
            abort(404)
        group = folder(targets[key][1])
        if not group:
            abort(404)
        if base and folder(base) != group:
            raise Invalid('Choose a starting poster in this rating system.')
        style = style_for(group)
        if proposing or base:
            if style != 'country':
                key = available[group]
            proposing = True
    _, template_path = targets[key]
    original_color, _, logo_path = guided.replacement_defaults(CATEGORY, key)
    if base:
        reference = guided.category_snapshot(CATEGORY)[1].get(collision_key(base))
        if not reference or reference['path'] != base:
            raise Invalid('The published starting point changed. Reopen the gallery.')
    else:
        reference = None
    shared = style != 'country'
    inherited = not new_system and shared
    if inherited:
        selected = records()[template_path].data
        if any(shared_settings(row.data) != shared_settings(selected)
               for path, row in records().items() if folder(path) == group):
            raise Invalid('The rating system has inconsistent shared artwork. Modify the system first.')
    repair = not proposing
    if repair:
        code = PurePosixPath(template_path).stem
    else:
        code = PurePosixPath(saved.get('destination', '')).stem if prior_item else ''
    if request.method in {'GET', 'HEAD'}:
        color = original_color if inherited or repair else saved.get('background')
        if not color:
            color = guided.nearby_background(original_color, guided.catalog_backgrounds() | store.draft_backgrounds(previous))
        countries = [(value, name) for value, name in sorted(COUNTRIES.items(), key=lambda row: row[1].casefold())
                     if value not in available and not (value == 'gb' and 'uk' in available)]
        return render_template('rating_add.html', category=CATEGORY, policy=guided.CATEGORIES[CATEGORY],
                               key=key, path=template_path, base=base, reference=reference, group=group, system_name=system_name,
                               style=style, color=color.upper(), inherited=inherited, repair=repair,
                               new_mode=new_mode, countries=countries, code=code,
                               previous=previous, revision=prior_item['revision'] if prior_item else None,
                               keep_logo=bool(legacy_upload or (correction and prior_item and saved.get('logo_source') == 'upload')))
    allowed = {'csrf', 'expected_revision', 'poster_name', 'background'}
    if new_system:
        allowed |= {'system', 'style'} if new_mode == 'provider' else {'system'}
    if (set(request.form) - allowed or set(request.files) - {'source'}
            or any(len(request.form.getlist(name)) != 1 for name in request.form)
            or len(request.files.getlist('source')) > 1):
        raise Invalid('One or more inputs are unavailable for this rating system.')
    revision = request.form.get('expected_revision', type=int)
    if previous and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    if prior_item and not new_system and folder(saved.get('destination', '')) != group:
        raise Invalid('Reopen the original rating system to correct this revision.')
    if new_system:
        valid = group in COUNTRIES if new_mode == 'country' else provider_system(group) and not country_system(group)
        if not valid or group in available or (group == 'gb' and 'uk' in available):
            raise Invalid('Choose an unused ISO 3166 country or a distinct provider code for this rating system.')
        if any(folder(path) == group for path in store.pending_destinations(previous)):
            raise Invalid('This rating system already has a pending addition.')
    if not repair:
        code = rating_code(request.form.get('poster_name', ''), style)
        if new_system and shared and code == 'NR':
            raise Invalid('Create the system with a regular rating first, then add Not Rated.')
    destination = identity_for(group, code) if not repair else template_path
    if proposing and collision_key(destination) in {collision_key(path) for _, path in targets.values()}:
        raise Invalid('This rating already has a catalog entry. Choose another rating or open Modify.')
    if current(destination):
        raise Invalid('This rating already has published artwork. Open Modify.')
    if inherited or repair:
        color = original_color.upper()
        if request.form.get('background', color).upper() != color or request.files:
            raise Invalid('This rating uses the system’s existing background and logo.')
        raw = guided.catalog_logo(CATEGORY, key).read_bytes()
        stem = PurePosixPath(logo_path).stem
    else:
        color = request.form.get('background', '').upper()
        if not re.fullmatch(r'#[0-9A-F]{6}', color):
            raise Invalid('Enter a background color in #RRGGBB format.')
        if (correction or legacy_upload) and prior_item and not request.files.get('source'):
            from create_defaults.regular_files import regular
            import hashlib

            raw = regular(store.directory(previous, prior_item['revision']), 'source').read_bytes()
            if hashlib.sha256(raw).hexdigest() != prior_item['source_hash']:
                raise Invalid('The saved rating logo changed. Upload it again.')
            if legacy_upload:
                raw = white_logo(FileStorage(BytesIO(raw), filename='previous-logo.png'), shared=shared)
        else:
            raw = white_logo(request.files.get('source'), shared=shared)
        stem = group if shared else f'{group}_{code.lower()}'
    palette_reuse = bool(style == 'country' and not new_system and any(
        folder(path) == group and row.data['composer']['base_color'].upper() == color
        for path, row in records().items()))
    images = companion_paths(destination, logo_stem=stem)
    proofs = companion_blobs(images)
    if not inherited and not repair and any(proofs.values()):
        raise Invalid('This rating logo or overlay filename is already in use.')
    details = dict(catalog_editor=True, action='add', category=CATEGORY, destination=destination,
                   previous=None, proposed=proposing, background=color, logo_kind='logo',
                   logo_source='catalog' if inherited or repair else 'upload',
                   companions=proofs, companion_logo_stem=stem, reuse_companions=inherited or repair,
                   artwork_identity=artwork_identity(), rating_system=dict(group=group, style=style,
                   inherited=inherited, new_mode=new_mode, palette_reuse=palette_reuse))
    if base:
        details['base_poster'] = base
    source = FileStorage(BytesIO(raw), filename='rating-logo.png')
    metadata = dict(kind='default', template=key, title=code, caption='' if repair else caption_for(code, style))
    identity = store.create(g.user, metadata, source, previous, guided=details, expected_revision=revision)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)
