"""Exercise the real isolated v2 candidate and native ADD transaction gate."""
from pathlib import Path
import hashlib
import unittest

import yaml
from PIL import Image

from create_defaults.bulk.lifecycle import operations
from create_defaults.bulk.lifecycle.candidates import poster_candidate
from create_defaults.bulk.lifecycle.previews import CompositionTrial
from create_defaults.phase4.tests import composition_samples as samples
from create_defaults.phase6.tests.test_playlist_variants import proper_request
from create_defaults.phase6 import playlist_v2_fixture as authority
from create_defaults.bulk.common import BulkError


class PlaylistV2LifecycleTests(unittest.TestCase):
    def test_committed_timeline_poster_and_shared_source_remain_exact(self):
        root = Path(__file__).resolve().parents[2]
        poster = root / 'phase6/staging_fixtures/approved/playlist/Battlestar Galactica (Timeline Order).jpg'
        logo = root / 'logos_playlist/bsg.png'
        self.assertEqual(hashlib.sha256(poster.read_bytes()).hexdigest(),
            '4db6f349cd3591c4a3d52b642dfd6f253294fccba130d0558b7085cf973a429c')
        self.assertEqual(hashlib.sha256(logo.read_bytes()).hexdigest(),
            'f59cf12ea9578825c118aa39e8e5209dc9d30ec4d3402c776fbb846ff133a276')
        with Image.open(poster) as image:
            self.assertEqual((image.format, image.mode, image.size), ('JPEG', 'RGB', (2000, 3000)))

    def test_proper_order_candidate_reaches_native_add_transaction(self):
        with CompositionTrial() as trial:
            registry = samples.registry(trial)
            request = proper_request()
            source = trial.stage('logos_playlist/Fixture Registry Example.png',
                (authority.HERE / 'assets/bsg.png').read_bytes())
            request['names']['source'] = source
            entry = samples.allocate(registry, category='Playlist', variant=request['variant'],
                names=request['names'], key='proper-viewing-fixture')
            definition = request['definition']
            definition['id'] = entry['id']
            definition['color_assignment']['id'] = entry['id'] + '.background'
            definition['composer']['logo'] = source['path']
            path, profiles = trial.root / 'candidate.yml', trial.root / 'profiles.yml'
            path.write_text(yaml.safe_dump(dict(schema_version=1, category='Playlist',
                definitions=[definition])), encoding='utf8')
            profiles.write_text(yaml.safe_dump(dict(schema_version=1, profiles={})), encoding='utf8')
            content = {entry['id']: dict(display_name=request['names']['display_name'], source=source,
                background_proposal=definition['composer']['base_color'], content_type=request['variant'])}
            candidate = poster_candidate(registry, expected=registry.view().head, paths=[path],
                profiles_path=profiles, posters=[entry['id']], content=content, config=trial.config)
            destination = authority.FixtureDestination(trial)
            capability = authority.issue(trial, registry, candidate, destination,
                operation='ADD', operation_id='synthetic.operation.playlist-v2')
            context = operations.propose(registry, before=None, candidate=candidate,
                identity='synthetic.operation.playlist-v2', operation='ADD', capability=capability)
            self.assertEqual(context.candidate.sha256, candidate.sha256)
            self.assertIs(context.playlist_v2_capability, capability)

    def test_proper_order_native_preview_requires_live_capability(self):
        with CompositionTrial() as trial:
            registry = samples.registry(trial)
            request = proper_request()
            source = trial.stage('logos_playlist/Fixture Registry Example.png',
                (authority.HERE / 'assets/bsg.png').read_bytes())
            request['names']['source'] = source
            entry = samples.allocate(registry, category='Playlist', variant=request['variant'],
                names=request['names'], key='proper-viewing-fixture')
            definition = request['definition']
            definition['id'] = entry['id']
            definition['color_assignment']['id'] = entry['id'] + '.background'
            definition['composer']['logo'] = source['path']
            path, profiles = trial.root / 'candidate.yml', trial.root / 'profiles.yml'
            path.write_text(yaml.safe_dump(dict(schema_version=1, category='Playlist',
                definitions=[definition])), encoding='utf8')
            profiles.write_text(yaml.safe_dump(dict(schema_version=1, profiles={})), encoding='utf8')
            content = {entry['id']: dict(display_name=request['names']['display_name'], source=source,
                background_proposal=definition['composer']['base_color'], content_type=request['variant'])}
            candidate = poster_candidate(registry, expected=registry.view().head, paths=[path],
                profiles_path=profiles, posters=[entry['id']], content=content, config=trial.config)
            destination = authority.FixtureDestination(trial)
            capability = authority.issue(trial, registry, candidate, destination,
                operation='ADD', operation_id='synthetic.operation.playlist-v2')
            context = operations.propose(registry, before=None, candidate=candidate,
                identity='synthetic.operation.playlist-v2', operation='ADD', capability=capability)
            evidence = operations.preview(context, trial)
            self.assertEqual(evidence.to_dict()['required_members'], [entry['id']])
            capability.close()
            with self.assertRaisesRegex(BulkError, 'unowned_capability'):
                operations.preview(context, trial)


if __name__ == '__main__':
    unittest.main()
