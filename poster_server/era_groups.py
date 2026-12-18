"""Shared calendar artwork settings and exact, grouped review artifacts."""

from copy import deepcopy
from io import BytesIO
from pathlib import PurePosixPath
import re

from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage

from create_defaults.bulk.common import fingerprint, sha256, confined
from create_defaults.bulk.definitions import Definition
from create_defaults.regular_files import regular

from . import guided, poster_categories
from .adapters import ROOT, template
from .publication_plan import MAX_BYTES, MAX_FILES
from .replacement import current_artwork
from .storage import Invalid

ERA = 'era_group'
CATEGORIES = frozenset({'year', 'decade'})


def base_path(path):
    category, *_, filename = PurePosixPath(path).parts
    if category not in CATEGORIES or not re.fullmatch(r'[0-9]{4}\.jpg', filename):
        return None
    return f'{category}/{filename}'


def required(intent):
    return (intent.get('action') == 'replace' and intent.get('category') in CATEGORIES
            and bool(intent.get('destination') and base_path(intent['destination'])))


def require_group(request_):
    if required(request_.get('guided', {})) and not request_.get(ERA):
        raise Invalid('Create a corrected revision to preview and review the complete calendar group.')


def installed():
    return {row.data['output']['remote_paths']['en']: row.data
            for category in CATEGORIES for row in poster_categories.catalog(category)[0].values()}


def font_choices(records):
    return {row['composer']['font']: row['composer']['font_size']
            for path, row in sorted(records.items())
            if path.startswith('decade/') and path == base_path(path)}


def affected(records, scope):
    """Color follows the global palette; typography follows the decade."""
    path = scope['path']
    year = int(PurePosixPath(path).stem)
    category = path.split('/')[0]
    result = {}
    for other, record in sorted(records.items()):
        if other != base_path(other):
            continue
        other_year = int(PurePosixPath(other).stem)
        other_category = other.split('/')[0]
        color = scope['color_changed'] and category == other_category and (
            category == 'decade' or other_year % 10 == year % 10)
        font = scope['font_changed'] and other_year // 10 == year // 10
        if color or font:
            result[other] = (color, font)
    return result


def adjusted(record, scope, color, font):
    result = deepcopy(record)
    if color:
        result['composer']['base_color'] = scope['color']
    if font:
        result['composer'].update(font=scope['font'], font_size=scope['font_size'])
        result['layout'] = dict(kind='fixed', measurement=None)
    return Definition.create(result).data


def targets_for(records, scope):
    bases = affected(records, scope)
    updates = {}
    targets = []
    for path, (color, font) in bases.items():
        original = records[path]
        changed = adjusted(original, scope, color, font)
        updates[path] = dict(id=original['id'], before=fingerprint(original), after=fingerprint(changed),
                             composer={key: changed['composer'][key] for key in ('base_color', 'font', 'font_size')},
                             layout=changed['layout'])
        targets.append(dict(path=path, key=original['id'], settings=updates[path]['composer'],
                            original_color=original['composer']['base_color'], parent=None))
    for path in bases:
        parent = PurePosixPath(path)
        best = str(parent.parent / 'best' / parent.name)
        if best in records:
            row = records[best]
            targets.append(dict(path=best, key=row['id'], settings=updates[path]['composer'],
                                original_color=records[path]['composer']['base_color'], parent=path))
    return targets, updates


