"""Prepare the DIC artwork definition for an approved Studio addition."""

from copy import deepcopy
import hashlib
import json
from pathlib import PurePosixPath

import yaml

from create_defaults.bulk.common import BulkError, canonical, fingerprint
from create_defaults.bulk.definitions import Definition
from create_defaults.regular_files import regular
from create_people_posters.github_inventory_core import blob_sha

from .catalog_retirement import PREFIX
from .publication_plan import MAX_ARTIFACT_BYTES, collision_key
from .storage import Invalid

INDEX = PREFIX + 'index-v1.json'


def binding(item, logo, *, white=False):
    """Use the approved artwork settings and rendered logo for regeneration."""
    from .artwork import paths

    request = item['request']
    intent = request['guided']
    dependency_id = intent.get('catalog_dependency_id')
    inherited_rating = intent.get('rating_system', {}).get('inherited')
    country_pair = intent.get('category') == 'country' and intent.get('country_pair')
    uses_template_source = (intent.get('logo_kind') in {'text', 'background'} or dependency_id is not None
                            or inherited_rating or intent.get('award_family_source') or (country_pair and white))
    if not uses_template_source and (not logo or not logo.get('sha256')
                          or (logo['previous'] is not None and logo['change'] != 'unchanged')):
        raise Invalid('Save and preview a new revision to include the catalog logo.')
    from create_defaults.bulk.poster_destinations import DIRECTORIES

    category = intent['category']
    destination = PurePosixPath(intent['destination'])
    filename = destination.name
    from .variants import LANGUAGE_PAIRS, pair_category

    language_pair = category in LANGUAGE_PAIRS
    identity = f"{category}.{item['id']}" + ('.white' if white and not language_pair else '')
    record = deepcopy(request['template_snapshot']['definition'])
    catalog_logo = record['composer']['logo']
    if not uses_template_source:
        logo_path = paths(intent['destination'], logo_stem=intent.get('companion_logo_stem'))['logo']
        logo_folder = 'logos_' + DIRECTORIES[category]
        if destination.parent.name == 'white':
            logo_folder += '/white'
        catalog_logo = f'{logo_folder}/{PurePosixPath(logo_path).name}'
    if country_pair and intent['logo_kind'] == 'logo':
        catalog_logo = f"logos_country/{intent['country_logo_stem']}.png"
    record.update(
        id=identity, display_name=request['title'],
        source=dict(kind='authored', path=f'catalog/{category}.yml', line=None, row_sha256=None),
        layout=dict(kind='fixed', measurement=None),
        languages=['en'], applicability={'en': dict(status='applicable', reason='Approved English artwork from Poster Studio')},
        output=dict(directory=destination.parent.as_posix(), filename=filename, remote_paths={'en': intent['destination']}),
        dependencies=[], overrides=[], generator=None,
        color_assignment=dict(id=identity + '.background', origin='independent',
                              parent=None, relationship=None, exception=None),
    )
    if dependency_id:
        catalog_logo = 'defaults-en/' + intent['dependency']['path']
        record['dependencies'] = [dict(poster_id=dependency_id, input='logo')]
    composer = record['composer']
    composer.update(logo=catalog_logo, out_name=PurePosixPath(filename).stem)
    if intent.get('background'):
        composer['base_color'] = intent['background']
    if category == 'based' and 'based_font_size' in intent:
        composer['font_size'] = intent['based_font_size']
    if country_pair:
        composer.update(intent['country_layout'])
        composer['white_wash'] = white or intent['logo_kind'] == 'text'

    if intent.get('logo_color') is not None or intent.get('genre_frame'):
        composer['white_wash'] = False
    text = request['title'].upper() if category == 'genre' else request['caption']
    if intent.get('catalog_caption'):
        record['caption'] = intent['catalog_caption']
    elif intent.get('poster_name_only') or text:
        record['caption'] = dict(mode='shared' if text else 'none', key=None, template_key=None,
                                 text=text, case='upper', direction='auto', fallback=None)
    if intent.get('award_family_source'):
        record['color_assignment'].update(origin='inherited', parent=request['template'],
                                          relationship='award-family')
    if inherited_rating:
        record['color_assignment'].update(origin='inherited', parent=request['template'],
                                          relationship='rating-system')
    if country_pair and white:
        record['color_assignment'].update(origin='inherited', parent=f"country.{item['id']}",
                                          relationship='country-pair')
    if language_pair and white:
        parent = f"{pair_category(category, 'white')}.{item['id']}"
        record['color_assignment'].update(origin='inherited', parent=parent, relationship='language-pair')
    if intent.get('logo_kind') == 'background':
        record['color_assignment'].update(origin='template', parent=request['template'],
                                          relationship='separator-color')
    try:
        Definition.create(record)
    except BulkError as error:
        raise Invalid('The approved settings cannot form a catalog entry.') from error
    return record


