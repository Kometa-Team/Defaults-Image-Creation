"""One editor for the two public variants of a catalog poster."""

from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re

from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage

from create_defaults.regular_files import regular

from . import category_add, guided, poster_categories
from .artwork import identity, paths
from .publication_plan import collision_key
from .replacement import companion_blobs, companion_image, current_artwork, same_image
from .storage import Invalid, MAX_UPLOAD
from .variants import LANGUAGE_PAIRS, WHITE, pair_category, pair_labels, source_path


def pair_keys(category, key):
    targets = guided.catalog_targets(category)
    if key not in targets:
        abort(404)
    filename = targets[key][1]
    keys = {}
    for branch in ('color', 'white'):
        branch_targets = guided.catalog_targets(pair_category(category, branch))
        keys[branch] = next((selection for selection, (_, path) in branch_targets.items()
                             if path == source_path(filename, branch)), None)
    if any(value is None for value in keys.values()):
        labels = pair_labels(category)
        raise Invalid(f'This filename needs matching {labels[0]} and {labels[1]} catalog entries.')
    return keys


def variants_for(category, keys, saved, proposing, base, store, previous):
    occupied = set()
    if proposing or base:
        occupied.update(guided.catalog_backgrounds() | store.draft_backgrounds(previous))
    variants = {}
    for branch, key in keys.items():
        branch_category = pair_category(category, branch)
        title, path = guided.catalog_targets(branch_category)[key]
        original_color, caption, _ = guided.replacement_defaults(branch_category, key)
        color = saved.get(branch, {}).get('guided', {}).get('background') or original_color
        if category in LANGUAGE_PAIRS | {'country'} and branch == 'white':
            color = variants['color']['color']
        elif proposing or base:
            if color in occupied:
                starting_color = guided.catalog_backgrounds_by_path(branch_category).get(source_path(base, branch)) if base else None
                color = guided.nearby_background(starting_color or color, occupied)
            occupied.add(color)
        variants[branch] = dict(key=key, category=branch_category, title=title, path=path, caption=caption,
                                color=color, original_color=original_color)
    return variants


def uploaded(field):
    entry = request.files.get(field)
    if not entry:
        return None
    if not entry.filename.lower().endswith('.png'):
        raise Invalid('Choose a transparent PNG logo for each upload.')
    return entry.stream.read(MAX_UPLOAD + 1)


def existing_source(prior, folder, *, white=False):
    if not prior:
        return None
    saved = regular(folder, 'white/source' if white else 'source')
    with saved.open('rb') as stream:
        raw = stream.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD or sha256(raw).hexdigest() != prior['source_hash']:
        raise Invalid('A saved logo changed. Upload the logo again.')
    return raw


def catalog_source(category, key):
    asset = guided.catalog_logo(category, key)
    if asset is None:
        raise Invalid('The catalog source artwork is unavailable. Upload a logo to continue.')
    with asset.open('rb') as stream:
        return stream.read(MAX_UPLOAD + 1)


def review_preimages(request):
    color, white = (request['guided'], request[WHITE]['guided'])
    destinations = [intent['destination'] for intent in (color, white)]
    observed = current_artwork(destinations)
    checks = {}
    expected = {}
    for branch, intent in (('color', color), ('white', white)):
        current = observed[intent['destination']]
        previous = intent['previous']
        if (previous is None and current is not None) or (previous and not same_image(previous, current and current[0])):
            raise Invalid('A canonical destination changed. Create and submit a fresh pair.')
        if 'companions' in intent:
            companion_paths = paths(intent['destination'], logo_stem=intent.get('companion_logo_stem'))
            checks.update((branch + '/' + asset, path) for asset, path in companion_paths.items())
            expected.update((branch + '/' + asset, blob) for asset, blob in intent['companions'].items())
    if checks and companion_blobs(checks) != expected:
        raise Invalid('A published logo or overlay changed. Create and submit a fresh pair.')
    return color['previous']


