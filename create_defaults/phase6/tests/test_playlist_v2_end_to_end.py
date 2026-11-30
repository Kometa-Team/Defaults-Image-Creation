"""Complete owned synthetic v2 ADD through review and preparation."""
import unittest
import yaml

from create_defaults.bulk.common import canonical, fingerprint
from create_defaults.bulk.contracts.evidence_consumption import consume, RequestContext
from create_defaults.bulk.contracts.translation_preflight import PosterRequest
from create_defaults.bulk.lifecycle import operations, apply
from create_defaults.bulk.lifecycle.candidates import poster_candidate, resolve_stable
from create_defaults.bulk.lifecycle.catalog_preparation import OwnedCatalog, prepare_catalog
from create_defaults.bulk.lifecycle.evidence import ReviewInputs, operation_payload
from create_defaults.bulk.lifecycle.previews import CompositionTrial
from create_defaults.bulk.lifecycle.publication_preparation import NativeSelection, OfflineDestination, plan_operation
from create_defaults.bulk.lifecycle.review import ReviewArchive, decision
from create_defaults.phase3.tests.consumption_samples import input_for, assemble
from create_defaults.phase4.tests import composition_samples as samples, review_samples as reviews
from create_defaults.phase6 import playlist_v2_fixture as fixture
from create_defaults.phase6.tests.test_playlist_variants import proper_request


class PlaylistV2EndToEndTests(unittest.TestCase):
    def test_owned_add_through_review_and_preparation(self):
        with CompositionTrial() as trial:
            registry = samples.registry(trial)
            request = proper_request()
            source = trial.stage('logos_playlist/Fixture Registry Example.png',
                (fixture.HERE / 'assets/bsg.png').read_bytes())
            request['names']['source'] = source
            entry = samples.allocate(registry, category='Playlist', variant=request['variant'],
                names=request['names'], key='proper-viewing-fixture')
            identity = entry['id']
            definition = request['definition']
            definition['id'] = identity
            definition['color_assignment']['id'] = identity + '.background'
            definition['composer']['logo'] = source['path']
            path, profiles = trial.root/'candidate.yml', trial.root/'profiles.yml'
            path.write_text(yaml.safe_dump(dict(schema_version=1, category='Playlist',
                definitions=[definition])), encoding='utf8')
            profiles.write_text(yaml.safe_dump(dict(schema_version=1, profiles={})), encoding='utf8')
            content = {identity: dict(display_name=request['names']['display_name'], source=source,
                background_proposal=definition['composer']['base_color'], content_type=request['variant'])}
            candidate = poster_candidate(registry, expected=registry.view().head, paths=[path],
                profiles_path=profiles, posters=[identity], content=content, config=trial.config)
            namespace = fixture.FixtureDestination(trial)
            capability = fixture.issue(trial, registry, candidate, namespace, operation='ADD',
                operation_id='synthetic.operation.playlist-v2')
            context = operations.propose(registry, before=None, candidate=candidate,
                identity='synthetic.operation.playlist-v2', operation='ADD', capability=capability)
            composition = operations.preview(context, trial)
            view = registry.view()
            resolution = resolve_stable(candidate.paths, candidate.profiles_path, view)
            package = fixture.candidate_package()
            outputs = [dict(id=identity, identity_sha256=fingerprint(entry),
                local_path=entry['names']['local_path'], public_path=entry['names']['public_path'])]
            translation_request = PosterRequest(resolution, identity, package, package.contract.sha256,
                package.rules.sha256, entry['variant'], canonical(outputs),
                candidate.graph.index().outputs[identity]['context_sha256'], offline_playlist_pilot=capability)
            item, policy = input_for(translation_request, snapshot=reviews.english_snapshot(), language='en',
                context_label='playlist-v2-owned-fixture')
            values = assemble((item,), policy, graph=candidate.graph)
            op = composition.to_dict()['operation']
            request_context = values['request_context'].to_dict()
            request_context.update(id=op['id'], revision=op['revision'], request_payload_sha256=operation_payload(composition))
            request_context = RequestContext.from_dict(request_context)
            values.update(request_context=request_context, expected_request_context_sha256=request_context.sha256)
            attestation = consume(**values)
            inputs = ReviewInputs(context, composition.sha256, attestation, attestation.sha256, values)
            actor = reviews.authority((trial, context, composition, ()))
            archive = ReviewArchive.create(trial.config.cache_dir)
            review_id = 'synthetic.review.playlist-v2'
            state = archive.start(review_id, submitter=reviews.SUBMITTER, inputs=inputs)
            bundle = archive.read(review_id, expected_sha256=state.sha256)[1]
            for action, name, role in [('confirm', reviews.SUBMITTER, 'submitter'),
                                       ('approve', reviews.MAINTAINER, 'maintainer')]:
                record = decision(bundle, state, actor=name, action=action)
                actor.authorize(record, actor=name, role=role)
                state = archive.decide(record, expected_sha256=state.sha256, inputs=inputs, authority=actor)
            transaction = operations.Transaction(inputs, review_id, state.sha256, canonical({identity: None}).decode())
            snapshot = transaction.prepare()
            result = apply.commit_synthetic(transaction, expected_snapshot_sha256=snapshot.sha256, authority=actor)
            self.assertTrue(result['isolated_committed'])
            self.assertFalse(result['publication_authorized'])
            selection = NativeSelection(registry, inputs, snapshot.sha256, actor)
            catalog_source = OwnedCatalog(trial, offline_playlist_v2_capability=capability)
            desired = operations.payload(snapshot.to_dict()['proposed_json'])['effective_definitions']
            catalog = prepare_catalog(catalog_source, desired)
            destination = OfflineDestination(trial, offline_playlist_v2_capability=capability)
            preparation = plan_operation(selection, catalog, destination)
            value = preparation.to_dict()
            self.assertEqual(value['required_members'], [identity])
            self.assertEqual([m['destination'] for m in value['manifest']['members']],
                             [entry['names']['public_path']])
            self.assertTrue(value['source']['simulation'])
            self.assertFalse(value['source']['production_authorized'])


if __name__ == '__main__':
    unittest.main()
