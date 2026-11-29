"""Prospective viewing-order reservations; no production owner is used."""
import unittest
from pathlib import Path
from unittest.mock import patch

from create_defaults.bulk.common import BulkError, Conflict
from create_defaults.bulk.catalog_reservations import check_variant_mapping, validate_playlist_namespace
from create_defaults.bulk.contracts.models import Contract
from create_defaults.bulk.contracts.categories.models import Rules
from create_defaults.bulk.contracts.playlist.validation import CONTRACT_SHA256
from create_defaults.phase6.tests import test_catalog_reservations as baseline

request_for = baseline.request_for


def proper_request():
    request = request_for()
    request['variant'] = 'proper-viewing-order'
    request['semantic']['key'] = 'proper-viewing-registry-example'
    request['token'] = 'reservation-proper-viewing-registry-example'
    names, definition = request['names'], request['definition']
    names['rendered_caption'] = 'PROPER VIEWING ORDER'
    for key in ('public_path', 'local_path'):
        names[key] = names[key].replace('(Timeline Order)', '(Proper Viewing Order)')
    definition['composer']['out_name'] = definition['composer']['out_name'].replace('(Timeline Order)', '(Proper Viewing Order)')
    definition['output']['filename'] = definition['output']['filename'].replace('(Timeline Order)', '(Proper Viewing Order)')
    definition['output']['remote_paths']['en'] = names['public_path']
    definition['caption'] = dict(mode='shared', key=None, template_key=None, text='Proper Viewing Order',
                                 case='upper', direction='auto', fallback=None)
    return request


class VariantBoundaryTests(unittest.TestCase):
    def test_candidate_package_rejects_tampering(self):
        from create_defaults.bulk.contracts.playlist import v2_candidate
        package = v2_candidate.candidate_package()
        self.assertEqual(package.contract.sha256, v2_candidate.CONTRACT_V2_SHA256)
        with patch.object(v2_candidate, 'CONTRACT_V2_SHA256', '0' * 64):
            with self.assertRaises(BulkError):
                v2_candidate.candidate_package()

    def test_v2_candidate_does_not_authorize_itself(self):
        from create_defaults.bulk.contracts.categories.release import authorize
        from create_defaults.bulk.contracts.playlist.v2_candidate import candidate_package
        with self.assertRaisesRegex(BulkError, 'approval is missing'):
            authorize(candidate_package(), 'proper-viewing-order', None)

    def test_v2_preserves_v1_design_and_validates_both_variants(self):
        root = Path(__file__).resolve().parents[2] / 'bulk/contracts/playlist'
        old = Contract.from_bytes((root / 'contract-v1.json').read_bytes())
        new = Contract.from_bytes((root / 'contract-v2.json').read_bytes())
        self.assertEqual(old.sha256, CONTRACT_SHA256)
        self.assertEqual(new.to_dict()['version'], '2.0.0')
        self.assertEqual(old.to_dict()['variants'][0], new.to_dict()['variants'][0])
        self.assertEqual([v['id'] for v in new.to_dict()['variants']],
                         ['timeline-order', 'proper-viewing-order'])
        for variant in ('timeline-order', 'proper-viewing-order'):
            self.assertEqual(new.validate_content(variant, {'content_type': variant}), {'content_type': variant})
            with self.assertRaises(BulkError):
                new.validate_content(variant, {'content_type': 'other'})

    def test_v2_rules_retain_historical_members_and_bind_new_design(self):
        from create_defaults.bulk.common import fingerprint
        from create_defaults.bulk.contracts.adoption.models import read_canonical
        from create_defaults.bulk.translations import Translations
        root = Path(__file__).resolve().parents[2] / 'bulk/contracts'
        contract = Contract.from_bytes((root / 'playlist/contract-v2.json').read_bytes())
        old = Rules.from_bytes((root / 'categories/data/rules/playlist-v1.json').read_bytes()).to_dict()
        new = Rules.from_bytes((root / 'categories/data/rules/playlist-v2.json').read_bytes()).to_dict()
        self.assertEqual(new['contract_sha256'], contract.sha256)
        self.assertEqual(new['members_json'], old['members_json'])
        previous, successor = read_canonical(old['rules_json']), read_canonical(new['rules_json'])
        self.assertEqual(previous['timeline-order'], successor['timeline-order'])
        rule = successor['proper-viewing-order']
        design = next(v['design'] for v in contract.to_dict()['variants'] if v['id'] == 'proper-viewing-order')
        self.assertEqual(rule['design_sha256'], fingerprint(design))
        item = read_canonical(rule['caption_types_json'])['proper-viewing-order']
        resolved = Translations({}).resolve(read_canonical(item['definition_json']), 'en')
        self.assertEqual(resolved.text, item['text'])
        self.assertEqual(resolved.fingerprint, read_canonical(item['translation_json'])['fingerprint'])

    def test_namespace_receives_actual_variant(self):
        entry = {'category': 'Playlist', 'variant': 'proper-viewing-order'}
        with patch('create_defaults.bulk.catalog_reservations.validate_namespace') as validate:
            validate_playlist_namespace([entry], [])
        self.assertEqual(validate.call_args.args[0].to_dict()['entries'], [entry])

    def test_caption_and_output_mapping_are_bound_to_each_variant(self):
        for request in (request_for(), proper_request()):
            entry = {'variant': request['variant'], 'names': request['names']}
            check_variant_mapping(entry, request['definition'])
            bad = dict(request['definition']['caption'], text='Wrong caption')
            definition = dict(request['definition'], caption=bad)
            with self.subTest(variant=request['variant']), self.assertRaises(BulkError):
                check_variant_mapping(entry, definition)


class PlaylistVariantTests(baseline.CatalogReservationTests):
    def test_shared_logo_distinct_identity_restart_retry(self):
        first = self.reserve()
        before = self.registry.head()
        request = proper_request()
        second = self.registry.reserve(expected=before, **request)
        self.assertNotEqual(first['entry']['id'], second['entry']['id'])
        head, ledger = self.open().state()
        self.assertEqual(2, len(ledger['entries']))
        self.assertEqual(first['entry']['names']['source'], second['entry']['names']['source'])
        retry = self.open().reserve(expected=before, **request)
        self.assertTrue(retry['reused'])
        self.assertEqual(second['entry'], retry['entry'])
        self.assertEqual(head, self.registry.head())

    def test_shared_logo_rejects_wrong_owner_or_bytes(self):
        self.reserve()
        wrong_owner = proper_request()
        wrong_owner['names']['display_name'] = 'Other'
        wrong_owner['names']['local_path'] = 'defaults-en/playlist/Other (Proper Viewing Order).jpg'
        wrong_owner['names']['public_path'] = 'playlist/Other (Proper Viewing Order).jpg'
        with self.assertRaises(Conflict):
            self.registry.reserve(expected=self.registry.head(), **wrong_owner)
        wrong_bytes = proper_request()
        wrong_bytes['names']['source']['sha256'] = '0' * 64
        with self.assertRaises(BulkError):
            self.registry.reserve(expected=self.registry.head(), **wrong_bytes)

    def test_wrong_caption_and_colliding_filename_rejected(self):
        self.reserve()
        wrong = proper_request()
        wrong['definition']['caption']['text'] = 'Timeline Order'
        with self.assertRaises(BulkError):
            self.registry.reserve(expected=self.registry.head(), **wrong)
        collision = proper_request()
        collision['names']['public_path'] = request_for()['names']['public_path']
        with self.assertRaises(BulkError):
            self.registry.reserve(expected=self.registry.head(), **collision)


if __name__ == '__main__':
    unittest.main()
