"""Current master namespace is separate from historical registry evidence."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

from create_defaults.bulk.common import BulkError
from create_defaults.bulk.catalog_reservations import CatalogReservations, git
from create_defaults.bulk.playlist_destination import inspect_current
from create_defaults.phase6.tests.test_catalog_reservations import init_repo


class CurrentDestinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='playlist-current-master-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.remote, self.local = root / 'remote', root / 'local'
        self.old_path = 'playlist/Example (Timeline Order).jpg'
        self.new_path = 'playlist/Example (Proper Viewing Order).jpg'
        self.head = init_repo(self.remote, {self.old_path: b'published jpeg bytes'})
        git(self.remote, 'branch', '-m', 'master')
        git(root, 'clone', str(self.remote), str(self.local))
        self.entries = [dict(id='old', names={'public_path': self.old_path}),
                        dict(id='new', names={'public_path': self.new_path})]
        self.requests = [dict(identity='old', approved_jpeg_sha256=hashlib.sha256(b'published jpeg bytes').hexdigest()),
                         dict(identity='new', approved_jpeg_sha256='a' * 64)]

    def inspect(self, head=None):
        return inspect_current(self.local, expected_head=head or self.head, environment='staging',
                               entries=self.entries, requests=self.requests, pending={'new'})

    def test_published_hash_and_pending_absence(self):
        proof = self.inspect()
        self.assertEqual(proof['published'], ['old'])
        self.assertEqual(proof['pending'], ['new'])
        self.requests[0]['approved_jpeg_sha256'] = '0' * 64
        with self.assertRaisesRegex(BulkError, 'published_hash'):
            self.inspect()

    def test_current_master_drift_and_casefold_collision_fail(self):
        target = self.remote / 'playlist' / 'example (proper viewing order).jpg'
        target.write_bytes(b'collision')
        git(self.remote, 'add', '--all')
        git(self.remote, 'commit', '-qm', 'Add conflicting path')
        with self.assertRaisesRegex(BulkError, 'stale_head'):
            self.inspect()
        new_head = git(self.remote, 'rev-parse', 'HEAD').decode().strip()
        git(self.local, 'fetch', 'origin', 'master')
        with self.assertRaisesRegex(BulkError, 'pending_collision'):
            self.inspect(new_head)

    def test_unexpected_pending_membership_rejected(self):
        with self.assertRaisesRegex(BulkError, 'membership'):
            inspect_current(self.local, expected_head=self.head, environment='staging',
                            entries=self.entries, requests=self.requests, pending={'foreign'})

    def test_publication_inventory_only_selects_pending_jpeg(self):
        candidate = Path(self.tmp.name) / 'candidate.jpg'
        Image.new('RGB', (2000, 3000), '#123456').save(candidate, 'JPEG')
        self.requests[1]['approved_jpeg_sha256'] = hashlib.sha256(candidate.read_bytes()).hexdigest()
        registry = object.__new__(CatalogReservations)
        registry.owner = dict(repository='Kometa-Team/Defaults-Image-Creation', branch='main', environment='staging')
        registry.destination_root = self.local
        registry.current_destination_head = self.head
        with patch.object(CatalogReservations, 'state', return_value=('catalog-head',
                dict(entries=self.entries, requests=self.requests))):
            inventory = registry.publication_inventory({'new': candidate}, expected='catalog-head')
        self.assertEqual(inventory['baseline']['head'], self.head)
        self.assertEqual([r['destination'] for r in inventory['rows']], [self.new_path])
        self.assertEqual(inventory['rows'][0]['hash_state'], 'missing')


if __name__ == '__main__':
    unittest.main()
