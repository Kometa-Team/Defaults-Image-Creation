"""Exact source-only successor; historical receipts and authority stay unchanged."""
from functools import lru_cache
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import subprocess
from threading import get_ident

from ci.people_storage_maintenance import regular
from ci.people_collection_maintenance import _head

ROOT=Path(__file__).resolve().parents[1]
BASE='d09e0170a73f473ba66d57c49c45590a242ba4ed'
RECEIPT='ci/people-source-only-v1.json'
PIN='0a82e18749bdc6007663cb7d68c0a321b8de2beda78ef24359ca708829271118'
PEOPLE_HEAD='10133c0a8bdc840390b10a23abe479be4c88b633'
BSG_RECEIPT='ci/catalog-bsg-proper-successor-v1.json'
BSG_PIN='22d86becd4559484f78f13c8b18f435dd6bbeee4b328df5d046f63de2fcc4418'
BSG_MEMBERS=frozenset(('create_defaults/bulk/catalog/index-v1.json',
    'create_defaults/bulk/catalog/playlist.yml','create_defaults/bulk/catalog/reservations-v1.json',
    'ci/dependency_tests/test_catalog_reservations_maintenance.py',
    'ci/dependency_tests/test_catalog_data_maintenance.py','ci/dependency_tests/test_playlist_v2_maintenance.py',
    'ci/dependency_tests/test_phase6_playlist_maintenance.py','create_defaults/phase6/render_review.py',
    'create_defaults/phase6/tests/test_historical_catalog.py','create_defaults/phase6/tests/test_playlist_pilot.py'))
OWNER='ci/people_source_maintenance.py'
ENTRY='ci/phase6_playlist_maintenance.py'
_ACTIVE=ContextVar('source_only_verification_owner',default=None)
MEMBERS=frozenset((
    'create_people_posters/audit_people_images.py',
    'create_people_posters/create_people_poster.py',
    'create_people_posters/find_and_download_missing_people.py',
    'create_people_posters/image_check.py',
    'create_people_posters/orchestrator.py',
    'create_people_posters/people_batch_safety.py',
    'create_people_posters/people_github.py',
    'create_people_posters/people_remote_inventory.py',
    'create_people_posters/people_workspaces.py',
    'create_people_posters/publish_people_github.py',
    'create_people_posters/recover_edge_chops.py',
    'create_people_posters/sel_remove_bg.py',
    'create_people_posters/sync_people_images.py',
    'create_people_posters/tmdb_people.py',
    'create_people_posters/tests/test_people_source_only.py',
    'create_people_posters/tests/test_people_api_orchestrator.py',
    'create_people_posters/tests/test_people_pipeline_failures.py',
    'create_people_posters/tests/test_background_orchestrator.py',
    'create_people_posters/tests/test_people_startup_retention.py',
    'create_people_posters/SOURCE_ONLY.md',
    'create_people_posters/reliability_tests/test_tree_diagnostic.py',
    'create_people_posters/tests/test_background_sync.py',
    'create_people_posters/bulk/Dockerfile',
    'create_people_posters/unicode/runtime-source-only-v1.json',
    'create_people_posters/unicode/tests/test_unicode_successor.py',
    'ci/people_unicode_maintenance.py',
    'ci/people_publication_maintenance.py',
    'ci/people_readme_maintenance.py',
    'ci/phase5_m7_maintenance.py',
    'ci/phase5_m6_maintenance.py',
    'ci/publication_tests/test_git_publication_maintenance.py',
    'ci/publication_tests/test_git_recovery_maintenance.py',
    'ci/unicode_tests/test_people_unicode_maintenance.py',
    'ci/dependency_tests/test_phase6_playlist_maintenance.py',
    'ci/dependency_tests/test_catalog_reservations_maintenance.py',
    'ci/dependency_tests/test_catalog_data_maintenance.py',
    'ci/dependency_tests/test_phase5_m7_followup.py',
    'ci/dependency_tests/test_phase5_m5_maintenance.py',
))

