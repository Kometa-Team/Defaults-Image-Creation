"""Exact Playlist v2 review candidate; loading it grants no authority."""
from pathlib import Path

from ...common import BulkError
from ..categories.models import Rules
from ..categories.release import Package
from ..models import Contract
from .validation import CONTRACT_SHA256

ROOT = Path(__file__).resolve().parent
CONTRACT_V2_SHA256 = 'faf4fc2753e77703a19088dcbe1de5f0084303d2d2be81929563ba1c7ed79f0c'
RULES_V2_SHA256 = '402815807dda77b4d35cff8cbac14036630aaa6e984085f49542c0a905e4814a'
RULES_V1_SHA256 = 'f8dabde54206a85aee1a2eb769dc066d0de47b7792bdd7a34c22bde145590932'


def candidate_package():
    """Verify exact v1 lineage and the v2 package, without activating it."""
    v1 = Contract.from_bytes((ROOT / 'contract-v1.json').read_bytes())
    v2 = Contract.from_bytes((ROOT / 'contract-v2.json').read_bytes())
    rules_dir = ROOT.parent / 'categories/data/rules'
    old = Rules.from_bytes((rules_dir / 'playlist-v1.json').read_bytes())
    new = Rules.from_bytes((rules_dir / 'playlist-v2.json').read_bytes())
    if (v1.sha256, v2.sha256, old.sha256, new.sha256) != (
            CONTRACT_SHA256, CONTRACT_V2_SHA256, RULES_V1_SHA256, RULES_V2_SHA256):
        raise BulkError('playlist_v2_pin', 'Playlist candidate or historical package differs')
    before, after = v1.to_dict(), v2.to_dict()
    previous, current = Package(v1, old).data(), Package(v2, new).data()
    if (after['version'] != '2.0.0' or after['category'] != 'Playlist'
            or after['kind'] != 'poster'
            or [v['id'] for v in after['variants']] != ['timeline-order', 'proper-viewing-order']
            or after['variants'][0] != before['variants'][0]
            or current[1] != previous[1]
            or current[0]['timeline-order'] != previous[0]['timeline-order']
            or new.to_dict()['contract_sha256'] != v2.sha256):
        raise BulkError('playlist_v2_lineage', 'Playlist candidate changed historical design or membership')
    return Package(v2, new)
