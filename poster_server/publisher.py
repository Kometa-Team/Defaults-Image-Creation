"""Separate GitHub worker for confirmed collection poster batches."""

import base64
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import time
from urllib.parse import quote

import requests

from create_defaults.bulk.common import BulkError
from create_defaults.bulk.workers import _check_image
from create_defaults.regular_files import regular
from create_people_posters.github_inventory_core import GitHubError, blob_sha

from .adapters import fingerprint
from . import catalog_retirement as catalog
from .publication_plan import (
    BRANCH, MAX_ARTIFACT_BYTES, REPOSITORY, catalog_operation, collision_key, destinations,
    limits, matches_destination, member_cost, member_files,
)
from .publication_queue import work
from .storage import Invalid, Store

LOGGER = logging.getLogger(__name__)
COMMIT = re.compile(r'[0-9a-f]{40}')
ROUTES = {
    'repository': ('GET', ''),
    'ref': ('GET', '/git/ref/heads/{}'),
    'create_ref': ('POST', '/git/refs'),
    'commit': ('GET', '/git/commits/{}'),
    'create_commit': ('POST', '/git/commits'),
    'tree': ('GET', '/git/trees/{}'),
    'create_tree': ('POST', '/git/trees'),
    'blob': ('GET', '/git/blobs/{}'),
    'create_blob': ('POST', '/git/blobs'),
    'compare': ('GET', '/compare/{}'),
    'pulls': ('GET', '/pulls'),
    'pull': ('GET', '/pulls/{}'),
    'files': ('GET', '/pulls/{}/files'),
    'create_pull': ('POST', '/pulls'),
}


class Failure(Exception):
    def __init__(self, message, *, status=None, retry=False):
        super().__init__(message)
        self.status = status
        self.retry = retry


def oid(value):
    if not isinstance(value, str) or COMMIT.fullmatch(value) is None:
        raise Failure('Invalid Git object identity')
    return value


