"""Exact current Phase 3 snapshots; original canonical records remain sealed."""
import hashlib
import json
from create_defaults.source_integrity import ROOT, retained_file, historical_blob
from create_defaults.regular_files import regular
from create_defaults.bulk.common import fingerprint

HISTORICAL = {'destination-preflight-v1.json': '0a398f0818b161da689839af95491a36930ce910ee361998c0320e2014690e15', 'evidence-consumption-v1.json': '180f39b4c9ccea8a40d83b0b8ab8b7a5fe5a0cbf053b33fe9e0ac614742bac35', 'phase3-final-acceptance-v1.json': '20ebcd619420521c02b5706172c1d87a2c7ce43f098c5b534b099a3e4e528b2d', 'translation-preflight-v1.json': '90eb28e66917aea1e93c4e90cd70f2703506ad2a222b5f8df6981b453da092d6'}

def current_fixture(name):
    if name not in HISTORICAL:
        raise ValueError('Unknown Phase 3 canonical successor')
    raw = retained_file('create_defaults/phase3/tests/'+name).replace(b'\r\n', b'\n')
    before = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != HISTORICAL[name]
            or fingerprint(before['evidence']) != before['sha256']):
        raise ValueError('Changed historical Phase 3 canonical record')
    value = json.loads(retained_file('create_defaults/phase6/canonical/'+name))
    if (set(value) != {'predecessor_sha256', 'sha256', 'evidence'}
            or value['predecessor_sha256'] != HISTORICAL[name]
            or value['sha256'] != fingerprint(value['evidence'])):
        raise ValueError('Changed current Phase 3 canonical successor')
    return value


def current_calibration_fixture(historical_current):
    """Only the unchanged wash adapter's two derived provenance hashes differ."""
    value = json.loads(retained_file('create_defaults/phase6/canonical/logo-calibration-pillow13.json'))
    if (set(value) != {'before_sha256', 'sha256', 'measurements', 'before_policy_sha256',
            'policy_sha256', 'before_adapter_sha256', 'adapter_sha256'}
            or fingerprint(historical_current) != value['before_sha256']):
        raise ValueError('Changed historical calibration successor input')
    adapter = historical_blob('create_defaults/bulk/contracts/logos/wash.py').decode('utf-8-sig').replace('\r\n', '\n')
    if fingerprint(adapter) != value['adapter_sha256']:
        raise ValueError('Changed calibration wash adapter')
    result = json.loads(json.dumps(historical_current))
    if len(result['measurements']) != value['measurements']:
        raise ValueError('Changed calibration successor membership')
    for row in result['measurements']:
        diagnostics = row['diagnostics']
        if (diagnostics['policy_sha256'] != value['before_policy_sha256']
                or diagnostics['transform']['adapter_sha256'] != value['before_adapter_sha256']):
            raise ValueError('Changed historical calibration transformation')
        diagnostics['policy_sha256'] = value['policy_sha256']
        diagnostics['transform']['adapter_sha256'] = value['adapter_sha256']
    if fingerprint(result) != value['sha256']:
        raise ValueError('Changed full current calibration expectation')
    # The retained measurement remains sealed above. Derive a separate current
    # expectation for the extracted adapter's provenance, without changing any
    # historical receipt or measured pixels.
    from create_defaults.bulk.contracts.logos.wash import implementation
    from create_defaults.bulk.contracts.logos.comparison import policy_fingerprint
    _, transform = implementation()
    for row in result['measurements']:
        row['diagnostics']['transform'] = dict(transform)
        row['diagnostics']['policy_sha256'] = policy_fingerprint(row['diagnostics'])
    return result
