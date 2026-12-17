"""Bind narrowly scoped retirements against the current catalog."""

import json
from functools import lru_cache

import yaml

from create_defaults.bulk.common import BulkError
from create_defaults.bulk.definitions import merge
from create_defaults.bulk.poster_destinations import category_for
from create_defaults.bulk.retirement import parse_retirements, read_retirements

from .adapters import fingerprint
from .guided import artwork_references, catalog_records, expanded_records, references_for
from .publication_plan import collision_key
from .storage import Invalid

REPOSITORY = 'Kometa-Team/Defaults-Image-Creation'
BRANCH = 'main'
PREFIX = 'create_defaults/bulk/catalog/'
LEDGER = 'create_defaults/bulk/retired-posters.json'


def dependent_ids(records, retired=()):
    return {dependency['poster_id'] for row in records if row['id'] not in retired
            for variant in (row, *(merge(row, rule['changes']) for rule in row['overrides']))
            for dependency in variant['dependencies']}


def eligible(path, records, references, retired=()):
    refs = references.get(collision_key(path), ())
    if len(refs) != 1:
        return None
    label, = refs
    prefix = 'catalog definition '
    if not label.startswith(prefix):
        return None
    identity = label[len(prefix):]
    category = category_for(path)
    if category is None:
        return None
    record = next((row for row in records if row['id'] == identity), None)
    if (not record or record['category'].lower() != category or record['generator'] is not None
            or record['overrides']
            or record['output']['remote_paths'] != {'en': path}
            or identity in dependent_ids(records, retired)):
        return None
    return dict(id=identity, fingerprint=fingerprint(record))


@lru_cache(maxsize=1)
def installed_records():
    return expanded_records(catalog_records())


def plan(path):
    try:
        return eligible(path, installed_records(), artwork_references(), read_retirements())
    except (BulkError, OSError, ValueError, TypeError, KeyError, yaml.YAMLError, RecursionError):
        return None


@lru_cache(maxsize=2)
def snapshot(github, tree):
    def read(path):
        entry = github.path_entry(tree, path)
        if (not entry or entry['type'] != 'blob' or entry['mode'] != '100644'
                or type(entry.get('size')) is not int or not 0 < entry['size'] <= 4 * 1024**2):
            raise Invalid('The live DIC catalog retirement data is unavailable')
        return entry['sha'], github.contents(entry['sha'], entry['size'])

    records = expanded_records(catalog_records(lambda name: read(PREFIX + name)[1]))
    blob, raw = read(LEDGER)
    retired = parse_retirements(raw)
    references = references_for(records, retired)
    return records, references, blob, retired


def changes(snapshot_, members):
    records, references, blob, retired = snapshot_
    proposed = dict(retired)
    ids = {row['id'] for row in records}
    dependencies = dependent_ids(records, retired)
    for member in members:
        path, binding = member['destination'], member['retirement']
        identity = binding['id']
        entry = dict(path=path, fingerprint=binding['fingerprint'])
        if identity in retired:
            if (retired[identity] != entry or identity not in ids or identity in dependencies
                    or references.get(collision_key(path))):
                raise Invalid('The retired entry or its references changed. Review the deletion again.')
            continue
        if eligible(path, records, references, retired) != binding:
            raise Invalid('The catalog entry or its references changed. Review the deletion again.')
        proposed[identity] = entry
    if proposed == retired:
        return {}
    data = (json.dumps(dict(version=1, posters=proposed), ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    parse_retirements(data)
    return {LEDGER: (blob, data)}