class GitHub:
    def __init__(self, token, session, *, catalog_repository=False):
        self.repository = catalog.REPOSITORY if catalog_repository else REPOSITORY
        self.branch = catalog.BRANCH if catalog_repository else BRANCH
        self.api = 'https://api.github.com/repos/' + self.repository
        self.session = session
        self.session.trust_env = False
        self.session.headers.update({'Authorization': 'Bearer ' + token,
            'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})

    def request(self, category, value=None, *, params=None, payload=None):
        verb, route = ROUTES[category]
        path = route.format(quote(str(value),safe='/')) if value is not None else route
        try:
            with self.session.request(verb,self.api+path,params=params,json=payload,timeout=(5,25),
                                      allow_redirects=False,stream=True) as response:
                status = response.status_code
                if not 200 <= status < 300:
                    raise Failure(f'GitHub {verb} {category} HTTP {status}', status=status,
                                  retry=status in {408,409,429} or status >= 500
                                  or (status == 403 and response.headers.get('X-RateLimit-Remaining') == '0'))
                limit = 2 * MAX_ARTIFACT_BYTES if category == 'blob' else 4_000_000
                data = bytearray()
                for chunk in response.iter_content(32768):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise Failure(f'GitHub {verb} {category} response exceeds the size limit')
                return json.loads(data)
        except (requests.RequestException, ValueError):
            raise Failure(f'GitHub {verb} {category} request failed', retry=True) from None

    def ref(self, branch):
        result = self.request('ref',branch)
        if result['ref'] != 'refs/heads/' + branch or result['object']['type'] != 'commit':
            raise Failure('GitHub branch identity changed')
        return oid(result['object']['sha'])

    def commit(self, head):
        commit = self.request('commit',oid(head))
        if commit['sha'] != head:
            raise Failure('GitHub commit identity mismatch')
        oid(commit['tree']['sha'])
        return commit

    def head(self, branch):
        meta = self.request('repository')
        if (meta['full_name'] != self.repository or meta['default_branch'] != self.branch
                or meta.get('archived') or meta.get('disabled') or branch != self.branch):
            raise Failure('Repository identity or default branch changed')
        head = self.ref(branch)
        return head, self.commit(head)['tree']['sha']

    @lru_cache(maxsize=128)
    def tree(self, sha):
        tree = self.request('tree',oid(sha))
        if tree['sha'] != sha or tree.get('truncated') is not False or not isinstance(tree['tree'],list):
            raise Failure('GitHub inventory is incomplete')
        names = [e['path'] for e in tree['tree']]
        if len(set(names)) != len(names) or any('/' in name for name in names):
            raise Failure('GitHub tree contains an invalid entry')
        return tree

    def path_entry(self, tree, path):
        *parents, name = PurePosixPath(path).parts
        for parent in parents:
            folder = next((entry for entry in self.tree(tree)['tree'] if entry['path'] == parent), None)
            if folder is None:
                return None
            if (folder['type'], folder['mode']) != ('tree', '040000'):
                raise Failure('Cannot verify artwork under a non-directory destination')
            tree = folder['sha']
        return next((entry for entry in self.tree(tree)['tree'] if entry['path'] == name), None)

    def lookup(self, tree, path):
        file = self.path_entry(tree, path)
        return oid(file['sha']) if file and (file['type'], file['mode']) == ('blob','100644') else None

    def path_present(self, tree, path):
        return self.path_entry(tree, path) is not None

    def contents(self, sha, length):
        value = self.request('blob',oid(sha))
        if value['sha'] != sha or value['encoding'] != 'base64' or value['size'] != length:
            raise Failure('Unexpected default branch blob')
        try:
            data = base64.b64decode(value['content'].replace('\n',''),validate=True)
        except (ValueError,TypeError):
            raise Failure('Invalid default branch blob encoding') from None
        if len(data) != length or blob_sha(data) != sha:
            raise Failure('Default branch blob integrity mismatch')
        return data

    def find_pull(self, branch, number):
        if number is not None:
            return self.request('pull',number)
        result = self.request('pulls',params={'head':'Kometa-Team:'+branch,'state':'all','per_page':2})
        if not isinstance(result,list) or len(result)>1:
            raise Failure('Ambiguous GitHub pull request identity')
        return self.request('pull',result[0]['number']) if result else None


def files_for(lease):
    batch = lease.batch
    members = batch['members']
    max_files,max_bytes = limits()
    costs = [member_cost(member) for member in members]
    if (not 1 <= sum(count for count, _ in costs) <= max_files or not 0 < batch['bytes'] <= max_bytes
            or batch['bytes'] != sum(size for _, size in costs)
            or batch['membership_sha256'] != fingerprint(members)
            or lease.id != fingerprint(dict(repository=REPOSITORY,branch=BRANCH,members=members))):
        raise Failure('Invalid or oversized publication batch')
    expected = {}
    all_files = [file for member in members for file in member_files(member)]
    materialized = {}
    for member in members:
        if any(file.get('deferred') for file in member_files(member)):
            from .era_groups import publication_artifacts

            materialized[member['id']] = publication_artifacts(lease, member)
    occupied = {}
    for member in all_files:
        if member.get('deferred'):
            proof = materialized[member['id']][member['destination']]
            member = dict(member, size=proof['size'], sha256=proof['sha256'],
                          asset='era-publication/' + member['asset'])
            if member['previous'] and member['previous'].get('sha256') == member['sha256']:
                member['change'] = 'unchanged'
        unchanged = member.get('change') == 'unchanged'
        key = collision_key(member['destination'])
        if key in occupied and (not unchanged or not occupied[key]):
            raise Failure('Publication batch has conflicting destinations')
        occupied[key] = unchanged
        if unchanged:
            continue
        folder = lease.store.directory(member['id'],member['revision'])
        if not 0 < member['size'] <= MAX_ARTIFACT_BYTES:
            raise Failure('Approved artifact exceeds the allowed size')
        deleting = member.get('action') == 'delete'
        if copy := member.get('copy_from'):
            if (copy['size'], copy['sha256']) != (member['size'], member['sha256']):
                raise Failure('Approved rename proof changed')
            expected[member['destination']] = (member, None, oid(copy['blob']))
            continue
        if member.get('rename_target'):
            expected[member['destination']] = (member, None, None)
            continue
        path = regular(folder,member['asset'])
        if member['asset'] in {'poster.jpg', 'white/poster.jpg'} or re.fullmatch(r'(?:era-publication/)?era/[0-9]{1,4}\.jpg', member['asset']):
            _check_image(path)
        with path.open('rb') as stream:
            data = stream.read(member['size']+1)
        if len(data) != member['size'] or hashlib.sha256(data).hexdigest() != member['sha256']:
            raise Failure('Approved artifact changed')
        sha = blob_sha(data)
        if member.get('deferred') and member['previous'] and member['previous']['blob'] == sha:
            continue
        if deleting and (not member['previous'] or member['previous']['blob'] != sha):
            raise Failure('Approved deletion target differs from its Git blob')
        expected[member['destination']] = (member,None if deleting else data,None if deleting else sha)
    if sum(row['size'] for row, _, _ in expected.values() if not row.get('rename_target')) > max_bytes:
        raise Failure('Rendered artwork exceeds the configured publication byte limit')
    return expected


def check_diff(files, expected):
    result = {}
    for file in files:
        path, status = file['filename'], file['status']
        if status == 'renamed':
            old = file['previous_filename']
            copied = expected.get(path, ({}, None, None))[0].get('copy_from', {})
            removed = expected.get(old, ({}, None, None))[0]
            if (not copied or not removed.get('rename_target') or old in result
                    or removed['previous']['blob'] != copied['blob']):
                raise Failure('GitHub rename differs from the approved source')
            result[old] = ('removed', None)
            status = 'added'
        elif 'previous_filename' in file:
            raise Failure('GitHub diff contains an unexpected file move')
        if path in result:
            raise Failure('GitHub diff repeats a publication path')
        result[path] = (status, None if status == 'removed' else file['sha'])
    required = {
        path: ('removed' if member.get('action') == 'delete' else 'modified' if member['previous'] else 'added',sha)
        for path,(member,_,sha) in expected.items()
    }
    if result != required:
        raise Failure('GitHub diff differs from the approved batch')


def check_pull_diff(github, pull, expected):
    files = github.request('files', pull['number'], params={'per_page': 100})
    if pull['changed_files'] not in {len(files), len(expected)}:
        raise Failure('GitHub pull request contains unexpected changes')
    check_diff(files, expected)


def verify_branch(github, head, expected):
    commit = github.commit(head)
    if len(commit['parents']) != 1:
        raise Failure('Publication branch contains unexpected commits')
    parent = oid(commit['parents'][0]['sha'])
    comparison = github.request('compare',parent+'...'+head)
    if comparison['status'] != 'ahead' or comparison['total_commits'] != 1:
        raise Failure('Publication branch is not a single commit from its reviewed base')
    check_diff(comparison['files'],expected)
    if any(member['previous'] for member,_,_ in expected.values()):
        previous_tree = github.commit(parent)['tree']['sha']
        for path,(member,_,_) in expected.items():
            previous = member['previous']
            if previous and github.lookup(previous_tree,path) != previous['blob']:
                raise Failure('Publication branch has an unexpected replacement preimage')
    tree = commit['tree']['sha']
    for path,(_,_,sha) in expected.items():
        if (sha is None and github.path_present(tree,path)) or (
                sha is not None and github.lookup(tree,path) != sha):
            raise Failure('Publication branch tree differs from approved changes')


def validate_artwork_text(lease):
    from .caption_policy import MissingTranslation, TranslationUnavailable, validate_caption
    from .guided import validate_filename_choice

    for member in lease.batch['members']:
        item = lease.store.item(member['id'], member['revision'])
        try:
            validate_filename_choice(item['request'])
        except Invalid as error:
            raise Failure(str(error)) from None
        try:
            from .variants import WHITE

            validate_caption(item['request'])
            if WHITE in item['request']:
                validate_caption(item['request'][WHITE])
        except MissingTranslation:
            raise Failure('TRANSLATION NOT FOUND. Check the English caption in Kometa Weblate before retrying.') from None
        except TranslationUnavailable as error:
            raise Failure(str(error), retry=True) from None
        except Invalid:
            raise Failure('Create and approve a corrected revision with an uppercase caption.') from None


def stage(github, lease, branch, expected, *, prerequisite=None):
    validate_artwork_text(lease)
    files = [file for member in lease.batch['members'] for file in member_files(member)]
    head,occupied = destinations(github,[file['destination'] for file in files])
    if not all(matches_destination(file,occupied) for file in files):
        raise Failure('Destination collision or approved replacement preimage changed')
    for file in files:
        previous = file['previous']
        if previous and 'size' in previous:
            data = github.contents(previous['blob'],previous['size'])
            if hashlib.sha256(data).hexdigest() != previous['sha256']:
                raise Failure('Replacement preimage does not match the reviewed canonical JPEG')
    try:
        branch_head = github.ref(branch)
    except Failure as error:
        if error.status != 404:
            raise
        branch_head = None
    if branch_head is None:
        tree = github.commit(head)['tree']['sha']
        changes = []
        for path,(_,data,sha) in expected.items():
            lease.guard()
            if data is not None:
                blob = github.request('create_blob',payload={
                    'encoding':'base64','content':base64.b64encode(data).decode('ascii')})
                if blob['sha'] != sha:
                    raise Failure('GitHub blob differs from approved artifact')
            changes.append({'path':path,'mode':'100644','type':'blob','sha':sha})
        lease.guard()
        created = github.request('create_tree',payload={'base_tree':tree,'tree':changes})
        lease.guard()
        commit = github.request('create_commit',payload={'message':'Publish approved collection posters',
            'tree':oid(created['sha']),'parents':[head]})
        branch_head = oid(commit['sha'])
        verify_branch(github,branch_head,expected)
        lease.validate()
        if prerequisite:
            prerequisite()
        if github.ref(BRANCH) != head:
            raise Failure('Default branch advanced before publishing branch',retry=True)
        try:
            github.request('create_ref',payload={'ref':'refs/heads/'+branch,'sha':branch_head})
        except Failure as error:
            if error.status not in {409,422}:
                raise
        branch_head = github.ref(branch)
    verify_branch(github,branch_head,expected)
    lease.validate()
    if prerequisite:
        prerequisite()
    if github.ref(BRANCH) != head or github.ref(branch) != branch_head:
        raise Failure('GitHub branch changed before opening the draft',retry=True)
    try:
        github.request('create_pull',payload={'head':branch,'base':BRANCH,'draft':True,
            'title':f"Publish {len(lease.batch['members'])} approved collection posters",
            'body':f'Poster Studio publication batch {lease.id}.'})
    except Failure as error:
        if error.status != 422:
            raise
    pull = github.find_pull(branch,None)
    if not pull:
        raise Failure('No draft receipt is visible yet',retry=True)
    if pull['head']['sha'] != branch_head or pull['draft'] is not True:
        raise Failure('GitHub pull request has an unexpected head or draft state')
    return pull


def reconcile(github, lease, pr, branch, expected):
    number = pr['number']
    head = oid(pr['head']['sha'])
    if (type(number) is not int or number < 1 or lease.pr not in (None,number)
            or lease.pr_head not in (None,head) or pr['head']['ref'] != branch
            or pr['head']['repo']['full_name'] != REPOSITORY or pr['base']['ref'] != BRANCH
            or pr['base']['repo']['full_name'] != REPOSITORY):
        raise Failure('GitHub pull request identity differs from the approved batch')
    check_pull_diff(github, pr, expected)
    verify_branch(github,head,expected)
    base,tree = github.head(BRANCH)
    files = [file for member in lease.batch['members'] for file in member_files(member)]
    if pr['state'] == 'open' and pr['merged'] is False:
        current,occupied = destinations(github,[file['destination'] for file in files])
        if base != current:
            raise Failure('Default branch advanced during reconciliation',retry=True)
        if github.ref(branch) != head or not all(matches_destination(file,occupied) for file in files):
            raise Failure('Open pull request or destination changed')
        lease.finish('pr_open',pr=number,head=head)
        return
    if pr['state'] == 'closed' and pr['merged'] is False:
        lease.finish('needs_attention',pr=number,head=head,error='Draft closed without a merge')
        return
    if pr['state'] != 'closed' or pr['merged'] is not True or not pr['merged_at']:
        raise Failure('GitHub merge has not been confirmed',retry=True)
    merge = oid(pr['merge_commit_sha'])
    history = github.request('compare',merge+'...'+base,params={'per_page':1})
    if history['status'] not in {'ahead','identical'} or history['merge_base_commit']['sha'] != merge:
        raise Failure('GitHub merge is not reachable from the default branch')
    verified = {member['id']: base for member in lease.batch['members']}
    for file in files:
        path = file['destination']
        if file.get('deferred'):
            if path in expected:
                file = expected[path][0]
            elif file['previous']:
                file = dict(file, change='unchanged')
                if 'sha256' in file['previous']:
                    file.update(size=file['previous']['size'], sha256=file['previous']['sha256'])
            else:
                raise Failure('A planned calendar artwork is missing from the publication')
        if file.get('change') == 'unchanged':
            blob = file['previous']['blob']
            matched = github.lookup(tree, path) == blob
            if matched and 'sha256' in file:
                matched = hashlib.sha256(github.contents(blob, file['size'])).hexdigest() == file['sha256']
        else:
            _, _, blob = expected[path]
            if blob is None:
                matched = not github.path_present(tree, path)
            else:
                matched = (github.lookup(tree, path) == blob
                           and hashlib.sha256(github.contents(blob, file['size'])).hexdigest() == file['sha256'])
        if not matched:
            verified.pop(file['id'], None)
    lease.validate()
    if github.ref(BRANCH) != base:
        raise Failure('Default branch advanced during merge verification',retry=True)
    complete = len(verified) == len(lease.batch['members'])
    lease.finish('published' if complete else 'needs_attention',pr=number,head=head,merge=merge,
                 verified=verified,error=None if complete else 'Some merged paths differ from the approved changes')


def catalog_edits(github, tree, members, store):
    try:
        snapshot = catalog.snapshot(github, tree)
        if members[0].get('country_settings'):
            from .country_settings import changes

            return changes(github, tree, snapshot, members, store)
        if members[0].get('aspect_color'):
            from .aspect_settings import changes

            return changes(github, tree, snapshot, members)
        if (members[0].get('separator_settings')
                or members[0].get('series_add', {}).get('scope', {}).get('category') == 'separators'):
            from .separator_groups import catalog_changes
            return catalog_changes(github, tree, snapshot, members)
        if members[0].get('series_add') or members[0].get('chart_settings'):
            from .series_groups import catalog_changes
            return catalog_changes(github, tree, snapshot, members, store)
        if members[0].get('award_settings'):
            from .award_groups import catalog_changes
            return catalog_changes(github, tree, snapshot, members, store)
        if members[0].get('rating_settings'):
            from .rating_groups import catalog_changes

            return catalog_changes(github, tree, snapshot, members, store)
        if members[0].get('era_settings'):
            from .era_groups import catalog_changes

            return catalog_changes(github, tree, snapshot, members)
        if members[0].get('catalog_add'):
            from . import catalog_addition

            return catalog_addition.changes(github, tree, snapshot, members, store)
        if members[0].get('rename'):
            from . import catalog_rename

            return catalog_rename.changes(github, tree, snapshot, members)
        return catalog.changes(snapshot, members)
    except Invalid as error:
        raise Failure(str(error)) from None
    except (OSError, BulkError, ValueError, KeyError, TypeError, catalog.yaml.YAMLError, RecursionError):
        raise Failure('Could not verify the live catalog for the approved change') from None


def catalog_expected(edits):
    return {path: ({'previous': {'blob': previous} if previous else None}, data, blob_sha(data))
            for path, (previous, data) in edits.items()}


def verify_catalog_branch(github, branch_head, members, store):
    commit = github.commit(branch_head)
    parents = commit['parents']
    if len(parents) != 1:
        raise Failure('Catalog retirement branch contains unexpected commits')
    parent = github.commit(oid(parents[0]['sha']))
    edits = catalog_edits(github, parent['tree']['sha'], members, store)
    if not edits:
        raise Failure('Catalog draft contains no approved edits')
    expected = catalog_expected(edits)
    verify_branch(github, branch_head, expected)
    return expected


def stage_catalog(github, lease, branch, head, tree, edits, members):
    expected = catalog_expected(edits)
    title = {
        'rename': 'Rename approved poster catalog entries',
        'retirement': 'Retire approved poster catalog entries',
        'catalog_add': 'Add approved poster catalog entries',
        'era_settings': 'Update approved Year and Decade settings',
        'aspect_color': 'Update approved Aspect background colors',
        'rating_settings': 'Update approved content rating artwork settings',
        'award_settings': 'Update approved award family artwork settings',
        'series_add': 'Add approved family poster series',
        'chart_settings': 'Update approved chart family artwork settings',
        'separator_settings': 'Update approved separator captions',
        'country_settings': 'Update approved Country poster pairs',
    }[catalog_operation(members[0])]
    try:
        branch_head = github.ref(branch)
    except Failure as error:
        if error.status != 404:
            raise
        branch_head = None
    if branch_head is None:
        changes = []
        for path, (_, data, sha) in expected.items():
            lease.validate()
            blob = github.request('create_blob', payload={
                'encoding': 'base64', 'content': base64.b64encode(data).decode('ascii')})
            if blob['sha'] != sha:
                raise Failure('Retired catalog blob differs from the approved edit')
            changes.append({'path': path, 'mode': '100644', 'type': 'blob', 'sha': sha})
        lease.guard()
        created = github.request('create_tree', payload={'base_tree': tree, 'tree': changes})
        lease.guard()
        commit = github.request('create_commit', payload={'message': title,
                                'tree': oid(created['sha']), 'parents': [head]})
        branch_head = oid(commit['sha'])
        verify_catalog_branch(github, branch_head, members, lease.store)
        lease.validate()
        if github.ref(catalog.BRANCH) != head:
            raise Failure('DIC main advanced before creating the retirement branch', retry=True)
        try:
            github.request('create_ref', payload={'ref': 'refs/heads/' + branch, 'sha': branch_head})
        except Failure as error:
            if error.status not in {409, 422}:
                raise
        branch_head = github.ref(branch)
    verify_catalog_branch(github, branch_head, members, lease.store)
    lease.validate()
    if github.ref(catalog.BRANCH) != head or github.ref(branch) != branch_head:
        raise Failure('DIC branch changed before opening the retirement draft', retry=True)
    try:
        github.request('create_pull', payload={'head': branch, 'base': catalog.BRANCH, 'draft': True,
                       'title': title,
                       'body': f'Poster Studio publication batch {lease.id}. The artwork draft follows verification of this merge.'})
    except Failure as error:
        if error.status != 422:
            raise
    pull = github.find_pull(branch, None)
    if not pull:
        raise Failure('Catalog draft is not visible yet', retry=True)
    if pull['head']['sha'] != branch_head or pull['draft'] is not True:
        raise Failure('Catalog draft has an unexpected head or draft state')
    return pull


def update_catalog(github, lease, members):
    prefix = {'rename': 'rename', 'retirement': 'retire', 'catalog_add': 'add', 'era_settings': 'era', 'aspect_color': 'aspect', 'rating_settings': 'rating', 'country_settings': 'country', 'award_settings': 'award', 'series_add': 'series', 'chart_settings': 'chart', 'separator_settings': 'separator'}[catalog_operation(members[0])]
    branch = f'poster-studio/{prefix}-' + lease.id
    receipt = lease.catalog_receipt()
    pull = github.find_pull(branch, receipt['pr'] if receipt else None)
    head, tree = github.head(catalog.BRANCH)
    if pull is None:
        if receipt:
            raise Failure('The recorded catalog pull request is unavailable')
        edits = catalog_edits(github, tree, members, lease.store)
        if not edits:
            return head
        pull = stage_catalog(github, lease, branch, head, tree, edits, members)

    number, branch_head = pull['number'], oid(pull['head']['sha'])
    if (type(number) is not int or number < 1
            or (receipt and (receipt['pr'], receipt['head']) != (number, branch_head))
            or pull['head']['ref'] != branch or pull['head']['repo']['full_name'] != catalog.REPOSITORY
            or pull['base']['ref'] != catalog.BRANCH or pull['base']['repo']['full_name'] != catalog.REPOSITORY):
        raise Failure('Catalog pull request identity differs from the authorized retirement')
    expected = verify_catalog_branch(github, branch_head, members, lease.store)
    check_pull_diff(github, pull, expected)
    lease.record_catalog(number, branch_head)
    if pull['state'] == 'open' and pull['merged'] is False:
        if github.ref(branch) != branch_head:
            raise Failure('Catalog draft branch changed')
        # Validate the current definitions even while the reviewed changes await merge.
        catalog_edits(github, tree, members, lease.store)
        return False
    if pull['state'] == 'closed' and pull['merged'] is False:
        raise Failure('Draft closed without a merge' if prefix in {'award', 'series', 'chart'} else 'Catalog retirement draft closed without a merge')
    if pull['state'] != 'closed' or pull['merged'] is not True or not pull['merged_at']:
        raise Failure('Catalog retirement merge has not been confirmed', retry=True)
    merge = oid(pull['merge_commit_sha'])
    history = github.request('compare', merge + '...' + head, params={'per_page': 1})
    if history['status'] not in {'ahead', 'identical'} or history['merge_base_commit']['sha'] != merge:
        raise Failure('Catalog retirement merge is not reachable from DIC main', retry=True)
    if catalog_edits(github, tree, members, lease.store):
        if prefix in {'add', 'rename', 'era', 'aspect', 'rating', 'country', 'award', 'series', 'chart'}:
            raise Failure('DIC main does not contain the approved catalog change')
        raise Failure('DIC main still contains a reference to the approved deletion')
    if github.ref(catalog.BRANCH) != head:
        raise Failure('DIC main changed during retirement verification', retry=True)
    return head


def run_once(store, github, catalog_github=None):
    lease = work(store)
    if lease is None:
        return False
    try:
        lease.validate()
        expected = files_for(lease)
        branch = 'poster-studio/' + lease.id
        pr = github.find_pull(branch,lease.pr)
        prerequisite = None
        catalog_members = [member for member in lease.batch['members'] if catalog_operation(member)]
        if catalog_members:
            if catalog_github is None:
                raise Failure('The publisher needs write access to the DIC repository for catalog changes')
            if pr is None:
                files = [file for member in catalog_members for file in member_files(member)]
                _, occupied = destinations(github, [file['destination'] for file in files])
                if not all(matches_destination(file, occupied) for file in files):
                    raise Failure('An approved artwork path changed before the catalog update')
            if (catalog_members[0].get('catalog_add') or catalog_members[0].get('series_add')) and pr is None:
                validate_artwork_text(lease)
            try:
                catalog_head = update_catalog(catalog_github, lease, catalog_members)
            except Failure as error:
                if error.status in {401, 403, 404} and not error.retry:
                    raise Failure('Verify that the publisher token has DIC Contents and Pull requests access') from None
                raise
            if not catalog_head:
                lease.finish('publishing')
                return True

            def prerequisite():
                if catalog_github.ref(catalog.BRANCH) != catalog_head:
                    raise Failure('DIC main advanced before opening the artwork draft', retry=True)

        if pr is None and not expected and catalog_members and all(
                (member.get('era_settings') or member.get('rating_settings') or member.get('award_settings') or member.get('chart_settings') or member.get('series_add') or member.get('separator_settings')) for member in lease.batch['members']):
            files = [file for member in catalog_members for file in member_files(member)]
            head, occupied = destinations(github, [file['destination'] for file in files])
            if not all(matches_destination(file, occupied) for file in files):
                raise Failure('A calendar artwork path changed during publication')
            lease.validate()
            if prerequisite:
                prerequisite()
            if github.ref(BRANCH) != head:
                raise Failure('Default branch advanced during verification', retry=True)
            lease.finish('published', verified={member['id']: head for member in catalog_members})
            return True
        if pr is None:
            pr = stage(github,lease,branch,expected,prerequisite=prerequisite)
        reconcile(github,lease,pr,branch,expected)
    except (Failure, Invalid, OSError, BulkError, GitHubError, KeyError, TypeError, ValueError) as error:
        message = str(error) if isinstance(error,Failure) else 'Publication evidence is unavailable or changed'
        retry = isinstance(error,Failure) and error.retry
        LOGGER.warning('%s',message)
        try:
            lease.finish('publishing' if retry else 'needs_attention',error=message)
        except Invalid:
            LOGGER.info('Publication lease changed before recording the result')
    return True


def main():
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
    token_file = Path(os.environ['POSTER_GITHUB_TOKEN_FILE'])
    token = token_file.read_text(encoding='utf-8').strip()
    if not 20 <= len(token) <= 4096 or not re.fullmatch(r'[A-Za-z0-9_.-]+',token):
        raise SystemExit('GitHub credential is invalid')
    store = Store(os.environ['POSTER_STORAGE'])
    with requests.Session() as session, requests.Session() as catalog_session:
        github = GitHub(token,session)
        dic = GitHub(token, catalog_session, catalog_repository=True)
        while True:
            if not run_once(store,github,dic):
                time.sleep(10)


if __name__ == '__main__':
    main()