def sha(raw):return hashlib.sha256(raw.replace(b'\r\n',b'\n')).hexdigest()
def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=True,allow_nan=False,separators=(',',':')).encode()).hexdigest()
def scope_members():return MEMBERS|{RECEIPT,OWNER,ENTRY}
def git(*args,data=None):
    result=subprocess.run(['git',*args],cwd=ROOT,input=data,capture_output=True,timeout=180)
    if result.returncode:raise ValueError('Cannot authenticate source-only successor history')
    return result.stdout

@lru_cache(maxsize=16)
def objects(head):
    trees=[];oids=set()
    for commit in (BASE,head):
        tree={}
        for row in filter(None,git('ls-tree','-r','-z',commit,'--',*sorted(scope_members())).split(b'\0')):
            metadata,name=row.split(b'\t');mode,kind,oid=metadata.decode().split();name=name.decode('utf8')
            if mode!='100644' or kind!='blob':raise ValueError('Source-only successor requires regular Git files')
            tree[name]=oid;oids.add(oid)
        trees.append(tree)
    payload=git('cat-file','--batch',data=b''.join((oid+'\n').encode() for oid in sorted(oids)))
    blobs={};offset=0
    for expected in sorted(oids):
        end=payload.index(b'\n',offset);oid,kind,length=payload[offset:end].decode().split();offset=end+1
        size=int(length)
        if oid!=expected or kind!='blob' or not 0<size<4*1024**2:raise ValueError('Invalid source-only Git object')
        raw=payload[offset:offset+size];offset+=size+1
        if hashlib.sha1(b'blob '+str(size).encode()+b'\0'+raw).hexdigest()!=oid:raise ValueError('Changed source-only Git object')
        blobs[oid]=raw
    if offset!=len(payload):raise ValueError('Extra source-only Git object bytes')
    return tuple(tuple((name,blobs[oid]) for name,oid in tree.items()) for tree in trees)

@lru_cache(maxsize=16)
def immutable(head):
    git('merge-base','--is-ancestor',BASE,head)
    before,current=map(dict,objects(head))
    value=json.loads(current[RECEIPT])
    if (fingerprint(value)!=PIN or set(value['files'])!=MEMBERS or value['baseline_commit']!=BASE
            or value['publication_authorized'] is not False or value['version']!=1):
        raise ValueError('Changed exact source-only receipt')
    rows=git('diff','--raw','--no-abbrev','--no-renames','-z',BASE,head).split(b'\0')
    if rows[-1]!=b'' or len(rows)!=2*len(scope_members())+1:raise ValueError('Incomplete source-only successor diff')
    seen=set()
    for offset in range(0,len(rows)-1,2):
        fields=rows[offset].split();name=rows[offset+1].decode('utf8')
        if (name not in scope_members() or name in seen or len(fields)!=5 or fields[1]!=b'100644'
                or fields[0]!=(b':100644' if name in before else b':000000')
                or fields[4]!=(b'M' if name in before else b'A')):
            raise ValueError('Unapproved source-only successor path, mode or operation')
        seen.add(name)
    if seen!=scope_members() or set(current)!=scope_members():raise ValueError('Missing source-only successor member')
    for name,binding in value['files'].items():
        if (set(binding)!={'before_sha256','sha256'} or sha(current[name])!=binding['sha256']
                or (sha(before[name]) if name in before else None)!=binding['before_sha256']):
            raise ValueError('Changed committed source-only predecessor or successor: '+name)
    return value,tuple(sorted(before.items())),tuple(sorted((name,sha(raw)) for name,raw in current.items()))