def editor(store, category, key, previous, prior_item):
    records = installed()
    selection = guided.catalog_targets(category).get(key)
    path = base_path(selection[1]) if selection else None
    if path is None or path not in records:
        abort(404)
    record = records[path]
    composer = record['composer']
    fonts = font_choices(records)
    # Reuse established era sizes. Other bundled fonts start with the current size.
    for asset in sorted((ROOT/'create_defaults/fonts').glob('*.ttf')):
        fonts.setdefault(f'fonts/{asset.name}', composer['font_size'])
    fonts.setdefault(composer['font'], composer['font_size'])
    saved = prior_item['request'].get(ERA) if prior_item else None
    if saved and saved['scope']['path'] != path:
        raise Invalid('Reopen the original calendar group to correct this revision.')
    if request.method in {'GET', 'HEAD'}:
        scope = dict(color=composer['base_color'], font=composer['font'])
        if request.args.get('reset') != '1' and prior_item:
            if saved:
                scope = saved['scope']
            else:
                scope['color'] = prior_item['request'].get('guided', {}).get('background') or scope['color']
        inventory = guided.category_snapshot(category)[1]
        from .publication_plan import collision_key

        published = inventory.get(collision_key(path))
        return render_template('era_editor.html', category=category, policy=guided.CATEGORIES[category],
                               title=record['display_name'], path=path, published=published, color=scope['color'],
                               font=scope['font'], fonts=fonts, previous=previous,
                               revision=prior_item['revision'] if prior_item else None,
                               color_count=len(affected(records, dict(path=path, color_changed=True, font_changed=False))),
                               font_count=len(affected(records, dict(path=path, color_changed=False, font_changed=True))))
    if (set(request.form) - {'csrf', 'background', 'font', 'expected_revision'} or request.files
            or any(len(request.form.getlist(key)) != 1 for key in request.form)):
        raise Invalid('Choose one background color and one font.')
    revision = request.form.get('expected_revision', type=int)
    if previous and (not prior_item or revision != prior_item['revision']):
        raise Invalid('The submission changed. Reopen the current revision.')
    color = request.form.get('background', '').upper()
    font = request.form.get('font', '')
    if not re.fullmatch(r'#[0-9A-F]{6}', color) or font not in fonts:
        raise Invalid('Choose a valid HEX background and catalog font.')
    scope = dict(path=path, color=color, font=font, font_size=fonts[font],
                 color_changed=color != composer['base_color'].upper(), font_changed=font != composer['font'])
    if not scope['color_changed'] and not scope['font_changed']:
        raise Invalid('Change the shared background color or decade font before saving.')
    if scope['color_changed'] and color in (guided.catalog_backgrounds() | store.draft_backgrounds(previous)):
        raise Invalid('Choose a background color that is available for this palette group.')
    targets, updates = targets_for(records, scope)
    if len(targets) > MAX_FILES or not targets:
        raise Invalid('This calendar group exceeds the supported publication size.')
    observed = current_artwork([target['path'] for target in targets], max_bytes=MAX_BYTES)
    if observed[path] is None and observed.get(selection[1]) is None:
        raise Invalid('The selected published calendar artwork is unavailable. Open the gallery again.')
    for index, target in enumerate(targets):
        selected = template('default', target['key'])
        target['template_hash'] = fingerprint(selected)
        target['previous'] = observed[target['path']][0] if observed[target['path']] else None
        target['artifact'] = 'poster.jpg' if target['path'] == path else f'era/{index}.jpg'
        font_path = confined(ROOT/'create_defaults', target['settings']['font'], must_exist=True)
        target['font_sha256'] = sha256(font_path)
        if target['parent'] is None:
            from create_defaults.bulk.planner import SHARED_ASSETS

            after = deepcopy(selected)
            old_font = after['definition']['composer']['font']
            after['definition']['composer'].update(target['settings'])
            after['definition']['layout'] = updates[target['path']]['layout']
            after['definition_sha256'] = fingerprint(after['definition'])
            if old_font not in SHARED_ASSETS:
                after['assets'].pop(old_font, None)
            after['assets'][target['settings']['font']] = target['font_sha256']
            target['after_template_hash'] = fingerprint(after)
    primary = next(target for target in targets if target['path'] == path)
    source_path = confined(ROOT/'create_defaults', 'transparent.png', must_exist=True)
    intent = dict(action='replace', category=category, destination=path, previous=primary['previous'],
                  background=primary['settings']['base_color'], logo_kind='text', catalog_editor=True,
                  proposed=False, logo_source='catalog')
    era = int(PurePosixPath(path).stem) // 10 * 10
    titles = []
    if scope['color_changed']:
        titles.append('All decades' if category == 'decade' else f'Years ending in {int(PurePosixPath(path).stem) % 10}')
    if scope['font_changed']:
        titles.append(f'{era}s font')
    metadata = dict(kind='default', template=record['id'], title=' · '.join(titles), caption='')
    group = dict(scope=scope, targets=targets, updates=updates)
    identity = store.create(g.user, metadata, FileStorage(BytesIO(source_path.read_bytes()), filename='transparent.png'),
                            previous, guided=intent, expected_revision=revision, era_group=group)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)


def render(request_, source, folder):
    """Render every base first, then regenerate Best Of from those exact pixels."""
    from create_defaults.create_poster import PosterOptions, create_poster
    from create_defaults.bulk.planner import effective_parameters
    from create_defaults.bulk.translations import Translations
    from create_defaults.bulk.typography import evaluate
    from create_defaults.bulk.workers import _check_image

    group = request_[ERA]
    generated = {}
    evidence = []
    (folder/'era').mkdir(exist_ok=True)
    translations = Translations({'en': ROOT/'create_defaults/fixtures/english/en.yml'})
    for row in group['targets']:
        selected = template('default', row['key'])
        if fingerprint(selected) not in {row['template_hash'], row.get('after_template_hash')}:
            raise ValueError('A calendar template changed')
        definition = selected['definition']
        options = dict(definition['composer'])
        if row['parent'] is None:
            options.update(row['settings'])
        options['text'] = translations.resolve(definition['caption'], 'en').text
        options = effective_parameters(options)
        font = confined(ROOT/'create_defaults', options['font'], must_exist=True)
        if row['parent'] is None and sha256(font) != row['font_sha256']:
            raise ValueError('The selected font changed')
        geometry = evaluate(font, sha256(font), options['text'], options['font_size'],
                            options['text_offset'], fingerprint(selected['version']), proposals=False)
        if geometry['state'] == 'geometric_failure':
            raise ValueError('Calendar text does not fit the chosen font')
        options['font'] = font
        options['logo'] = generated[row['parent']] if row['parent'] else source
        artifact = folder / row['artifact']
        create_poster(PosterOptions(**options), output_path=artifact, asset_dir=ROOT/'create_defaults')
        _check_image(artifact)
        generated[row['path']] = artifact
        evidence.append(dict(path=row['path'], sha256=sha256(artifact), size=artifact.stat().st_size))
    primary = next(row for row in evidence if row['path'] == group['scope']['path'])
    return dict(artifact='poster.jpg', artifact_hash=primary['sha256'], template_hash=request_['template_hash'],
                publication_authorized=False, validation={ERA: evidence, 'warnings': []})


