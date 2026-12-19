"""Review and publish shared rating-system artwork as a single change."""

from copy import deepcopy
from hashlib import sha256 as hash_bytes
from io import BytesIO
from pathlib import PurePosixPath
import re

import yaml
from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage

from create_defaults.bulk.common import fingerprint
from create_defaults.bulk.rating_systems import country_system, system_name
from create_defaults.regular_files import regular
from . import guided, rating_editor
from .adapters import template
from .artwork import identity as artwork_identity, paths as companion_paths
from .publication_plan import MAX_FILES
from .replacement import companion_blobs
from .storage import Invalid


def required(intent):
    return (intent.get('action') == 'replace' and intent.get('category') == rating_editor.CATEGORY
            and bool(rating_editor.folder(intent.get('destination', ''))))


def group_records(path, records):
    group = rating_editor.folder(path)
    if country_system(group):
        return {path: records[path]} if path in records else {}
    return {other: definition for other, definition in records.items() if rating_editor.folder(other) == group}


def with_color(record, color):
    changed = deepcopy(record)
    changed['composer']['base_color'] = color
    return changed


def editor(store, key, previous, prior_item):
    from .era_groups import capture_preimages

    available = rating_editor.records()
    selection = guided.catalog_targets(rating_editor.CATEGORY).get(key)
    if not selection or selection[1] not in available:
        abort(404)
    path = selection[1]
    group = rating_editor.folder(path)
    if not group:
        abort(404)
    records = group_records(path, {target: row.data for target, row in available.items()})
    record = records[path]
    composer = record['composer']
    shared = not country_system(group)
    if shared and any(rating_editor.shared_settings(row) != rating_editor.shared_settings(record)
                      for row in records.values()):
        raise Invalid('The catalog group has inconsistent shared artwork settings.')
    saved = prior_item['request'].get('era_group') if prior_item else None
    if prior_item:
        intent = prior_item['request'].get('guided', {})
        if not required(intent) or intent['destination'] != path:
            raise Invalid('Reopen the original rating system to correct this revision.')
    if saved and (saved['scope']['path'] != path or saved.get('kind') != 'rating'):
        raise Invalid('Reopen the original rating system to modify this revision.')
    reset = request.args.get('reset') == '1'
    legacy_upload = bool(prior_item and not saved and not reset and
                         prior_item['request']['guided'].get('logo_source') not in {'catalog', 'published'})
    old_color = composer['base_color'].upper()
    if request.method in {'GET', 'HEAD'}:
        color = old_color
        if previous and not reset:
            color = prior_item['request']['guided'].get('background', color)
        from .publication_plan import collision_key

        inventory = guided.category_snapshot(rating_editor.CATEGORY)[1]
        return render_template('rating_modify.html', category=rating_editor.CATEGORY, group=group,
                               system_name=system_name, title=PurePosixPath(path).stem, shared=shared,
                               key=key, path=path, published=inventory.get(collision_key(path)), color=color,
                               count=len(records), previous=previous,
                               revision=prior_item['revision'] if prior_item else None,
                               keep_logo=bool(legacy_upload or (saved and saved['scope']['logo_changed'] and not reset)))
    if (set(request.form) - {'csrf', 'expected_revision', 'background'} or set(request.files) - {'source'}
            or any(len(request.form.getlist(name)) != 1 for name in request.form)
            or len(request.files.getlist('source')) > 1):
        raise Invalid('Choose one shared background and an optional rating logo.')
    revision = request.form.get('expected_revision', type=int)
    if previous and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    color = request.form.get('background', old_color).upper()
    if not re.fullmatch(r'#[0-9A-F]{6}', color):
        raise Invalid('Enter a background color in #RRGGBB format.')
    old_logo = guided.catalog_logo(rating_editor.CATEGORY, key).read_bytes()
    upload = request.files.get('source')
    if upload:
        raw = rating_editor.white_logo(upload, shared=shared)
    elif legacy_upload or (previous and not reset and saved and saved['scope']['logo_changed']):
        raw = regular(store.directory(previous, prior_item['revision']), 'source').read_bytes()
        if hash_bytes(raw).hexdigest() != prior_item['source_hash']:
            raise Invalid('The saved rating logo changed. Upload it again.')
        if legacy_upload:
            raw = rating_editor.white_logo(FileStorage(BytesIO(raw), filename='previous-logo.png'), shared=shared)
    else:
        raw = old_logo
    old_hash = hash_bytes(old_logo).hexdigest()
    new_hash = hash_bytes(raw).hexdigest()
    logo_changed = old_hash != new_hash
    color_changed = color != old_color
    palette_reuse = not shared and any(
        other != path and rating_editor.folder(other) == group and row.data['composer']['base_color'].upper() == color
        for other, row in available.items())
    if color_changed and not palette_reuse and color in (guided.catalog_backgrounds() | store.draft_backgrounds(previous)):
        raise Invalid('Choose a background color available for this rating artwork.')
    # A saved request can restore a missing public companion; a changed shared
    # logo or color always regenerates every poster in the system.
    stem = PurePosixPath(composer['logo']).stem
    images = companion_paths(path, logo_stem=stem)
    proofs = companion_blobs(images)
    if not color_changed and not logo_changed and all(proofs.values()):
        raise Invalid('Change the background or logo before saving.')
    if len(records) + len(images) > MAX_FILES:
        raise Invalid('The rating system exceeds the publication batch size.')
    scope = dict(path=path, group=group, color=color, color_changed=color_changed,
                 logo_changed=logo_changed, logo=composer['logo'], logo_before=old_hash, logo_after=new_hash,
                 shared=shared, palette_reuse=palette_reuse)
    targets, updates = [], {}
    for target, definition in sorted(records.items()):
        current_template = template('default', definition['id'])
        updated = with_color(definition, color)
        after = deepcopy(current_template)
        after['definition'] = updated
        after['definition_sha256'] = fingerprint(updated)
        after['assets'][composer['logo']] = new_hash
        settings = dict(base_color=color, font=definition['composer']['font'],
                        font_size=definition['composer']['font_size'])
        targets.append(dict(path=target, key=definition['id'], settings=settings, parent=None,
                            original_color=definition['composer']['base_color'],
                            template_hash=fingerprint(current_template), after_template_hash=fingerprint(after),
                            font_sha256=current_template['assets'][definition['composer']['font']]))
        updates[target] = dict(id=definition['id'], before=fingerprint(definition), after=fingerprint(updated),
                               composer=settings)
    samples = [path]
    if shared:
        alternative = next((target for target in records if target != path and PurePosixPath(target).stem == 'NR'), None)
        alternative = alternative or next((target for target in sorted(records) if target != path), None)
        if alternative:
            samples.append(alternative)
    previous_by_path = capture_preimages(targets, samples)
    if previous_by_path[path] is None:
        raise Invalid('The selected rating is no longer published. Reopen the gallery.')
    for index, target in enumerate(targets):
        target['previous'] = previous_by_path[target['path']]
        target['artifact'] = 'poster.jpg' if target['path'] == path else f'era/{index}.jpg'
    details = dict(action='replace', category=rating_editor.CATEGORY, destination=path,
                   previous=previous_by_path[path], background=color, logo_kind='logo', catalog_editor=True,
                   proposed=False, logo_source='upload' if logo_changed else 'catalog',
                   companions=proofs, reuse_companions=not logo_changed,
                   companion_logo_stem=stem, artwork_identity=artwork_identity())
    group_request = dict(kind='rating', scope=scope, targets=targets, updates=updates, preview_paths=samples)
    metadata = dict(kind='default', template=key,
                    title=f'{system_name(group)} ratings' if shared else f'{system_name(group)} {PurePosixPath(path).stem}',
                    caption='')
    identity = store.create(g.user, metadata, FileStorage(BytesIO(raw), filename='rating-logo.png'),
                            previous, guided=details, expected_revision=revision, era_group=group_request)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)