def editor(store, *, action, category, key, previous, prior_item, base, proposing, json_response):
    if category == 'country':
        from .country_editor import editor as country_editor

        return country_editor(store, action=action, key=key, previous=previous, prior_item=prior_item,
                              base=base, proposing=proposing, json_response=json_response)
    keys = pair_keys(category, key)
    prior = prior_item['request'] if prior_item else {}
    prior_intent = prior.get('guided', {})
    same = bool(prior_item and prior.get('template') in keys.values() and prior_intent.get('category') == category
                and prior_intent.get('action') == action and prior_intent.get('proposed') == proposing
                and prior_intent.get('base_poster') == base)
    resetting = request.args.get('reset') == '1'
    saved = {}
    if same and not resetting:
        if WHITE in prior:
            saved = {'color': prior, 'white': prior[WHITE]}
        else:
            saved['white' if prior['template'] == keys['white'] else 'color'] = prior
    variants = variants_for(category, keys, saved, proposing, base, store, previous)
    caption_field = category_add.caption_field_for(category, poster_categories.catalog(category)[0][keys['color']])
    language_pair = category in LANGUAGE_PAIRS
    if language_pair and proposing:
        from . import language_codes

        language_choices = language_codes.available(store, previous)
    else:
        language_choices = []
    inventory = guided.category_snapshot(category)[1] if not proposing or base else {}
    if language_pair and (not proposing or base):
        inventory = {**inventory, **guided.category_snapshot(pair_category(category, 'white'))[1]}
    if base and base != prior_intent.get('base_poster') and (inventory.get(collision_key(base)) or {}).get('path') != base:
        abort(404)
    for row in variants.values():
        source = inventory.get(collision_key(row['path']))
        if source and source['path'] != row['path']:
            raise Invalid('The catalog filename conflicts with published artwork.')
        row['published'] = source if not proposing else None
        row['kind'] = poster_categories.logo_kind(poster_categories.catalog(row['category'])[0][row['key']])
    if not proposing:
        present = [row['published'] for row in variants.values()]
        if action == 'replace' and not any(present):
            abort(404)
        if action == 'add' and all(present):
            raise Invalid('Both posters are already published. Open the pair in Modify.')
    suffix = poster_categories.provider_suffix(category, variants['color']['path']) if proposing else ''
    if request.method in {'GET', 'HEAD'}:
        references = {branch: inventory.get(collision_key(source_path(base, branch)))
                      for branch in variants} if base else {}
        return render_template('variant_editor.html', category=category, policy=guided.CATEGORIES[category],
                               action=action, previous=previous, variants=variants, proposing=proposing, base=base,
                               references=references, key=keys['color'], language_pair=language_pair, pair_labels=pair_labels(category), language_choices=language_choices,
                               title=variants['color']['title'], correcting=same and not resetting, suffix=suffix,
                               identity_field=category_add.IDENTITY_FIELDS.get(category),
                               caption_field=caption_field,
                               caption=variants['color']['caption'], logo_kind=variants['color']['kind'],
                               caption_value=prior_intent.get('caption_input', '') if saved else '',
                               layouts=category_add.layouts(category) if proposing and not base and not previous else (),
                               poster_name=PurePosixPath(prior_intent['destination']).stem.removesuffix(suffix)
                               if proposing and saved else '',
                               revision=prior_item['revision'] if prior_item else None)
    allowed = {'csrf', 'expected_revision', 'background', 'white_background', 'published_blob',
               'white_published_blob', 'use_color_logo'}
    if proposing:
        allowed.add('poster_name')
        if caption_field:
            allowed.add('caption')
    revision = request.form.get('expected_revision', type=int)
    if previous and (not same or revision != prior_item['revision']):
        raise Invalid('The submission changed. Reopen the current revision.')
    if (set(request.form) - allowed or any(len(request.form.getlist(k)) != 1 for k in request.form)
            or set(request.files) - {'source', 'white_source'}
            or any(len(request.files.getlist(k)) != 1 for k in request.files)):
        raise Invalid('Choose one set of settings for each variant.')
    sources = {branch: uploaded(field) for branch, field in [('color', 'source'), ('white', 'white_source')]}
    use_color = request.form.get('use_color_logo')
    if use_color not in {None, '1'} or (use_color and sources['white'] is not None):
        raise Invalid('Choose either the color logo or a separate White logo.')
    if use_color and variants['white']['kind'] != 'logo':
        raise Invalid('This catalog pair uses text instead of a logo.')
    if proposing:
        caption_input = request.form.get('caption', '')
        if language_pair:
            code = request.form.get('poster_name', '').strip().lower()
            caption_name = language_codes.name_for(code)
            if code not in dict(language_choices):
                raise Invalid(f'{caption_name} ({code}) already has a catalog entry or another Studio submission. Choose an available language.')
            if caption_input and caption_input.strip().casefold() != caption_name.casefold():
                raise Invalid('The English language name must match the selected ISO 639 code.')
            caption_input = caption_name
        title, color_path = category_add.destination(category, variants['color']['path'],
                                                         request.form.get('poster_name', ''), caption_input,
                                                         request.files.get('source'))
        stem = PurePosixPath(color_path).stem.removesuffix(suffix)
        for branch, row in variants.items():
            row['path'] = source_path(color_path, branch)
            row['title'] = title
            row['new_caption'], row['caption_settings'] = category_add.caption_for(row['category'], row['key'], caption_input, title)
            if language_pair:
                row['caption_settings']['iso_language_code'] = title
            category_add.require_available(row['category'], row['path'])
    observed = current_artwork([row['path'] for row in variants.values()])
    all_paths = {}
    for branch, row in variants.items():
        form_prefix = 'white_' if branch == 'white' else ''
        if language_pair and branch == 'white':
            row['color'] = variants['color']['color']
            if request.form.get('white_background', row['color']).upper() != row['color']:
                raise Invalid('Both language posters must use the same background color.')
        else:
            row['color'] = request.form.get(form_prefix + 'background', row['color']).upper()
        if not re.fullmatch(r'#[0-9A-Fa-f]{6}', row['color']):
            raise Invalid('Enter a HEX background color for both variants.')
        verified = observed[row['path']]
        prior_blob = request.form.get(form_prefix + 'published_blob') or None
        if (verified[0]['blob'] if verified else None) != prior_blob or (verified and proposing):
            raise Invalid('One of the published variants changed. Reopen the pair to review it.')
        row['previous'] = verified[0] if verified else None
        if row['kind'] != 'logo' and sources[branch] is not None:
            raise Invalid('This catalog poster uses text instead of a logo.')
        mapped_stem, shared = guided.mapped_logo(category, row['key']) if row['kind'] == 'logo' and not proposing else (None, False)
        row['stem'] = stem if proposing else mapped_stem
        row['shared'] = shared
        row['companions'] = paths(row['path'], logo_stem=row['stem'], logo_kind=row['kind'])
        all_paths.update((branch + '/' + asset, path) for asset, path in row['companions'].items())
        if proposing and base and row['kind'] == 'logo':
            origin = source_path(base, branch)
            template = next((key for key, (_, path) in guided.catalog_targets(category).items() if path == origin), None)
            if template:
                mapped, _ = guided.mapped_logo(category, template)
                all_paths['reference/' + branch] = paths(origin, logo_stem=mapped)['logo']
    proofs = companion_blobs(all_paths) if all_paths else {}
    folder = store.directory(previous, prior_item['revision']) if saved else None
    prepared = {}
    for branch, row in variants.items():
        details = dict(catalog_editor=True, action=action, category=row['category'], destination=row['path'],
                       previous=row['previous'], proposed=proposing, background=row['color'], logo_kind=row['kind'])
        if base:
            details['base_poster'] = base
        if proposing:
            details.update(row['caption_settings'])
            details['poster_name_only'] = not (suffix or row['new_caption'] or caption_field)
        companions = {asset: proofs[branch + '/' + asset] for asset in row['companions']}
        raw = sources[branch]
        retained = saved.get(branch)
        borrow = (branch == 'white' and row['kind'] == 'logo' and raw is None
                  and (use_color or (sources['color'] is not None and (not retained or retained['guided'].get('from_color_logo')))
                       or (proposing and not base and not retained and not companions.get('logo'))))
        if borrow:
            raw = prepared['color'][1]
            details.update(from_color_logo=True, logo_color='white')
        elif raw is not None and branch == 'white':
            details['logo_color'] = 'white'
        elif raw is None and retained:
            raw = existing_source(retained, folder, white=branch == 'white' and WHITE in prior)
            details.update({k: retained['guided'][k] for k in ('logo_color', 'logo_source', 'from_color_logo')
                            if k in retained['guided']})
        if proposing and not companions.get('logo') and any(companions.values()):
            raise Invalid('This provider has published overlays with a missing logo.')
        if proposing and companions.get('logo'):
            published = companion_image(companions['logo'], row['companions']['logo'])
            if raw is not None and raw != published:
                raise Invalid('This provider already has a published logo for this branch. Leave the upload blank to use it.')
            raw = published
            details.pop('logo_color', None)
            details.pop('from_color_logo', None)
            details.update(logo_source='published', reuse_assets=['standard', 'bigger'])
        if raw is None:
            if companions.get('logo'):
                raw = companion_image(companions['logo'], row['companions']['logo'])
                details['logo_source'] = 'published'
            elif proposing and base and proofs.get('reference/' + branch):
                reference = 'reference/' + branch
                raw = companion_image(proofs[reference], all_paths[reference])
                details['logo_source'] = 'reference'
            elif proposing and not base and row['kind'] == 'logo':
                raise Invalid('Upload a color PNG logo. Studio can use it to create the White variant.')
            else:
                raw = catalog_source(row['category'], row['key'])
                details['logo_source'] = 'catalog'
        if row['shared'] and any(companions.values()):
            details['shared_catalog_logo'] = True
        if row['companions'] and (not row['shared'] or not any(companions.values()) or details.get('logo_source')):
            details.update(companions=companions, artwork_identity=identity(), reuse_companions=(
                not proposing and bool(details.get('logo_source'))
            ))
            if row['stem']:
                details['companion_logo_stem'] = row['stem']
        if details.get('logo_source') == 'published' and companions.get('logo'):
            from create_people_posters.github_inventory_core import blob_sha

            if blob_sha(raw) != companions['logo']:
                raise Invalid('A published logo changed. Reset the pair or upload a logo again.')
        prepared[branch] = (dict(kind='default', template=row['key'], title=row['title'],
                                  caption=row.get('new_caption', '')), raw, details)
    metadata, color_raw, details = prepared['color']
    metadata_white, white_raw, details_white = prepared['white']
    submission = store.create(g.user, metadata, FileStorage(BytesIO(color_raw), filename='color.png'), previous,
                              guided=details, expected_revision=revision,
                              white=(metadata_white, FileStorage(BytesIO(white_raw), filename='white.png'), details_white))
    location = url_for('detail', identity=submission)
    return (jsonify(location=location), 201) if json_response else redirect(location)
