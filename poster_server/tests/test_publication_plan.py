"""Plan from approved revisions and immutable GitHub tree reads."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from poster_server.adapters import fingerprint
from poster_server.publication_plan import preview
from poster_server.storage import Invalid


class GitHubFixture:
    def __init__(self, *names):
        self.names = names

    def head(self, branch):
        assert branch == 'master'
        return 'd' * 40, 'e' * 40

    def tree(self, sha):
        if sha == 'e' * 40:
            entries = [{'path': 'genre', 'mode': '040000', 'sha': 'f' * 40}]
        else:
            assert sha == 'f' * 40
            entries = [{'path': name, 'mode': '100644', 'sha': 'a' * 40} for name in self.names]
        return {'sha': sha, 'truncated': False, 'tree': entries}


class ApprovalFixture:
    def __init__(self, directory, *paths):
        self.root = Path(directory)
        self.entries = {}
        for index, path in enumerate(paths):
            identity = f'{index:032x}'
            folder = self.root / identity
            folder.mkdir()
            (folder / 'poster.jpg').write_bytes(b'x' * 10)
            template = {'definition': {'output': {'remote_paths': {'en': path}}}}
            self.entries[identity] = {
                'id': identity, 'revision': 1, 'owner': 11,
                'status': 'approved', 'artifact': 'poster.jpg',
                'artifact_hash': 'c' * 64, 'binding': 'b' * 64,
                'request': {'kind': 'default', 'caption': '', 'template_snapshot': template,
                            'template_hash': fingerprint(template)},
            }

    def list(self, user, *, kind):
        assert kind == 'default'
        return list(self.entries.values())

    def inspect(self, identity):
        return self.entries[identity]

    def history(self, identity):
        return [{'revision': 1, 'actor': 12, 'decision': 'approved', 'sequence': 5, 'binding': 'b' * 64}]

    def replacement(self, identity, revision, approval):
        return None

    def directory(self, identity, revision):
        return self.root / identity


class PublicationPlanTests(unittest.TestCase):
    maintainer = {'id': 12, 'role': 'maintainer'}

    def test_multiple_members_share_one_batch_and_byte_boundary_splits(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ApprovalFixture(folder, 'genre/Z.jpg', 'genre/B.jpg', 'genre/C.jpg')
            with patch.dict('os.environ', {'POSTER_BATCH_MAX_BYTES': '20', 'POSTER_BATCH_MAX_FILES': '3'}):
                planned = preview(store, self.maintainer, client=GitHubFixture())
                batches = planned['plan']['batches']
                self.assertEqual([batch['bytes'] for batch in batches], [20, 10])
                self.assertEqual([m['destination'] for m in batches[0]['members']], ['genre/B.jpg', 'genre/C.jpg'])
                self.assertEqual(planned, preview(store, self.maintainer, list(reversed(store.entries)),
                                                  client=GitHubFixture()))

    def test_canonical_alias_duplicate_and_stale_binding_are_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ApprovalFixture(folder, 'genre/Clash.jpg', 'genre/B.jpg', 'genre/b.jpg',
                                    'genre/Stale.jpg', 'genre/Allowed.jpg')
            fourth = list(store.entries)[3]
            store.entries[fourth]['binding'] = 'd' * 64
            report = preview(store, self.maintainer, client=GitHubFixture('clash.JPG'))
            self.assertEqual(len(report['excluded']), 4)
            self.assertEqual(report['plan']['batches'][0]['members'][0]['destination'], 'genre/Allowed.jpg')
            with self.assertRaisesRegex(Invalid, 'Only a Maintainer'):
                preview(store, {'id': 12, 'role': 'contributor'}, client=GitHubFixture())

    def test_preview_all_excludes_already_queued_or_published_revisions(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ApprovalFixture(folder, 'genre/Queued.jpg', 'genre/Published.jpg', 'genre/Ready.jpg')
            first, second, third = store.entries
            store.entries[first]['publication_state'] = 'queued'
            store.entries[second]['publication_state'] = 'published'
            planned = preview(store, self.maintainer, client=GitHubFixture())
            members = [member for batch in planned['plan']['batches'] for member in batch['members']]
            self.assertEqual([member['id'] for member in members], [third])
