"""Fast authority tests; registry and candidate replay are isolated by mocks.

The full native candidate integration must separately exercise those expensive
existing replay primitives without mocks.
"""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from create_defaults.bulk.common import BulkError, canonical
from create_defaults.bulk.lifecycle.candidates import PosterCandidate
from create_defaults.bulk.lifecycle.identities import IdentityRegistry, RegistryHead
from create_defaults.bulk.lifecycle.previews import CompositionTrial
from create_defaults.bulk.lifecycle import operations
from create_defaults.phase6 import playlist_v2_fixture as authority
from create_defaults.phase6.tests.test_playlist_variants import proper_request


class FixtureAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.trial = CompositionTrial()
        self.addCleanup(self.trial.close)
        self.fixture = authority.fixture()
        self.destination = authority.FixtureDestination(self.trial)
        source = self.trial.stage(self.fixture['names']['source']['path'],
            (authority.HERE / 'assets/bsg.png').read_bytes())
        request = proper_request()
        definition = request['definition']
        identity = self.fixture['identity']
        definition['id'] = identity
        definition['color_assignment']['id'] = identity + '.background'
        definition['composer']['logo'] = source['path']
        self.entry = dict(id=identity, category='Playlist', variant='proper-viewing-order',
            origin='assigned', revision=1, tombstone_sha256=None, aliases=[],
            semantic=dict(parent=None, key='proper-viewing-fixture', role='single', language='en'),
            names=self.fixture['names'], original_names=self.fixture['names'])
        self.head = RegistryHead(2, '1'*64, '2'*64, '3'*64)
        self.view = SimpleNamespace(head=self.head, entry=lambda _: self.entry,
                                    snapshot=SimpleNamespace(sha256=self.head.snapshot_sha256))
        self.registry = object.__new__(IdentityRegistry)
        self.registry.identity = 'synthetic-composition'
        self.registry.operations = SimpleNamespace(root=self.trial.config.cache_dir)
        self.view_patch = patch.object(IdentityRegistry, 'view', lambda _: self.view)
        self.view_patch.start()
        self.addCleanup(self.view_patch.stop)
        self.candidate_patch = patch.object(PosterCandidate, 'verify', lambda candidate: candidate)
        self.candidate_patch.start()
        self.addCleanup(self.candidate_patch.stop)
        graph = SimpleNamespace(index=lambda: SimpleNamespace(outputs={identity: {}}))
        data = dict(effective_definitions={identity: definition}, families={})
        content = {identity: dict(display_name=self.entry['names']['display_name'], source=source,
            background_proposal=definition['composer']['base_color'], content_type=self.fixture['variant'])}
        self.candidate = PosterCandidate(self.registry, self.head, (), Path('profiles.yml'), (identity,),
            canonical(content).decode(), self.trial.config, '{}', canonical(data), graph)
        self.args = dict(trial=self.trial, registry=self.registry, candidate=self.candidate,
            destination=self.destination, operation='ADD', operation_id=self.fixture['operation'])

    def issue(self):
        return authority.issue(**self.args)

    def test_issue_verify_exact_retry_and_closed_replay(self):
        capability = self.issue()
        self.assertIs(capability.verify(**self.args), capability)
        self.assertIs(capability.verify(**self.args), capability)
        with self.assertRaisesRegex(BulkError, 'duplicate_invocation'):
            self.issue()
        capability.close()
        with self.assertRaisesRegex(BulkError, 'unowned_capability'):
            capability.verify(**self.args)
        with self.assertRaisesRegex(BulkError, 'duplicate_invocation'):
            self.issue()

    def test_native_gate_requires_owned_add_capability(self):
        capability = self.issue()
        rule = {'source_kind': 'logo', 'required_presentations': ['single']}
        with patch('create_defaults.bulk.lifecycle.coverage.require_variant', return_value=(None, rule)):
            operations.require_adapter(self.candidate, capability=capability, registry=self.registry,
                operation='ADD', identity=self.fixture['operation'], trial=self.trial)
            with self.assertRaisesRegex(BulkError, 'unsupported_transaction_category'):
                operations.require_adapter(self.candidate)
            with self.assertRaisesRegex(BulkError, 'unowned_capability'):
                operations.require_adapter(self.candidate, capability={'approved': True},
                    registry=self.registry, operation='ADD', identity=self.fixture['operation'])
            for operation in ('UPDATE', 'REMOVE', 'REPLACE'):
                with self.subTest(operation=operation), self.assertRaisesRegex(BulkError, 'capability_scope'):
                    operations.require_adapter(self.candidate, capability=capability, registry=self.registry,
                        operation=operation, identity=self.fixture['operation'])
            with self.assertRaisesRegex(BulkError, 'capability_scope'):
                operations.require_adapter(self.candidate, capability=capability, registry=self.registry,
                    operation='ADD', identity='synthetic.operation.foreign')
            self.entry['category'] = 'Genre'
            with self.assertRaisesRegex(BulkError, 'unsupported_transaction_category'):
                operations.require_adapter(self.candidate, capability=capability, registry=self.registry,
                    operation='ADD', identity=self.fixture['operation'])
            self.entry['category'] = 'Playlist'
            capability.close()
            with self.assertRaisesRegex(BulkError, 'unowned_capability'):
                operations.require_adapter(self.candidate, capability=capability, registry=self.registry,
                    operation='ADD', identity=self.fixture['operation'])

    def test_native_proposal_rejects_forged_and_non_add_before_writes(self):
        capability = self.issue()
        with self.assertRaisesRegex(BulkError, 'unowned_capability'):
            operations.propose(self.registry, before=None, candidate=self.candidate,
                identity=self.fixture['operation'], operation='ADD', capability={'approved': True})
        for operation in ('UPDATE', 'REMOVE', 'REPLACE'):
            with self.subTest(operation=operation), self.assertRaises(BulkError):
                operations.propose(self.registry, before=None, candidate=self.candidate,
                    identity=self.fixture['operation'], operation=operation, capability=capability)

    def test_forged_capability_and_fixture_hash_rejected(self):
        with self.assertRaisesRegex(BulkError, 'unowned_capability'):
            object.__new__(authority.FixtureAddCapability).verify(**self.args)
        with patch.object(authority, 'FIXTURE_SHA256', '0'*64):
            with self.assertRaisesRegex(BulkError, 'fixture_pin'):
                self.issue()
        original = Path.read_bytes
        def altered(path):
            raw = original(path)
            return raw + b' ' if path.name == 'PLAYLIST_V2_FIXTURE.json' else raw
        with patch.object(Path, 'read_bytes', altered):
            with self.assertRaisesRegex(BulkError, 'fixture_pin'):
                self.issue()
        with self.assertRaisesRegex(BulkError, 'owner'):
            authority.issue(**(self.args | {'candidate': {'approved': True}}))
        for operation in ('REPLACE', 'REMOVE'):
            with self.subTest(operation=operation), self.assertRaisesRegex(BulkError, 'operation_scope'):
                authority.issue(**(self.args | {'operation': operation}))

    def test_foreign_trial_registry_and_operation_rejected(self):
        capability = self.issue()
        with CompositionTrial() as foreign:
            with self.assertRaisesRegex(BulkError, 'capability_scope'):
                capability.verify(**(self.args | {'trial': foreign}))
        foreign_registry = object.__new__(IdentityRegistry)
        with self.assertRaisesRegex(BulkError, 'capability_scope'):
            capability.verify(**(self.args | {'registry': foreign_registry}))
        for operation in ('REPLACE', 'REMOVE', 'UPDATE'):
            with self.subTest(operation=operation), self.assertRaisesRegex(BulkError, 'capability_scope'):
                capability.verify(**(self.args | {'operation': operation}))

    def test_changed_registry_and_rollback_rejected(self):
        capability = self.issue()
        self.view.head = RegistryHead(3, '4'*64, '5'*64, '6'*64)
        with self.assertRaisesRegex(BulkError, 'registry_revision'):
            capability.verify(**self.args)
        self.view.head = self.head
        with self.assertRaisesRegex(BulkError, 'unowned_capability'):
            capability.verify(**self.args)

    def test_changed_variant_rejected(self):
        capability = self.issue()
        self.entry['variant'] = 'timeline-order'
        with self.assertRaises(BulkError):
            capability.verify(**self.args)

    def test_changed_identity_rejected(self):
        capability = self.issue()
        self.entry['id'] = 'playlist.' + 'f'*32
        with self.assertRaisesRegex(BulkError, 'fixture_candidate'):
            capability.verify(**self.args)

    def test_changed_candidate_definition_rejected(self):
        capability = self.issue()
        data = json.loads(self.candidate.encoded)
        data['effective_definitions'][self.fixture['identity']]['display_name'] = 'Changed'
        object.__setattr__(self.candidate, 'encoded', canonical(data))
        with self.assertRaisesRegex(BulkError, 'candidate_changed'):
            capability.verify(**self.args)

    def test_changed_logo_rejected(self):
        capability = self.issue()
        logo = self.trial.config.asset_dir / self.fixture['names']['source']['path']
        logo.write_bytes(b'changed')
        with self.assertRaisesRegex(BulkError, 'source_hash'):
            capability.verify(**self.args)

    def test_source_quality_reuses_only_the_exact_bsg_fixture_report(self):
        from create_defaults.bulk.contracts.logos.assets import inspect_png
        capability = self.issue()
        report = inspect_png((authority.HERE / 'assets/bsg.png').read_bytes()).report()
        result = authority.source_quality_fixture(capability, self.trial.config, self.view, self.entry, report)
        self.assertFalse(result['production_authorized'])
        self.assertFalse(result['publication_authorized'])
        with self.assertRaisesRegex(BulkError, 'unreviewed_fixture_quality'):
            authority.source_quality_fixture(capability, self.trial.config, self.view, self.entry,
                report | {'mode': 'RGB'})

    def test_local_catalog_and_destination_reverify_the_same_owner(self):
        from create_defaults.bulk.lifecycle.catalog_preparation import OwnedCatalog
        from create_defaults.bulk.lifecycle.publication_preparation import OfflineDestination
        capability = self.issue()
        source = OwnedCatalog(self.trial, offline_playlist_v2_capability=capability)
        target = OfflineDestination(self.trial, offline_playlist_v2_capability=capability)
        self.assertEqual(source.category, 'Playlist')
        self.assertEqual(target.observe(), target.base)
        with self.assertRaises(BulkError):
            OfflineDestination(self.trial, existing={self.fixture['names']['public_path']: b'collision'},
                offline_playlist_v2_capability=capability)
        capability.close()
        with self.assertRaises(BulkError):
            source.require()
        with self.assertRaises(BulkError):
            target.observe()

    def test_phase3_rejects_changed_variant_definition_and_source_root(self):
        capability = self.issue()
        identity = self.fixture['identity']
        definition = self.candidate.data()['effective_definitions'][identity]
        request = SimpleNamespace(identity=identity, variant=self.fixture['variant'],
            package=authority.candidate_package(),
            resolution=SimpleNamespace(source_pins=(('candidate', str(self.trial.root / 'candidate.yml'), 'a'*64),)))
        self.assertEqual(authority.require_phase3(capability, request, definition), authority.FIXTURE_SHA256)
        request.variant = 'timeline-order'
        with self.assertRaisesRegex(BulkError, 'phase3_scope'):
            authority.require_phase3(capability, request, definition)
        request.variant = self.fixture['variant']
        with self.assertRaisesRegex(BulkError, 'phase3_scope'):
            authority.require_phase3(capability, request, definition | {'display_name': 'Changed'})
        request.resolution.source_pins = (('candidate', str(Path(__file__).resolve()), 'a'*64),)
        with self.assertRaisesRegex(BulkError, 'phase3_source_root'):
            authority.require_phase3(capability, request, definition)

    def test_preparation_fixture_shape_rejects_existing_destination(self):
        identity = self.fixture['identity']
        row = dict(identity=identity, destination=self.fixture['names']['public_path'],
                   previous_sha256=None, previous_git_blob='0'*40)
        value = dict(required_members=[identity], members=[row],
            source=dict(files={k:{} for k in ('genre.yml','playlist.yml','profiles.yml','index-v1.json')},
                        simulation=True, production_authorized=False))
        self.assertTrue(authority.preparation_membership(value))
        row['previous_sha256'] = 'a'*64
        self.assertFalse(authority.preparation_membership(value))
        row['previous_sha256'] = None
        row['destination'] = 'playlist/foreign.jpg'
        self.assertFalse(authority.preparation_membership(value))

    def test_owned_destination_rejects_head_change_and_rebinding(self):
        from create_defaults.bulk.lifecycle.catalog_preparation import git
        from create_defaults.bulk.lifecycle.publication_preparation import OfflineDestination
        capability = self.issue()
        target = OfflineDestination(self.trial, offline_playlist_v2_capability=capability)
        original_head = target.base['head']
        git(target.root, 'commit', '--allow-empty', '-m', 'Unexpected destination head')
        changed_head = git(target.root, 'rev-parse', 'HEAD').decode().strip()
        # Even replacing the public baseline with the new observation must not
        # replace the independently retained destination binding.
        target.base = target._observe(initial=True)
        with self.assertRaisesRegex(BulkError, 'destination_changed'):
            target.observe()
        git(target.root, 'update-ref', 'refs/heads/master', original_head, changed_head)
        with self.assertRaisesRegex(BulkError, 'destination_changed'):
            target.observe()

    def test_destination_drift_and_closed_trial_rejected(self):
        capability = self.issue()
        context = authority._DESTINATIONS[self.destination]
        (context.root / 'unexpected').write_bytes(b'collision')
        with self.assertRaisesRegex(BulkError, 'destination_drift'):
            capability.verify(**self.args)
        (context.root / 'unexpected').unlink()
        with self.assertRaisesRegex(BulkError, 'unowned_capability'):
            capability.verify(**self.args)

    def test_closed_trial_rejected(self):
        capability = self.issue()
        self.trial.close()
        with self.assertRaises(BulkError):
            capability.verify(**self.args)

    def test_revocation_during_verification_is_rejected(self):
        capability = self.issue()
        def revoked(candidate):
            capability.close()
            return candidate
        with patch.object(PosterCandidate, 'verify', revoked):
            with self.assertRaisesRegex(BulkError, 'unowned_capability'):
                capability.verify(**self.args)


if __name__ == '__main__':
    unittest.main()