def changes(github, tree, snapshot, members, store):
    records, references, _, retired = snapshot
    by_id = {row['id']: row for row in records}
    occupied_colors = {row['composer']['base_color'].upper() for row in records if row['id'] not in retired}
    edits, additions = {}, {}

    def read(path, *, required=False):
        entry = github.path_entry(tree, path)
        if not entry and not required:
            return None, None
        if (not entry or (entry['type'], entry['mode']) != ('blob', '100644')
                or not 0 < entry['size'] <= MAX_ARTIFACT_BYTES):
            raise Invalid(f'Cannot verify {path} in the DIC catalog.')
        return entry['sha'], github.contents(entry['sha'], entry['size'])

    index_blob, index_raw = read(INDEX, required=True)
    index = json.loads(index_raw)
    if index.get('schema_version') != 1 or index['sha256'] != fingerprint({
            key: value for key, value in index.items() if key != 'sha256'}):
        raise Invalid('The DIC catalog index could not be verified.')
    entries = index['posters']
    from .variants import LANGUAGE_PAIRS, WHITE, pair_category, source_path

    accepted = {}
    scoped = [(member, '') for member in members]
    scoped.extend((member[WHITE], 'white/') for member in members if WHITE in member)
    for member, prefix in scoped:
        record = member['catalog_add']
        identity = record['id']
        destination = member['destination']
        present = identity in by_id
        dependencies = [entry['poster_id'] for entry in record['dependencies']]
        index_entry = dict(definition=identity, category=record['category'], dependencies=dependencies)
        for dependency in dependencies:
            parent = by_id.get(dependency)
            if (not parent or dependency in retired or 'defaults-en/' + parent['output']['remote_paths']['en']
                    != record['composer']['logo']):
                raise Invalid('The base poster catalog entry changed. Create a corrected revision.')
        color = record['composer']['base_color'].upper()
        palette_source = record['category'] == 'Separators' and record['composer']['logo'].startswith('@base/')
        if palette_source:
            template = by_id.get(record['color_assignment']['parent'] or '')
            if (not template or template['id'] in retired
                    or template['composer']['logo'] != record['composer']['logo']
                    or template['composer']['base_color'].upper() != color
                    or template['output']['directory'] != record['output']['directory']):
                raise Invalid('The selected separator palette changed. Create a corrected revision.')
        related_rating = False
        rating_palette = False
        rating = member.get('rating_system')
        if rating:
            from .rating_editor import folder, shared_settings

            group = rating['group']
            active_group = [row for row in records if row['category'] == 'ContentRating'
                            and row['id'] not in retired and folder(row['output']['remote_paths'].get('en', '')) == group
                            and row['id'] != identity]
            if rating['new_mode'] and active_group and not present:
                raise Invalid('The rating system already exists. Add a rating to the existing system.')
            if rating.get('palette_reuse'):
                from create_defaults.bulk.rating_systems import country_system
                rating_palette = country_system(group) and any(
                    row['composer']['base_color'].upper() == color for row in active_group)
                if not rating_palette:
                    raise Invalid('The selected country rating palette changed.')
            if rating['inherited']:
                if (record['color_assignment']['parent'] not in {row['id'] for row in active_group}
                        or any(shared_settings(row) != shared_settings(record) for row in active_group)):
                    raise Invalid('The rating system’s shared artwork changed. Create a corrected revision.')
                path = 'create_defaults/' + record['composer']['logo']
                _, source = read(path, required=True)
                if hashlib.sha256(source).hexdigest() != rating['source_hash']:
                    raise Invalid('The shared catalog logo changed. Create a corrected revision.')
                related_rating = True
        related_award = False
        if family := member.get('award_family_new'):
            from .award_family_add import family_code, family_name, first_destination
            from .poster_categories import award_family, AWARD_FAMILY_NAMES
            code = family_code(family_name(family['name']), family['code'])
            if (record['category'] != 'Awards' or code != family['code']
                    or record['display_name'] != family['name']
                    or destination != first_destination(code, family['layout'], family['year'])
                    or record['composer']['logo'] != f'logos_award/{code}.png'
                    or record['color_assignment']['origin'] != 'independent'):
                raise Invalid('The approved award family settings changed.')
            if not present:
                for row in (*records, *accepted.values()):
                    if row['category'] != 'Awards' or row['id'] in retired:
                        continue
                    existing = award_family(row['output']['remote_paths'].get('en'))
                    if not existing:
                        continue
                    label = AWARD_FAMILY_NAMES.get(existing)
                    if label is None and row['color_assignment']['origin'] == 'independent':
                        label = row['display_name']
                    if existing.casefold() == code or (label and label.casefold() == family['name'].casefold()):
                        raise Invalid('This award family already exists. Add a poster to the existing family.')
        if record['category'] == 'Awards' and record['color_assignment']['relationship'] == 'award-family':
            from .award_groups import shared_settings
            from .poster_categories import award_family
            family = award_family(destination)
            siblings = [row for row in records if row['category'] == 'Awards' and row['id'] not in retired
                        and row['id'] != identity and award_family(row['output']['remote_paths'].get('en')) == family]
            parent = record['color_assignment']['parent']
            if parent not in {row['id'] for row in siblings} or any(shared_settings(row) != shared_settings(record) for row in siblings):
                raise Invalid('The award family settings changed. Create a corrected revision.')
            _, source = read('create_defaults/' + record['composer']['logo'], required=True)
            if hashlib.sha256(source).hexdigest() != member['award_source_hash']:
                raise Invalid('The award family logo changed. Create a corrected revision.')
            related_award = True
        related_country = False
        related_language = False
        category = record['category'].lower()
        assignment = record['color_assignment']
        if category == 'country' and assignment['relationship'] == 'country-pair':
            parent = accepted.get(assignment['parent'])
            related_country = bool(parent and parent['category'] == 'Country'
                and parent['output']['remote_paths']['en'] == source_path(destination, 'color')
                and all(parent['composer'][key] == record['composer'][key] for key in
                        ('base_color', 'logo', 'logo_resize', 'logo_offset', 'font', 'font_size', 'text_offset'))
                and record['composer']['white_wash'] and not parent['composer']['white_wash'])
            if not related_country:
                raise Invalid('Both Country posters must share one map, background and layout.')
        if category in LANGUAGE_PAIRS and assignment['relationship'] == 'language-pair':
            parent = accepted.get(assignment['parent'])
            related_language = bool(
                parent and parent['category'].lower() == pair_category(category, 'white')
                and parent['output']['remote_paths']['en'] == source_path(destination, 'white')
                and parent['composer']['base_color'].upper() == color)
            if not related_language:
                raise Invalid('Both language posters must be approved with the same background color.')
        if present:
            if (by_id[identity] != record or identity in retired or entries.get(identity) != index_entry
                    or references.get(collision_key(destination)) != {'catalog definition ' + identity}):
                raise Invalid('The catalog entry differs from the approved addition.')
        else:
            if identity in entries or references.get(collision_key(destination)):
                raise Invalid(f'{destination} is already reserved in the live DIC catalog.')
            if color in occupied_colors and not (palette_source or related_language or related_rating or rating_palette or related_country or related_award):
                raise Invalid(f'Background color {color} is already used. Save a corrected revision with an available color.')
            entries[identity] = index_entry
            occupied_colors.add(color)
            additions.setdefault(record['category'].lower(), []).append(record)

        accepted[identity] = record
        if record['composer']['logo'] == 'transparent.png' or palette_source or dependencies or related_rating or related_country or related_award:
            continue
        logo = member['companions']['logo']
        folder = store.directory(member['id'], member['revision'])
        with regular(folder, prefix + 'logo.png').open('rb') as stream:
            data = stream.read(logo['size'] + 1)
        if (len(data) != logo['size'] or hashlib.sha256(data).hexdigest() != logo['sha256']
                or blob_sha(data) != logo['blob']):
            raise Invalid('The approved catalog logo changed.')
        path = 'create_defaults/' + record['composer']['logo']
        logo_blob, existing = read(path)
        if existing is None and not present:
            if path in edits:
                raise Invalid('More than one approved addition targets this catalog logo.')
            edits[path] = (None, data)
        elif existing != data or logo_blob != logo['blob']:
            raise Invalid('The catalog logo filename is already in use or has changed.')

    for category, rows in additions.items():
        path = PREFIX + category + '.yml'
        previous, raw = read(path, required=True)
        appended = raw.rstrip(b'\n') + b'\n' + yaml.safe_dump(rows, allow_unicode=True, sort_keys=False).encode('utf-8')
        before = yaml.safe_load(raw)
        after = yaml.safe_load(appended)
        if after != dict(before, definitions=before['definitions'] + rows):
            raise Invalid('The prepared catalog differs from the approved addition.')
        edits[path] = (previous, appended)
    if additions:
        index.pop('sha256')
        index['sha256'] = fingerprint(index)
        edits[INDEX] = (index_blob, canonical(index) + b'\n')
    return edits