def catalog_changes(github, tree, snapshot, members, store):
    """Update original rating definitions, including generator parents, and one logo."""
    from .catalog_retirement import PREFIX

    records, _, _, retired = snapshot
    active = {row['output']['remote_paths']['en']: row for row in records
              if row['category'] == 'ContentRating' and row['id'] not in retired}
    colors = set()
    changes = {}
    edits = {}
    for member in members:
        update = member['rating_settings']
        scope = update['scope']
        group = group_records(scope['path'], active)
        if set(group) != set(update['paths']) or set(group) != set(update['updates']):
            raise Invalid('The rating system membership changed. Create a corrected revision.')
        if scope['color_changed']:
            color = scope['color']
            palette_reuse = bool(scope.get('palette_reuse') and country_system(scope['group']) and any(
                path != scope['path'] and rating_editor.folder(path) == scope['group']
                and row['composer']['base_color'].upper() == color for path, row in active.items()))
            if not palette_reuse and (color in colors or any(row['id'] not in retired
                    and row['output']['remote_paths'].get('en') not in group
                    and row['composer']['base_color'].upper() == color for row in records)):
                raise Invalid('The new rating background is already used by unrelated artwork.')
            colors.add(color)
        for path, record in group.items():
            bound = update['updates'][path]
            current = fingerprint(record)
            if (record['id'] != bound['id'] or current not in {bound['before'], bound['after']}
                    or record['composer']['logo'] != scope['logo']
                    or fingerprint(with_color(record, scope['color'])) != bound['after']):
                raise Invalid('The rating catalog settings changed. Create a corrected revision.')
            if current != bound['after']:
                changes[path] = scope['color']
        path = 'create_defaults/' + scope['logo']
        entry = github.path_entry(tree, path)
        if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 12 * 1024**2:
            raise Invalid('The shared rating catalog logo is unavailable.')
        original = github.contents(entry['sha'], entry['size'])
        current_hash = hash_bytes(original).hexdigest()
        if current_hash not in {scope['logo_before'], scope['logo_after']}:
            raise Invalid('The rating catalog logo changed. Create a corrected revision.')
        if current_hash != scope['logo_after']:
            raw = regular(store.directory(member['id'], member['revision']), 'source').read_bytes()
            if hash_bytes(raw).hexdigest() != scope['logo_after'] or path in edits:
                raise Invalid('The approved rating logo changed or conflicts with another change.')
            edits[path] = (entry['sha'], raw)
    if changes:
        path = PREFIX + 'contentrating.yml'
        entry = github.path_entry(tree, path)
        if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 4 * 1024**2:
            raise Invalid('The live content rating catalog is unavailable.')
        raw = github.contents(entry['sha'], entry['size'])
        document = yaml.safe_load(raw)
        seen = set()
        for record in document['definitions']:
            destination = record['output']['remote_paths'].get('en')
            if destination in changes:
                record['composer']['base_color'] = changes[destination]
                seen.add(destination)
                if record.get('generator'):
                    params = record['generator']['parameters']
                    seen.update(f"{params['directory']}/{value}.jpg" for value in params['values']
                                if f"{params['directory']}/{value}.jpg" in changes)
        if seen != changes.keys():
            raise Invalid('The rating definitions are no longer directly editable.')
        edits[path] = (entry['sha'], yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return edits
