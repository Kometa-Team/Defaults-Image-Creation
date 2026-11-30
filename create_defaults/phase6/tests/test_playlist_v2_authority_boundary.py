"""Executable proof of the missing external v2 contract attribution.

These documents and decisions are synthetic.  Their successful structural
selection is not a maintainer decision or an ADD capability.
"""
import unittest
from dataclasses import replace

from create_defaults.bulk.common import BulkError
from create_defaults.bulk.contracts.categories.release import authorize
from create_defaults.bulk.contracts.expanded.validation import Authority
from create_defaults.bulk.contracts.models import ContractApproval, RegistryDocument
from create_defaults.bulk.contracts.playlist.v2_candidate import candidate_package
from create_defaults.bulk.contracts.registry import TrustedDecision, package_reference
from create_defaults.bulk.lifecycle.review_authority import require_operational_approval
from create_defaults.phase6.playlist import manifest


class PlaylistV2AuthorityBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = candidate_package()
        package = package_reference(cls.package.contract)
        provenance = dict(actor='bullmoose20', role='maintainer',
                          source='synthetic untrusted claim', evidence_sha256='a' * 64)
        cls.approval = ContractApproval.from_dict(dict(schema_version=1,
            kind='contract-approval', package=package, id='synthetic-v2.approval',
            revision=1, scope='category-contract', decision='approved', provenance=provenance))
        cls.registry = RegistryDocument.from_dict(dict(schema_version=1,
            kind='category-contract-registry', id='synthetic-v2', version='1.0.0',
            owner='bullmoose20', provenance=provenance,
            entries=[dict(package=package, variants=['timeline-order', 'proper-viewing-order'],
                          approval_sha256=cls.approval.sha256, adoption_sha256=[])]))
        objects = {cls.package.contract.sha256: cls.package.contract.encoded,
                   cls.approval.sha256: cls.approval.encoded}
        cls.authority = Authority(cls.registry.encoded, cls.registry.sha256,
            objects.__getitem__, {}, 'Playlist', 'poster', '2.0.0',
            cls.package.contract.sha256, 'proper-viewing-order')

    def test_self_described_approval_is_rejected(self):
        with self.assertRaisesRegex(BulkError, 'external maintainer decision'):
            authorize(self.package, 'proper-viewing-order', self.authority)

    def test_caller_supplied_attribution_selects_contract_but_is_not_authentication(self):
        # RegistrySnapshot explicitly treats this map as an externally supplied
        # trust boundary; arbitrary callers can also construct it in-process.
        claimed = replace(self.authority, trusted_decisions={self.approval.sha256:
            TrustedDecision('bullmoose20', 'a' * 64)})
        self.assertEqual(authorize(self.package, 'proper-viewing-order', claimed).sha256,
                         self.package.contract.sha256)
        # The separate operational-approval boundary still fails closed.
        with self.assertRaisesRegex(BulkError, 'real_authority_unavailable'):
            require_operational_approval(claimed)

    def test_existing_pilot_has_no_proper_viewing_order_grant(self):
        pilot = manifest()
        self.assertFalse(pilot['production_authorized'])
        self.assertFalse(pilot['publication_authorized'])
        self.assertEqual({row['proposed']['rendered_caption'] for row in pilot['requests']},
                         {'TIMELINE ORDER'})


if __name__ == '__main__':
    unittest.main()
