"""Remove retired poster identities from active catalog selections."""

from pathlib import Path
import json
import re

from .common import BulkError
from .poster_destinations import DIRECTORIES, ROOTS, belongs

LEDGER_PATH = Path(__file__).with_name('retired-posters.json')
RETIREMENT_CATEGORIES = tuple(ROOTS)
RETIREMENT_DIRECTORIES = frozenset(DIRECTORIES.values())


def parse_retirements(data):
    doc = json.loads(data)
    if (not isinstance(doc, dict) or set(doc) != {'version', 'posters'}
            or type(doc['version']) is not int or doc['version'] != 1 or not isinstance(doc['posters'], dict)):
        raise BulkError('corrupt_catalog', 'Invalid poster retirements')
    for identity, entry in doc['posters'].items():
        prefix, _, suffix = identity.partition('.')
        if (prefix not in DIRECTORIES or not re.fullmatch(r'[a-z0-9.-]+', suffix)
                or not isinstance(entry, dict) or set(entry) != {'path', 'fingerprint'}
                or not isinstance(entry['path'], str)
                or not belongs(entry['path'], prefix)
                or not isinstance(entry['fingerprint'], str) or not re.fullmatch('[a-f0-9]{64}', entry['fingerprint'])):
            raise BulkError('corrupt_catalog', 'Invalid retired poster binding')
    return doc['posters']


def read_retirements():
    return parse_retirements(LEDGER_PATH.read_bytes())


def is_retired(row, retirements):
    entry = retirements.get(row['id'])
    if entry is None:
        return False
    if row['output']['remote_paths'] != {'en': entry['path']}:
        raise BulkError('corrupt_catalog', 'A retired identity now points at unexpected artwork')
    return True
