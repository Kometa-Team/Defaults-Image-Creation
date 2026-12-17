"""Prepare exact catalog edits for a filename-only artwork rename."""

from copy import deepcopy
import json
from pathlib import PurePosixPath

import yaml

from .adapters import fingerprint
from .catalog_retirement import PREFIX, artwork_references, eligible, installed_records
from .guided import CatalogMetadataLoader, NAME_ONLY_CATEGORIES
from .publication_plan import collision_key
from .storage import Invalid


def updated_record(record, destination):
    updated = deepcopy(record)
    filename = PurePosixPath(destination).name
    name = PurePosixPath(filename).stem
    updated['display_name'] = name
    updated['output'].update(filename=filename, remote_paths={'en': destination})
    updated['composer']['out_name'] = name
    logo = record['composer']['logo']
    if logo and logo.startswith(f"logos_{record['category'].lower()}/"):
        updated['composer']['logo'] = str(PurePosixPath(logo).with_name(name + '.png'))
    return updated


def plan(source, destination, records=None, references=None):
    if source.split('/', 1)[0] not in NAME_ONLY_CATEGORIES:
        raise Invalid('This category does not support filename-only renames.')
    if records is None:
        records, references = installed_records(), artwork_references()
    binding = eligible(source, records, references)
    if binding is None:
        raise Invalid('This poster has shared or generated catalog references that require a catalog edit.')
    if references.get(collision_key(destination)):
        raise Invalid(f'{destination} already has a catalog mapping. Choose a different name.')
    record = next(row for row in records if row['id'] == binding['id'])
    updated = updated_record(record, destination)
    return dict(binding, renamed_fingerprint=fingerprint(updated))


def edit_text(text, edits):
    """Replace only the approved scalar values, preserving surrounding YAML."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)

    def fields(node):
        return {key.value: value for key, value in node.value}

    pending = dict(edits)
    replacements = []
    for node in fields(root)['definitions'].value:
        item = fields(node)
        updated = pending.pop(item['id'].value, None)
        if updated is None:
            continue
        output = fields(item['output'])
        composer = fields(item['composer'])
        nodes = [(item['display_name'], updated['display_name']),
                 (output['filename'], updated['output']['filename']),
                 (fields(output['remote_paths'])['en'], updated['output']['remote_paths']['en']),
                 (composer['out_name'], updated['composer']['out_name'])]
        if 'logo' in composer and composer['logo'].value != updated['composer']['logo']:
            nodes.append((composer['logo'], updated['composer']['logo']))
        for field, value in nodes:
            replacements.append((field.start_mark.index, field.end_mark.index,
                                 json.dumps(value, ensure_ascii=False)))
    if pending:
        raise Invalid('The approved catalog definition is unavailable.')
    for start, end, value in sorted(replacements, reverse=True):
        text = text[:start] + value + text[end:]
    return text.encode('utf-8')


def changes(github, tree, snapshot, members):
    records, references, _, retired = snapshot
    by_id = {row['id']: row for row in records}
    edits, updates = {}, {}

    def asset(path):
        entry = github.path_entry(tree, path)
        if entry is None:
            return None
        if (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 12 * 1024**2:
            raise Invalid('The catalog file or logo could not be verified.')
        return entry

    for member in members:
        rename = member['rename']
        binding = rename['catalog']
        identity = binding['id']
        row = by_id.get(identity)
        if not row or identity in retired:
            raise Invalid('The catalog definition changed. Review the rename again.')
        present = fingerprint(row) == binding['renamed_fingerprint']
        if present:
            if (references.get(collision_key(rename['original']['path']))
                    or references.get(collision_key(member['destination'])) != {'catalog definition ' + identity}):
                raise Invalid('The renamed catalog references changed. Review the rename again.')
            updated = row
            old_logo = rename['catalog_logo']
        else:
            if plan(rename['original']['path'], member['destination'], records, references) != binding:
                raise Invalid('The catalog definition changed. Review the rename again.')
            updated = updated_record(row, member['destination'])
            old_logo = row['composer']['logo']
            updates.setdefault(row['category'].lower(), {})[identity] = updated

        removing = [part['source'] for part in rename['companions'].values() if part['blob'] and not part['shared']]
        if any(references.get(collision_key(source)) for source in removing):
            raise Invalid('Another catalog entry uses this published logo or overlay.')
        if removing and old_logo and old_logo.startswith(f"logos_{row['category'].lower()}/"):
            if any(other['id'] != identity and other['id'] not in retired and other['composer']['logo'] == old_logo
                   for other in records):
                raise Invalid('Another catalog entry now shares this logo. Review the rename again.')

        new_logo = updated['composer']['logo']
        if old_logo != new_logo:
            original = asset('create_defaults/' + old_logo)
            destination = 'create_defaults/' + new_logo
            current = asset(destination)
            if original is None or (current and current['sha'] != original['sha']) or (present and current is None):
                raise Invalid('The renamed catalog logo conflicts with an existing file or has changed.')
            if current is None:
                data = github.contents(original['sha'], original['size'])
                previous = edits.setdefault(destination, (None, data))
                if previous != (None, data):
                    raise Invalid('More than one catalog logo targets the new filename.')

    for category, updated in updates.items():
        path = PREFIX + category + '.yml'
        entry = asset(path)
        text = github.contents(entry['sha'], entry['size']).decode('utf-8')
        data = edit_text(text, updated)
        parsed = yaml.load(data, Loader=CatalogMetadataLoader)
        for raw in parsed['definitions']:
            approved = updated.get(raw['id'])
            if approved and (raw['output'] != approved['output']
                             or raw['display_name'] != approved['display_name']
                             or any(value != approved['composer'][key] for key, value in raw['composer'].items())):
                raise Invalid('The prepared catalog edit differs from the approved rename.')
        edits[path] = (entry['sha'], data)
    return edits
