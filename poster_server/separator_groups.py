"""Caption-only separator families with every catalog background variant."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import json
import re

from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import FileStorage
import yaml

from create_defaults.bulk.common import canonical, confined, fingerprint
from create_defaults.bulk.definitions import Definition, merge
from create_defaults.bulk.generators import separator_variants
from create_defaults.bulk.typography import evaluate
from . import category_add, guided
from .adapters import ROOT, template
from .artwork import identity as artwork_identity
from .caption_policy import bundled_translations, normalized_text
from .era_groups import capture_preimages
from .publication_plan import collision_key
from .storage import Invalid


CATEGORY = 'separators'


@lru_cache(maxsize=1)
def parents():
    return {row['generator']['parameters']['filename']: Definition.create(row).data
            for row in guided.catalog_records() if row['category'] == 'Separators'
            and row['generator'] and row['generator']['name'] == 'separator-variants'}


def caption_text(record):
    return bundled_translations().resolve(record['caption'], 'en').text


def words(record):
    return normalized_text(caption_text(record)).removesuffix(' COLLECTIONS').strip()


def children(parent):
    return {row.data['output']['remote_paths']['en']: row.data
            for row in separator_variants(Definition.create(parent), parent['generator']['parameters'])}


def changed_parent(parent, spec, text, chosen, *, filename=None):
    result = deepcopy(parent)
    if filename:
        identity = 'separators.series.studio-' + sha256(filename.casefold().encode()).hexdigest()[:24]
        original_path = PurePosixPath(result['output']['remote_paths']['en'])
        path = str(original_path.with_name(filename))
        result.update(id=identity, display_name=PurePosixPath(filename).stem,
                      source=dict(kind='authored', path='catalog/separators.yml', line=None, row_sha256=None),
                      languages=['en'], applicability={'en': dict(status='applicable', reason='Approved English artwork from Poster Studio')},
                      output=dict(directory=original_path.parent.as_posix(), filename=filename, remote_paths={'en': path}))
        result['composer']['out_name'] = PurePosixPath(filename).stem
        result['generator']['parameters']['filename'] = filename
        result['color_assignment']['id'] = identity + '.background'
    result['caption'] = spec
    result['layout'] = dict(kind='fixed', measurement=None)
    for variant in result['generator']['parameters']['variants']:
        variant['evidence_sha256'] = None
    composer = result['composer']
    font = confined(ROOT/'create_defaults', composer['font'], must_exist=True)
    fit = evaluate(font, chosen['assets'][composer['font']], text, composer['font_size'],
                   composer['text_offset'], fingerprint(chosen['version']))
    if fit['state'] == 'geometric_failure':
        raise Invalid('The separator caption is too long for the catalog typography.')
    if fit['proposal']:
        composer['font_size'] = fit['proposal']['font_size']
    return Definition.create(result).data


def editor(store, action, previous, prior_item):
    families = parents()
    if not families:
        raise Invalid('The separator color layouts are unavailable.')
    modifying = action == 'replace'
    saved = prior_item['request'] if prior_item else {}
    intent = saved.get('guided', {})
    path = intent.get('destination') if modifying and intent else request.args.get('base')
    key = request.args.get('poster')
    if key:
        path = guided.catalog_targets(CATEGORY).get(key, (None, None))[1]
        if not path:
            abort(404)
    if modifying and not path:
        samples = [dict(label=caption_text(parent), path=parent['output']['remote_paths']['en'],
                        key=next(iter(children(parent).values()))['id'])
                   for parent in families.values()]
        return render_template('separator_families.html', families=sorted(samples, key=lambda item: item['label']))
    filename = PurePosixPath(path).name if path else 'collectionless.jpg'
    if filename not in families:
        abort(404)
    basis = families[filename]
    old_rows = children(basis)
    original = path if path in old_rows else next(iter(old_rows))
    selected = template('default', old_rows[original]['id'])
    current_words = intent.get('separator_caption') or (words(basis) if modifying else '')
    if request.method in {'GET', 'HEAD'}:
        return render_template('separator_editor.html', modifying=modifying, caption=current_words,
                               sample=original, sample_key=selected['key'], count=len(old_rows), previous=previous,
                               revision=prior_item['revision'] if prior_item else None)
    if (set(request.form) - {'csrf', 'expected_revision', 'caption'} or request.files
            or any(len(request.form.getlist(field)) != 1 for field in request.form)):
        raise Invalid('Enter only the separator caption.')
    revision = request.form.get('expected_revision', type=int)
    if prior_item and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    entered = normalized_text(request.form.get('caption', '')).removesuffix(' COLLECTIONS').strip()
    if not entered:
        raise Invalid('Enter the words that appear before COLLECTIONS.')
    rendered, settings = category_add.caption_for(CATEGORY, selected['key'], entered)
    spec = settings.get('catalog_caption') or dict(mode='shared', text=rendered, key=None,
                                                   template_key=None, case='upper', direction='auto', fallback=None)
    if modifying and rendered == caption_text(basis):
        raise Invalid('Enter a different separator caption.')
    if not modifying:
        stem = re.sub(r'[^\w]+', '_', entered.casefold()).strip('_')
        if not stem or len(stem) > 120:
            raise Invalid('Enter a caption that can form a separator filename.')
        filename = stem + '.jpg'
        if any(collision_key(filename) == collision_key(existing) for existing in families):
            raise Invalid('A separator with this name already exists. Open it using Modify.')
    after = changed_parent(basis, spec, rendered, selected, filename=None if modifying else filename)
    new_rows = children(after)
    primary = str(PurePosixPath(original).with_name(filename))
    samples = [primary, next(path for path in reversed(new_rows) if path != primary)]
    old_by_color = {PurePosixPath(path).parent.name: record for path, record in old_rows.items()}
    targets, updates = [], {}
    for index, (destination, record) in enumerate(new_rows.items()):
        old = old_by_color[PurePosixPath(destination).parent.name]
        chosen = template('default', old['id'])
        after_hash = None
        if modifying:
            snapshot = deepcopy(chosen)
            snapshot.update(definition=record, definition_sha256=fingerprint(record))
            after_hash = fingerprint(snapshot)
            updates[destination] = dict(before=fingerprint(old), after=fingerprint(record))
        composer = record['composer']
        targets.append(dict(path=destination, key=old['id'], parent=None, record=record,
                            settings=dict(base_color=composer['base_color'], font=composer['font'], font_size=composer['font_size']),
                            original_color=old['composer']['base_color'], template_hash=fingerprint(chosen),
                            after_template_hash=after_hash, font_sha256=chosen['assets'][composer['font']],
                            artifact='poster.jpg' if destination == primary else f'era/{index}.jpg'))
    observed = capture_preimages(targets, samples)
    if not modifying and any(observed.values()):
        raise Invalid('One or more of these separator filenames already exist.')
    if modifying and not observed[primary]:
        raise Invalid('The selected separator artwork is no longer published.')
    for row in targets:
        row['previous'] = observed[row['path']]
    group = dict(kind='separator' if modifying else 'series_add',
                 scope=dict(category=CATEGORY, group=filename, name=entered, path=primary,
                            new=not modifying, shared=True, color_changed=False, logo_changed=False),
                 definition=after, basis_id=basis['id'], basis_hash=fingerprint(basis),
                 targets=targets, updates=updates, preview_paths=samples)
    source = confined(ROOT/'create_defaults', selected['definition']['composer']['logo'], must_exist=True)
    details = dict(action=action, category=CATEGORY, destination=primary, previous=observed[primary],
                   proposed=not modifying, background=new_rows[primary]['composer']['base_color'],
                   logo_kind='background', catalog_editor=True, logo_source='catalog', companions={},
                   reuse_companions=True, artwork_identity=artwork_identity(), series_group=True,
                   shared_family_source=True, separator_caption=entered, filename_action='keep' if modifying else None)
    meta = dict(kind='default', template=selected['key'], title=entered, caption=rendered)
    identity = store.create(g.user, meta, FileStorage(BytesIO(source.read_bytes()), filename='background.png'),
                            previous, guided=details, expected_revision=revision, era_group=group)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)


def catalog_changes(github, tree, snapshot, members):
    from .catalog_retirement import PREFIX
    from .catalog_addition import INDEX
    from .publication_plan import MAX_ARTIFACT_BYTES

    member, = members
    adding = 'series_add' in member
    recipe = member['series_add'] if adding else member['separator_settings']
    approved = Definition.create(recipe['definition']).data
    expected = children(approved)
    if (set(expected) != set(recipe['paths'])
            or expected != {row['output']['remote_paths']['en']: row for row in recipe['records']}):
        raise Invalid('The approved separator color family changed.')
    records, references, _, retired = snapshot
    if any(row['id'] in retired for row in expected.values()):
        raise Invalid('A separator color variant has been retired.')

    def read(path):
        entry = github.path_entry(tree, path)
        if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= MAX_ARTIFACT_BYTES:
            raise Invalid(f'Cannot verify {path} in the catalog.')
        return entry['sha'], github.contents(entry['sha'], entry['size'])

    path = PREFIX + 'separators.yml'
    blob, raw = read(path)
    document = yaml.safe_load(raw)
    _, profiles_raw = read(PREFIX + 'profiles.yml')
    profiles = yaml.safe_load(profiles_raw)['profiles']
    current = {row['id']: Definition.create(merge(profiles[row['extends']] if 'extends' in row else {},
                                                 {key: value for key, value in row.items() if key != 'extends'})).data
               for row in document['definitions']}
    basis = current.get(recipe['basis_id'])
    if not basis or fingerprint(basis) not in {recipe['basis_hash'], fingerprint(approved)}:
        raise Invalid('The separator catalog layout changed. Create a corrected revision.')
    existing = current.get(approved['id'])
    edits = {}
    if adding:
        if existing and existing != approved:
            raise Invalid('The separator family already exists with different settings.')
        if not existing:
            if any(references.get(collision_key(destination)) for destination in expected):
                raise Invalid('A separator filename is already reserved.')
            document['definitions'].append(approved)
            edits[path] = (blob, raw.rstrip(b'\n') + b'\n' + yaml.safe_dump([approved], allow_unicode=True, sort_keys=False).encode('utf-8'))
        index_blob, index_raw = read(INDEX)
        index = json.loads(index_raw)
        if index.get('schema_version') != 1 or index['sha256'] != fingerprint({key: value for key, value in index.items() if key != 'sha256'}):
            raise Invalid('The DIC catalog index could not be verified.')
        entries = index['posters']
        for identity in (approved['id'], *(row['id'] for row in expected.values())):
            bound = dict(definition=approved['id'], category='Separators', dependencies=[])
            if existing:
                if entries.get(identity) != bound:
                    raise Invalid('A separator catalog index entry changed.')
            else:
                if identity in entries:
                    raise Invalid('A separator catalog identity is already in use.')
                entries[identity] = bound
        if not existing:
            index.pop('sha256')
            index['sha256'] = fingerprint(index)
            edits[INDEX] = (index_blob, canonical(index) + b'\n')
    elif existing != approved:
        current_rows = {row['output']['remote_paths']['en']: row for row in records
                        if row['id'] in {child['id'] for child in expected.values()}}
        if set(current_rows) != set(expected) or any(
                fingerprint(row) != recipe['updates'][destination]['before']
                or fingerprint(expected[destination]) != recipe['updates'][destination]['after']
                for destination, row in current_rows.items()):
            raise Invalid('The separator color family changed. Create a corrected revision.')
        document['definitions'] = [approved if row['id'] == approved['id'] else row for row in document['definitions']]
        edits[path] = (blob, yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return edits
