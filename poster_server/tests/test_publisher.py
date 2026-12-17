"""Confirmed collection batches recover GitHub writes and verify each merge."""

import base64
import hashlib
from io import BytesIO
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from werkzeug.datastructures import FileStorage

from create_people_posters.github_inventory_core import blob_sha
from poster_server.app import create_app
from poster_server.logscan_identity import LogscanIdentity
from poster_server.publication_plan import preview, REPOSITORY
from poster_server.publication_queue import confirm, receipts, retry, work
from poster_server.publisher import Failure, run_once
from poster_server.storage import Invalid, Store

BASE, ROOT, ART, HEAD, MERGE, AFTER, GENRE, PLAYLIST = (digit * 40 for digit in '12345678')


class GitHubFixture:
    def __init__(self):
        self.pull = self.branch = None
        self.blobs, self.files, self.default_files = {}, {}, {}
        self.default = BASE
        self.previous_files = {}
        self.pr_writes = self.ref_writes = 0

    def head(self, branch):
        assert branch == 'master'
        return self.default, ROOT if self.default == BASE else AFTER

    def tree(self, sha, recursive=False):
        folders = {ROOT: '', AFTER: '', GENRE: 'genre/', PLAYLIST: 'playlist/'}
        categories = {'genre/': GENRE, 'playlist/': PLAYLIST}

        def folder_oid(path):
            return categories.get(path) or hashlib.sha1(path.encode()).hexdigest()

        for path in self.default_files:
            folder = path.rpartition('/')[0]
            while folder:
                folders[folder_oid(folder + '/')] = folder + '/'
                folder = folder.rpartition('/')[0]
        prefix = folders[sha]
        entries = {}
        for path, blob in self.default_files.items():
            if not path.startswith(prefix):
                continue
            if recursive:
                relative = path.removeprefix(prefix)
                entries[relative] = {'path': relative, 'mode': '100644', 'sha': blob}
                continue
            name, separator, _ = path.removeprefix(prefix).partition('/')
            entries[name] = ({'path': name, 'mode': '040000', 'sha': folder_oid(prefix + name + '/')}
                             if separator else {'path': name, 'mode': '100644', 'sha': blob})
        return {'truncated': False, 'tree': list(entries.values())}

    def ref(self, branch):
        if branch == 'master':
            return self.default
        if self.branch != branch:
            raise Failure('Not found', status=404)
        return HEAD

    def commit(self, head):
        return {'tree': {'sha': ART}, 'parents': [{'sha': BASE}]} if head == HEAD else {'tree': {'sha': ROOT}}

    def lookup(self, tree, path):
        selected = self.files if tree == ART else self.previous_files if tree == ROOT and self.default != BASE else self.default_files
        return selected.get(path)

    def path_present(self, tree, path):
        return self.lookup(tree,path) is not None

    def blob(self, sha):
        data = self.blobs[sha]
        return {'sha':sha,'encoding':'base64','size':len(data),'content':base64.b64encode(data).decode()}

    def put(self, path, data):
        sha = blob_sha(data)
        self.default_files[path] = sha
        self.blobs[sha] = data

    def contents(self, sha, length):
        return self.blobs[sha]

    def find_pull(self, branch, number):
        assert number in (None, 3)
        return self.pull

    def request(self, category, value=None, *, payload=None, params=None):
        if category == 'create_blob':
            data = base64.b64decode(payload['content'])
            sha = blob_sha(data)
            self.blobs[sha] = data
            return {'sha': sha}
        if category == 'create_tree':
            self.files = {r['path']: r['sha'] for r in payload['tree']}
            self.previous_files = dict(self.default_files)
            assert payload['base_tree'] == ROOT
            return {'sha': ART}
        if category == 'create_commit':
            assert payload['parents'] == [BASE]
            return {'sha': HEAD}
        if category == 'create_ref':
            self.branch = payload['ref'].removeprefix('refs/heads/')
            self.ref_writes += 1
            return {}
        if category == 'create_pull':
            self.pr_writes += 1
            assert payload['draft'] is True and payload['base'] == 'master'
            self.pull = {
                'head': {'sha': HEAD, 'ref': self.branch, 'repo': {'full_name': REPOSITORY}},
                'base': {'ref': 'master', 'repo': {'full_name': REPOSITORY}},
                'number': 3, 'draft': True, 'state': 'open', 'merged': False, 'changed_files': len(self.files),
            }
            raise Failure('GitHub timed out after draft creation', retry=True)
        files = [{'filename':p, 'sha':s if s is not None else self.previous_files[p],
                  'status':'removed' if s is None else 'modified' if p in self.previous_files else 'added'}
                 for p,s in self.files.items()]
        if category == 'files':
            return files
        if category == 'compare':
            if value == BASE + '...' + HEAD:
                return {'status': 'ahead', 'total_commits': 1, 'files': files}
            assert value == MERGE + '...' + self.default
            return {'status': 'identical', 'merge_base_commit': {'sha': MERGE}}
        raise AssertionError(category)


def image_bytes(image_format, color='blue'):
    buffer = BytesIO()
    with Image.new('RGB',(2000,3000),color=color) as image:
        image.save(buffer,format=image_format)
    return buffer.getvalue()


class PublisherTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'state'
        self.store = Store(self.root)
        self.author = self.store.logscan_user({'id':'11','name':'Author','maintainer':False})
        self.maintainer = self.store.logscan_user({'id':'12','name':'Maintainer','maintainer':True})
        self.github = GitHubFixture()
        template = patch('poster_server.storage.template', side_effect=lambda _kind,key: {
            'definition': {'output': {'remote_paths': {'en': f'genre/{key}.jpg'}}},
        })
        template.start()
        self.addCleanup(template.stop)

    def approved(self, title, *, submit_only=False):
        upload = FileStorage(stream=BytesIO(image_bytes('PNG')),filename='source.png')
        identity = self.store.create(self.author,{'kind':'default','template':title,'title':title},upload)
        rendered = image_bytes('JPEG')
        self.store.claim(identity,1)
        (self.store.directory(identity,1)/'poster.jpg').write_bytes(rendered)
        self.store.finish(identity,1,{'artifact':'poster.jpg','artifact_hash':hashlib.sha256(rendered).hexdigest(),
                                      'validation':{'decoder':'test fixture'}})
        binding = self.store.inspect(identity)['binding']
        self.store.decide(identity,self.author,'submit',1,binding)
        if not submit_only:
            self.store.decide(identity,self.maintainer,'approved',1,binding)
        return identity

    def make_due(self):
        with self.store.db() as db:
            db.execute('UPDATE poster_batches SET available=0')

    def test_shared_draft_recovered_after_restart_and_exact_files_verified_independently(self):
        first,second = self.approved('First'),self.approved('Second')
        plan = preview(self.store,self.maintainer,client=self.github)['plan']
        self.assertEqual(len(plan['batches']),1)
        confirm(self.store,self.maintainer,plan,plan['sha256'])
        confirm(self.store,self.maintainer,plan,plan['sha256'])
        self.assertEqual(len(receipts(self.store)),2)
        self.assertTrue(run_once(self.store,self.github))
        self.make_due()
        restarted = Store(self.root)
        self.assertTrue(run_once(restarted,self.github))
        self.assertEqual((self.github.pr_writes,self.github.ref_writes),(1,1))
        self.assertEqual({(r['pr'],r['state']) for r in receipts(restarted)},{(3,'pr_open')})

        self.github.default = MERGE
        self.github.default_files = {'genre/First.jpg': self.github.files['genre/First.jpg']}
        self.github.pull.update(state='closed',merged=True,merged_at='2026-12-14T20:00:00Z',merge_commit_sha=MERGE)
        self.make_due()
        self.assertTrue(run_once(restarted,self.github))
        results = {r['submission']:r for r in receipts(restarted)}
        self.assertEqual((results[first]['state'],results[first]['verified_head']),('published',MERGE))
        self.assertEqual((results[second]['state'],results[second]['verified_head']),('needs_attention',None))

    def test_stale_preview_and_old_lease_fail_closed(self):
        self.approved('Lease')
        plan = preview(self.store,self.maintainer,client=self.github)['plan']
        with self.assertRaisesRegex(Invalid,'preview changed'):
            confirm(self.store,self.maintainer,plan,'0'*64)
        confirm(self.store,self.maintainer,plan,plan['sha256'])
        stale = work(self.store)
        with self.store.db() as db:
            db.execute('UPDATE poster_batches SET expires=0')
        fresh = work(self.store)
        self.assertNotEqual(stale.token,fresh.token)
        with self.assertRaisesRegex(Invalid,'lease ended'):
            stale.finish('published')
        fresh.guard()

    def test_replacement_approval_is_explicit_and_preimage_is_rechecked_before_writes(self):
        destination = 'genre/Replace.jpg'
        old = image_bytes('JPEG',color='green')
        old_blob = blob_sha(old)
        previous = dict(path=destination,head=BASE,blob=old_blob,size=len(old),sha256=hashlib.sha256(old).hexdigest())
        self.github.blobs[old_blob] = old
        self.github.default_files[destination] = old_blob
        item = self.approved('Replace',submit_only=True)
        app = create_app(self.root,url_prefix='/posters',secure_cookie=True,logscan_origin='https://logscan.example')
        client = app.test_client()
        client.set_cookie('session','local.actor')
        base = 'https://localhost'
        path = f'/posters/submissions/{item}'
        logged_in = {'id':'12','name':'Maintainer','maintainer':True}
        with patch.object(LogscanIdentity,'actor',return_value=(200,logged_in)):
            with patch('poster_server.replacement.current',return_value=previous):
                review = client.get(path+'/destination',base_url=base)
            self.assertEqual(review.status_code,200)
            self.assertIn(b'Approve artwork changes',review.data)
            fields = dict(decision='approved')
            for name in ('csrf','revision','binding','target'):
                fields[name] = re.search(f'name="{name}" value="([^"]+)"'.encode(),review.data)[1].decode()
            with patch('poster_server.replacement.current',return_value=dict(previous,blob='a'*40)):
                self.assertEqual(client.post(path+'/decide',base_url=base,data=fields).status_code,409)
            with patch('poster_server.replacement.current',return_value=previous):
                self.assertEqual(client.post(path+'/decide',base_url=base,data=fields).status_code,302)
        plan = preview(self.store,self.maintainer,client=self.github)['plan']
        self.assertEqual(plan['batches'][0]['members'][0]['previous'],previous)
        confirm(self.store,self.maintainer,plan,plan['sha256'])
        self.github.default_files[destination] = 'a'*40
        self.assertTrue(run_once(self.store,self.github))
        self.assertEqual(self.github.ref_writes,0)
        self.assertEqual(receipts(self.store)[0]['state'],'needs_attention')
        self.assertIn('preimage changed',receipts(self.store)[0]['error'])

        self.github.default_files[destination] = old_blob
        retry(self.store,self.maintainer,receipts(self.store)[0]['batch'])
        self.assertTrue(run_once(self.store,self.github))
        self.assertEqual((self.github.pr_writes,self.github.ref_writes),(1,1))
        self.assertEqual(self.github.default_files[destination],old_blob)
        self.make_due()
        self.assertTrue(run_once(Store(self.root),self.github))
        self.assertEqual(receipts(self.store)[0]['state'],'pr_open')