def verify(root=ROOT):
    if Path(root).resolve()!=ROOT.resolve():raise ValueError('Foreign source-only checkout')
    head=_head(ROOT)
    git('merge-base','--is-ancestor',PEOPLE_HEAD,head)
    value,before,current=immutable(PEOPLE_HEAD)
    bsg=json.loads(regular(ROOT,BSG_RECEIPT).read_bytes())
    if (fingerprint(bsg)!=BSG_PIN or set(bsg['members'])!=BSG_MEMBERS
            or bsg['publication_authorized'] is not False):
        raise ValueError('Changed exact BSG successor receipt')
    allowed=BSG_MEMBERS|{ENTRY,OWNER,BSG_RECEIPT}
    # The receipt authenticates these historical members, not every future
    # file in the repository. Keep the exact mode, membership and physical
    # checks below while allowing unrelated commits to coexist with the proof.
    rows=git('diff','--raw','--no-abbrev','--no-renames','-z',PEOPLE_HEAD,head,
             '--',*sorted(allowed)).split(b'\0')
    if rows[-1]!=b'' or len(rows)!=2*len(allowed)+1:raise ValueError('Incomplete combined successor diff')
    seen=set()
    for offset in range(0,len(rows)-1,2):
        fields=rows[offset].split();name=rows[offset+1].decode('utf8')
        if (name not in allowed or name in seen or len(fields)!=5 or fields[1]!=b'100644'
                or fields[0]!=(b':000000' if name==BSG_RECEIPT else b':100644')
                or fields[4]!=(b'A' if name==BSG_RECEIPT else b'M')):
            raise ValueError('Unapproved combined successor path, mode or operation')
        seen.add(name)
    if seen!=allowed:raise ValueError('Missing combined successor member')
    git('diff','--exit-code',head,'--',*sorted(BSG_MEMBERS))
    for name,binding in bsg['members'].items():
        if sha(regular(ROOT,name).read_bytes())!=binding['sha256']:
            raise ValueError('Changed physical BSG successor: '+name)
    if fingerprint(json.loads(regular(ROOT,RECEIPT).read_bytes()))!=PIN:raise ValueError('Changed physical source-only receipt')
    for name,expected in current:
        if name in BSG_MEMBERS:expected=bsg['members'][name]['sha256']
        if name in {ENTRY,OWNER}:expected=sha(git('show',head+':'+name))
        if sha(regular(ROOT,name).read_bytes())!=expected:raise ValueError('Changed physical source-only successor: '+name)
    if _head(ROOT)!=head:raise ValueError('HEAD moved during source-only verification')
    return value,dict(before)

def _metadata(root=ROOT):
    active=_ACTIVE.get()
    if active is None:return verify(root)
    key,alive,head,entry=active
    if (not alive[0] or key!=(str(Path(root).resolve()),get_ident())
            or Path(root).resolve()!=ROOT.resolve() or _head(ROOT)!=head):
        raise ValueError('Expired, foreign or changed source-only verification owner')
    return entry

@contextmanager
def invocation(root=ROOT):
    # Only synchronous nested proof work shares this witness. Public verify()
    # stays fresh, projections reread their input, and closing checks every file.
    if Path(root).resolve()!=ROOT.resolve():raise ValueError('Foreign source-only checkout')
    if _ACTIVE.get() is not None:
        _metadata(root)
        yield
        return
    head=_head(ROOT)
    value,before=verify(root)
    entry=json.loads(json.dumps(value)),dict(before)
    alive=[True]
    token=_ACTIVE.set(((str(ROOT.resolve()),get_ident()),alive,head,entry))
    try:
        yield
        if _head(ROOT)!=head or verify(root)!=entry:
            raise ValueError('Changed closing source-only proof or HEAD')
    finally:
        alive[0]=False
        _ACTIVE.reset(token)

def historical_bytes(root,name,current):
    if name not in MEMBERS:return current
    value,before=_metadata(root);binding=value['files'][name]
    actual=regular(ROOT,name).read_bytes()
    approved=json.loads(regular(ROOT,BSG_RECEIPT).read_bytes())['members']
    successor=approved[name]['sha256'] if name in approved else binding['sha256']
    if sha(actual)!=successor:raise ValueError('Changed source-only projection input: '+name)
    return before.get(name,current) if sha(current)==successor else current

def selected_hash(name,expected):
    if name not in MEMBERS:return expected
    value,_=_metadata();binding=value['files'][name]
    approved=json.loads(regular(ROOT,BSG_RECEIPT).read_bytes())['members']
    if name in approved and expected in {binding['before_sha256'],binding['sha256']}:
        return approved[name]['sha256']
    return binding['sha256'] if expected==binding['before_sha256'] else expected

def test_ids():return list(verify()[0]['pytest_ids'])
