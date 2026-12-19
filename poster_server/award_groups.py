"""Award-family artwork settings and grouped publication."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re

import yaml
from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage

from create_defaults.bulk.common import fingerprint
from create_defaults.regular_files import regular
from . import guided, poster_categories
from .adapters import template
from .artwork import identity as artwork_identity, paths as companion_paths
from .publication_plan import collision_key
from .replacement import companion_blobs
from .storage import Invalid, MAX_UPLOAD

CATEGORY = 'awards'


def required(intent):
    return (intent.get('action') == 'replace' and intent.get('category') == CATEGORY
            and bool(poster_categories.award_family(intent.get('destination'))))


def group_records(family, records):
    return {path: row for path, row in records.items() if poster_categories.award_family(path) == family}


def installed(family):
    return group_records(family, {row.data['output']['remote_paths']['en']: row.data
                                 for row in poster_categories.catalog(CATEGORY)[0].values()})


def shared_settings(record):
    composer = record['composer']
    return composer['logo'], composer['base_color'].upper()


def templates(records):
    # Each family uses shared image assets. Hash those assets and the renderer
    # once per distinct font rather than repeatedly for every generated year.
    cache = {}
    for path, record in records.items():
        composer = record['composer']
        assets = composer['font'], composer['logo']
        if assets not in cache:
            cache[assets] = template('default', record['id'])
        yield path, dict(cache[assets], key=record['id'], definition=record, definition_sha256=fingerprint(record))


def changed_record(record, color):
    changed = deepcopy(record)
    changed['composer']['base_color'] = color
    return changed


def editor(store, key, previous, prior_item):
    from .era_groups import capture_preimages

    selection = guided.catalog_targets(CATEGORY).get(key)
    if not selection:
        abort(404)
    path = selection[1]
    family = poster_categories.award_family(path)
    records = installed(family)
    record = records[path]
    logo, old_color = shared_settings(record)
    if any(shared_settings(row) != (logo, old_color) for row in records.values()):
        raise Invalid('The award family has inconsistent shared logo or background settings.')
    previous_request = prior_item['request'] if prior_item else {}
    intent = previous_request.get('guided', {})
    saved = previous_request.get('era_group')
    if prior_item and (not required(intent) or intent['destination'] != path):
        raise Invalid('Reopen the original award family to modify this submission.')
    if saved and (saved.get('kind') != 'award' or saved['scope']['path'] != path):
        raise Invalid('Reopen the original award family to modify this revision.')
    reset = request.args.get('reset') == '1'
    keep_logo = bool(prior_item and not reset and
                     ((saved and saved['scope']['logo_changed']) or
                      (not saved and intent.get('logo_source') not in {'catalog', 'published'})))
    if request.method in {'GET', 'HEAD'}:
        inventory = guided.category_snapshot(CATEGORY)[1]
        published = inventory.get(collision_key(path))
        if not published or published['path'] != path:
            abort(404)
        return render_template('award_modify.html', category=CATEGORY, family=family, key=key,
                               family_name=poster_categories.award_family_name(family), path=path,
                               published=published, color=intent.get('background', old_color) if not reset else old_color,
                               count=len(records), previous=previous, keep_logo=keep_logo,
                               revision=prior_item['revision'] if prior_item else None)
    if (set(request.form) - {'csrf', 'expected_revision', 'background'} or set(request.files) - {'source'}
            or any(len(request.form.getlist(name)) != 1 for name in request.form)
            or len(request.files.getlist('source')) > 1):
        raise Invalid('Choose one shared award background and an optional family logo.')
    revision = request.form.get('expected_revision', type=int)
    if previous and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    color = request.form.get('background', old_color).upper()
    if not re.fullmatch(r'#[0-9A-F]{6}', color):
        raise Invalid('Enter a background color in #RRGGBB format.')
    color_changed = color != old_color
    if color_changed and color in guided.catalog_backgrounds() | store.draft_backgrounds(previous):
        raise Invalid('Choose a background color available for this award family.')
    old_logo = guided.catalog_logo(CATEGORY, key).read_bytes()
    if upload := request.files.get('source'):
        if not upload.filename.lower().endswith('.png'):
            raise Invalid('Choose a transparent PNG logo.')
        raw = upload.stream.read(MAX_UPLOAD + 1)
    elif keep_logo:
        raw = regular(store.directory(previous, prior_item['revision']), 'source').read_bytes()
        if sha256(raw).hexdigest() != prior_item['source_hash']:
            raise Invalid('The saved logo changed. Upload it again.')
    else:
        raw = old_logo
    if not raw or len(raw) > MAX_UPLOAD:
        raise Invalid('The award logo must be at most 8 MiB.')
    old_hash, new_hash = sha256(old_logo).hexdigest(), sha256(raw).hexdigest()
    logo_changed = old_hash != new_hash
    stem = PurePosixPath(logo).stem
    proofs = companion_blobs(companion_paths(path, logo_stem=stem))
    if not color_changed and not logo_changed and all(proofs.values()):
        raise Invalid('Change the family background or logo before saving.')
    scope = dict(path=path, group=family, color=color, original_color=old_color, color_changed=color_changed,
                 logo_changed=logo_changed, logo=logo, logo_before=old_hash, logo_after=new_hash, shared=True)
    targets, updates = [], {}
    for target, current in templates(dict(sorted(records.items()))):
        definition = current['definition']
        updated = changed_record(definition, color)
        after = deepcopy(current)
        after['definition'] = updated
        after['definition_sha256'] = fingerprint(updated)
        after['assets'][logo] = new_hash
        composer = definition['composer']
        settings = dict(base_color=color, font=composer['font'], font_size=composer['font_size'])
        targets.append(dict(path=target, key=definition['id'], settings=settings, parent=None,
                            original_color=composer['base_color'], template_hash=fingerprint(current),
                            after_template_hash=fingerprint(after), font_sha256=current['assets'][composer['font']]))
        updates[target] = dict(id=definition['id'], before=fingerprint(definition), after=fingerprint(updated))
    # Select a small number of published examples from different award layouts.
    inventory = guided.category_snapshot(CATEGORY)[1]
    samples = [path]
    directories = {PurePosixPath(path).parent}
    for target in sorted(records):
        parent = PurePosixPath(target).parent
        if parent not in directories and (inventory.get(collision_key(target)) or {}).get('path') == target:
            samples.append(target)
            directories.add(parent)
        if len(samples) == 3:
            break
    previous_by_path = capture_preimages(targets, samples)
    if previous_by_path[path] is None:
        raise Invalid('The selected award is no longer published. Reopen the gallery.')
    for index, target in enumerate(targets):
        target['previous'] = previous_by_path[target['path']]
        target['artifact'] = 'poster.jpg' if target['path'] == path else f'era/{index}.jpg'
    details = dict(action='replace', category=CATEGORY, destination=path, previous=previous_by_path[path],
                   background=color, logo_kind='logo', catalog_editor=True, proposed=False,
                   logo_source='upload' if logo_changed else 'catalog', companions=proofs,
                   reuse_companions=not logo_changed, companion_logo_stem=stem, artwork_identity=artwork_identity())
    group = dict(kind='award', scope=scope, targets=targets, updates=updates, preview_paths=samples)
    metadata = dict(kind='default', template=key, title=poster_categories.award_family_name(family), caption='')
    identity = store.create(g.user, metadata, FileStorage(BytesIO(raw), filename='award-logo.png'),
                            previous, guided=details, expected_revision=revision, era_group=group)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)


def validate_text(group):
    """Apply the existing language checks to every retained award caption."""
    from .caption_policy import bundled_translations, validate_caption

    records = installed(group['scope']['group'])
    if set(records) != {row['path'] for row in group['targets']}:
        raise Invalid('The award family membership changed. Create a corrected revision.')
    seen = set()
    translations = bundled_translations()
    for record in records.values():
        spec = fingerprint(record['caption'])
        if spec in seen:
            continue
        seen.add(spec)
        validate_caption(dict(kind='default', template_snapshot={'definition': record},
                              guided={'category': CATEGORY, 'action': 'replace'}, caption=''), translations=translations)


def catalog_changes(github, tree, snapshot, members, store):
    """Update one family, including generator definitions and private artwork inputs."""
    from .catalog_retirement import PREFIX

    records, _, _, retired = snapshot
    active = {row['output']['remote_paths']['en']: row for row in records
              if row['category'] == 'Awards' and row['id'] not in retired and row['output']['remote_paths'].get('en')}
    edits = {}
    families = {}
    for member in members:
        update = member['award_settings']
        scope = update['scope']
        family = scope['group']
        group = group_records(family, active)
        if set(group) != set(update['paths']) or set(group) != set(update['updates']) or family in families:
            raise Invalid('The award family membership changed. Create a corrected revision.')
        if scope['color_changed'] and any(row['id'] not in retired
                and row['output']['remote_paths'].get('en') not in group
                and row['composer']['base_color'].upper() == scope['color']
                and not (row['category'] == 'Awards' and row['composer']['logo'] == scope['logo'])
                for row in records):
            raise Invalid('The new award background is used by unrelated artwork.')
        for path, record in group.items():
            bound = update['updates'][path]
            if (record['id'] != bound['id'] or fingerprint(record) not in {bound['before'], bound['after']}
                    or record['composer']['logo'] != scope['logo']
                    or fingerprint(changed_record(record, scope['color'])) != bound['after']):
                raise Invalid('The award catalog settings changed. Create a corrected revision.')
        families[family] = scope
        path = 'create_defaults/' + scope['logo']
        entry = github.path_entry(tree, path)
        if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 12 * 1024**2:
            raise Invalid('The shared award logo is unavailable.')
        original = github.contents(entry['sha'], entry['size'])
        current_hash = sha256(original).hexdigest()
        if current_hash not in {scope['logo_before'], scope['logo_after']}:
            raise Invalid('The shared award logo changed. Create a corrected revision.')
        if current_hash != scope['logo_after']:
            raw = regular(store.directory(member['id'], member['revision']), 'source').read_bytes()
            if sha256(raw).hexdigest() != scope['logo_after'] or path in edits:
                raise Invalid('The approved award logo changed or conflicts with another change.')
            edits[path] = (entry['sha'], raw)
    path = PREFIX + 'awards.yml'
    entry = github.path_entry(tree, path)
    if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 4 * 1024**2:
        raise Invalid('The live awards catalog is unavailable.')
    raw = github.contents(entry['sha'], entry['size'])
    document = yaml.safe_load(raw)
    changed = False
    for record in document['definitions']:
        directory = record['output']['directory'].removeprefix('_intermediates/')
        family = poster_categories.award_family(directory + '/example.jpg')
        if family not in families:
            continue
        scope = families[family]
        composer = record['composer']
        if (composer['logo'] != scope['logo']
                or composer['base_color'].upper() not in {scope['original_color'], scope['color']}):
            raise Invalid('The award family source settings changed. Create a corrected revision.')
        if composer['base_color'].upper() != scope['color']:
            composer['base_color'] = scope['color']
            changed = True
    if changed:
        edits[path] = (entry['sha'], yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return edits
