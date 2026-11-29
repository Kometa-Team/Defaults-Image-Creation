"""Unmocked registry and candidate replay for the v2 fixture authority."""
import unittest
import yaml

from create_defaults.bulk.lifecycle.candidates import poster_candidate
from create_defaults.bulk.lifecycle.previews import CompositionTrial
from create_defaults.phase4.tests import composition_samples as samples
from create_defaults.phase6 import playlist_v2_fixture as authority
from create_defaults.phase6.tests.test_playlist_variants import proper_request


class FixtureIntegrationTests(unittest.TestCase):
    def test_real_candidate_qualified_for_isolated_add(self):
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
            args = dict(trial=trial, registry=registry, candidate=candidate, destination=destination,
                operation='ADD', operation_id='synthetic.operation.playlist-v2')
            capability = authority.issue(**args)
            self.assertIs(capability.verify(**args), capability)


if __name__ == '__main__':
    unittest.main()
