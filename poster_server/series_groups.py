"""Shared award-series and chart-provider recipes, preview and publication."""

from copy import deepcopy
from functools import lru_cache
from hashlib import sha256 as hash_bytes
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import json
import os
import re
import yaml

from create_defaults.bulk.common import canonical, fingerprint, sha256
from create_defaults.bulk.definitions import Definition
from create_defaults.regular_files import regular
from . import poster_categories
from .adapters import ROOT, template
from .publication_plan import collision_key
from .storage import Invalid
from .variants import WHITE


@lru_cache(maxsize=1)
def chart_families():
    families = {}
    for row in poster_categories.catalog('chart')[0].values():
        data = row.data
        path = data['output']['remote_paths']['en']
        stem = PurePosixPath(data['composer']['logo']).stem
        families.setdefault(stem.casefold(), {})[path] = data
    return families


def chart_family(path):
    for family, records in chart_families().items():
        if path in records:
            return family
    return None


def chart_name(family, records=None):
    records = records or chart_families().get(family, {})
    for row in records.values():
        if row['source'].get('kind') == 'authored' and row['color_assignment']['origin'] == 'independent':
            return row['display_name']
    names = {'css': 'Common Sense', 'simkl': 'SIMKL', 'hulu': 'Hulu', 'itunes': 'iTunes',
             'star_plus': 'Star+', 'vudu': 'Vudu', 'mojo': 'Box Office Mojo'}
    return names.get(family, PurePosixPath(next(iter(records.values()))['composer']['logo']).stem
                     if records else family.title())


def family_records(category, family):
    if category == 'chart':
        return chart_families().get(family, {})
    from .award_groups import installed
    return installed(family)


def branch_for(path):
    return 'white' if path.startswith('chart/white/') else 'color'


def source_settings(category, records):
    logos = {}
    colors = set()
    for path, record in records.items():
        branch = branch_for(path)
        composer = record['composer']
        logo = composer['logo']
        if branch in logos and logos[branch] != logo:
            raise Invalid('The family uses inconsistent shared logo files.')
        logos[branch] = logo
        colors.add(composer['base_color'].upper())
    if len(colors) != 1 or (category == 'chart' and set(logos) != {'color', 'white'}):
        raise Invalid('The family needs a single shared background and both catalog logo variants.')
    if category == 'chart':
        color_names = {PurePosixPath(path).name for path in records if branch_for(path) == 'color'}
        white_names = {PurePosixPath(path).name for path in records if branch_for(path) == 'white'}
        if color_names != white_names:
            raise Invalid('The chart family has incomplete Color and White artwork.')
    return next(iter(colors)), logos


def new_record(selected, destination, caption, color, logo, identity, parent, title):
    record = deepcopy(selected['definition'])
    category = record['category']
    filename = PurePosixPath(destination)
    record.update(id=identity, display_name=title,
                  source=dict(kind='authored', path=f'catalog/{category.lower()}.yml', line=None, row_sha256=None),
                  layout=dict(kind='fixed', measurement=None), languages=['en'],
                  applicability={'en': dict(status='applicable', reason='Approved English artwork from Poster Studio')},
                  output=dict(directory=filename.parent.as_posix(), filename=filename.name, remote_paths={'en': destination}),
                  dependencies=[], overrides=[], generator=None, caption=caption,
                  color_assignment=dict(id=identity + '.background', origin='inherited' if parent else 'independent',
                                        parent=parent, relationship='award-family' if parent and category == 'Awards'
                                        else 'chart-family' if parent else None, exception=None))
    record['composer'].update(logo=logo, base_color=color, out_name=filename.stem)
    if category == 'Chart':
        record['composer']['white_wash'] = False
    return Definition.create(record).data


def validate_text(group):
    from .caption_policy import bundled_translations, validate_caption
    translations = bundled_translations()
    seen = set()
    for row in group['targets']:
        spec = row['record']['caption']
        key = fingerprint(spec)
        if key not in seen:
            seen.add(key)
            validate_caption(dict(kind='default', caption='', template_snapshot={'definition': row['record']},
                                  guided={'category': group['scope']['category'], 'action': 'replace'}),
                             translations=translations)


def selected_templates(group):
    cache = {}
    for row in group['targets']:
        key = row['key']
        if key not in cache:
            cache[key] = template('default', key)
    return cache


