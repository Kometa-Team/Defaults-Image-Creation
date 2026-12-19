"""One shared source and artwork layout for a Country poster pair."""

from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re

from flask import abort, jsonify, g, redirect, render_template, request, url_for
from PIL import Image, ImageChops
from werkzeug.datastructures import FileStorage

from . import category_add, guided, poster_categories, variant_editor
from .artwork import identity, paths
from .publication_plan import collision_key
from .replacement import companion_blobs, companion_image, current_artwork
from .storage import Invalid, MAX_PIXELS, MAX_UPLOAD
from .variants import WHITE, source_path

CATEGORY = 'country'
MAP_WIDTH = 1500
MAP_HEIGHT = 1800


def map_source(raw):
    """Keep the flag's colors, remove empty margins and fit the geographic outline."""
    if not raw or len(raw) > MAX_UPLOAD:
        raise Invalid('Upload a transparent color map PNG of at most 8 MiB.')
    try:
        with Image.open(BytesIO(raw)) as image:
            if (image.format != 'PNG' or image.width * image.height > MAX_PIXELS
                    or getattr(image, 'n_frames', 1) != 1):
                raise ValueError()
            rgba = image.convert('RGBA')
            alpha = rgba.getchannel('A')
            low, high = alpha.getextrema()
            if low != 0 or high == 0:
                raise ValueError()
            bounds = alpha.getbbox()
            white = Image.new('RGB', rgba.size, 'white')
            if not ImageChops.difference(Image.composite(rgba.convert('RGB'), white, alpha), white).getbbox():
                raise Invalid('Upload the flag-filled color map. Studio creates the white silhouette automatically.')
            if bounds != (0, 0, image.width, image.height):
                rgba = rgba.crop(bounds)
                if rgba.getchannel('A').getextrema()[0] == 255:
                    # A genuinely rectangular geographic area still needs a
                    # transparent margin around its filled outline.
                    framed = Image.new('RGBA', (rgba.width + 2, rgba.height + 2))
                    framed.alpha_composite(rgba, (1, 1))
                    rgba = framed
                with BytesIO() as output:
                    rgba.save(output, format='PNG')
                    raw = output.getvalue()
            width = min(MAP_WIDTH, MAP_HEIGHT * rgba.width // rgba.height)
            if width < 1:
                raise Invalid('The geographic outline is too narrow to fit the Country layout.')
            return raw, width
    except Invalid:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise Invalid('Use a single transparent PNG showing the geographic outline filled with its flag.') from error


def caption_size(caption, key):
    from create_defaults.bulk.common import BulkError, confined, sha256 as file_sha256
    from create_defaults.bulk.planner import renderer_identity
    from create_defaults.bulk.typography import evaluate
    from .adapters import ROOT, fingerprint

    composer = poster_categories.catalog(CATEGORY)[0][key].data['composer']
    font = confined(ROOT / 'create_defaults', composer['font'], must_exist=True)
    try:
        result = evaluate(font, file_sha256(font), caption.upper(), 250, 850,
                          fingerprint(renderer_identity()), proposals=True)
    except (BulkError, ValueError) as error:
        raise Invalid('Use an English geographic name supported by the Country font.') from error
    if result['state'] == 'fits_current':
        return 250
    if result['proposal'] and result['proposal']['font_size'] >= 190:
        return result['proposal']['font_size']
    raise Invalid('The geographic name is too long for the Country poster layout.')


def independent_map_stem(path):
    stem = PurePosixPath(path).stem
    return stem[:100] + '-map-' + sha256(path.encode('utf-8')).hexdigest()[:8]


def editor(store, *, action, key, previous, prior_item, base, proposing, json_response):
    keys = variant_editor.pair_keys(CATEGORY, key)
    if proposing and poster_categories.logo_kind(poster_categories.catalog(CATEGORY)[0][keys['color']]) == 'text':
        keys = variant_editor.pair_keys(CATEGORY, guided.template_example(CATEGORY))
    prior = prior_item['request'] if prior_item else {}
    prior_intent = prior.get('guided', {})
    same = bool(prior_item and prior_intent.get('category') == CATEGORY and prior_intent.get('action') == action
                and prior_intent.get('proposed') == proposing and prior_intent.get('base_poster') == base
                and (prior.get('template') in keys.values() or proposing))
    resetting = request.args.get('reset') == '1'
    saved = {}
    if same and not resetting:
        if WHITE in prior:
            saved = {'color': prior, 'white': prior[WHITE]}
        else:
            saved['white' if prior['template'] == keys['white'] else 'color'] = prior
    rows = variant_editor.variants_for(CATEGORY, keys, saved, proposing, base, store, previous)
    color_row = rows['color']
    definitions = poster_categories.catalog(CATEGORY)[0]
    color_definition = definitions[keys['color']].data
    color_composer = color_definition['composer']
    white_composer = definitions[keys['white']].data['composer']
    map_pair = poster_categories.logo_kind(definitions[keys['color']]) == 'logo'
    inventory = guided.category_snapshot(CATEGORY)[1] if not proposing or base else {}
    if base and base != prior_intent.get('base_poster') and (inventory.get(collision_key(base)) or {}).get('path') != base:
        abort(404)
    for row in rows.values():
        entry = inventory.get(collision_key(row['path']))
        if entry and entry['path'] != row['path']:
            raise Invalid('The catalog filename conflicts with published artwork.')
        row['published'] = entry if not proposing else None
        row['kind'] = poster_categories.logo_kind(definitions[row['key']])
    if not proposing:
        present = [row['published'] for row in rows.values()]
        if action == 'replace' and not any(present):
            abort(404)
        if action == 'add' and all(present):
            raise Invalid('Both posters are already published. Open the pair in Modify.')
    if request.method in {'GET', 'HEAD'}:
        references = {branch: inventory.get(collision_key(source_path(base, branch))) for branch in rows} if base else {}
        return render_template('variant_editor.html', category=CATEGORY, policy=guided.CATEGORIES[CATEGORY],
                               action=action, previous=previous, variants=rows, proposing=proposing, base=base,
                               references=references, key=keys['color'], language_pair=False, pair_labels=('Color', 'White'),
                               title=color_row['title'], correcting=same and not resetting,
                               identity_field=None, caption_field=category_add.CAPTION_FIELDS[CATEGORY],
                               caption=color_row['caption'], logo_kind=color_row['kind'],
                               caption_value=(prior_intent.get('caption_input') or PurePosixPath(prior_intent['destination']).stem)
                               if saved and proposing else '',
                               layouts=(), country_upload_required=proposing and saved.get('color', {}).get('guided', {}).get('logo_kind') != 'logo',
                               revision=prior_item['revision'] if prior_item else None)
    allowed = {'csrf', 'expected_revision', 'background', 'white_background', 'published_blob',
               'white_published_blob', 'use_color_logo'}
    if proposing:
        allowed.update(('caption', 'poster_name'))
    if (set(request.form) - allowed or set(request.files) - {'source'}
            or any(len(request.form.getlist(name)) != 1 for name in request.form)
            or len(request.files.getlist('source')) > 1):
        raise Invalid('Upload one color map and choose one shared background for both country posters.')
    revision = request.form.get('expected_revision', type=int)
    if previous and (not same or revision != prior_item['revision']):
        raise Invalid('The submission changed. Reopen the current Country revision.')
    background = request.form.get('background', color_row['color']).upper()
    if not re.fullmatch(r'#[0-9A-F]{6}', background):
        raise Invalid('Choose a HEX background color for the Country pair.')
    if request.form.get('white_background', background).upper() != background:
        raise Invalid('Both Country posters use the same background color.')
    caption = ''
    caption_settings = {}
    if proposing:
        caption_input = request.form.get('caption', '').strip()
        if not caption_input:
            raise Invalid('Enter the country, continent or geographic area name.')
        title, color_path = category_add.destination(CATEGORY, color_row['path'], '', caption_input, None)
        caption, caption_settings = category_add.caption_for(CATEGORY, keys['color'], caption_input, title)
        for branch, row in rows.items():
            row['path'] = source_path(color_path, branch)
            row['title'] = title
            category_add.require_available(CATEGORY, row['path'])
    observed = current_artwork([row['path'] for row in rows.values()])
    for branch, row in rows.items():
        verified = observed[row['path']]
        blob = request.form.get('white_published_blob' if branch == 'white' else 'published_blob') or None
        if (verified[0]['blob'] if verified else None) != blob or (verified and proposing):
            raise Invalid('One of the published posters changed. Reopen the pair.')
        row['previous'] = verified[0] if verified else None

    old_raw = variant_editor.catalog_source(CATEGORY, keys['color'])
    old_logo = color_composer['logo']
    stem = PurePosixPath(color_row['path']).stem if proposing else PurePosixPath(old_logo).stem
    if proposing and map_pair:
        from .adapters import ROOT
        asset = f'logos_country/{stem}.png'
        if asset.casefold() in {logo.casefold() for logo in guided.logo_use(CATEGORY)} or (ROOT / 'create_defaults' / asset).exists():
            stem = independent_map_stem(color_row['path'])
    proof_paths = paths(color_row['path'], logo_stem=stem) if map_pair else {}
    proofs = companion_blobs(proof_paths) if proof_paths else {}
    uploaded = variant_editor.uploaded('source')
    retained = saved.get('color')
    new_map = bool(uploaded is not None or proposing)
    if not map_pair:
        if uploaded is not None:
            raise Invalid('This Other poster uses its existing text-only layout.')
        raw = old_raw
        resize = color_composer['logo_resize']
    else:
        if uploaded is not None:
            raw, resize = map_source(uploaded)
        elif retained and retained['guided'].get('logo_kind') == 'logo':
            raw = variant_editor.existing_source(retained, store.directory(previous, prior_item['revision']))
            new_map = proposing or raw != old_raw
            if new_map:
                raw, resize = map_source(raw)
            else:
                resize = color_composer['logo_resize']
        elif proposing:
            raise Invalid('Upload the color map of the country, continent or geographic area.')
        elif proofs.get('logo'):
            raw = companion_image(proofs['logo'], proof_paths['logo'])
            new_map = raw != old_raw
            if new_map:
                raw, resize = map_source(raw)
            else:
                resize = color_composer['logo_resize']
        else:
            raw = old_raw
            resize = color_composer['logo_resize']
        if not proposing and raw != old_raw and guided.logo_use(CATEGORY).get(old_logo, 0) > 2:
            stem = independent_map_stem(color_row['path'])
            proof_paths = paths(color_row['path'], logo_stem=stem)
            proofs = companion_blobs(proof_paths)
            if any(proofs.values()):
                raise Invalid('The dedicated Country map filename already has published artwork.')
        if proposing and any(proofs.values()):
            raise Invalid('This map or overlay filename already has published artwork.')
    color_changed = not proposing and background != color_composer['base_color'].upper()
    map_changed = map_pair and raw != old_raw
    size = caption_size(caption, keys['color']) if proposing else color_composer['font_size']
    layout = dict(logo_resize=resize, font_size=size,
                  logo_offset=-500 if proposing else color_composer['logo_offset'],
                  text_offset=850 if proposing else color_composer['text_offset'])
    settings_changed = not proposing and (color_changed or map_changed
                          or background != white_composer['base_color'].upper()
                          or resize != color_composer['logo_resize']
                          or resize != white_composer['logo_resize'])
    prepared = {}
    for branch, row in rows.items():
        details = dict(catalog_editor=True, action=action, category=CATEGORY, destination=row['path'],
                       previous=row['previous'], proposed=proposing, background=background, logo_kind=row['kind'],
                       country_pair=True, country_layout=layout, country_logo_stem=stem, logo_source='upload'
                       if new_map and map_pair else 'catalog')
        if base:
            details['base_poster'] = base
        if proposing:
            details.update(caption_settings)
        if settings_changed:
            details['country_settings'] = True
            details['country_color_changed'] = color_changed
        if branch == 'white' and map_pair:
            details['from_color_logo'] = True
        if branch == 'color' and map_pair:
            details.update(companions=proofs, companion_logo_stem=stem, artwork_identity=identity(),
                           reuse_companions=not proposing and not map_changed)
        metadata = dict(kind='default', template=row['key'], title=row['title'], caption=caption)
        prepared[branch] = (metadata, FileStorage(BytesIO(raw), filename='map.png'), details)
    metadata, source, intent = prepared['color']
    submission = store.create(g.user, metadata, source, previous, guided=intent, expected_revision=revision,
                              white=prepared['white'])
    location = url_for('detail', identity=submission)
    return (jsonify(location=location), 201) if json_response else redirect(location)
