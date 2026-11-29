"""Exact fixture-only successor: fresh leaves, history, and scope."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from ci import phase6_playlist_maintenance as pilot


class PlaylistV2MaintenanceTests(unittest.TestCase):
    def test_pilot_unchanged_catalog_checks_original_current_and_collisions(self):
        from create_defaults.bulk.catalog import load_catalog
        from create_defaults.phase6.playlist import manifest
        from create_defaults.phase6.tests.test_playlist_pilot import assert_unchanged_catalog
        proposed = {row['proposed']['persistent_identity'] for row in manifest()['requests']}
        assert_unchanged_catalog({'unchanged_jobs': 17}, proposed)
        with self.assertRaises(AssertionError):
            assert_unchanged_catalog({'unchanged_jobs': 9}, proposed)
        existing = load_catalog(('Playlist',))[0].id
        with self.assertRaises(AssertionError):
            assert_unchanged_catalog({'unchanged_jobs': 17}, proposed | {existing})

    def test_review_uses_authenticated_historical_nine_and_current_seventeen(self):
        from create_defaults.bulk.catalog import load_catalog
        from create_defaults.bulk.catalog_history import resolve_historical
        from create_defaults.phase6.render_review import historical_review_definitions
        historical = historical_review_definitions()
        expected = resolve_historical(categories=('Playlist',))
        self.assertEqual(len(historical), 9)
        self.assertEqual({d.id: d.for_language('en').data for d in historical}, expected.data()['expanded'])
        self.assertEqual(len(load_catalog(('Playlist',))), 17)

    def test_successor_binds_exact_predecessor_and_disallows_publication(self):
        result = pilot.verify_checkout()
        value, rows = pilot._decode_v2((pilot.ROOT / pilot.V2_RECEIPT).read_bytes())
        self.assertFalse(result['production_authorized'])
        self.assertFalse(result['publication_authorized'])
        self.assertEqual({name for name, _, _ in rows}, pilot.V2_MODIFIED | pilot.V2_ADDED)
        for name in (pilot.RECEIPT, pilot.REGISTRY_RECEIPT, pilot.REGISTRY_PRIOR_RECEIPT, pilot.DATA_RECEIPT):
            self.assertEqual(pilot.git('show', pilot.V2_BASE + ':' + name), (pilot.ROOT / name).read_bytes().replace(b'\r\n', b'\n'))
        self.assertEqual(value['baseline_commit'], pilot.V2_BASE)

    def test_receipt_tampering_and_scope_expansion_fail(self):
        value = json.loads((pilot.ROOT / pilot.V2_RECEIPT).read_bytes())
        for attack in ('member', 'hash', 'predecessor', 'publication', 'allocation'):
            bad = deepcopy(value)
            if attack == 'member': bad['members']['unapproved.txt'] = next(iter(bad['members'].values()))
            elif attack == 'hash': next(iter(bad['members'].values()))['sha256'] = '0' * 64
            elif attack == 'predecessor': bad['baseline_commit'] = '0' * 40
            elif attack == 'publication': bad['publication_authorized'] = True
            else: bad['production_allocations_authorized'] = True
            with self.subTest(attack=attack), self.assertRaises(ValueError):
                pilot._decode_v2(json.dumps(bad).encode())
        row = (b':000000 100644 ' + b'0' * 40 + b' ' + b'1' * 40 + b' A', 'unapproved.txt')
        with self.assertRaises(ValueError):
            pilot._regular_diff((row,), pilot.V2_MODIFIED | pilot.V2_ADDED | {pilot.OWNER, pilot.V2_RECEIPT}, exact=True)

    def test_every_physical_successor_rejects_tamper_deletion_and_rollback(self):
        original = Path.read_bytes
        predecessor = dict(pilot._blobs(pilot.V2_BASE))
        pilot.verify_checkout()
        for name in pilot.V2_MODIFIED | pilot.V2_ADDED | {pilot.V2_RECEIPT}:
            target = pilot.ROOT / name
            variants = [original(target) + b'tamper', None]
            if name in predecessor: variants.append(predecessor[name])
            for bad in variants:
                def read(path):
                    if path == target:
                        if bad is None: raise FileNotFoundError(name)
                        return bad
                    return original(path)
                with self.subTest(name=name, deletion=bad is None), patch.object(Path, 'read_bytes', read):
                    with self.assertRaises((ValueError, OSError)):
                        pilot.verify_checkout()


if __name__ == '__main__': unittest.main()
