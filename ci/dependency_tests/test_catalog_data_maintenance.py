"""Exact eight-reservation data successor; historical evidence is immutable."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from ci import phase6_playlist_maintenance as pilot
from ci import phase5_m7_maintenance as m7


class CatalogDataMaintenanceTests(unittest.TestCase):
    def test_exact_data_scope_and_preserved_history(self):
        result=pilot.verify_checkout()
        self.assertFalse(result['publication_authorized'])
        before=dict(pilot._blobs(pilot.DATA_BASE))
        for name in (pilot.RECEIPT,pilot.REGISTRY_RECEIPT,pilot.REGISTRY_PRIOR_RECEIPT):
            self.assertEqual(before[name],(pilot.ROOT/name).read_bytes().replace(b'\r\n',b'\n'))
        self.assertEqual(pilot.git('rev-parse',pilot.DATA_PREDECESSOR+'^').decode().strip(),pilot.DATA_ALLOCATION)
        pilot.integrity_evidence(pilot.ROOT)
        rows=pilot._diff(pilot.CORE_BASE,pilot.DATA_BASE)
        self.assertEqual({name for _,name in rows},pilot.DATA_MODIFIED|pilot.DATA_ADDED|{pilot.OWNER,pilot.DATA_RECEIPT})
        pilot._regular_diff(rows,pilot.DATA_MODIFIED|pilot.DATA_ADDED|{pilot.OWNER,pilot.DATA_RECEIPT},exact=True)
        for metadata,name in rows:
            self.assertEqual(metadata.split()[4],b'M' if name in pilot.DATA_MODIFIED|{pilot.OWNER} else b'A')
        pilot._regular_diff(pilot._diff(result['head'],pilot.CORE_BASE),pilot.CORE_SCOPE,exact=True)

    def test_all_eight_mappings_sources_artwork_and_original_nine(self):
        from create_defaults.bulk.catalog import load_catalog
        from create_defaults.bulk.catalog_reservations import LEDGER,INDEX
        from create_defaults.bulk.library_sources import check_seal
        from create_defaults.bulk.catalog_history import resolve_historical
        value=check_seal(json.loads((pilot.ROOT/LEDGER).read_bytes()))
        self.assertFalse(value['publication_authorized'])
        self.assertEqual(len(value['entries']),8);self.assertEqual(len(value['requests']),8)
        current={d.id:d.for_language('en').data for d in load_catalog(('Playlist',))}
        historical=resolve_historical()
        original={key:v for key,v in historical.data()['expanded'].items() if v['category']=='Playlist'}
        self.assertEqual(len(original),9);self.assertEqual(len(current),17)
        self.assertEqual({key:current[key] for key in original},original)
        entries={e['id']:e for e in value['entries']}
        self.assertEqual(set(current),set(original)|set(entries))
        old=check_seal(json.loads(pilot.git('show',pilot.DATA_BASE+':'+INDEX)))['posters']
        index=check_seal(json.loads((pilot.ROOT/INDEX).read_bytes()))['posters']
        self.assertEqual({key:index[key] for key in old},old)
        self.assertEqual(set(index),set(old)|set(entries))
        self.assertEqual(len({r['token'] for r in value['requests']}),8)
        for request in value['requests']:
            entry=entries[request['identity']];names=entry['names'];definition=current[entry['id']]
            self.assertEqual(names,request['request']['names'])
            self.assertEqual(definition['output']['remote_paths'],{'en':names['public_path']})
            self.assertEqual(index[entry['id']],dict(definition=entry['id'],category='Playlist',dependencies=[]))
            logo=(pilot.ROOT/'create_defaults'/names['source']['path']).read_bytes()
            self.assertEqual(hashlib.sha256(logo).hexdigest(),names['source']['sha256'])
            self.assertEqual(logo,(pilot.ROOT/'create_defaults/phase6/assets'/Path(names['source']['path']).name).read_bytes())
            jpeg=(pilot.ROOT/'create_defaults/phase6/staging_fixtures/approved'/names['public_path']).read_bytes()
            self.assertEqual(hashlib.sha256(jpeg).hexdigest(),request['approved_jpeg_sha256'])

    def test_exact_data_rejects_tamper_rollback_missing_and_unapproved_hash(self):
        original=Path.read_bytes
        before=dict(pilot._blobs(pilot.DATA_BASE))
        pilot.verify_checkout()
        for name in pilot.DATA_MODIFIED|pilot.DATA_ADDED|{pilot.DATA_RECEIPT}:
            target=pilot.ROOT/name
            for bad in (original(target)+b'changed',None,*([before[name]] if name in before else [])):
                def read(path):
                    if path==target:
                        if bad is None:raise FileNotFoundError(name)
                        return bad
                    return original(path)
                with self.subTest(path=name,missing=bad is None),patch.object(Path,'read_bytes',read):
                    with self.assertRaises((ValueError,OSError)):pilot.verify_checkout()

    def test_exact_data_receipt_does_not_grant_future_successors_or_publication(self):
        value=json.loads((pilot.ROOT/pilot.DATA_RECEIPT).read_bytes())
        for attack in ('member','hash','predecessor','publication','allocation'):
            bad=deepcopy(value)
            if attack=='member':bad['members']['unapproved.txt']=next(iter(bad['members'].values()))
            elif attack=='hash':next(iter(bad['members'].values()))['sha256']='0'*64
            elif attack=='predecessor':bad['predecessor_commit']='0'*40
            elif attack=='publication':bad['publication_authorized']=True
            else:bad['allocation_commit']='0'*40
            with self.subTest(attack=attack),self.assertRaises(ValueError):pilot._decode_data(json.dumps(bad).encode())

    def test_current_data_selectors_and_historical_views_recheck_leaves(self):
        from ci.dependency_maintenance import selected_hash
        before=dict(pilot._blobs(pilot.DATA_BASE));original=Path.read_bytes
        with m7._invocation(pilot.ROOT),m7._cohort_invocation(pilot.ROOT):
            for name in pilot.DATA_PROTECTED:
                target=pilot.ROOT/name;raw=original(target);expected=pilot.member_sha(name,before[name])
                self.assertEqual(selected_hash(name,expected),pilot.member_sha(name,raw))
                self.assertEqual(selected_hash(name,'0'*64),'0'*64)
                self.assertEqual(pilot.historical_bytes(pilot.ROOT,name,raw),before[name])
                for bad in (raw+b'changed',before[name],None):
                    def read(path):
                        if path==target:
                            if bad is None:raise FileNotFoundError(name)
                            return bad
                        return original(path)
                    with self.subTest(path=name,missing=bad is None),patch.object(Path,'read_bytes',read):
                        with self.assertRaises((ValueError,OSError)):selected_hash(name,expected)
                        with self.assertRaises((ValueError,OSError)):pilot.historical_bytes(pilot.ROOT,name,raw)

    def test_historical_playlist_audit_keeps_exact_nine(self):
        from create_defaults.bulk.contracts.playlist.validation import PlaylistBoundary,CONTRACT_SHA256,REGISTRY_SHA256,M2_SHA256
        with m7._invocation(pilot.ROOT),m7._cohort_invocation(pilot.ROOT):
            report=PlaylistBoundary.load(contract_sha256=CONTRACT_SHA256,registry_sha256=REGISTRY_SHA256,adoption_sha256=M2_SHA256).audit()
        self.assertTrue(report['membership_exact']);self.assertTrue(report['compatible'])
        self.assertEqual(len(report['items']),9)
        self.assertFalse(report['publication_authorized'])

    def test_complete_lifecycle_preservation_with_original_pins(self):
        from ci.phase4_m7 import preservation
        with m7._invocation(pilot.ROOT),m7._cohort_invocation(pilot.ROOT):
            report=preservation()
        self.assertEqual(report['protected_members'],190)
        self.assertEqual(report['adoption_sources'],299)
        self.assertEqual(report['unexplained_differences'],0)


class IntegrityVerificationTests(unittest.TestCase):
    """Independent core qualification; no historical consumer uses it yet."""

    def setUp(self):
        self.core=pilot.integrity_core()
        self.name='ci/dependency_tests/test_catalog_data_maintenance.py'
        self.target=pilot.ROOT/self.name

    def test_exact_admission_and_unchanged_historical_ids(self):
        value=pilot._decode_integrity((pilot.ROOT/pilot.CORE_RECEIPT).read_bytes())
        head=pilot.git('rev-parse','HEAD').decode().strip()
        rows=pilot._diff(head,pilot.CORE_BASE)
        self.assertEqual({name for _,name in rows},pilot.CORE_SCOPE)
        pilot._regular_diff(rows,pilot.CORE_SCOPE,exact=True)
        evidence=pilot.integrity_evidence(pilot.ROOT)
        before=dict(evidence[3])
        for name in pilot.CORE_TESTS:
            original=pilot._integrity_ids(name,before[name])
            current=pilot._integrity_ids(name,(pilot.ROOT/name).read_bytes())
            self.assertEqual(original,value['historical_test_ids'][name])
            self.assertTrue(set(original)<=set(current))
        for name,digest in value['historical_anchors'].items():
            self.assertEqual(pilot.sha((pilot.ROOT/name).read_bytes()),digest)

    def test_one_authentication_per_invocation_and_fresh_calls(self):
        core=self.core;read=Path.read_bytes;reads=[]
        def observed(path):
            reads.append(path)
            return read(path)
        with patch.object(core,'_authenticate',wraps=core._authenticate) as authenticate,patch.object(Path,'read_bytes',observed):
            for count in (1,2):
                with core.qualify() as proof:
                    with core.qualify() as nested:self.assertIs(nested,proof)
                    for _ in range(3):
                        raw=proof.check_many((self.name,))[self.name]
                        self.assertEqual(raw,read(self.target))
                    metadata=proof.expected_hashes((self.name,));metadata[self.name]='0'*64
                    self.assertNotEqual(proof.expected_hashes((self.name,)),metadata)
                    with self.assertRaises(AttributeError):proof.head='0'*40
                    self.assertEqual(authenticate.call_count,count)
            self.assertGreaterEqual(reads.count(self.target),10)

    def test_rejects_tamper_rollback_and_missing_at_entry_and_use(self):
        read=Path.read_bytes;raw=read(self.target)
        before=dict(pilot.integrity_evidence(pilot.ROOT)[3])[self.name]
        for bad in (raw+b'changed',before,None):
            def changed(path):
                if path==self.target:
                    if bad is None:raise FileNotFoundError(path)
                    return bad
                return read(path)
            with self.subTest(entry=True,bad=bad is None),patch.object(Path,'read_bytes',changed):
                with self.assertRaises((ValueError,OSError)):
                    with self.core.qualify():pass
            with self.core.qualify() as proof:
                with self.subTest(entry=False,bad=bad is None),patch.object(Path,'read_bytes',changed):
                    with self.assertRaises((ValueError,OSError)):proof.check_many((self.name,))

    def test_loader_rejects_core_bytes_before_execution(self):
        read=Path.read_bytes;target=pilot.ROOT/pilot.CORE_SOURCE
        with patch.object(Path,'read_bytes',lambda path:read(path)+b'changed' if path==target else read(path)):
            with patch.object(pilot,'_integrity_module',side_effect=AssertionError('unverified execution')):
                with self.assertRaises(ValueError):pilot.integrity_core()

    def test_changed_manifest_and_owner_are_rejected(self):
        read=Path.read_bytes
        for name in (pilot.CORE_RECEIPT,pilot.OWNER):
            target=pilot.ROOT/name
            with self.core.qualify() as proof:
                with self.subTest(name=name),patch.object(Path,'read_bytes',lambda path:read(path)+b'changed' if path==target else read(path)):
                    with self.assertRaises(ValueError):proof.check_many((self.name,))

    def test_modes_links_reparse_and_parents_are_rechecked(self):
        from types import SimpleNamespace
        import stat
        original=Path.lstat
        for path in (self.target,self.target.parent):
            for mode in ('link','reparse','executable'):
                if path!=self.target and mode=='executable':continue
                def changed(target):
                    info=original(target)
                    if target!=path:return info
                    return SimpleNamespace(st_mode=(stat.S_IFLNK if mode=='link' else info.st_mode|(0o111 if mode=='executable' else 0)),
                        st_file_attributes=0x400 if mode=='reparse' else 0,st_dev=info.st_dev,st_ino=info.st_ino)
                with self.core.qualify() as proof:
                    with self.subTest(path=path,mode=mode),patch.object(Path,'lstat',changed):
                        with self.assertRaises(ValueError):proof.check_many((self.name,))

    def test_replacement_during_read_rejects_even_identical_bytes(self):
        from types import SimpleNamespace
        read,stat=Path.read_bytes,Path.lstat;replaced=[False]
        def reading(path):
            raw=read(path)
            if path==self.target:replaced[0]=True
            return raw
        def identity(path):
            info=stat(path)
            if path!=self.target or not replaced[0]:return info
            return SimpleNamespace(st_mode=info.st_mode,st_file_attributes=0,st_dev=info.st_dev,st_ino=info.st_ino+1)
        with self.core.qualify() as proof:
            with patch.object(Path,'read_bytes',reading),patch.object(Path,'lstat',identity):
                with self.assertRaises(ValueError):proof.check_many((self.name,))

    def test_head_movement_rejects_projection_and_closing(self):
        for stage in ('use','closing'):
            with self.subTest(stage=stage),patch.object(self.core,'_head',wraps=self.core._head) as head:
                with self.assertRaises(ValueError):
                    with self.core.qualify() as proof:
                        head.return_value='0'*40
                        if stage=='use':proof.check_many((self.name,))
        self.assertIsNone(self.core._ACTIVE.get())

    def test_stale_copied_and_foreign_thread_witnesses_reject(self):
        from contextvars import copy_context
        from concurrent.futures import ThreadPoolExecutor
        with self.core.qualify() as proof:
            snapshot=copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(snapshot.run,proof.check_many,(self.name,))
                with self.assertRaises(ValueError):future.result()
        with self.assertRaises(ValueError):snapshot.run(proof.check_many,(self.name,))
        with self.assertRaises(ValueError):proof.expected_hashes((self.name,))

    def test_foreign_roots_scopes_and_unlisted_paths_reject(self):
        for root,scope in ((pilot.ROOT/'foreign','core'),(pilot.ROOT,'widened')):
            with self.subTest(root=root,scope=scope),self.assertRaises(ValueError):
                with self.core.qualify(root,scope):pass
        with self.core.qualify() as proof:
            for names in (('unapproved.txt',),('../unapproved.txt',),(self.name,self.name)):
                with self.subTest(names=names),self.assertRaises(ValueError):proof.check_many(names)
            with self.assertRaises(ValueError):
                with self.core.qualify(scope='widened'):pass

    def test_closing_checks_unrelated_members_and_caller_exception(self):
        read=Path.read_bytes;other=pilot.ROOT/'ci/people-publication-git-recovery-v1.json'
        with patch.object(Path,'read_bytes',autospec=True,side_effect=read) as reading:
            with self.assertRaisesRegex(RuntimeError,'caller'):
                with self.core.qualify():raise RuntimeError('caller')
            self.assertGreaterEqual(sum(call.args==(other,) for call in reading.call_args_list),2)
        with patch.object(Path,'read_bytes',autospec=True,side_effect=read) as reading:
            with self.assertRaises(ValueError):
                with self.core.qualify() as proof:
                    proof.check_many((self.name,))
                    reading.side_effect=lambda path:read(path)+b'changed' if path==other else read(path)
        self.assertIsNone(self.core._ACTIVE.get())

    def test_historical_projection_requires_exact_fresh_input(self):
        before=dict(pilot.integrity_evidence(pilot.ROOT)[3])[self.name]
        with self.core.qualify() as proof:
            raw=proof.check_many((self.name,))[self.name]
            self.assertEqual(proof.project(self.name,raw),before)
            for current,view in ((raw+b'changed','baseline'),(before,'baseline'),(raw,'other')):
                with self.subTest(view=view),self.assertRaises(ValueError):proof.project(self.name,current,historical=view)
            with self.assertRaises(ValueError):proof.project(pilot.CORE_SOURCE,(pilot.ROOT/pilot.CORE_SOURCE).read_bytes())

    def test_manifest_cannot_reseal_or_widen_authority(self):
        raw=(pilot.ROOT/pilot.CORE_RECEIPT).read_bytes()
        for attack in ('member','mode','predecessor','anchor','scope','publication'):
            value=json.loads(raw)
            if attack=='member':value['files']['unapproved.txt']=next(iter(value['files'].values()))
            elif attack=='mode':next(iter(value['files'].values()))['mode']='100755'
            elif attack=='predecessor':value['baseline_commit']='0'*40
            elif attack=='anchor':next(iter(value['historical_anchors'].keys()));value['historical_anchors'][pilot.RECEIPT]='0'*64
            elif attack=='scope':value['scopes']['core'].append('unapproved.txt')
            else:value['publication_authorized']=True
            with self.subTest(attack=attack),self.assertRaises(ValueError):pilot._decode_integrity(json.dumps(value).encode())


if __name__=='__main__':unittest.main()
