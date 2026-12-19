"""Publish reviewed Aspect background changes with the artwork."""

from copy import deepcopy

import yaml

from .adapters import fingerprint, template_matches
from .catalog_retirement import PREFIX
from .storage import Invalid


def updated_definition(definition, color):
    updated = deepcopy(definition)
    updated['composer']['base_color'] = color
    return updated


def binding(request):
    definition = request['template_snapshot']['definition']
    color = request['guided']['background']
    updated = updated_definition(definition, color)
    return dict(id=definition['id'], color=color, before=fingerprint(definition),
                after=fingerprint(updated))


def matches_updated_template(request, selected):
    if fingerprint(request['template_snapshot']) != request['template_hash']:
        return False
    updated = deepcopy(request)
    snapshot = updated['template_snapshot']
    snapshot['definition'] = updated_definition(snapshot['definition'], binding(request)['color'])
    snapshot['definition_sha256'] = fingerprint(snapshot['definition'])
    updated['template_hash'] = fingerprint(snapshot)
    return template_matches(updated, selected)


def changes(github, tree, snapshot, members):
    records, _, _, retired = snapshot
    active = [record for record in records if record['id'] not in retired]
    indexed = {record['id']: record for record in active}
    updates = {}
    colors = set()
    for member in members:
        change = member['aspect_color']
        identity, color = change['id'], change['color']
        record = indexed.get(identity)
        if (not record or record['category'].lower() != 'aspect'
                or record['output']['remote_paths'].get('en') != member['destination']
                or fingerprint(record) not in {change['before'], change['after']}
                or fingerprint(updated_definition(record, color)) != change['after']):
            raise Invalid('The Aspect catalog entry changed. Create a corrected revision.')
        if color in colors or any(row['id'] != identity and row['composer']['base_color'].upper() == color
                                  for row in active):
            raise Invalid('The new Aspect background color is already used by other artwork.')
        colors.add(color)
        if fingerprint(record) != change['after']:
            updates[identity] = color
    if not updates:
        return {}
    path = PREFIX + 'aspect.yml'
    entry = github.path_entry(tree, path)
    if not entry or (entry['type'], entry['mode']) != ('blob', '100644') or not 0 < entry['size'] <= 4 * 1024**2:
        raise Invalid('The live Aspect catalog is unavailable.')
    original = github.contents(entry['sha'], entry['size'])
    document = yaml.safe_load(original)
    seen = set()
    for record in document['definitions']:
        if record['id'] in updates:
            record['composer']['base_color'] = updates[record['id']]
            seen.add(record['id'])
    if seen != updates.keys():
        raise Invalid('The Aspect definition is no longer directly editable.')
    return {path: (entry['sha'], yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode('utf-8'))}