def render(request_, source, folder, *, full=False):
    from create_defaults.create_poster import PosterOptions, create_poster
    from create_defaults.bulk.planner import effective_parameters
    from create_defaults.bulk.translations import Translations
    from create_defaults.bulk.typography import evaluate
    from create_defaults.bulk.workers import _check_image
    from .era_groups import matches_calendar_template, preview_rows
    from .artwork import render_companions

    group = request_['era_group']
    cache = selected_templates(group)
    translations = Translations({'en': ROOT/'create_defaults/fixtures/english/en.yml'})
    white = request_.get(WHITE)
    sources = {'color': source}
    if white:
        sources['white'] = regular(folder, 'white/source')
        if sha256(sources['white']) != white['source_hash']:
            raise ValueError('The White logo changed')
    evidence = []
    with TemporaryDirectory(prefix='family-render-', dir=folder) as temporary:
        working = Path(temporary)
        for row in preview_rows(group, full=full):
            selected = cache[row['key']]
            if not matches_calendar_template(selected, row):
                raise ValueError('A family template changed')
            definition = row['record']
            options = dict(definition['composer'])
            options['text'] = translations.resolve(definition['caption'], 'en').text
            options = effective_parameters(options)
            from create_defaults.bulk.common import confined
            font = confined(ROOT/'create_defaults', options['font'], must_exist=True)
            if sha256(font) != row['font_sha256']:
                raise ValueError('The selected font changed')
            if evaluate(font, row['font_sha256'], options['text'], options['font_size'], options['text_offset'],
                        fingerprint(selected['version']), proposals=False)['state'] == 'geometric_failure':
                raise ValueError('The family caption does not fit its layout')
            options['font'] = font
            if group['scope']['category'] == 'separators':
                background = confined(ROOT/'create_defaults', options['logo'], must_exist=True)
                if sha256(background) != selected['assets'][options['logo']]:
                    raise ValueError('A separator background changed')
                options['logo'] = background
            else:
                options['logo'] = sources[branch_for(row['path'])]
            artifact = working / row['artifact']
            artifact.parent.mkdir(parents=True, exist_ok=True)
            create_poster(PosterOptions(**options), output_path=artifact, asset_dir=ROOT/'create_defaults')
            _check_image(artifact)
            evidence.append(dict(path=row['path'], sha256=sha256(artifact), size=artifact.stat().st_size))
        for row in preview_rows(group, full=full):
            target = folder / row['artifact']
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(working / row['artifact'], target)
    validation = dict(era_group=evidence, warnings=[],
                      companions=render_companions(request_['guided'], source, folder))
    if white:
        validation[WHITE] = dict(artifact='poster.jpg', artifact_hash=sha256(folder/'white/poster.jpg'),
                                 template_hash=white['template_hash'], publication_authorized=False,
                                 validation=dict(companions=render_companions(white['guided'], sources['white'], folder/'white'),
                                                 warnings=[]))
    return dict(artifact='poster.jpg', artifact_hash=sha256(folder/'poster.jpg'),
                template_hash=request_['template_hash'], publication_authorized=False, validation=validation)


def binding(item):
    group = item['request']['era_group']
    result = dict(scope=group['scope'], records=[row['record'] for row in group['targets']],
                  updates=group['updates'], paths=[row['path'] for row in group['targets']])
    if group['scope']['category'] == 'separators':
        result.update(definition=group['definition'], basis_id=group['basis_id'], basis_hash=group['basis_hash'])
    return result


