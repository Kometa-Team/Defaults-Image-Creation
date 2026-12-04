"""Verify the original retention receipt against its immutable Git objects.

This is historical evidence, not authorization to execute or delete anything.
"""
import hashlib
import json
from pathlib import Path
import subprocess

from create_people_posters.people_workspaces import reject_links

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = 'ci/people-retention-maintenance-v1.json'
PIN = '2cb290d27f5f4e6bf0bd7bc71f2751be851d64b5c1850d2af25cf7cb8afdea36'
HISTORICAL_COMMIT = '36083d9f3b693c54d339e1bedc32e12be07383bd'


def verify_historical_retention(root=ROOT):
    root = Path(root).resolve()
    receipt = root / RECEIPT
    reject_links(receipt)
    value = json.loads(receipt.read_bytes())
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                           separators=(',', ':')).encode()
    if hashlib.sha256(canonical).hexdigest() != PIN:
        raise ValueError('Changed historical retention receipt')

    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', *args], cwd=root)

    def blob(commit, name):
        row = git('ls-tree', '-z', commit, '--', name)
        if not row:
            return None
        fields, path = row.rstrip(b'\0').split(b'\t', 1)
        mode, kind, _ = fields.split()
        if path.decode('utf8') != name or mode != b'100644' or kind != b'blob':
            raise ValueError('Historical retention member is not an exact regular Git file: '+name)
        return git('show', commit+':'+name).replace(b'\r\n', b'\n')

    subprocess.check_call(['git', '--no-replace-objects', 'merge-base', '--is-ancestor',
                           HISTORICAL_COMMIT, 'HEAD'], cwd=root)
    historical_receipt = blob(HISTORICAL_COMMIT, RECEIPT)
    if historical_receipt is None or json.loads(historical_receipt) != value:
        raise ValueError('Historical retention receipt differs from the pinned receipt')
    for name, binding in value['members'].items():
        current = blob(HISTORICAL_COMMIT, name)
        before = blob(value['baseline_commit'], name)
        current_hash = hashlib.sha256(current).hexdigest() if current is not None else None
        before_hash = hashlib.sha256(before).hexdigest() if before is not None else None
        if current_hash != binding['sha256'] or before_hash != binding['before_sha256']:
            raise ValueError('Changed historical retention member: '+name)
    return {'commit': HISTORICAL_COMMIT, 'members': len(value['members']),
            'publication_authorized': value['publication_authorized']}


if __name__ == '__main__':
    print(json.dumps(verify_historical_retention(), sort_keys=True))
