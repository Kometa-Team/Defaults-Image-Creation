"""Bind shared Country pair changes to their catalog definitions and map asset."""

from copy import deepcopy
from hashlib import sha256

import yaml

from create_defaults.regular_files import regular
from .adapters import fingerprint, template_matches
from .catalog_retirement import PREFIX
from .storage import Invalid
from .variants import WHITE


def updated_definition(request):
    definition = deepcopy(request['template_snapshot']['definition'])
    intent = request['guided']
    composer = definition['composer']
    composer.update(intent['country_layout'])
    composer['base_color'] = intent['background']
    if intent['logo_kind'] == 'logo':
        composer['logo'] = f"logos_country/{intent['country_logo_stem']}.png"
        composer['white_wash'] = '/white/' in intent['destination']
    return definition


def binding(item):
    primary = item['request']
    entries = []
    for request in (primary, primary[WHITE]):
        before = request['template_snapshot']['definition']
        after = updated_definition(request)
        entries.append(dict(id=before['id'], path=request['guided']['destination'], before=fingerprint(before),
                            after=fingerprint(after), composer={key: after['composer'][key] for key in
                            ('logo', 'base_color', 'logo_resize', 'logo_offset', 'font_size', 'text_offset', 'white_wash')}))
    snapshot = primary['template_snapshot']
    old_logo = snapshot['definition']['composer']['logo']
    new_logo = entries[0]['composer']['logo']
    return dict(entries=entries, old_logo=old_logo, new_logo=new_logo,
                old_hash=snapshot['assets'][old_logo], new_hash=primary['source_hash'],
                color_changed=bool(primary['guided'].get('country_color_changed')))


def matches_updated_template(request, selected):
    if fingerprint(request['template_snapshot']) != request['template_hash']:
        return False
    updated = deepcopy(request)
    snapshot = updated['template_snapshot']
    original_logo = snapshot['definition']['composer']['logo']
    snapshot['definition'] = updated_definition(request)
    snapshot['definition_sha256'] = fingerprint(snapshot['definition'])
    logo = snapshot['definition']['composer']['logo']
    if logo != original_logo:
        from create_defaults.bulk.planner import SHARED_ASSETS
        if original_logo not in SHARED_ASSETS:
            snapshot['assets'].pop(original_logo, None)
    snapshot['assets'][logo] = request['source_hash']
    updated['template_hash'] = fingerprint(snapshot)
    return template_matches(updated, selected)


def changes(github, tree, snapshot, members, store):
    """Persist the approved pair and its one master map before artwork publication."""
    records, _, _, retired = snapshot
    active = [record for record in records if record['id'] not in retired]
    indexed = {record['id']: record for record in active}
    edits, updates = {}, {}
    colors = set()

    def read(path, required=True):
        entry = github.path_entry(tree, path)
        if not entry and not required:
            return None, None
        if (not entry or (entry['type'], entry['mode']) != ('blob', '100644')
                or not 0 < entry['size'] <= 12 * 1024**2):
            raise Invalid('The Country catalog artwork or definition is unavailable.')
        return entry['sha'], github.contents(entry['sha'], entry['size'])

    for member in members:
        change = member['country_settings']
        identities = {entry['id'] for entry in change['entries']}
        paths = {entry['path'] for entry in change['entries']}
        if paths != {member['destination'], member[WHITE]['destination']} or len(identities) != 2:
            raise Invalid('The approved Country pair changed.')
        color = change['entries'][0]['composer']['base_color'].upper()
        if change['color_changed']:
            if color in colors or any(record['id'] not in identities and
                    record['composer']['base_color'].upper() == color for record in active):
                raise Invalid('The new Country background color is already used by other artwork.')
            colors.add(color)
        for entry in change['entries']:
            record = indexed.get(entry['id'])
            if (not record or record['category'] != 'Country'
                    or record['output']['remote_paths'].get('en') != entry['path']
                    or fingerprint(record) not in {entry['before'], entry['after']}):
                raise Invalid('A Country catalog entry changed. Create a corrected revision.')
            adjusted = deepcopy(record)
            adjusted['composer'].update(entry['composer'])
            if fingerprint(adjusted) != entry['after']:
                raise Invalid('The approved Country catalog settings changed.')
            if fingerprint(record) != entry['after']:
                updates[entry['id']] = entry['composer']

        old_logo, new_logo = change['old_logo'], change['new_logo']
        if old_logo == new_logo and change['old_hash'] == change['new_hash']:
            _, existing = read('create_defaults/' + old_logo)
            if sha256(existing).hexdigest() != change['old_hash']:
                raise Invalid('The Country map changed. Create a corrected revision.')
            continue
        if any(record['id'] not in identities and record['composer']['logo'] == new_logo for record in active):
            raise Invalid('The revised map is shared by another poster; create a corrected revision.')
        path = 'create_defaults/' + new_logo
        blob, existing = read(path, required=old_logo == new_logo)
        current_hash = sha256(existing).hexdigest() if existing is not None else None
        if current_hash == change['new_hash']:
            continue
        if (old_logo == new_logo and current_hash != change['old_hash']) or (old_logo != new_logo and existing is not None):
            raise Invalid('The Country map filename changed or is already in use.')
        if old_logo != new_logo:
            _, original = read('create_defaults/' + old_logo)
            if sha256(original).hexdigest() != change['old_hash']:
                raise Invalid('The original shared map changed. Create a corrected revision.')
        raw = regular(store.directory(member['id'], member['revision']), 'source').read_bytes()
        if sha256(raw).hexdigest() != change['new_hash'] or path in edits:
            raise Invalid('The approved map source changed or conflicts with another addition.')
        edits[path] = (blob, raw)
    if updates:
        path = PREFIX + 'country.yml'
        blob, original = read(path)
        document = yaml.safe_load(original)
        seen = set()
        for record in document['definitions']:
            if record['id'] in updates:
                record['composer'].update(updates[record['id']])
                seen.add(record['id'])
        if seen != updates.keys():
            raise Invalid('The Country definitions are no longer directly editable.')
        edits[path] = (blob, yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))
    return edits