def catalog_changes(github, tree, snapshot, members, store):
    """Verify the entire family recipe, then prepare its catalog and logo edits."""
    from .catalog_retirement import PREFIX
    from .catalog_addition import INDEX
    from .publication_plan import MAX_ARTIFACT_BYTES

    records, references, _, retired = snapshot
    by_id = {row['id']: row for row in records}
    edits = {}

    def read(path, required=True):
        entry = github.path_entry(tree, path)
        if not entry and not required:
            return None, None
        if (not entry or (entry['type'], entry['mode']) != ('blob', '100644')
                or not 0 < entry['size'] <= MAX_ARTIFACT_BYTES):
            raise Invalid(f'Cannot verify {path} in the catalog.')
        return entry['sha'], github.contents(entry['sha'], entry['size'])

    # Series members are deliberately planned in disjoint, single-member parts.
    member, = members
    adding = 'series_add' in member
    recipe = member['series_add'] if adding else member['chart_settings']
    scope = recipe['scope']
    category, family = scope['category'], scope['group']
    expected = {row['output']['remote_paths']['en']: row for row in recipe['records']}
    if set(expected) != set(recipe['paths']):
        raise Invalid('Family artwork destinations changed.')
    def in_family(record):
        if record['category'].lower() != category:
            return False
        path = record['output']['remote_paths'].get('en')
        if not path:
            return False
        return (poster_categories.award_family(path) == family if category == 'awards'
                else PurePosixPath(record['composer']['logo']).stem.casefold() == family)
    active = {row['output']['remote_paths']['en']: row for row in records if row['id'] not in retired and in_family(row)}
    if any(row['id'] not in retired and not in_family(row) and
           row['composer']['base_color'].upper() == scope['color'] for row in records):
        # Existing unchanged colors may have historical duplicates.
        if scope['color_changed'] or scope['new']:
            raise Invalid('The new family background is used by unrelated artwork.')
    path = PREFIX + category + '.yml'
    catalog_blob, catalog_raw = read(path)
    document = yaml.safe_load(catalog_raw)
    if adding:
        present = [row for row in expected.values() if row['id'] in by_id]
        if present and len(present) != len(expected):
            raise Invalid('Only some of the approved family entries are present in the live catalog.')
        if not present:
            if scope['new']:
                names = set()
                for row in records:
                    if row['category'].lower() != category or row['id'] in retired:
                        continue
                    other_path = row['output']['remote_paths'].get('en')
                    if not other_path:
                        continue
                    other = (poster_categories.award_family(other_path) if category == 'awards'
                             else PurePosixPath(row['composer']['logo']).stem.casefold())
                    if category == 'awards' and other in poster_categories.AWARD_FAMILY_NAMES:
                        names.add(poster_categories.AWARD_FAMILY_NAMES[other].casefold())
                    if row['source'].get('kind') == 'authored' and row['color_assignment']['origin'] == 'independent':
                        names.add(row['display_name'].casefold())
                if active or scope['name'].casefold() in names:
                    raise Invalid('The award or chart family already exists. Reopen the family.')
            if not scope['new']:
                color, logos = source_settings(category, active)
                if color != scope['color'] or logos != {branch: row['path'] for branch, row in scope['logos'].items()}:
                    raise Invalid('The shared family settings changed. Create a corrected revision.')
            if any(references.get(collision_key(destination)) for destination in expected):
                raise Invalid('A family destination is already reserved in the catalog.')
        index_blob, index_raw = read(INDEX)
        index = json.loads(index_raw)
        if index.get('schema_version') != 1 or index['sha256'] != fingerprint({key: value for key, value in index.items() if key != 'sha256'}):
            raise Invalid('The DIC catalog index could not be verified.')
        entries = index['posters']
        for row in expected.values():
            identity = row['id']
            bound = dict(definition=identity, category=row['category'], dependencies=[])
            if present:
                if by_id[identity] != row or entries.get(identity) != bound or identity in retired:
                    raise Invalid('An approved family catalog entry changed.')
            else:
                if identity in entries:
                    raise Invalid('An approved family catalog identity is already in use.')
                entries[identity] = bound
        if not present:
            appended = catalog_raw.rstrip(b'\n') + b'\n' + yaml.safe_dump(list(expected.values()), allow_unicode=True, sort_keys=False).encode('utf-8')
            if yaml.safe_load(appended) != dict(document, definitions=document['definitions'] + list(expected.values())):
                raise Invalid('The prepared family catalog differs from the approved entries.')
            edits[path] = (catalog_blob, appended)
            index.pop('sha256')
            index['sha256'] = fingerprint(index)
            edits[INDEX] = (index_blob, canonical(index) + b'\n')
    else:
        if set(active) != set(expected):
            raise Invalid('The chart family membership changed. Create a corrected revision.')
        changes = {}
        for destination, row in active.items():
            bound = recipe['updates'][destination]
            if fingerprint(row) not in {bound['before'], bound['after']} or fingerprint(expected[destination]) != bound['after']:
                raise Invalid('The chart family template changed. Create a corrected revision.')
            if fingerprint(row) != bound['after']:
                changes[destination] = expected[destination]['composer']['base_color']
        if changes:
            seen = set()
            for row in document['definitions']:
                destination = row['output']['remote_paths'].get('en')
                if destination in changes:
                    row['composer']['base_color'] = changes[destination]
                    seen.add(destination)
            if seen != changes.keys():
                raise Invalid('The chart family definitions are no longer directly editable.')
            edits[path] = (catalog_blob, yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    for branch, logo in scope['logos'].items():
        path = 'create_defaults/' + logo['path']
        previous, raw = read(path, required=logo['before'] is not None)
        digest = hash_bytes(raw).hexdigest() if raw is not None else None
        if digest not in {logo['before'], logo['after']}:
            raise Invalid('The shared family logo changed. Create a corrected revision.')
        if digest != logo['after']:
            source = 'white/source' if branch == 'white' else 'source'
            data = regular(store.directory(member['id'], member['revision']), source).read_bytes()
            if hash_bytes(data).hexdigest() != logo['after']:
                raise Invalid('The approved family logo changed.')
            edits[path] = (previous, data)
    return edits