def verify(request_, report, folder):
    group = request_.get(ERA)
    if not group:
        return
    if fingerprint(request_['template_snapshot']) != request_['template_hash']:
        raise ValueError('The original calendar template changed')
    evidence = report.get(ERA, [])
    if len(evidence) != len(group['targets']):
        raise ValueError('Incomplete calendar preview')
    for row, proof in zip(group['targets'], evidence, strict=True):
        artifact = regular(folder, row['artifact'])
        if (proof['path'] != row['path'] or proof['size'] != artifact.stat().st_size
                or proof['sha256'] != sha256(artifact)
                or fingerprint(template('default', row['key'])) not in {row['template_hash'], row.get('after_template_hash')}):
            raise ValueError('A calendar preview changed')
        if row['parent'] is None and sha256(confined(ROOT/'create_defaults', row['settings']['font'], must_exist=True)) != row['font_sha256']:
            raise ValueError('The selected font changed')


def review_preimages(request_):
    import requests
    from create_defaults.bulk.common import BulkError
    from create_defaults.bulk.remote import GitHubError
    from . import publication_plan

    group = request_[ERA]
    # Save already verified the complete JPEGs against their immutable Git blobs.
    # A tree lookup is enough to confirm those exact preimages at review.
    try:
        with requests.Session() as session:
            client = publication_plan.ReadOnlyGitHub(session=session)
            _, occupied = publication_plan.destinations(client, [row['path'] for row in group['targets']])
    except (GitHubError, BulkError, KeyError, TypeError, ValueError):
        raise Invalid('The current calendar artwork could not be verified. Try again shortly.') from None
    for row in group['targets']:
        if not publication_plan.matches_destination(
                dict(destination=row['path'], previous=row['previous']), occupied):
            raise Invalid('A related calendar poster changed. Create a corrected revision.')
    return request_['guided']['previous']


def member_artwork(item):
    group = item['request'][ERA]
    artifacts = []
    for row, proof in zip(group['targets'], item['report'][ERA], strict=True):
        if row['path'] == group['scope']['path']:
            continue
        file = dict(id=item['id'], revision=item['revision'], destination=row['path'], previous=row['previous'],
                    sha256=proof['sha256'], size=proof['size'], asset=row['artifact'])
        if row['previous'] and row['previous']['sha256'] == proof['sha256']:
            file['change'] = 'unchanged'
        artifacts.append(file)
    return artifacts


def catalog_changes(github, tree, snapshot, members):
    """Persist reviewed shared settings to the actual DIC definitions."""
    import yaml
    from .catalog_retirement import PREFIX

    records, _, _, retired = snapshot
    indexed = {row['output']['remote_paths']['en']: row for row in records
               if row['category'].lower() in CATEGORIES and row['id'] not in retired}
    edits = {}
    by_category = {}
    new_colors = set()
    for member in members:
        group = member['era_settings']
        expected, updates = targets_for(indexed, group['scope'])
        if set(updates) != set(group['updates']) or {row['path'] for row in expected} != set(group['paths']):
            raise Invalid('The calendar group membership changed. Create a corrected revision.')
        if group['scope']['color_changed']:
            color = group['scope']['color']
            color_paths = {path for path, flags in affected(indexed, group['scope']).items() if flags[0]}
            if color in new_colors or any(
                    row['composer']['base_color'].upper() == color
                    and row['output']['remote_paths'].get('en') not in color_paths
                    for row in records if row['id'] not in retired):
                raise Invalid('The new calendar palette color is already used by unrelated artwork.')
            new_colors.add(color)
        for path, update in group['updates'].items():
            record = indexed[path]
            current = fingerprint(record)
            if record['id'] != update['id'] or current not in {update['before'], update['after']}:
                raise Invalid('Calendar settings changed in the live catalog. Create a corrected revision.')
            if current == update['after']:
                continue
            category = record['category'].lower()
            by_category.setdefault(category, {})[record['id']] = update
    for category, changes in by_category.items():
        path = PREFIX + category + '.yml'
        entry = github.path_entry(tree, path)
        if not entry or entry['type'] != 'blob' or not 0 < entry['size'] <= 4 * 1024**2:
            raise Invalid('The live calendar catalog is unavailable.')
        original = github.contents(entry['sha'], entry['size'])
        document = yaml.safe_load(original)
        seen = set()
        for record in document['definitions']:
            update = changes.get(record['id'])
            if update:
                record['composer'].update(update['composer'])
                record['layout'] = update['layout']
                seen.add(record['id'])
        if seen != changes.keys():
            raise Invalid('The calendar definition is no longer directly editable.')
        edits[path] = (entry['sha'], yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return edits
