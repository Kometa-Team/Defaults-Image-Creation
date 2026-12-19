"""Guided submissions use exact approvals and the durable draft publisher."""

import hashlib
import json
from io import BytesIO
import re
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote, urlencode

from PIL import Image, ImageDraw, PngImagePlugin
import pytest
import requests
from werkzeug.datastructures import FileStorage, MultiDict

from create_defaults.bulk.remote import GitHubError
from poster_server import guided, replacement
from poster_server.adapters import fingerprint, template_matches
from poster_server.app import create_app
from poster_server.artwork import paths as companion_paths
from poster_server.logscan_identity import LogscanIdentity
from poster_server.publication_queue import receipts, retry
from poster_server.publisher import run_once
from poster_server.replacement import raw_image
from poster_server.storage import MAX_UPLOAD, Store

from test_publisher import GitHubFixture, MERGE, image_bytes

ORIGIN = 'https://localhost'
ACTION = 'genre/Action.jpg'
PLAYLIST = 'playlist/Arrowverse (Timeline Order).jpg'
RETIRED = 'genre/Retired example.jpg'
MAINTAINER = {'id': '22', 'name': 'Reviewer', 'maintainer': True}


def field(response, name):
    assert response.status_code == 200, response.text
    return re.search(fr'name="{name}" value="([^"]+)"'.encode(),response.data)[1].decode()


def logo(*, transparent=True, padding=0):
    out = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    if padding:
        metadata.add_text('fixture', 'x' * padding)
    with Image.new('RGBA' if transparent else 'RGB',(640,320)) as image:
        ImageDraw.Draw(image).ellipse((40,35,600,285),fill=(235,186,94,255))
        image.save(out,'PNG',pnginfo=metadata)
    out.seek(0)
    return out,'logo.png'


class Studio:
    def __init__(self, app, remote):
        self.store = app.extensions['poster_store']
        self.remote = remote
        self.author = app.test_client()
        self.reviewer = app.test_client()
        self.author.set_cookie('session','author')
        self.reviewer.set_cookie('session','reviewer')

    def create(self, action, category, selection, **data):
        endpoint = f'/posters/new?action={action}&category={category}'
        if selection == 'unmapped':
            endpoint += '&propose=1'
        elif action == 'add':
            endpoint += '&catalog=1'
        if action == 'replace':
            endpoint += f'&poster={selection}'
        page = self.author.get(endpoint,base_url=ORIGIN)
        if action == 'replace':
            data['published_blob'] = field(page,'published_blob')
            data.setdefault('filename_action', 'keep')
        return self.author.post(endpoint,base_url=ORIGIN,data=dict(csrf=field(page,'csrf'),selection=selection,**data))

    def submit(self, path, *, render=False):
        identity = path.rsplit('/',1)[1]
        if render:
            # The hosted view always establishes a session CSRF token via the form.
            page = self.author.get(path,base_url=ORIGIN)
            outcome = self.author.post(path+'/process',base_url=ORIGIN,data={'csrf':field(page,'csrf')})
            assert outcome.status_code == 302, outcome.text
            assert self.store.inspect(identity)['status'] == 'preview', self.store.inspect(identity)['report']
            artifact = self.author.get(path+'/1/poster',base_url=ORIGIN)
            assert artifact.status_code == 200
            with Image.open(BytesIO(artifact.data)) as image:
                assert (image.format,image.size) == ('JPEG',(2000,3000))
        page = self.author.get(path,base_url=ORIGIN)
        data = {key:field(page,key) for key in ('csrf','revision','binding')}
        outcome = self.author.post(path+'/decide',base_url=ORIGIN,data=dict(data,decision='submit'))
        assert outcome.status_code == 302, outcome.text
        return identity

    def decision(self, path, *, page=None):
        if page is None:
            page = self.reviewer.get(path,base_url=ORIGIN)
        data = {key:field(page,key) for key in ('csrf','revision','binding','target')}
        return self.reviewer.post(path+'/decide',base_url=ORIGIN,data=dict(data,decision='approved'))

    def bulk_approve(self, identity):
        page = self.reviewer.get('/posters/publication', base_url=ORIGIN)
        assert page.status_code == 200, page.text
        values = re.findall(r'name="approve_selection" value="([^"]+)"', page.text)
        token = next(value for value in values if value.startswith(identity + ':'))
        result = self.reviewer.post('/posters/publication', base_url=ORIGIN,
                                    data=dict(csrf=field(page, 'csrf'), approval='approve', approve_selection=token))
        assert result.status_code == 200 and self.store.item(identity)['status'] == 'approved', result.text
        return result

    def plan(self, identity):
        page = self.reviewer.get('/posters/publication',base_url=ORIGIN)
        self.fields = dict(csrf=field(page,'csrf'),scope='selected',poster=identity)
        return self.reviewer.post('/posters/publication',base_url=ORIGIN,data=self.fields)

    def confirm(self, page):
        confirmed = self.reviewer.post('/posters/publication',base_url=ORIGIN,
                                       data=dict(self.fields,confirm=field(page,'confirm')))
        assert confirmed.status_code == 302, confirmed.text

    def due(self):
        with self.store.db() as db:
            db.execute('UPDATE poster_batches SET available=0')

    def draft_and_restart(self):
        assert run_once(self.store,self.remote)
        assert self.remote.pr_writes == 1
        self.due()
        self.store = Store(self.store.root)
        assert run_once(self.store,self.remote)
        assert (self.remote.pr_writes,self.remote.ref_writes) == (1,1)
        record, = receipts(self.store)
        assert record['state'] == 'pr_open' and record['pr'] == 3

    def merge(self):
        self.remote.default = MERGE
        self.remote.pull.update(state='closed',merged=True,merged_at='2026-12-15T12:00:00Z',merge_commit_sha=MERGE)
        self.due()
        assert run_once(self.store,self.remote)
        return receipts(self.store)[0]


@pytest.fixture
def studio(tmp_path,monkeypatch):
    guided.invalidate_replacement_inventory()
    remote = GitHubFixture()
    monkeypatch.setenv('POSTER_PUBLICATION_ENABLED','1')
    for module in ('guided','publication_plan','replacement'):
        monkeypatch.setattr(f'poster_server.{module}.ReadOnlyGitHub',lambda **kwargs: remote)
    monkeypatch.setattr('poster_server.replacement.raw_image', lambda *args: None)
    monkeypatch.setattr(LogscanIdentity,'actor',lambda self,cookie,*,read_only=False: (
        (200,MAINTAINER if cookie == 'reviewer' else {'id':'11','name':'Contributor','maintainer':False})
        if cookie in {'author','reviewer'} else (401,None)
    ))
    app = create_app(tmp_path/'studio',url_prefix='/posters',secure_cookie=True,logscan_origin='https://logscan.example')
    return Studio(app,remote)


def test_detail_approval_rechecks_destination_after_review(studio):
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    saved = studio.create('add', 'genre', key, source=logo())
    assert saved.status_code == 302, saved.text
    identity = studio.submit(saved.location, render=True)
    combined = studio.reviewer.get(saved.location, base_url=ORIGIN)
    assert b'>Approve</button>' in combined.data
    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    refused = studio.decision(saved.location, page=combined)
    assert refused.status_code == 409
    assert b'canonical destination changed' in refused.data
    assert studio.store.item(identity)['status'] == 'ready_for_review'


@pytest.mark.parametrize(('action','category','path'),[('add','genre',ACTION),('replace','playlist',PLAYLIST)])
@pytest.mark.parametrize('own_submission', [False, True], ids=['contributor', 'maintainer'])
def test_guided_render_draft_restart_and_merge(studio,action,category,path,own_submission):
    if own_submission:
        studio.author = studio.reviewer
    start = studio.author.get('/posters/new',base_url=ORIGIN)
    assert b'What do you want to do?' in start.data
    assert all(label.encode() in start.data for label in guided.ACTIONS.values())
    companions = companion_paths(path)
    if action == 'replace':
        studio.remote.put(path,image_bytes('JPEG','green'))
        for destination in companions.values():
            studio.remote.put(destination, logo(padding=12)[0].getvalue())
    selection = next(key for key,(_,destination) in guided.catalog_targets(category).items() if destination == path)
    additions = {'background':'#274F42','caption':'PROPER VIEWING ORDER'} if category == 'playlist' else {}
    if action == 'replace' and category == 'playlist':
        undecided = studio.create(action, category, selection, source=logo(), filename_action='', **additions)
        assert undecided.status_code == 409 and b'The caption changed' in undecided.data
    response = studio.create(action,category,selection,source=logo(),**additions)
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location,render=True)
    if action == 'replace':
        request = studio.store.inspect(identity)['request']
        assert request['caption'] == 'PROPER VIEWING ORDER'
        assert request['guided']['destination'] == path
    details = studio.author.get(response.location, base_url=ORIGIN)
    assert (b'Maintainer decision' in details.data) == own_submission
    queue = studio.reviewer.get('/posters/', base_url=ORIGIN)
    selection_page = studio.reviewer.post('/posters/submissions/selection', base_url=ORIGIN, data={
        'csrf': field(queue, 'csrf'), 'operation': 'review', 'submission': identity + ':1',
    })
    assert b'Review changes' in selection_page.data
    review = studio.reviewer.get(response.location+'/destination',base_url=ORIGIN)
    assert (b'Current artwork' in review.data) == (action == 'replace')
    assert b'Proposed artwork' in review.data
    for asset, destination in companions.items():
        assert destination.encode() in review.data
        image = studio.reviewer.get(response.location + '/1/' + asset, base_url=ORIGIN)
        assert image.mimetype == 'image/png'
        with Image.open(BytesIO(image.data)) as artwork:
            if asset != 'logo':
                width, height = (285, 85) if asset == 'standard' else (440, 100)
                assert artwork.width <= width and artwork.height <= height
                assert artwork.width == width or artwork.height == height
    ambiguous = MultiDict((key, field(review, key)) for key in ('csrf', 'revision', 'binding', 'target'))
    ambiguous.add('decision', 'approved')
    ambiguous.add('decision', 'rejected')
    rejected = studio.reviewer.post(response.location + '/decide', base_url=ORIGIN, data=ambiguous)
    assert rejected.status_code == 409
    assert b'Choose exactly one review decision' in rejected.data
    assert studio.store.inspect(identity)['status'] == 'ready_for_review'
    combined = studio.reviewer.get(response.location, base_url=ORIGIN)
    assert b'>Approve</button>' in combined.data and b'Review destination' not in combined.data
    assert b'Artwork files' in combined.data
    for negative_decision in ('changes_requested', 'rejected'):
        blank = studio.reviewer.post(response.location + '/decide', base_url=ORIGIN, data={
            **{key: field(combined, key) for key in ('csrf', 'revision', 'binding')},
            'decision': negative_decision, 'reason': '   ',
        })
        assert blank.status_code == 409
        assert b'A reason is required for Request changes or Reject.' in blank.data
        assert b'Maintainer decision' in blank.data and b'Unable to complete this request' not in blank.data
        assert studio.store.item(identity)['status'] == 'ready_for_review'
    assert studio.decision(response.location,page=combined).status_code == 302
    item = studio.store.inspect(identity)
    assert (studio.store.history(identity)[-1]['actor'] == item['owner']) == own_submission
    with patch.dict('os.environ', {'POSTER_BATCH_MAX_FILES': '3'}):
        assert b'Approved artwork exceeds' in studio.plan(identity).data
    studio.confirm(studio.plan(identity))
    queue = studio.reviewer.get('/posters/',base_url=ORIGIN)
    assert (response.location + '/withdraw').encode() not in queue.data
    blocked = studio.reviewer.post(response.location+'/withdraw',base_url=ORIGIN,
                                   data=dict(csrf=field(review,'csrf'),revision=1))
    assert blocked.status_code == 409
    studio.draft_and_restart()
    approved = studio.store.inspect(identity)['artifact_hash']
    assert studio.remote.files.keys() == {path, *companions.values()}
    if action == 'replace':
        missing = companions['bigger']
        studio.remote.default_files.update({p: blob for p, blob in studio.remote.files.items() if p != missing})
        incomplete = studio.merge()
        assert incomplete['state'] == 'needs_attention'
        retry(studio.store, studio.store.logscan_user(MAINTAINER), incomplete['batch'])
    studio.remote.default_files.update(studio.remote.files)
    assert hashlib.sha256(studio.remote.blobs[studio.remote.files[path]]).hexdigest() == approved
    assert studio.merge()['state'] == 'published'
    page = studio.author.get(response.location,base_url=ORIGIN)
    assert b'GitHub PR #3' in page.data and b'Verified on Default-Images master' in page.data


def test_color_only_preview_preserves_published_companions(studio):
    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    companions = companion_paths(ACTION)
    originals = logo()[0].getvalue()
    for path in companions.values():
        studio.remote.put(path, originals)
    selection = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    saved = studio.create('replace', 'genre', selection, background='#78485A')
    assert saved.status_code == 302, saved.text
    identity = saved.location.rsplit('/', 1)[1]
    redirected = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN)
    revision_url = redirected.location
    revision_form = studio.author.get(revision_url, base_url=ORIGIN)
    studio.remote.put(companions['logo'], logo(padding=20)[0].getvalue())
    correction = studio.author.post(revision_url, base_url=ORIGIN, data={
        'csrf': field(revision_form, 'csrf'), 'selection': selection, 'caption': 'ACTION',
        'expected_revision': field(revision_form, 'expected_revision'),
        'published_blob': field(revision_form, 'published_blob'), 'background': '#78485A',
    })
    assert correction.status_code == 409 and b'The published logo changed' in correction.data
    assert studio.store.item(identity)['source_hash'] == hashlib.sha256(originals).hexdigest()
    studio.remote.put(companions['logo'], originals)

    studio.submit(saved.location, render=True)
    review = studio.reviewer.get(saved.location+'/destination', base_url=ORIGIN)
    assert review.data.count(b'Unchanged') == 3
    logo_path = saved.location + '/1/logo'
    from poster_server.replacement import ArtworkUnavailable
    with patch('poster_server.replacement.companion_image',
               side_effect=ArtworkUnavailable('Cannot load the reviewed PNG. Try again shortly.')):
        failed = studio.reviewer.get(logo_path, base_url=ORIGIN)
    assert failed.status_code == 503 and b'Try again shortly' in failed.data
    assert studio.reviewer.get(logo_path, base_url=ORIGIN).data == originals
    studio.remote.put(companions['standard'], logo(padding=12)[0].getvalue())
    stale = studio.decision(saved.location, page=review)
    assert stale.status_code == 409
    assert b'logo or overlay changed' in stale.data
    studio.remote.put(companions['standard'], originals)
    assert studio.decision(saved.location).status_code == 302
    studio.confirm(studio.plan(identity))
    studio.draft_and_restart()
    assert studio.remote.files.keys() == {ACTION}
    studio.remote.default_files.update(studio.remote.files)
    assert studio.merge()['state'] == 'published'


def test_queue_removal_respects_ownership_and_uses_display_names(studio):
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    author_post = studio.create('add','genre',key,source=logo())
    second_post = studio.create('add','genre',key,source=logo())
    reviewer = studio.reviewer
    studio.author = reviewer
    reviewer_post = studio.create('add','genre',key,source=logo())
    original_author = reviewer.application.test_client()
    original_author.set_cookie('session','author')

    own_queue = original_author.get('/posters/',base_url=ORIGIN)
    review_queue = reviewer.get('/posters/',base_url=ORIGIN)
    assert b'logscan:' not in review_queue.data
    assert b'Contributor' in review_queue.data and b'Reviewer' in review_queue.data
    csrf = field(own_queue,'csrf')
    assert original_author.post(reviewer_post.location+'/withdraw',base_url=ORIGIN,
                                data=dict(csrf=csrf,revision=1)).status_code == 403
    assert original_author.post(author_post.location+'/withdraw',base_url=ORIGIN,
                                data=dict(csrf=csrf,revision=2)).status_code == 409
    assert original_author.post(author_post.location+'/withdraw',base_url=ORIGIN,
                                data=dict(csrf=csrf,revision=1)).status_code == 302
    assert reviewer.post(second_post.location+'/withdraw',base_url=ORIGIN,
                         data=dict(csrf=field(review_queue,'csrf'),revision=1)).status_code == 302
    updated_queue = reviewer.get('/posters/',base_url=ORIGIN)
    assert second_post.location.encode() not in updated_queue.data
    assert reviewer_post.location.encode() in updated_queue.data
    detail = original_author.get(author_post.location,base_url=ORIGIN)
    assert b'Removed from Submissions' in detail.data and b'logscan:' not in detail.data


def test_corrected_replacement_keeps_logo_and_rejects_stale_form(studio, monkeypatch):
    monkeypatch.setattr('poster_server.caption_policy.synced_names', lambda: {})
    studio.remote.put(ACTION,image_bytes('JPEG','green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    created = studio.create('replace','genre',key,source=logo(),caption='Review CoMeDy',background='#445566')
    identity = created.location.rsplit('/',1)[1]
    old = studio.store.item(identity)
    detail = studio.author.get(created.location,base_url=ORIGIN)
    assert b'data-source-dialog="source-preview"' in detail.data
    assert b'data-preview-status' in detail.data and b'data-preview-title="Current artwork"' in detail.data
    route = f'/posters/new?revise={identity}'
    linked = studio.author.get(route,base_url=ORIGIN)
    form = studio.author.get(linked.location,base_url=ORIGIN)
    assert b'Save corrected revision' in form.data and b'value="#445566"' in form.data
    payload = dict(csrf=field(form,'csrf'),selection=key,published_blob=field(form,'published_blob'),
                   expected_revision=field(form,'expected_revision'),caption='Review dRaMa',background='#AABBCC',
                   filename_action='keep')
    saved = studio.author.post(linked.location,base_url=ORIGIN,data=payload)
    assert saved.location == created.location
    new = studio.store.item(identity)
    assert new['revision'] == 2 and new['source_hash'] == old['source_hash']
    assert new['request']['guided']['genre_frame'] == old['request']['guided']['genre_frame']
    assert new['request']['caption'] == 'REVIEW DRAMA'
    assert studio.author.post(linked.location,base_url=ORIGIN,data=payload).status_code == 409

    source = studio.store.directory(identity, 2) / 'source'
    source.write_bytes(b'changed bytes')
    fresh = studio.author.get(linked.location, base_url=ORIGIN)
    payload.update(csrf=field(fresh, 'csrf'), expected_revision=field(fresh, 'expected_revision'))
    blocked = studio.author.post(linked.location, base_url=ORIGIN, data=payload)
    assert blocked.status_code == 409
    assert b'The saved logo could not be verified' in blocked.data
    source.unlink()
    missing = studio.author.post(linked.location, base_url=ORIGIN, data=payload)
    assert missing.status_code == 409
    assert b'The saved logo could not be verified' in missing.data
    assert studio.store.item(identity)['revision'] == 2

    recovered = studio.author.post(linked.location, base_url=ORIGIN, data=dict(payload, source=logo()))
    assert recovered.status_code == 302
    assert studio.store.item(identity)['revision'] == 3

    reset_url = linked.location + '&reset=1'
    reset = studio.author.get(reset_url, base_url=ORIGIN)
    color, caption, _ = guided.replacement_defaults('genre', key)
    assert f'value="{color}"'.encode() in reset.data
    assert f'value="{caption}"'.encode() in reset.data
    assert studio.store.item(identity)['revision'] == 3
    payload.update(csrf=field(reset,'csrf'), expected_revision=field(reset,'expected_revision'),
                   caption=caption, background=color, published_blob=field(reset,'published_blob'))
    restored = studio.author.post(reset_url, base_url=ORIGIN, data=payload)
    assert restored.status_code == 302
    item = studio.store.item(identity)
    assert item['revision'] == 4 and item['request']['guided']['logo_source'] == 'catalog'
    assert 'genre_frame' not in item['request']['guided']
    assert item['source_hash'] == hashlib.sha256(guided.catalog_logo('genre', key).read_bytes()).hexdigest()


def test_genre_filename_follows_caption_and_checks_collisions(studio, monkeypatch):
    path = 'genre/Adult Cartoon.jpg'
    monster = 'genre/Monster.jpg'
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    original = studio.remote.default_files[path]
    studio.remote.put(monster, image_bytes('JPEG', 'red'))
    key = next(key for key, (_, destination) in guided.catalog_targets('genre').items() if destination == path)
    monkeypatch.setattr('poster_server.caption_policy.synced_names', lambda: {'studio_monster': 'STUDIO MONSTER'})

    page_url = f'/posters/new?action=replace&category=genre&poster={key}'
    page = studio.author.get(page_url, base_url=ORIGIN)
    assert b'data-genre-destination' in page.data and b'name="filename_action"' not in page.data
    collision = studio.create('replace', 'genre', key, caption='Monster', filename_action='keep', source=logo())
    assert collision.status_code == 409 and b'genre/Monster.jpg already exists' in collision.data
    studio.remote.put('genre/MONSTER.jpg', image_bytes('JPEG', 'blue'))
    alias = studio.create('replace', 'genre', key, caption='Monster', source=logo())
    assert alias.status_code == 409 and b'collision' in alias.data

    unsafe = studio.create('replace', 'genre', key, caption='Monster/Other', source=logo())
    assert unsafe.status_code == 409

    accented = studio.create('replace', 'genre', key, caption='cafe\u0301 STRA\u1e9eE', source=logo())
    assert accented.status_code == 302, accented.text
    accented_request = studio.store.item(accented.location.rsplit('/', 1)[1])['request']
    assert accented_request['caption'] == 'CAF\u00c9 STRA\u1e9eE'
    assert accented_request['guided']['destination'] == 'genre/CAF\u00c9 STRA\u1e9eE.jpg'
    guided.validate_filename_choice(accented_request)
    assert guided.new_genre_path('\u03aa\u0301\u03a1\u0399\u03a3', path) == 'genre/\u03aa\u0301\u03c1\u03b9\u03c2.jpg'

    draft = studio.create('replace', 'genre', key, caption='studio monster',
                          new_filename='Ignored Name.jpg', source=logo())
    assert draft.status_code == 302, draft.text
    identity = draft.location.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    assert item['request']['caption'] == 'STUDIO MONSTER'
    intent = item['request']['guided']
    assert intent['destination'] == 'genre/Studio Monster.jpg'
    assert intent['previous'] is None and intent['reference']['blob'] == original and intent['proposed']
    assert studio.remote.default_files[path] == original and studio.remote.pr_writes == 0
    detail = studio.author.get(draft.location, base_url=ORIGIN)
    assert b'The published <code>genre/Adult Cartoon.jpg</code> stays in place.' in detail.data
    assert studio.submit(draft.location, render=True) == identity
    assert studio.decision(draft.location).status_code == 302
    assert guided.DEFINITION_REQUIRED.encode() in studio.plan(identity).data
    assert studio.remote.default_files[path] == original and studio.remote.pr_writes == 0


def test_inline_replacement_collision_can_retry_with_same_upload(studio):
    original = 'genre/Adult Cartoon.jpg'
    studio.remote.put(original, image_bytes('JPEG', 'green'))
    studio.remote.put('genre/Monster.jpg', image_bytes('JPEG', 'red'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == original)
    url = f'/posters/new?action=replace&category=genre&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert b'data-replace-error' in page.data
    source, filename = logo()
    raw = source.read()
    form = dict(csrf=field(page, 'csrf'), selection=key, published_blob=field(page, 'published_blob'),
                background='#102030')
    headers = {'Accept': 'application/json'}
    rejected = studio.author.post(url, base_url=ORIGIN, headers=headers,
                                  data=dict(form, source=(BytesIO(raw), filename), caption='Monster'))
    assert rejected.status_code == 409
    assert 'genre/Monster.jpg already exists' in rejected.json['error']
    assert 'Location' not in rejected.headers
    actor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    assert studio.store.list(actor) == []

    saved = studio.author.post(url, base_url=ORIGIN, headers=headers,
                               data=dict(form, source=(BytesIO(raw), filename), caption='Studio Monster'))
    assert saved.status_code == 201
    location = saved.json['location']
    assert location.startswith('/posters/submissions/')
    item = studio.store.item(location.rsplit('/', 1)[-1])
    assert item['request']['guided']['destination'] == 'genre/Studio Monster.jpg'
    assert item['request']['guided']['background'] == '#102030'
    assert item['source_hash'] == hashlib.sha256(raw).hexdigest()


def test_existing_pr_with_legacy_filename_choice_still_reconciles(studio):
    from poster_server.replacement import current

    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    source = guided.catalog_logo('genre', key)
    actor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    intent = dict(action='replace', category='genre', destination=ACTION, previous=current(ACTION),
                  proposed=False, background='', filename_action='keep')
    from poster_server.adapters import template
    old_template = template('default', key)
    old_template['application']['adapters.py'] = '279e8c820fe885ab7368da3a66cf55260a77cb5bd998f82f209aad55f64d9bf8'
    with patch('poster_server.storage.template', return_value=old_template), source.open('rb') as stream:
        identity = studio.store.create(
            actor, dict(kind='default', template=key, title='Action', caption='COMEDY'),
            FileStorage(stream, filename=source.name), guided=intent,
        )
    path = f'/posters/submissions/{identity}'
    studio.submit(path, render=True)
    assert studio.decision(path).status_code == 302
    assert b'Genre caption must match the filename' in studio.plan(identity).data
    with patch.object(guided, 'validate_filename_choice'):
        # Simulate a draft opened by the preceding deployment.
        studio.confirm(studio.plan(identity))
        studio.draft_and_restart()
    studio.remote.default_files[ACTION] = studio.remote.files[ACTION]
    merged = studio.merge()
    assert merged['state'] == 'published' and merged['verified_head'] == MERGE


def test_custom_caption_requires_synced_translation(studio, monkeypatch):
    from poster_server import caption_policy

    path = 'genre/Adult Cartoon.jpg'
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, destination) in guided.catalog_targets('genre').items() if destination == path)
    names = {}

    def synced_names():
        if names is None:
            raise caption_policy.TranslationUnavailable('Could not check the synced English translations. Try again shortly.')
        return names

    monkeypatch.setattr(caption_policy, 'synced_names', synced_names)
    saved = studio.create('replace', 'genre', key, caption='Adult mega', source=logo())
    assert saved.status_code == 302
    detail = studio.author.get(saved.location, base_url=ORIGIN)
    assert b'TRANSLATION NOT FOUND' in detail.data
    assert b'key_names-&gt;adult_mega' in detail.data and b'Adult Mega' in detail.data
    assert b'href="https://translations.kometa.wiki/"' in detail.data
    status_url = saved.location + '/1/caption-status'
    response = studio.author.get(status_url, base_url=ORIGIN)
    assert response.json == {'state': 'missing', 'key': 'key_names->adult_mega', 'value': 'Adult Mega'}
    assert response.headers['Cache-Control'] == 'no-store'
    other = studio.author.application.test_client()
    other.set_cookie('session', 'other')
    with patch.object(LogscanIdentity, 'actor', return_value=(
        200, {'id': '33', 'name': 'Other contributor', 'maintainer': False},
    )):
        assert other.get(status_url, base_url=ORIGIN).status_code == 403
    identity = studio.submit(saved.location, render=True)
    assert studio.store.item(identity)['request']['caption'] == 'ADULT MEGA'
    assert studio.decision(saved.location).status_code == 302
    # Simulate adding the catalog mapping to exercise the separate translation gate.
    assert guided.DEFINITION_REQUIRED.encode() in studio.plan(identity).data
    monkeypatch.setattr(guided, 'DEFINITION_REQUIRED', '')
    blocked = studio.plan(identity)
    assert b'TRANSLATION NOT FOUND' in blocked.data

    names = {'adult_mega': 'ADULT MEGA'}
    assert studio.author.get(status_url, base_url=ORIGIN).json == {'state': 'ready'}
    studio.confirm(studio.plan(identity))

    names = None
    assert run_once(studio.store, studio.remote)
    receipt, = receipts(studio.store)
    assert receipt['state'] == 'publishing'
    assert (studio.remote.pr_writes, studio.remote.ref_writes) == (0, 0)

    names = {'adult_mega': 'ADULT MEGA'}
    studio.due()
    studio.draft_and_restart()
    names = None
    destination = 'genre/Adult Mega.jpg'
    assert studio.remote.files.keys() == {destination, *companion_paths(destination).values()}
    studio.remote.default_files.update(studio.remote.files)
    merged = studio.merge()
    assert merged['state'] == 'published' and merged['verified_head'] == MERGE


def test_previous_framed_genre_revision_keeps_its_rendering_identity():
    from poster_server.adapters import template
    from poster_server.genre_frame import frame_identity

    selection = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    selected = template('default', selection)
    previous = dict(selected, application={
        **selected['application'],
        'adapters.py': 'bcc5730cf0ff235bb34d7da0bc7f5b27e9e0dc3c28eb2694d24a544f63fd9b1c',
    })
    frame = dict(frame_identity(), recipe='78d1f10c94d78baaeea30df9299ffc80b7708a3604c04456f6c107d16ee77b13')
    request = dict(template_snapshot=previous, template_hash=fingerprint(previous), guided={'genre_frame': frame})
    assert template_matches(request, selected)
    request['guided']['logo_color'] = 'original'
    assert not template_matches(request, selected)


def test_framed_genre_preview_detects_changed_frame(studio):
    from poster_server.genre_frame import frame_identity

    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, destination) in guided.catalog_targets('genre').items() if destination == ACTION)
    stream, name = logo()
    source_hash = hashlib.sha256(stream.getvalue()).hexdigest()
    response = studio.create('replace', 'genre', key, source=(stream, name))
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    assert item['source_hash'] == source_hash
    assert item['request']['guided']['genre_frame'] == frame_identity()
    changed_frame = dict(frame_identity(), artwork='0' * 64)
    with patch('poster_server.genre_frame.frame_identity', return_value=changed_frame):
        review = studio.reviewer.get(response.location + '/destination', base_url=ORIGIN)
        assert review.status_code == 409
        assert studio.store.item(identity)['status'] == 'stale'


def test_correction_preserves_legacy_genre_logo_without_adding_a_frame(studio):
    from poster_server.replacement import current

    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, destination) in guided.catalog_targets('genre').items() if destination == ACTION)
    source = guided.catalog_logo('genre', key)
    actor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    intent = dict(action='replace', category='genre', destination=ACTION, previous=current(ACTION),
                  proposed=False, background='')
    with source.open('rb') as stream:
        identity = studio.store.create(actor, dict(kind='default', template=key, title='Action'),
                                       FileStorage(stream, filename=source.name), guided=intent)

    redirect = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN)
    form = studio.author.get(redirect.location, base_url=ORIGIN)
    corrected = studio.author.post(redirect.location, base_url=ORIGIN, data={
        'csrf': field(form, 'csrf'), 'selection': key, 'expected_revision': field(form, 'expected_revision'),
        'published_blob': field(form, 'published_blob'), 'caption': 'ACTION',
    })
    assert corrected.status_code == 302
    item = studio.store.item(identity)
    assert item['revision'] == 2 and 'genre_frame' not in item['request']['guided']
    assert item['source_hash'] == hashlib.sha256(source.read_bytes()).hexdigest()


@pytest.mark.parametrize('size', [(400, 20), (20, 400)])
def test_genre_frame_preserves_tv_and_fits_white_icon(tmp_path, size):
    from poster_server.genre_frame import FRAME, SCREEN, compose

    source, target = tmp_path/'icon.png', tmp_path/'framed.png'
    with Image.new('RGBA', (450, 450)) as image:
        image.paste((20, 30, 70, 255), (20, 20, 20 + size[0], 20 + size[1]))
        image.save(source)
    compose(source, target, 1800)
    with Image.open(FRAME) as reference, Image.open(target) as framed:
        screen = framed.crop(SCREEN)
        expected_frame = reference.convert('RGBA')
        expected_frame.paste((0, 0, 0, 0), SCREEN)
        actual_frame = framed.copy()
        actual_frame.paste((0, 0, 0, 0), SCREEN)
        assert actual_frame.tobytes() == expected_frame.tobytes()
        left, top, right, bottom = screen.getchannel('A').getbbox()
        assert min(left, top, screen.width-right, screen.height-bottom) == 42
        assert screen.getpixel(((left+right)//2, (top+bottom)//2)) == (255,255,255,255)


def test_replace_gallery_caches_browsing_and_rechecks_selected_artwork(studio, monkeypatch):
    remote = studio.remote
    remote.put(PLAYLIST, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('playlist').items() if path == PLAYLIST)
    root = '/posters/new?action=replace&category=playlist'
    original = remote.default_files[PLAYLIST]
    thumbnail = f'/posters/published/playlist/{original}.jpg'
    monkeypatch.setattr(replacement, 'raw_image', lambda session, path, digest, image_format, head: remote.blobs[digest])

    with patch.object(remote, 'head', wraps=remote.head) as head, patch.object(remote, 'blob', wraps=remote.blob) as blob:
        found = studio.author.get(root + '&q=arrowverse', base_url=ORIGIN)
        assert thumbnail.encode() in found.data
        assert b'No eligible posters match' in studio.author.get(root + '&q=unknown', base_url=ORIGIN).data
        page = studio.author.get(root + f'&poster={key}', base_url=ORIGIN)
        assert field(page, 'published_blob') == original
        assert b'value="TIMELINE ORDER" selected' in page.data
        assert b'value="PROPER VIEWING ORDER"' in page.data
        for _ in range(2):
            assert studio.author.get(thumbnail, base_url=ORIGIN).mimetype == 'image/jpeg'
        assert head.call_count == 1
        assert blob.call_count == 0

    payload = dict(csrf=field(page, 'csrf'), selection=key, published_blob=original)
    invalid = studio.author.post(root, base_url=ORIGIN, data=dict(payload, source=logo(), caption='Any text'))
    assert invalid.status_code == 409 and b'approved playlist caption' in invalid.data
    remote.put(PLAYLIST, image_bytes('JPEG', 'red'))
    stale = studio.author.post(root, base_url=ORIGIN, data=dict(payload, source=logo(), caption='TIMELINE ORDER'))
    assert stale.status_code == 409 and b'published poster changed' in stale.data
    updated = studio.author.get(root + f'&poster={key}', base_url=ORIGIN)
    assert field(updated, 'published_blob') == remote.default_files[PLAYLIST]


def test_large_gallery_loads_verified_thumbnails_without_blob_api(studio, monkeypatch):
    remote = studio.remote
    for index in range(100):
        color = (25 * (index % 10), 25 * (index // 10), 90)
        with Image.new('RGB', (40, 60), color) as image, BytesIO() as buffer:
            image.save(buffer, 'JPEG')
            remote.put(f'genre/Archive & {index:03d}.jpg', buffer.getvalue())

    monkeypatch.setattr(replacement, 'raw_image', raw_image)
    gallery_url = '/posters/new?action=delete&category=genre&per_page=100'
    urls = []
    wrong_path = 'genre/Archive & 000.jpg'
    wrong_blob = remote.default_files[wrong_path]

    def fetch(session, url, **options):
        prefix = f'https://raw.githubusercontent.com/Kometa-Team/Default-Images/{remote.default}/'
        assert url.startswith(prefix)
        assert options['allow_redirects'] is False
        path = unquote(url.removeprefix(prefix))
        urls.append(path)
        result = requests.Response()
        result.status_code = 200
        result.raw = BytesIO(remote.blobs[remote.default_files[path]])
        return result

    monkeypatch.setattr(requests.Session, 'get', fetch)
    with (
        patch.object(remote, 'head', wraps=remote.head) as head,
        patch.object(remote, 'blob', side_effect=GitHubError('rate limited', status=403)) as blob,
    ):
        gallery = studio.author.get(gallery_url, base_url=ORIGIN)
        assert gallery.status_code == 200
        paths = re.findall(rb'src="(/posters/published/genre/[a-f0-9]{40}[.]jpg)"', gallery.data)
        assert len(paths) == 100
        remote.put(wrong_path, image_bytes('JPEG', 'blue'))
        wrong = studio.author.get(f'/posters/published/genre/{wrong_blob}.jpg', base_url=ORIGIN)
        assert wrong.status_code == 503
        assert wrong.headers['Cache-Control'] == 'no-store'
        remote.default_files[wrong_path] = wrong_blob
        for path in paths:
            jpeg = studio.author.get(path.decode(), base_url=ORIGIN)
            assert jpeg.status_code == 200, jpeg.text
            assert jpeg.mimetype == 'image/jpeg'
            assert jpeg.cache_control.private
        assert len(urls) == 101
        assert len(set(urls)) == 100
        assert head.call_count == 1
        blob.assert_not_called()


def test_gallery_keeps_snapshot_during_rate_limit_and_recovers(studio, monkeypatch):
    remote = studio.remote
    remote.put(ACTION, image_bytes('JPEG', 'green'))
    remote.put(PLAYLIST, image_bytes('JPEG', 'blue'))
    clock = 1000
    monkeypatch.setattr(guided, 'monotonic', lambda: clock)
    genre = '/posters/new?action=delete&category=genre'
    playlist = '/posters/new?action=replace&category=playlist'
    with patch.object(remote, 'head', side_effect=GitHubError('rate limited', status=403)) as head:
        unavailable = studio.author.get(genre, base_url=ORIGIN)
        assert unavailable.status_code == 503
        assert b'published gallery is temporarily unavailable' in unavailable.data
        assert studio.author.get(playlist, base_url=ORIGIN).status_code == 503
        add = studio.author.get('/posters/new?action=add&category=genre', base_url=ORIGIN)
        assert add.status_code == 200 and b'Start fresh' in add.data
        assert b'published gallery is temporarily unavailable' in add.data
        assert head.call_count == 1

    clock += 60
    assert b'Action' in studio.author.get(genre, base_url=ORIGIN).data
    old = remote.default_files[ACTION]
    remote.put(ACTION, image_bytes('JPEG', 'red'))
    clock += 600
    with patch.object(remote, 'head', side_effect=GitHubError('rate limited', status=429)) as head:
        stale = studio.author.get(genre, base_url=ORIGIN)
        assert stale.status_code == 200 and old.encode() in stale.data
        cached_playlist = studio.author.get(playlist, base_url=ORIGIN)
        assert cached_playlist.status_code == 200 and b'Arrowverse' in cached_playlist.data
        assert old.encode() not in cached_playlist.data
        assert head.call_count == 1

    clock += 60
    # A real Git tree's identity changes when its contents change.
    from test_publisher import GENRE, ROOT
    new_root, new_genre = 'a' * 40, '9' * 40
    original_tree = remote.tree

    def tree(sha):
        if sha == new_genre:
            return original_tree(GENRE)
        assert sha == new_root
        result = original_tree(ROOT)
        for entry in result['tree']:
            if entry['path'] == 'genre':
                entry['sha'] = new_genre
        return result

    with patch.object(remote, 'head', return_value=(MERGE, new_root)), patch.object(remote, 'tree', side_effect=tree) as fetch:
        refreshed = studio.author.get(genre, base_url=ORIGIN)
        assert refreshed.status_code == 200 and remote.default_files[ACTION].encode() in refreshed.data
        assert {call.args[0] for call in fetch.call_args_list} == {new_root, new_genre}


def test_custom_playlist_caption_previews_separate_artwork_and_checks_translation(studio, monkeypatch):
    from poster_server import caption_policy

    studio.remote.put(PLAYLIST, image_bytes('JPEG', 'green'))
    original = studio.remote.default_files[PLAYLIST]
    key = next(key for key, (_, path) in guided.catalog_targets('playlist').items() if path == PLAYLIST)
    root = f'/posters/new?action=replace&category=playlist&poster={key}'
    names = {}
    monkeypatch.setattr(caption_policy, 'synced_names', lambda: names)
    page = studio.author.get(root, base_url=ORIGIN)
    assert b'<option value="other">Other</option>' in page.data
    assert b'name="custom_caption"' in page.data

    draft = studio.create('replace', 'playlist', key, caption='other', custom_caption='Studio Marathon Order',
                          filename_action='', source=logo())
    assert draft.status_code == 302, draft.text
    identity = draft.location.rsplit('/', 1)[1]
    item = studio.store.inspect(identity)
    intent = item['request']['guided']
    assert item['request']['caption'] == 'STUDIO MARATHON ORDER'
    assert intent['destination'] == 'playlist/Arrowverse (Studio Marathon Order).jpg'
    assert intent['previous'] is None and intent['reference']['blob'] == original and intent['proposed']
    assert studio.author.get(draft.location + '/1/caption-status', base_url=ORIGIN).json == {
        'state': 'missing', 'key': 'key_names->studio_marathon_order', 'value': 'Studio Marathon Order',
    }
    corrected = studio.author.get(root + f'&revise={identity}', base_url=ORIGIN)
    assert b'<option value="other" selected>Other</option>' in corrected.data
    assert b'name="custom_caption" value="STUDIO MARATHON ORDER"' in corrected.data

    assert studio.submit(draft.location, render=True) == identity
    names['studio_marathon_order'] = 'STUDIO MARATHON ORDER'
    assert studio.author.get(draft.location + '/1/caption-status', base_url=ORIGIN).json == {'state': 'ready'}
    assert studio.decision(draft.location).status_code == 302
    assert guided.DEFINITION_REQUIRED.encode() in studio.plan(identity).data
    assert studio.remote.default_files[PLAYLIST] == original and studio.remote.pr_writes == 0


@pytest.mark.parametrize('conflict', [
    'playlist/Arrowverse (Studio Marathon Order).jpg',
    'playlist/ARROWVERSE (STUDIO MARATHON ORDER).jpeg',
    'playlist/logos/Arrowverse (Studio Marathon Order).png',
])
def test_custom_playlist_caption_rejects_destination_and_companion_collisions(studio, conflict):
    studio.remote.put(PLAYLIST, image_bytes('JPEG', 'green'))
    studio.remote.put(conflict, image_bytes('JPEG', 'red'))
    key = next(key for key, (_, path) in guided.catalog_targets('playlist').items() if path == PLAYLIST)
    response = studio.create('replace', 'playlist', key, caption='other', custom_caption='Studio Marathon Order',
                             filename_action='', source=logo())
    assert response.status_code == 409
    assert b'already exists' in response.data or b'collision' in response.data
    assert not studio.store.list(studio.store.logscan_user(MAINTAINER))


@pytest.mark.parametrize('caption,filename_action,message', [
    ('', '', b'Enter an English Playlist caption'),
    ('Timeline Order', '', b'Select the matching Playlist caption'),
    ('Invalid/Path', '', b'form a distinct JPEG filename'),
    ('Studio Marathon Order', 'keep', b'Studio determines the filename'),
])
def test_custom_playlist_caption_fails_closed_on_invalid_input(studio, caption, filename_action, message):
    studio.remote.put(PLAYLIST, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('playlist').items() if path == PLAYLIST)
    response = studio.create('replace', 'playlist', key, caption='other', custom_caption=caption,
                             filename_action=filename_action, source=logo())
    assert response.status_code == 409 and message in response.data


def test_replace_gallery_page_sizes_and_navigation(studio, monkeypatch):
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    inventory = [dict(key=key, label='Action', path=ACTION, blob='a' * 40)]
    inventory.extend(
        dict(key=f'genre-{index}', label=f'Genre {index}', path=f'genre/Genre {index}.jpg', blob='b' * 40)
        for index in range(1, 110)
    )
    monkeypatch.setattr(guided, 'replacement_inventory', lambda category: inventory)
    root = '/posters/new?action=replace&category=genre'

    for query, size in [('', 10), ('&per_page=invalid', 10), ('&per_page=20', 10),
                        ('&per_page=5', 5), ('&per_page=25', 25), ('&per_page=50', 50), ('&per_page=100', 100)]:
        page = studio.author.get(root + query, base_url=ORIGIN)
        assert page.status_code == 200
        assert page.data.count(b'loading="lazy"') == size
        assert f'<option value="{size}" selected>'.encode() in page.data

    last = studio.author.get(root + '&q=genre&per_page=100&page=99', base_url=ORIGIN)
    assert last.data.count(b'loading="lazy"') == 10
    assert b'Page 2 of 2' in last.data
    assert b'q=genre&amp;page=1&amp;per_page=100' in last.data
    assert b'action=replace&amp;per_page=100' in last.data

    categories = studio.author.get('/posters/new?action=replace&per_page=100', base_url=ORIGIN)
    assert b'category=playlist&amp;per_page=100' in categories.data

    selected = studio.author.get(root + f'&poster={key}&q=Action&per_page=25&page=1', base_url=ORIGIN)
    assert selected.status_code == 200
    assert b'q=Action&amp;page=1&amp;per_page=25' in selected.data


@pytest.mark.parametrize('padding', [37 * 1024, 160 * 1024])
def test_replace_accepts_png_above_the_old_multipart_buffer_limit(studio, padding):
    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    upload = logo(padding=padding)
    expected_hash = hashlib.sha256(upload[0].getvalue()).hexdigest()

    response = studio.create('replace', 'genre', key, source=upload)

    assert response.status_code == 302, response.text
    saved = studio.store.inspect(response.location.rsplit('/', 1)[1])
    assert saved['status'] == 'draft'
    assert saved['source_hash'] == expected_hash


def test_replace_distinguishes_file_size_from_multipart_limits(studio):
    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    too_many_fields = {f'extra_{index}': 'value' for index in range(12)}
    malformed = studio.create('replace', 'genre', key, source=logo(), **too_many_fields)
    assert malformed.status_code == 413
    assert b'form exceeds a size or field-count limit' in malformed.data
    assert b'8 MiB' not in malformed.data

    oversized_file = studio.create('replace', 'genre', key, source=(BytesIO(b'x' * (MAX_UPLOAD + 1)), 'logo.png'))
    assert oversized_file.status_code == 409
    assert b'Image must be at most 8 MiB' in oversized_file.data

    oversized_request = studio.create(
        'replace', 'genre', key, source=(BytesIO(b'x' * (MAX_UPLOAD + 64 * 1024)), 'logo.png')
    )
    assert oversized_request.status_code == 413
    assert b'The upload request is too large' in oversized_request.data
    assert not studio.store.list(studio.store.logscan_user(MAINTAINER))


@pytest.mark.parametrize(('category', 'path', 'color', 'caption', 'override'), [
    ('genre', 'genre/Astronaut.jpg', '#773A54', 'ASTRONAUT', 'ASTRONAUT'),
    ('playlist', PLAYLIST, '#2B8F40', 'TIMELINE ORDER', 'PROPER VIEWING ORDER'),
])
def test_replace_prefills_catalog_logo_and_saves_optional_overrides(studio, category, path, color, caption, override):
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, destination) in guided.catalog_targets(category).items() if destination == path)
    root = f'/posters/new?action=replace&category={category}&poster={key}'
    page = studio.author.get(root, base_url=ORIGIN)
    assert f'value="{color}"'.encode() in page.data
    assert f'value="{caption}"'.encode() in page.data
    logo_url = f'/posters/replacement-logo/{category}/{key}.png'
    assert logo_url.encode() in page.data
    existing_logo = studio.author.get(logo_url, base_url=ORIGIN)
    assert existing_logo.status_code == 200 and existing_logo.mimetype == 'image/png'
    assert existing_logo.data == guided.catalog_logo(category, key).read_bytes()
    assert studio.author.get(f'/posters/replacement-logo/{category}/unknown.png', base_url=ORIGIN).status_code == 404

    draft = studio.create('replace', category, key, caption=override, background='#26354A', source=(BytesIO(), ''))
    assert draft.status_code == 302, draft.text
    identity = studio.submit(draft.location, render=True)
    saved = studio.store.inspect(identity)
    assert saved['source_hash'] == hashlib.sha256(existing_logo.data).hexdigest()
    assert saved['request']['caption'] == override
    assert saved['request']['guided']['background'] == '#26354A'
    assert saved['request']['guided']['destination'] == path
    assert saved['request']['guided']['logo_source'] == 'catalog'


def test_failed_replacement_preview_can_retry_the_exact_source(studio, monkeypatch):
    monkeypatch.setenv('POSTER_SECURE_COOKIE', '1')
    destination = 'genre/Adult Cartoon.jpg'
    studio.remote.put(destination, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == destination)
    draft = studio.create('replace', 'genre', key)
    assert draft.status_code == 302
    identity = draft.location.rsplit('/', 1)[1]
    before = studio.store.inspect(identity)
    assert before['request']['guided']['logo_source'] == 'catalog'
    assert before['source_hash'] == hashlib.sha256(guided.catalog_logo('genre', key).read_bytes()).hexdigest()
    page = studio.author.get(draft.location, base_url=ORIGIN)
    assert b'data-auto-preview' in page.data
    numbered = studio.author.get(draft.location + '?revision=1', base_url=ORIGIN)
    assert b'data-auto-preview' in numbered.data
    fields = {'csrf': field(page, 'csrf'), 'revision': field(page, 'revision')}
    stale = studio.author.post(draft.location + '/process', base_url=ORIGIN, data=dict(fields, revision=2))
    assert stale.status_code == 409 and studio.store.item(identity)['status'] == 'draft'
    with patch('poster_server.app.run_process', return_value=SimpleNamespace(returncode=70, stderr='private value')):
        failed = studio.author.post(draft.location + '/process', base_url=ORIGIN, data=fields)
    assert failed.status_code == 302
    failed_page = studio.author.get(draft.location, base_url=ORIGIN)
    assert b'Retry preview' in failed_page.data and b'data-auto-preview' not in failed_page.data
    assert b'worker memory limit' in failed_page.data
    assert b'private value' not in failed_page.data

    studio.submit(draft.location, render=True)
    after = studio.store.inspect(identity)
    assert 'artifact_hash' in after and after['artifact_hash']
    assert after['revision'] == before['revision']
    assert after['source_hash'] == before['source_hash']


def test_guided_deletion_checks_preimage_and_verified_absence(studio):
    studio.remote.put(RETIRED,image_bytes('JPEG','green'))
    response = studio.create('delete','genre',RETIRED,reason='This collection was retired.')
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location)
    review = studio.reviewer.get(response.location+'/destination',base_url=ORIGIN)
    assert b'This collection was retired.' in review.data and b'Current artwork' in review.data
    original = studio.remote.default_files[RETIRED]
    studio.remote.put(RETIRED,image_bytes('JPEG','red'))
    assert studio.decision(response.location,page=review).status_code == 409
    studio.remote.default_files[RETIRED] = original
    assert studio.decision(response.location,page=review).status_code == 302
    plan = studio.plan(identity)
    assert plan.status_code == 200, plan.text
    studio.confirm(plan)
    studio.remote.put(RETIRED,image_bytes('JPEG','red'))
    assert run_once(studio.store,studio.remote)
    assert studio.remote.pr_writes == 0
    batch, = receipts(studio.store)
    assert batch['state'] == 'needs_attention'
    studio.remote.default_files[RETIRED] = original
    retry(studio.store,studio.store.logscan_user(MAINTAINER),batch['batch'])
    studio.draft_and_restart()
    assert studio.remote.files == {RETIRED:None}
    assert studio.merge()['state'] == 'needs_attention'
    del studio.remote.default_files[RETIRED]
    retry(studio.store,studio.store.logscan_user(MAINTAINER),batch['batch'])
    assert studio.merge()['state'] == 'published'
    assert studio.remote.pr_writes == 1


def test_invalid_category_input_alias_and_changed_replacement(studio):
    key = next(key for key,(_,path) in guided.catalog_targets('genre').items() if path == ACTION)
    invalid = studio.create('add','genre',key,source=logo(),font='unapproved.ttf')
    assert invalid.status_code == 409 and b'unavailable' in invalid.data
    invalid = studio.create('add','genre',key,source=logo(transparent=False))
    assert invalid.status_code == 409 and b'transparent PNG' in invalid.data
    studio.remote.put('genre/action.jpeg',image_bytes('JPEG'))
    invalid = studio.create('add','genre',key,source=logo())
    assert invalid.status_code == 409 and b'collision' in invalid.data
    studio.remote.default_files.clear()
    studio.remote.put(ACTION,image_bytes('JPEG','green'))
    response = studio.create('replace','genre',key,source=logo())
    assert response.status_code == 302, response.text
    studio.submit(response.location,render=True)
    studio.remote.put(ACTION,image_bytes('JPEG','red'))
    review = studio.reviewer.get(response.location+'/destination',base_url=ORIGIN)
    assert review.status_code == 409 and b'fresh revision' in review.data


def test_generator_deletion_is_blocked_and_new_poster_gets_a_catalog_entry(studio,monkeypatch):
    assert 'catalog definition' in guided.deletion_dependency(ACTION)
    studio.remote.put(RETIRED,image_bytes('JPEG'))
    monkeypatch.setattr(guided,'artwork_references',lambda: {guided.collision_key(RETIRED): {'generator theme-family'}})
    delete = studio.create('delete','genre',RETIRED,reason='Remove retired artwork.')
    identity = studio.submit(delete.location)
    review = studio.reviewer.get(delete.location+'/destination',base_url=ORIGIN)
    assert b'generator theme-family' in review.data
    assert studio.decision(delete.location,page=review).status_code == 302
    blocked = studio.plan(identity)
    assert b'generator theme-family' in blocked.data and b'name="confirm"' not in blocked.data

    add = studio.create('add','playlist','unmapped',proposed_title='A new playlist',source=logo())
    assert add.status_code == 302, add.text
    identity = studio.submit(add.location,render=True)
    assert studio.decision(add.location).status_code == 302
    publication = studio.plan(identity)
    assert b'Studio prepares the catalog entry and logo' in publication.data
    assert b'name="confirm"' in publication.data
    assert not receipts(studio.store)


def test_legacy_review_template_accepts_unrelated_application_changes():
    old = {'key':'legacy', 'application': {
        'adapters.py':'0f633c80366296ed68c0974548a8cd2cd7f1e377cfcee5e97efd19213fddb810',
        'worker.py':'retained', 'app.py':'older routes',
    }, 'version':'same renderer'}
    new = dict(old,application={'adapters.py':'guided adapter','worker.py':'retained'})
    request = {'template_snapshot':old,'template_hash':fingerprint(old)}
    assert template_matches(request,new)
    assert not template_matches(request,dict(new,version='changed renderer'))

    before_frames = dict(old, application={
        'adapters.py': 'e34c30566a3e9b533582b5385bc5ab90f1a72ca780c639adbcb7a6554276fe1b',
        'worker.py': 'retained',
    })
    request = dict(template_snapshot=before_frames, template_hash=fingerprint(before_frames),
                   guided={'action': 'replace', 'category': 'genre', 'background': '#445566'})
    assert template_matches(request, new)
    assert not template_matches(request, dict(new, version='changed renderer'))


def test_expanded_generator_child_is_a_deletion_dependency(monkeypatch):
    root = {'id':'year.family','generator':{'name':'fixture'},'overrides':[],
            'output':{'remote_paths':{'en':None}},'composer':{'logo':None}}
    child = SimpleNamespace(id='year.child',data={
        'id':'year.child', 'generator':None, 'overrides':[], 'output':{'remote_paths':{'en':RETIRED}},'composer':{'logo':None},
    })
    monkeypatch.setattr(guided,'catalog_records',lambda: [root])
    monkeypatch.setattr(guided.Definition,'create',lambda data: SimpleNamespace(id=data['id']))
    monkeypatch.setattr(guided.Planner,'expand',lambda *_: ({child.id:child},{root['id']:[child.id]},{}))
    guided.artwork_references.cache_clear()
    try:
        assert 'catalog definition year.child' in guided.deletion_dependency(RETIRED)
    finally:
        guided.artwork_references.cache_clear()


@pytest.mark.parametrize(('category', 'base', 'caption', 'extra', 'destination'), [
    ('genre', ACTION, 'Studio Testing Genre', {}, 'genre/Studio Testing Genre.jpg'),
    ('playlist', PLAYLIST, 'Testing Order', {'playlist_name': 'Studio Testing'}, 'playlist/Studio Testing (Testing Order).jpg'),
])
def test_add_from_published_gallery_creates_new_draft(studio, category, base, caption, extra, destination, monkeypatch):
    from poster_server import caption_policy

    monkeypatch.setattr(caption_policy, 'synced_names', dict)
    studio.remote.put(base, image_bytes('JPEG', 'blue'))
    root = f'/posters/new?action=add&category={category}'
    gallery = studio.author.get(root + '&per_page=5', base_url=ORIGIN)
    assert gallery.status_code == 200
    assert b'Start fresh' in gallery.data and b'Start from an existing poster' in gallery.data
    fresh = studio.author.get(root + '&propose=1', base_url=ORIGIN)
    assert fresh.data.index(b'name="source"') < fresh.data.index(b'name="proposed_title"')
    assert b'per_page=5' in gallery.data
    selection = next(item['base'] for item in guided.published_inventory(category) if item['path'] == base)
    url = root + '&' + urlencode({'base': base, 'per_page': 5})
    page = studio.author.get(url, base_url=ORIGIN)
    assert b'Published starting point' in page.data
    original_color, _, _ = guided.replacement_defaults(category, selection)
    assert b'Background color (catalog)' in page.data and original_color.encode() in page.data
    suggested = field(page, 'background')
    assert suggested != original_color and suggested not in guided.catalog_backgrounds()
    assert sum(abs(a - b) for a, b in zip(bytes.fromhex(original_color[1:]), bytes.fromhex(suggested[1:]))) <= 3
    fields = dict(csrf=field(page, 'csrf'), selection=selection, caption=caption, background=suggested, **extra)
    studio.remote.put(destination, image_bytes('JPEG', 'red'))
    blocked = studio.author.post(url, base_url=ORIGIN, data=dict(fields, source=logo()))
    assert blocked.status_code == 409 and b'destination already exists' in blocked.data
    del studio.remote.default_files[destination]
    blocked_color = studio.author.post(url, base_url=ORIGIN,
                                      data=dict(fields, source=logo(), background=original_color.lower()))
    assert blocked_color.status_code == 409 and b'already used' in blocked_color.data
    draft = studio.author.post(url, base_url=ORIGIN, data=dict(fields, source=logo()))
    assert draft.status_code == 302, draft.text
    item = studio.store.item(draft.location.rsplit('/', 1)[1])
    intent = item['request']['guided']
    assert intent['destination'] == destination and intent['base_poster'] == base
    assert intent['proposed'] and intent['previous'] is None and intent['background'] == suggested
    assert studio.submit(draft.location, render=True) == item['id']
    assert studio.remote.pr_writes == 0
    reused_color = studio.author.post(url, base_url=ORIGIN, data=dict(fields, source=logo()))
    assert reused_color.status_code == 409 and b'already used' in reused_color.data

    detail = studio.author.get(draft.location, base_url=ORIGIN)
    correction_link = re.search(rb'href="([^"]+)">Create a corrected revision', detail.data)[1].decode()
    monkeypatch.setattr(guided, 'published_inventory', lambda category: pytest.fail('correction should use saved artwork settings'))
    edit_redirect = studio.author.get(correction_link, base_url=ORIGIN)
    assert edit_redirect.status_code == 302 and 'base=' in edit_redirect.location
    corrected = studio.author.get(edit_redirect.location, base_url=ORIGIN)
    assert b'Save corrected revision' in corrected.data
    assert field(corrected, 'background') == suggested
    assert field(corrected, 'caption') == caption.upper()
    revision_data = dict(fields, expected_revision=field(corrected, 'expected_revision'),
                         caption=caption + ' Revised', csrf=field(corrected, 'csrf'))
    saved = studio.author.post(edit_redirect.location, base_url=ORIGIN, data=revision_data)
    assert saved.status_code == 302 and saved.location == draft.location
    revised = studio.store.item(item['id'])
    assert revised['revision'] == 2 and revised['source_hash'] == item['source_hash']
    assert revised['request']['caption'] == (caption + ' Revised').upper()


@pytest.mark.parametrize(('category', 'base', 'extra', 'destination'), [
    ('genre', ACTION, {}, 'genre/Logo Caption.jpg'),
    ('seasonal', 'seasonal/aapi.jpg', {}, 'seasonal/Logo Caption.jpg'),
    ('playlist', PLAYLIST, {'playlist_name': 'My Playlist'}, 'playlist/My Playlist (Logo Caption).jpg'),
])
def test_captioned_add_suggests_caption_from_upload(studio, category, base, extra, destination):
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    url = '/posters/new?' + urlencode(dict(action='add', category=category, base=base))
    form = studio.author.get(url, base_url=ORIGIN)
    assert re.search(rb'<input name="caption" value=""[^>]*data-logo-filename', form.data)
    added = studio.author.post(url, base_url=ORIGIN, data=dict(
        csrf=field(form, 'csrf'), selection=field(form, 'selection'),
        background=field(form, 'background'), source=(logo()[0], 'Logo Caption.PNG'), **extra))
    assert added.status_code == 302, added.text
    saved = studio.store.item(added.location.rsplit('/', 1)[1])['request']
    assert saved['caption'] == 'LOGO CAPTION'
    assert saved['guided']['destination'] == destination

    proposal = studio.create('add', category, 'unmapped', source=(logo()[0], 'Proposed Collection.png'))
    assert proposal.status_code == 302, proposal.text
    saved_proposal = studio.store.item(proposal.location.rsplit('/', 1)[1])['request']
    suffix = ' (Timeline Order)' if category == 'playlist' else ''
    assert saved_proposal['guided']['destination'] == f'{category}/Proposed Collection{suffix}.jpg'


@pytest.mark.parametrize('proposed', [False, True])
def test_corrected_add_reopens_catalog_and_legacy_proposal_forms(studio, proposed, monkeypatch):
    from poster_server import caption_policy

    monkeypatch.setattr(caption_policy, 'synced_names', dict)
    key = next(key for key, (_, path) in guided.catalog_targets('playlist').items() if path == PLAYLIST)
    selection = 'unmapped' if proposed else key
    data = dict(source=logo(), background='#135724')
    if proposed:
        data['proposed_title'] = 'Studio Legacy Collection'
    added = studio.create('add', 'playlist', selection, **data)
    assert added.status_code == 302, added.text
    identity = added.location.rsplit('/', 1)[1]
    detail = studio.author.get(added.location, base_url=ORIGIN)
    correction_link = re.search(rb'href="([^"]+)">Create a corrected revision', detail.data)[1].decode()
    start = studio.author.get(correction_link, base_url=ORIGIN)
    assert start.status_code == 302 and ('propose=1' if proposed else 'catalog=1') in start.location
    form = studio.author.get(start.location, base_url=ORIGIN)
    assert form.status_code == 200 and b'Save corrected revision' in form.data
    assert b'Leave blank to keep the logo' in form.data
    assert b'value="#135724"' in form.data
    if proposed:
        assert field(form, 'proposed_title') == 'Studio Legacy Collection'
    else:
        assert field(form, 'selection') == key
    updated = dict(csrf=field(form, 'csrf'), expected_revision=field(form, 'expected_revision'),
                   selection=selection, background='#135725')
    if proposed:
        updated['proposed_title'] = 'Studio Corrected Collection'
    saved = studio.author.post(start.location, base_url=ORIGIN, data=updated)
    assert saved.status_code == 302 and saved.location == added.location
    item = studio.store.item(identity)
    assert item['revision'] == 2 and item['source_hash'] == studio.store.item(identity, 1)['source_hash']
    assert item['request']['guided']['background'] == '#135725'


def test_owner_can_withdraw_a_deletion_from_detail(studio):
    studio.remote.put(RETIRED, image_bytes('JPEG', 'green'))
    created = studio.create('delete', 'genre', RETIRED, reason='Retire this artwork.')
    assert created.status_code == 302
    identity = created.location.rsplit('/', 1)[1]
    detail = studio.author.get(created.location, base_url=ORIGIN)
    assert b'Create a corrected revision' not in detail.data
    assert b'Withdraw deletion request' in detail.data
    old_link = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN)
    assert old_link.status_code == 302 and old_link.location == created.location
    result = studio.author.post(created.location + '/withdraw', base_url=ORIGIN,
                                data=dict(csrf=field(detail, 'csrf'), revision=field(detail, 'revision')))
    assert result.status_code == 302 and studio.store.item(identity)['status'] == 'withdrawn'
    assert RETIRED in studio.remote.default_files and studio.remote.pr_writes == 0


@pytest.mark.parametrize(('category', 'base', 'stem'), [
    ('franchise', 'franchise/Reacher.jpg', 'Reacher'),
    ('universe', 'universe/avp.jpg', 'avp'),
    ('seasonal', 'seasonal/aapi.jpg', 'APAC month'),
    ('studio', 'studio/101 Studios.jpg', '101 Studios'),
])
def test_extended_category_supports_add_modify_and_delete(studio, category, base, stem, monkeypatch):
    from create_defaults.bulk.retirement import parse_retirements
    from poster_server import catalog_retirement, caption_policy

    monkeypatch.setattr(caption_policy, 'synced_names', dict)
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    label = guided.CATEGORIES[category]['name']
    key = next(key for key, (_, path) in guided.catalog_targets(category).items() if path == base)
    for action in ('add', 'replace', 'delete'):
        gallery = studio.author.get(f'/posters/new?action={action}&category={category}', base_url=ORIGIN)
        assert gallery.status_code == 200
        assert f'/posters/published/{category}/'.encode() in gallery.data
    example = studio.author.get(f'/posters/examples/{category}.jpg', base_url=ORIGIN)
    assert example.status_code == 302 and example.location.endswith(studio.remote.default_files[base] + '.jpg')

    add_url = '/posters/new?' + urlencode(dict(action='add', category=category, base=base))
    add_page = studio.author.get(add_url, base_url=ORIGIN)
    color = field(add_page, 'background')
    assert color not in guided.catalog_backgrounds()
    name_field = 'poster_name' if category in guided.NAME_ONLY_CATEGORIES else 'caption'
    wording = {name_field: 'Studio Category Trial'}
    draft = studio.author.post(add_url, base_url=ORIGIN, data=dict(
        csrf=field(add_page, 'csrf'), selection=field(add_page, 'selection'),
        background=color, source=logo(), **wording))
    assert draft.status_code == 302, draft.text
    added = studio.store.item(draft.location.rsplit('/', 1)[1])
    assert added['request']['guided']['destination'] == f'{category}/Studio Category Trial.jpg'

    if category == 'seasonal':
        current_logo = companion_paths(base, logo_stem=stem)['logo']
        studio.remote.put(current_logo, logo(padding=32)[0].getvalue())
    modified = studio.create('replace', category, key, background='#26354A', source=logo())
    assert modified.status_code == 302, modified.text
    identity = studio.submit(modified.location, render=True)
    approval = studio.reviewer.get(modified.location + '/destination', base_url=ORIGIN)
    assert studio.decision(modified.location, page=approval).status_code == 302
    publication = studio.plan(identity)
    expected_paths = companion_paths(base, logo_stem=stem)
    assert publication.status_code == 200
    for path in (base, *expected_paths.values()):
        assert path.encode() in publication.data
    if category == 'seasonal':
        studio.confirm(publication)
        studio.draft_and_restart()
        assert studio.remote.files.keys() == {base, *expected_paths.values()}

    delete_url = f'/posters/delete/{category}/selection'
    selection = dict(csrf=field(gallery, 'csrf'), target=studio.remote.default_files[base] + ':' + base)
    review = studio.author.post(delete_url, base_url=ORIGIN, data=dict(selection, step='review'))
    assert review.status_code == 200 and b'Request poster deletion' in review.data
    delete = studio.author.post(delete_url, base_url=ORIGIN,
                               data=dict(selection, step='submit', reason='Retire this entry.'))
    assert delete.status_code == 201, delete.text
    detail = re.search(rb'href="(/posters/submissions/[a-f0-9]{32})"', delete.data)[1].decode()
    deletion_review = studio.reviewer.get(detail + '/destination', base_url=ORIGIN)
    assert b'Approve catalog retirement and artwork deletion' in deletion_review.data
    assert studio.decision(detail, page=deletion_review).status_code == 302
    retirement = catalog_retirement.plan(base)
    entry = dict(path=base, fingerprint=retirement['fingerprint'])
    ledger = json.dumps({'version': 1, 'posters': {key: entry}})
    assert parse_retirements(ledger)[key] == entry

    queue = studio.reviewer.get(f'/posters/?category={category}', base_url=ORIGIN)
    for action in ('Add', 'Modify', 'Delete'):
        assert f'{action} · {label}'.encode() in queue.data


@pytest.mark.parametrize(('category', 'base'), [
    ('franchise', 'franchise/Reacher.jpg'),
    ('universe', 'universe/avp.jpg'),
    ('studio', 'studio/101 Studios.jpg'),
])
def test_name_only_add_suggests_the_logo_filename_and_allows_edits(studio, category, base):
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    add_url = '/posters/new?' + urlencode(dict(action='add', category=category, base=base))
    form = studio.author.get(add_url, base_url=ORIGIN)
    assert b'name="poster_name"' in form.data and b'name="caption"' not in form.data
    common = dict(csrf=field(form, 'csrf'), selection=field(form, 'selection'),
                  background=field(form, 'background'))
    if category == 'franchise':
        assert b'<option value="white" selected>Make logo white</option>' in form.data
        common['logo_color'] = 'original'

    first = studio.author.post(add_url, base_url=ORIGIN, data=dict(common, source=(logo()[0], 'Detective Club.png')))
    assert first.status_code == 302, first.text
    identity = first.location.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    assert item['request']['title'] == 'Detective Club'
    assert item['request']['caption'] == ''
    assert item['request']['guided']['destination'] == f'{category}/Detective Club.jpg'
    assert item['request']['guided']['poster_name_only'] is True

    duplicate = studio.create('add', category, 'unmapped', proposed_title='dEtEcTiVe ClUb', source=logo())
    assert duplicate.status_code == 409 and b'already in another Studio submission' in duplicate.data
    studio.remote.put(f'{category}/Already Used.JPG', image_bytes('JPEG', 'green'))
    published = studio.create('add', category, 'unmapped', source=(logo()[0], 'already used.png'))
    assert published.status_code == 409 and b'collision' in published.data

    corrected = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    assert b'<h1>Modify Detective Club</h1>' in corrected.data
    assert field(corrected, 'poster_name') == 'Detective Club'
    if category == 'franchise':
        assert b'<option value="original" selected>Keep original colors</option>' in corrected.data
    blocked = studio.author.post(add_url, base_url=ORIGIN, data=dict(
        common, poster_name=base.rsplit('/', 1)[1], source=logo()))
    assert blocked.status_code == 409
    forged = studio.author.post(add_url, base_url=ORIGIN,
                                data=dict(common, caption='DRAWN CAPTION', poster_name='Different', source=logo()))
    assert forged.status_code == 409
    edit = studio.author.post(corrected.request.full_path, base_url=ORIGIN, data=dict(
        common, poster_name='Different Name', expected_revision=field(corrected, 'expected_revision')))
    assert edit.status_code == 302 and edit.location == first.location
    assert studio.store.item(identity)['request']['guided']['destination'] == f'{category}/Different Name.jpg'

    key = next(key for key, (_, destination) in guided.catalog_targets(category).items() if destination == base)
    modify = studio.author.get('/posters/new?' + urlencode(dict(action='replace', category=category, poster=key)),
                               base_url=ORIGIN)
    assert modify.status_code == 200
    assert b'name="caption"' not in modify.data
    assert base.encode() in modify.data

    proposal = studio.create('add', category, 'unmapped', source=(logo()[0], 'Proposed Collection.png'))
    assert proposal.status_code == 302, proposal.text
    proposed = studio.store.item(proposal.location.rsplit('/', 1)[1])['request']
    assert proposed['guided']['destination'] == f'{category}/Proposed Collection.jpg'
    assert proposed['caption'] == ''


def test_studio_add_does_not_inherit_the_starting_poster_caption(studio, tmp_path):
    from create_defaults import create_poster
    from poster_server.adapters import render

    base = 'studio/other.jpg'
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    add_url = '/posters/new?' + urlencode(dict(action='add', category='studio', base=base))
    form = studio.author.get(add_url, base_url=ORIGIN)
    added = studio.author.post(add_url, base_url=ORIGIN, data=dict(
        csrf=field(form, 'csrf'), selection=field(form, 'selection'),
        background=field(form, 'background'), poster_name='New Studio', source=logo()))
    assert added.status_code == 302, added.text

    key = next(key for key, (_, destination) in guided.catalog_targets('studio').items() if destination == base)
    modified = studio.create('replace', 'studio', key, source=logo())
    assert modified.status_code == 302, modified.text
    for response, expected in ((added, ''), (modified, 'OTHER STUDIOS')):
        identity = response.location.rsplit('/', 1)[1]
        item = studio.store.item(identity)
        output = tmp_path / identity
        output.mkdir()
        with patch.object(create_poster, 'create_poster', wraps=create_poster.create_poster) as compose:
            render(item['request'], studio.store.directory(identity, item['revision']) / 'source', output)
        assert compose.call_args.args[0].text == expected


@pytest.mark.parametrize(('category', 'path'), [
    ('genre', ACTION), ('playlist', PLAYLIST), ('franchise', 'franchise/Reacher.jpg'),
    ('universe', 'universe/avp.jpg'), ('seasonal', 'seasonal/aapi.jpg'), ('studio', 'studio/101 Studios.jpg'),
])
@pytest.mark.parametrize('treatment', ['white', 'original'])
def test_modify_logo_treatment_reaches_poster_and_companions(studio, category, path, treatment):
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    selection = next(key for key, (_, destination) in guided.catalog_targets(category).items() if destination == path)
    page = studio.author.get('/posters/new?' + urlencode(dict(action='replace', category=category, poster=selection)),
                             base_url=ORIGIN)
    if category != 'studio':
        assert b'<option value="white" selected>Make logo white</option>' in page.data
    draft = studio.create('replace', category, selection, background='#26354A',
                          logo_color=treatment, source=logo())
    assert draft.status_code == 302, draft.text
    identity = studio.submit(draft.location, render=True)
    item = studio.store.item(identity)
    assert item['request']['guided']['logo_color'] == treatment
    exception = treatment == 'original' and category != 'studio'
    detail = studio.author.get(draft.location, base_url=ORIGIN)
    assert re.search(rb'<figcaption>Current artwork.*?Background color \(catalog\).*?</figcaption>', detail.data, re.S)
    assert re.search(rb'<figcaption>Proposed artwork.*?HEX #26354A.*?RGB 38, 53, 74.*?</figcaption>', detail.data, re.S)
    assert b'<details><summary>Validation</summary>' in detail.data
    queue = studio.reviewer.get(f'/posters/?category={category}', base_url=ORIGIN)
    assert (b'Color exception' in queue.data) == exception
    review = studio.reviewer.get(draft.location + '/destination', base_url=ORIGIN)
    assert (b'Approval accepts the original logo colors' in review.data) == exception
    assert b'RGB 38, 53, 74' in review.data
    for asset in ('logo', 'standard', 'bigger'):
        asset_response = studio.author.get(draft.location + f'/1/{asset}', base_url=ORIGIN)
        assert asset_response.status_code == 200
        with Image.open(BytesIO(asset_response.data)) as image:
            colors = {pixel[:3] for pixel in image.convert('RGBA').get_flattened_data() if pixel[3] >= 248}
            if treatment == 'white':
                assert colors == {(255, 255, 255)}
            else:
                assert any(r > 210 and 150 < g < 210 and b < 120 for r, g, b in colors)
    preview = studio.author.get(draft.location + '/1/poster', base_url=ORIGIN)
    with Image.open(BytesIO(preview.data)) as image:
        sample = image.resize((200, 300))
        assert any(r > 210 and 150 < g < 210 and b < 120 for r, g, b in sample.get_flattened_data()) == (treatment == 'original')


def test_new_catalog_add_reuses_the_published_seasonal_logo(studio):
    path = 'seasonal/aapi.jpg'
    published_logo = 'seasonal/logos/APAC month.png'
    studio.remote.put(published_logo, logo()[0].getvalue())
    key = next(key for key, (_, dest) in guided.catalog_targets('seasonal').items() if dest == path)
    draft = studio.create('add', 'seasonal', key)
    assert draft.status_code == 302, draft.text
    item = studio.store.item(draft.location.rsplit('/', 1)[1])
    intent = item['request']['guided']
    assert intent['destination'] == path and intent['logo_source'] == 'published'
    assert intent['reuse_companions'] and intent['companions']['logo'] == studio.remote.default_files[published_logo]


def test_seasonal_modify_preserves_companions_shared_by_christmas_posters(studio):
    path = 'seasonal/christmas_cartoons.jpg'
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, dest) in guided.catalog_targets('seasonal').items() if dest == path)
    modified = studio.create('replace', 'seasonal', key, source=logo())
    assert modified.status_code == 302, modified.text
    item = studio.store.item(modified.location.rsplit('/', 1)[1])
    intent = item['request']['guided']
    assert intent['shared_catalog_logo'] is True and 'companions' not in intent
    assert studio.submit(modified.location, render=True) == item['id']


def test_previous_genre_and_playlist_artwork_fingerprints_remain_valid():
    from poster_server.adapters import template
    from poster_server.artwork import identity

    for category, path in (('genre', ACTION), ('playlist', PLAYLIST)):
        key = next(key for key, (_, destination) in guided.catalog_targets(category).items() if destination == path)
        current = template('default', key)
        prior = dict(current, application=dict(current['application'],
                     **{'adapters.py': '3e42664bfc2b961c381d877061750d647e6f60ee83b8e8c5a5fd0eb22da0d171'}))
        prior_artwork = dict(identity(), studio='ba028b799b63a6cc501b5164ebef7cad4a0507b3326ef4cfa2256383c0083544')
        saved = dict(template_snapshot=prior, template_hash=fingerprint(prior),
                     guided=dict(category=category, companions={}, artwork_identity=prior_artwork))
        assert template_matches(saved, current)
        assert not template_matches(saved, dict(current, key='different'))


def test_publication_inline_review_and_bulk_approval(studio):
    from poster_server import publication_plan

    paths = [f'genre/Review {name}.jpg' for name in ('First', 'Second', 'Changed', 'Question', 'Reject')]
    for path in paths:
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    artwork = replacement.current_artwork(paths)
    contributor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    identities = studio.store.submit_deletions(contributor, [
        (dict(action='delete', category='genre', destination=path, previous=artwork[path][0],
              proposed=False, reason='Test deletion'), artwork[path][1])
        for path in paths
    ])
    first, second, changed, question, rejected = identities
    report = studio.store.item(question)['report']
    report['warnings'] = ['Review this warning']
    with studio.store.db() as db:
        db.execute('UPDATE revisions SET report=? WHERE id=?', (json.dumps(report), question))

    url = '/posters/publication'
    page = studio.reviewer.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'How review and publication work' in page.data
    assert b'Review artwork and decide' in page.data
    assert b'Review this warning' in page.data
    assert b'Awaiting approval with issues (1)' in page.data
    assert b'data-review-visible-count>5<' in page.data
    tokens = {value.split(':', 1)[0]: value for value in
              re.findall(r'name="approve_selection" value="([^"]+)"', page.text)}
    assert set(tokens) == {first, second, changed, rejected}
    csrf = field(page, 'csrf')

    # Invalid decisions stay inline, and a question is recorded for the contributor.
    def decision(identity, action, reason):
        item = studio.store.item(identity)
        return studio.reviewer.post(url, base_url=ORIGIN,
                                    data=dict(csrf=csrf, review_id=identity, revision=item['revision'],
                                              binding=item['binding'], decision=action, reason=reason))

    response = decision(question, 'changes_requested', '')
    assert response.status_code == 409
    assert b'Review this warning' in response.data and b'A reason is required' in response.data
    assert studio.store.item(question)['status'] == 'ready_for_review'
    assert decision(question, 'changes_requested', 'Can you explain the reason?').status_code == 200
    assert studio.store.item(question)['status'] == 'changes_requested'
    assert studio.store.history(question)[-1]['reason'] == 'Can you explain the reason?'
    assert decision(rejected, 'rejected', 'Keep this poster.').status_code == 200
    assert studio.store.item(rejected)['status'] == 'rejected'

    author_page = studio.author.get('/posters/', base_url=ORIGIN)
    assert studio.author.post(url, base_url=ORIGIN, data=dict(
        csrf=field(author_page, 'csrf'), approval='approve', approve_selection=[tokens[first]]
    )).status_code == 403

    # A changed destination is left in the queue; the other selected revisions
    # are approved and planned together using one inventory lookup per stage.
    studio.remote.put(paths[2], image_bytes('JPEG', 'red'))
    with patch('poster_server.publication_plan.destinations', wraps=publication_plan.destinations) as inventory:
        result = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
            csrf=csrf, approval='preview', approve_selection=[tokens[first], tokens[second], tokens[changed]]
        ))
        assert inventory.call_count == 2
    assert result.status_code == 200, result.text
    assert b'2 submissions approved' in result.data
    assert b'1 submission needs another review' in result.data
    assert b'genre/Review Changed.jpg changed' in result.data
    assert b'2 approved submissions included' in result.data
    assert b'1 planned GitHub pull requests' in result.data
    assert studio.store.item(first)['status'] == studio.store.item(second)['status'] == 'approved'
    assert studio.store.item(changed)['status'] == 'ready_for_review'
    assert studio.remote.pr_writes == 0 and not receipts(studio.store)

    studio.fields = dict(csrf=csrf, scope='selected', poster=[first, second])
    studio.confirm(result)
    queued = studio.reviewer.get(url, base_url=ORIGIN)
    assert b'Publication in progress (1 batches)' in queued.data
    assert len(receipts(studio.store)) == 2


def test_bulk_review_decisions_require_acknowledgements_and_shared_reason(studio):
    paths = [f'genre/Bulk review {name}.jpg' for name in ('Reject A', 'Reject B', 'Question A', 'Question B', 'Stale', 'Approve')]
    raw = image_bytes('JPEG', 'green')
    for path in paths:
        studio.remote.put(path, raw)
    artwork = replacement.current_artwork(paths)
    contributor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    first, second, question_a, question_b, stale, approve = studio.store.submit_deletions(contributor, [
        (dict(action='delete', category='genre', destination=path, previous=artwork[path][0],
              proposed=False, reason='Test deletion'), artwork[path][1]) for path in paths
    ])
    # A flagged submission can be rejected or returned for changes, but cannot be bulk approved.
    report = studio.store.item(second)['report']
    report['warnings'] = ['Review this warning']
    with studio.store.db() as db:
        db.execute('UPDATE revisions SET report=? WHERE id=?', (json.dumps(report), second))

    url = '/posters/publication'
    page = studio.reviewer.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'Reject selected' in page.data and b'Request changes for selected' in page.data
    assert b'I reviewed this revision and approve it with the batch' in page.data
    assert b'data-review-visible-count>6<' in page.data

    def tokens(name):
        return {value.split(':', 1)[0]: value for value in
                re.findall(fr'name="{name}" value="([^"]+)"', page.text)}

    selected = tokens('review_selection')
    reviewed = tokens('approve_selection')
    assert len(selected) == 6 and len(reviewed) == 5 and second not in reviewed
    csrf = field(page, 'csrf')

    # Selecting rows for rejection cannot authorize approval.
    response = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
        csrf=csrf, approval='approve', review_selection=[selected[first], selected[second]]
    ))
    assert response.status_code == 409 and b'mark it reviewed for approval' in response.data
    assert studio.store.item(first)['status'] == 'ready_for_review'
    response = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
        csrf=csrf, approval='rejected', review_selection=[selected[first], selected[second]], reason=' '
    ))
    assert response.status_code == 409 and b'A shared reason is required' in response.data
    assert all(studio.store.item(identity)['status'] == 'ready_for_review' for identity in (first, second))

    item = studio.store.item(stale)
    maintainer = studio.store.logscan_user(MAINTAINER)
    studio.store.decide(stale, maintainer, 'changes_requested', item['revision'], item['binding'], 'Already reviewed')
    before = dict(studio.remote.default_files)
    with patch('poster_server.publication_plan.destinations', side_effect=AssertionError('Negative decisions must not query GitHub')):
        result = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
            csrf=csrf, approval='rejected', review_selection=[selected[first], selected[second], selected[stale]],
            approve_selection=reviewed[approve], reason='Keep the existing published posters.'
        ))
        assert result.status_code == 200, result.text
        assert b'2 submissions rejected' in result.data
        assert b'1 submission needs another review' in result.data
        assert re.search(fr'name="approve_selection" value="{approve}:[^"]+" checked', result.text)
        for identity in (first, second):
            assert studio.store.item(identity)['status'] == 'rejected'
            assert studio.store.history(identity)[-1]['reason'] == 'Keep the existing published posters.'
        assert studio.store.item(stale)['status'] == 'changes_requested'
        result = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
            csrf=csrf, approval='changes_requested', review_selection=[selected[question_a], selected[question_b]],
            approve_selection=reviewed[approve], reason='Can you explain why these should be deleted?'
        ))
        assert result.status_code == 200, result.text
        assert b'2 submissions returned for changes' in result.data
        for identity in (question_a, question_b):
            assert studio.store.item(identity)['status'] == 'changes_requested'
            assert studio.store.history(identity)[-1]['reason'] == 'Can you explain why these should be deleted?'
    assert studio.remote.default_files == before and studio.remote.pr_writes == 0
    assert not receipts(studio.store)

    result = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
        csrf=csrf, approval='approve', approve_selection=reviewed[approve]
    ))
    assert result.status_code == 200 and b'1 submission approved' in result.data
    assert studio.store.item(approve)['status'] == 'approved'


def test_publication_bulk_approval_handles_57_submissions(studio):
    from poster_server import publication_plan

    paths = [f'genre/Batch {index:02d}.jpg' for index in range(57)]
    raw = image_bytes('JPEG', 'green')
    for path in paths:
        studio.remote.put(path, raw)
    artwork = replacement.current_artwork(paths)
    contributor = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    identities = studio.store.submit_deletions(contributor, [
        (dict(action='delete', category='genre', destination=path, previous=artwork[path][0],
              proposed=False, reason='Test deletion'), artwork[path][1]) for path in paths
    ])
    url = '/posters/publication'
    page = studio.reviewer.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'data-review-visible-count>57<' in page.data
    tokens = re.findall(r'name="approve_selection" value="([^"]+)"', page.text)
    assert len(tokens) == 57
    with patch('poster_server.publication_plan.destinations', wraps=publication_plan.destinations) as inventory:
        plan = studio.reviewer.post(url, base_url=ORIGIN, data=dict(
            csrf=field(page, 'csrf'), approval='preview', approve_selection=tokens
        ))
        assert inventory.call_count == 2
    assert plan.status_code == 200, plan.text
    assert b'57 submissions approved' in plan.data
    assert b'57 approved submissions included' in plan.data
    assert all(studio.store.item(identity)['status'] == 'approved' for identity in identities)
    assert not receipts(studio.store) and studio.remote.pr_writes == 0


def test_bulk_delete_gallery_submits_exact_independent_requests(studio):
    path_a, path_b = 'genre/Retired First.jpg', 'genre/Retired Second.jpg'
    for path in (path_a, path_b):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    root = '/posters/new?action=delete&category=genre&per_page=5'
    gallery = studio.author.get(root, base_url=ORIGIN)
    assert gallery.status_code == 200
    assert gallery.data.count(b'type="checkbox" name="target"') == 2
    values = [studio.remote.default_files[path] + ':' + path for path in (path_a, path_b)]
    url = '/posters/delete/genre/selection?per_page=5'
    fields = dict(csrf=field(gallery, 'csrf'), target=values)
    review = studio.author.post(url, base_url=ORIGIN, data=dict(fields, step='review'))
    assert review.status_code == 200 and b'Shared deletion reason' in review.data
    assert b'Request deletion of 2 posters' in review.data and b'Submit deletion requests' in review.data
    assert b'Background color (catalog)' not in review.data
    assert b'name="reason_0"' in review.data and b'name="reason_1"' in review.data
    assert b'per_page=5' in review.data
    confirmed = dict(fields, step='submit', reason='Shared reason', reason_1='Individual reason')
    studio.remote.put(path_b, image_bytes('JPEG', 'red'))
    stale = studio.author.post(url, base_url=ORIGIN, data=confirmed)
    assert stale.status_code == 409 and b'changed' in stale.data
    duplicate = studio.author.post(url, base_url=ORIGIN, data=dict(fields, step='review', target=values[:1] * 2))
    assert duplicate.status_code == 409 and b'only once' in duplicate.data
    assert not studio.store.list(studio.store.logscan_user(MAINTAINER))
    studio.remote.default_files[path_b] = values[1].split(':', 1)[0]
    denied = studio.author.post(url, base_url=ORIGIN, data=dict(confirmed, reason='', reason_1=''))
    assert denied.status_code == 409
    for _ in range(2):
        submitted = studio.author.post(url, base_url=ORIGIN, data=confirmed)
        assert submitted.status_code == 201, submitted.text
        assert b'Deletion requests submitted' in submitted.data
    items = {json.loads(item['request'])['guided']['destination']: item
             for item in studio.store.list(studio.store.logscan_user(MAINTAINER))}
    assert set(items) == {path_a, path_b}
    assert all(item['status'] == 'ready_for_review' for item in items.values())
    for path, reason in ((path_a, 'Shared reason'), (path_b, 'Individual reason')):
        item = studio.store.inspect(items[path]['id'])
        intent = item['request']['guided']
        assert intent['reason'] == reason and intent['previous']['blob'] == studio.remote.default_files[path]
        assert studio.store.history(item['id'])[-1]['binding'] == item['binding']
    first = '/posters/submissions/' + items[path_a]['id']
    assert studio.author.get(first + '/destination', base_url=ORIGIN).status_code == 403
    with patch('poster_server.publication_plan.destinations', side_effect=AssertionError('queue should not query GitHub')):
        awaiting = studio.reviewer.get('/posters/publication', base_url=ORIGIN)
        assert awaiting.status_code == 200
        assert b'Awaiting approval (2)' in awaiting.data and b'Ready for approval (2)' in awaiting.data
        assert first.encode() in awaiting.data
        assert ('/posters/submissions/' + items[path_b]['id']).encode() in awaiting.data
    assert studio.decision(first).status_code == 302
    with patch('poster_server.publication_plan.destinations', side_effect=AssertionError('queue should not query GitHub')):
        approved = studio.reviewer.get('/posters/publication', base_url=ORIGIN)
        assert b'Awaiting approval (1)' in approved.data
        assert b'Approved, awaiting publication (1)' in approved.data
        assert b'Preview all eligible (1)' in approved.data
    assert studio.plan(items[path_a]['id']).status_code == 200
    assert studio.store.inspect(items[path_b]['id'])['status'] == 'ready_for_review'
    assert studio.remote.pr_writes == 0
    assert studio.decision('/posters/submissions/' + items[path_b]['id']).status_code == 302

    publication_url = '/posters/publication'
    page = studio.reviewer.get(publication_url, base_url=ORIGIN)
    studio.fields = dict(csrf=field(page, 'csrf'), scope='all')
    with patch('poster_server.publication_plan.destinations', side_effect=GitHubError('inventory unavailable')):
        blocked_plan = studio.reviewer.post(publication_url, base_url=ORIGIN, data=studio.fields)
        assert blocked_plan.status_code == 409
        assert b'Cannot verify the current Default-Images destination' in blocked_plan.data
        assert b'Approved, awaiting publication (2)' in blocked_plan.data
    plan = studio.reviewer.post(publication_url, base_url=ORIGIN, data=studio.fields)
    assert b'2 approved submissions included' in plan.data
    assert b'1 planned GitHub pull requests' in plan.data
    studio.confirm(plan)
    queued = studio.reviewer.get(publication_url, base_url=ORIGIN)
    assert b'Approved, awaiting publication (0)' in queued.data
    assert b'Publication in progress (1 batches)' in queued.data
    assert b'2 submissions' in queued.data
    assert b'name="poster" value=' not in queued.data
    assert run_once(studio.store, studio.remote)
    studio.due()
    studio.store = Store(studio.store.root)
    assert run_once(studio.store, studio.remote)
    assert (studio.remote.pr_writes, studio.remote.ref_writes) == (1, 1)
    recorded = receipts(studio.store)
    assert len(recorded) == 2 and {(row['pr'], row['state']) for row in recorded} == {(3, 'pr_open')}
    for path in (path_a, path_b):
        del studio.remote.default_files[path]
    studio.merge()
    assert {row['state'] for row in receipts(studio.store)} == {'published'}
    published = studio.reviewer.get(publication_url, base_url=ORIGIN)
    assert b'Approved, awaiting publication (0)' in published.data
    assert b'Publication history (1 completed batches)' in published.data
    assert published.data.count(b'Pull request #3') == 1


@pytest.mark.parametrize('action', ['add', 'delete'])
def test_add_and_delete_use_search_and_replace_page_sizes(studio, action):
    for index in range(12):
        studio.remote.put(f'genre/Studio Archive {index:02}.jpg', image_bytes('JPEG', 'green'))
    url = f'/posters/new?action={action}&category=genre&q=studio+archive&per_page=5&page=2'
    gallery = studio.author.get(url, base_url=ORIGIN)
    assert gallery.status_code == 200
    assert gallery.data.count(b'loading="lazy"') == 5
    assert b'Page 2 of 3' in gallery.data and b'Studio Archive 05' in gallery.data
    assert b'q=studio+archive&amp;page=3&amp;per_page=5' in gallery.data
    expected = b'name="target"' if action == 'delete' else b'base=genre/'
    assert expected in gallery.data


@pytest.mark.parametrize("count", [25, 200])
def test_saved_revision_history_does_not_block_replacements_or_deletions(studio, count):
    author = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    with studio.store.db() as db:
        for number in range(count):
            identity = f'{number:032x}'
            db.execute('INSERT INTO submissions VALUES(?,?,1)', (identity, author['id']))
            db.execute("INSERT INTO revisions VALUES(?,1,?,'fixture',NULL,NULL,NULL,'withdrawn',0)",
                       (identity, '{"kind":"default"}'))
    studio.remote.put(ACTION, image_bytes('JPEG', 'green'))
    key = next(key for key, (_, path) in guided.catalog_targets('genre').items() if path == ACTION)
    replacement = studio.create('replace', 'genre', key, source=logo())
    assert replacement.status_code == 302, replacement.text

    studio.remote.put(RETIRED, image_bytes('JPEG', 'green'))
    single = studio.create('delete', 'genre', RETIRED, reason='Retired from the catalog.')
    assert single.status_code == 302, single.text

    paths = ['genre/Retired Alpha.jpg', 'genre/Retired Beta.jpg']
    for path in paths:
        studio.remote.put(path, image_bytes('JPEG', 'blue'))
    guided.invalidate_replacement_inventory()
    gallery = studio.author.get('/posters/new?action=delete&category=genre', base_url=ORIGIN)
    targets = [studio.remote.default_files[path] + ':' + path for path in paths]
    result = studio.author.post('/posters/delete/genre/selection', base_url=ORIGIN,
                                data=dict(csrf=field(gallery, 'csrf'), step='submit', target=targets,
                                          reason='Retired from the catalog.'))
    assert result.status_code == 201, result.text
    assert b'Deletion requests submitted' in result.data
    assert len(studio.store.list(author)) == 4


class CatalogGitHubFixture(GitHubFixture):
    def head(self, branch):
        assert branch == 'main'
        return super().head('master')

    def ref(self, branch):
        return super().ref('master' if branch == 'main' else branch)

    def path_entry(self, tree, path):
        blob = self.lookup(tree, path)
        if blob:
            return dict(type='blob', mode='100644', sha=blob, size=len(self.blobs[blob]))

    def request(self, category, value=None, *, payload=None, params=None):
        if category != 'create_pull':
            return super().request(category, value, payload=payload, params=params)
        from poster_server import catalog_retirement as catalog
        assert payload['base'] == catalog.BRANCH
        try:
            return super().request(category, value, payload=dict(payload, base='master'), params=params)
        finally:
            self.pull['head']['repo']['full_name'] = catalog.REPOSITORY
            self.pull['base'].update(ref=catalog.BRANCH, repo={'full_name': catalog.REPOSITORY})


def test_new_artwork_drafts_catalog_and_publication_from_one_approval(studio):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement as catalog

    category = 'franchise'
    destination = f'{category}/New Series.jpg'
    created = studio.create('add', category, 'unmapped', source=(logo()[0], 'New Series.png'),
                            logo_color='original')
    assert created.status_code == 302, created.text
    identity = studio.submit(created.location, render=True)
    item = studio.store.inspect(identity)
    detail = studio.author.get(created.location, base_url=ORIGIN)
    assert b'Add the Kometa collection or playlist definition' not in detail.data
    assert b'Background color' in detail.data and b'RGB ' in detail.data
    approval = studio.reviewer.get(created.location + '/destination', base_url=ORIGIN)
    assert b'Logo color exception' in approval.data
    assert studio.decision(created.location, page=approval).status_code == 302
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for file in guided.CATALOG.glob('*.yml'):
        dic.put(catalog.PREFIX + file.name, file.read_bytes())
    dic.put(catalog.PREFIX + 'index-v1.json', (guided.CATALOG / 'index-v1.json').read_bytes())
    dic.put(catalog.LEDGER, LEDGER_PATH.read_bytes())

    assert run_once(studio.store, studio.remote, dic)
    assert (dic.pr_writes, studio.remote.pr_writes) == (1, 0)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    receipt, = receipts(studio.store)
    assert receipt['catalog_pr'] == 3 and receipt['pr'] is None
    assert dic.files['create_defaults/logos_franchise/New Series.png'] == item['report']['companions']['logo']['blob']
    dic.default_files.update(dic.files)
    raw_index = dic.blobs[dic.default_files[catalog.PREFIX + 'index-v1.json']]
    index = json.loads(raw_index)
    assert index['sha256'] == fingerprint({key: value for key, value in index.items() if key != 'sha256'})
    records = guided.catalog_records(lambda name: dic.blobs[dic.default_files[catalog.PREFIX + name]])
    record = next(row for row in records if row['id'] == f'{category}.{identity}')
    assert index['posters'][record['id']]['definition'] == record['id']
    assert record['output']['remote_paths'] == {'en': destination}
    assert record['composer']['base_color'] == item['request']['guided']['background']
    assert record['caption']['mode'] == 'none'
    guided.Definition.create(record)

    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert (dic.pr_writes, studio.remote.pr_writes) == (1, 1)
    studio.remote.default_files.update(studio.remote.files)
    assert hashlib.sha256(studio.remote.blobs[studio.remote.default_files[destination]]).hexdigest() == item['artifact_hash']
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'


@pytest.mark.parametrize(('category', 'source'), [
    ('franchise', 'franchise/Reacher.jpg'),
    ('universe', 'universe/avp.jpg'),
    ('studio', 'studio/101 Studios.jpg'),
])
def test_modify_can_save_and_correct_a_rename_without_upload(studio, category, source):
    poster = image_bytes('JPEG', 'green')
    studio.remote.put(source, poster)
    selection = next(key for key, (_, path) in guided.catalog_targets(category).items() if path == source)
    page_url = '/posters/new?' + urlencode(dict(action='replace', category=category, poster=selection))
    page = studio.author.get(page_url, base_url=ORIGIN)
    assert b'Rename published poster' in page.data
    assert b'Background color (catalog)' in page.data and b'RGB ' in page.data
    gallery = studio.author.get(f'/posters/new?action=delete&category={category}', base_url=ORIGIN)
    removal_preview = studio.author.post(f'/posters/delete/{category}/selection', base_url=ORIGIN, data=dict(
        csrf=field(gallery, 'csrf'), target=studio.remote.default_files[source] + ':' + source, step='review'))
    assert b'Background color (catalog)' in removal_preview.data and b'RGB ' in removal_preview.data
    payload = dict(csrf=field(page, 'csrf'), selection=selection, published_blob=field(page, 'published_blob'),
                   poster_name='Renamed Poster')
    url = f'/posters/rename/{category}'
    occupied = f'{category}/Renamed Poster.jpg'
    studio.remote.put(occupied, poster)
    blocked = studio.author.post(url, base_url=ORIGIN, data=payload, headers={'Accept': 'application/json'})
    assert blocked.status_code == 409 and 'already exists' in blocked.json['error']
    del studio.remote.default_files[occupied]

    saved = studio.author.post(url, base_url=ORIGIN, data=payload)
    assert saved.status_code == 302, saved.text
    identity = saved.location.rsplit('/', 1)[1]
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview'
    assert studio.author.get(saved.location + '/1/poster', base_url=ORIGIN).data == poster
    assert item['request']['guided']['destination'] == occupied
    detail = studio.author.get(saved.location, base_url=ORIGIN)
    assert b'Background color (catalog)' in detail.data and b'RGB ' in detail.data
    assert b'data-auto-preview' not in detail.data

    corrected = studio.author.get('/posters/new?' + urlencode(dict(revise=identity)),
                                  base_url=ORIGIN, follow_redirects=True)
    assert field(corrected, 'poster_name') == 'Renamed Poster'
    edit = studio.author.post(url, base_url=ORIGIN, data=dict(
        payload, revise=identity, expected_revision=field(corrected, 'expected_revision'), poster_name='Corrected Name'))
    assert edit.status_code == 302 and edit.location == saved.location
    revised = studio.store.item(identity)
    assert revised['request']['guided']['destination'] == f'{category}/Corrected Name.jpg'
    assert revised['source_hash'] == item['source_hash']


def test_rename_merges_catalog_then_reuses_exact_published_blobs(studio, monkeypatch):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement as catalog
    from test_publisher import BASE, HEAD

    source, destination = 'franchise/Reacher.jpg', 'franchise/New Reacher.jpg'
    old = companion_paths(source)
    new = companion_paths(destination)
    studio.remote.put(source, image_bytes('JPEG', 'green'))
    for kind, path in old.items():
        studio.remote.put(path, logo(padding=len(kind))[0].getvalue())
    original = dict(studio.remote.default_files)

    selection = next(key for key, (_, path) in guided.catalog_targets('franchise').items() if path == source)
    page_url = '/posters/new?' + urlencode(dict(action='replace', category='franchise', poster=selection))
    page = studio.author.get(page_url, base_url=ORIGIN)
    saved = studio.author.post('/posters/rename/franchise', base_url=ORIGIN, data=dict(
        csrf=field(page, 'csrf'), selection=selection, published_blob=field(page, 'published_blob'), poster_name='New Reacher'))
    assert saved.status_code == 302, saved.text
    identity = studio.submit(saved.location)
    studio.remote.put(old['logo'], logo(padding=100)[0].getvalue())
    stale = studio.reviewer.get(saved.location + '/destination', base_url=ORIGIN)
    assert stale.status_code == 409 and b'published artwork changed' in stale.data
    studio.remote.default_files[old['logo']] = original[old['logo']]
    approval = studio.reviewer.get(saved.location + '/destination', base_url=ORIGIN)
    assert b'Approve rename' in approval.data
    studio.bulk_approve(identity)
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for file in guided.CATALOG.glob('*.yml'):
        dic.put(catalog.PREFIX + file.name, file.read_bytes())
    dic.put(catalog.LEDGER, LEDGER_PATH.read_bytes())
    path = 'logos_franchise/Reacher.png'
    dic.put('create_defaults/' + path, (guided.CATALOG.parents[1] / path).read_bytes())

    assert run_once(studio.store, studio.remote, dic)
    assert (dic.pr_writes, studio.remote.pr_writes) == (1, 0)
    studio.due()
    studio.store = Store(studio.store.root)
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['catalog_pr'] == 3
    changed = catalog.PREFIX + 'franchise.yml'
    assert b'en: "franchise/New Reacher.jpg"' in dic.blobs[dic.files[changed]]
    assert dic.files['create_defaults/logos_franchise/New Reacher.png'] == dic.default_files['create_defaults/' + path]
    dic.default_files.update(dic.files)
    original_definition = next(row for row in catalog.installed_records() if row['id'] == selection)
    records = guided.catalog_records(lambda name: dic.blobs[dic.default_files[catalog.PREFIX + name]])
    renamed_definition = next(row for row in records if row['id'] == selection)
    assert renamed_definition['composer']['base_color'] == original_definition['composer']['base_color']
    assert renamed_definition['output']['remote_paths'] == {'en': destination}
    guided.Definition.create(renamed_definition)

    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)

    moves = {destination: source, **{new[kind]: old[kind] for kind in old}}
    original_request = studio.remote.request

    def report_git_renames(action, value=None, **options):
        result = original_request(action, value, **options)
        if action not in ('files', 'compare') or (action == 'compare' and value != BASE + '...' + HEAD):
            return result
        entries = result['files'] if action == 'compare' else result
        by_path = {row['filename']: row for row in entries}
        renamed = [dict(by_path[after], status='renamed', previous_filename=before)
                   for after, before in moves.items()]
        return dict(result, files=renamed) if action == 'compare' else renamed

    monkeypatch.setattr(studio.remote, 'request', report_git_renames)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1
    assert studio.remote.files == ({after: original[before] for after, before in moves.items()}
                                   | {before: None for before in moves.values()})

    studio.remote.default_files = {after: original[before] for after, before in moves.items()}
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    receipt, = receipts(studio.store)
    assert (receipt['state'], receipt['catalog_pr'], receipt['pr']) == ('published', 3, 3)


def test_catalog_retirement_and_artwork_remove_in_order_with_restart(studio, tmp_path):
    from create_defaults.bulk.catalog import load_catalog
    from create_defaults.bulk.retirement import LEDGER_PATH, parse_retirements
    from poster_server import catalog_retirement as catalog

    path = 'genre/1001 Movies You Must See Before You Die.jpg'
    filename = catalog.PREFIX + 'genre.yml'
    binding = catalog.plan(path)
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    gallery = studio.author.get('/posters/new?action=delete&category=genre', base_url=ORIGIN)
    url = '/posters/delete/genre/selection'
    target = studio.remote.default_files[path] + ':' + path
    payload = dict(csrf=field(gallery, 'csrf'), target=target)
    review = studio.author.post(url, base_url=ORIGIN, data=dict(payload, step='review'))
    assert b'Why should this poster be deleted?' in review.data
    assert b'Catalog retirement included' not in review.data
    outcome = studio.author.post(url, base_url=ORIGIN, data=dict(payload, step='submit', reason='Retire this poster.'))
    assert outcome.status_code == 201, outcome.text
    identity = studio.store.list(studio.store.logscan_user(MAINTAINER))[0]['id']
    detail_url = '/posters/submissions/' + identity
    contributor = studio.author.get(detail_url, base_url=ORIGIN)
    assert contributor.status_code == 200
    assert b'Catalog retirement included' not in contributor.data
    approval = studio.reviewer.get(detail_url + '/destination', base_url=ORIGIN)
    assert b'Catalog retirement included' in approval.data
    assert b'Approve catalog retirement and artwork deletion' in approval.data
    assert studio.decision(detail_url, page=approval).status_code == 302
    plan = studio.plan(identity)
    assert b'1 planned GitHub pull requests' in plan.data and b'1 additional DIC' in plan.data
    studio.confirm(plan)

    dic = CatalogGitHubFixture()
    for source in guided.CATALOG.glob('*.yml'):
        dic.put(catalog.PREFIX + source.name, source.read_bytes())
    dic.put(catalog.LEDGER, LEDGER_PATH.read_bytes())
    original = dic.default_files[filename]
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0
    studio.due()
    studio.store = Store(studio.store.root)
    assert run_once(studio.store, studio.remote, dic)
    receipt, = receipts(studio.store)
    assert receipt['catalog_pr'] == 3 and receipt['pr'] is None and studio.remote.pr_writes == 0
    contributor = studio.author.get(detail_url, base_url=ORIGIN)
    assert b'Preparing artwork deletion' in contributor.data
    assert b'Catalog PR' not in contributor.data
    reviewer = studio.reviewer.get(detail_url, base_url=ORIGIN)
    assert b'Catalog PR #3' in reviewer.data
    assert set(dic.files) == {catalog.LEDGER}
    changed = dic.blobs[dic.files[catalog.LEDGER]]
    assert parse_retirements(changed) == {binding['id']: {'path': path, 'fingerprint': binding['fingerprint']}}
    assert dic.default_files[filename] == original
    ledger = tmp_path / 'retired-posters.json'
    ledger.write_bytes(changed)
    with patch('create_defaults.bulk.retirement.LEDGER_PATH', ledger):
        assert binding['id'] not in {item.id for item in load_catalog(['Genre'])}
        with pytest.raises(ValueError, match='has been retired'):
            load_catalog(['Genre'], posters=[binding['id']])
        historical = load_catalog(['Genre'], posters=[binding['id']], include_retired=True)
        assert historical[0].id == binding['id']

    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 0
    [blocked] = receipts(studio.store)
    assert blocked['state'] == 'needs_attention'
    assert 'still contains a reference' in blocked['error']
    dic.default_files.update(dic.files)
    # The fake server uses a fixed tree ID for its merged tree.
    catalog.snapshot.cache_clear()
    retry(studio.store, studio.store.logscan_user(MAINTAINER), blocked['batch'])
    assert run_once(studio.store, studio.remote, dic)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert (dic.pr_writes, studio.remote.pr_writes) == (1, 1)
    del studio.remote.default_files[path]
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-16T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    receipt, = receipts(studio.store)
    assert (receipt['state'], receipt['catalog_pr'], receipt['pr']) == ('published', 3, 3)


def test_catalog_retirement_rejects_changed_definition(studio):
    from poster_server import catalog_retirement as catalog

    path = 'genre/1001 Movies You Must See Before You Die.jpg'
    binding = catalog.plan(path)
    assert binding
    records = [dict(row, display_name='Changed') if row['id'] == binding['id'] else row
               for row in catalog.installed_records()]
    with pytest.raises(ValueError, match='catalog entry or its references changed'):
        catalog.changes((records, guided.references_for(records), '1' * 40, {}),
                        [{'destination': path, 'retirement': binding}])


def test_submission_filters_and_bulk_withdraw_keep_revision_and_permissions(studio):
    from uuid import uuid4

    owner = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    reviewer = studio.store.logscan_user(MAINTAINER)
    ids = {}
    with studio.store.db() as db:
        for action, actor in [('add', owner), ('replace', owner), ('delete', owner), ('private', reviewer)]:
            identity = ids[action] = uuid4().hex
            db.execute('INSERT INTO submissions VALUES(?,?,1)', (identity, actor['id']))
            metadata = {'action': action, 'category': 'playlist' if action == 'replace' else 'genre'}
            request = dict(kind='default', title=f'Test {action}', guided=metadata)
            db.execute("INSERT INTO revisions VALUES(?,1,?,'test',NULL,NULL,NULL,'ready_for_review',0)",
                       (identity, json.dumps(request)))
    filtered = studio.author.get('/posters/?action=delete', base_url=ORIGIN)
    assert b'Test delete' in filtered.data and b'Test replace' not in filtered.data
    listing = studio.author.get('/posters/', base_url=ORIGIN)
    assert b'Test add' in listing.data and b'Test private' not in listing.data
    assert 'Add · Genre'.encode() in listing.data and 'Modify · Playlist'.encode() in listing.data
    combined = studio.author.get('/posters/?action=replace&category=playlist', base_url=ORIGIN)
    assert b'Test replace' in combined.data and b'Test delete' not in combined.data
    assert b'action=replace&amp;category=playlist" aria-current="page">Playlist' in combined.data
    empty = studio.author.get('/posters/?action=replace&category=genre', base_url=ORIGIN)
    assert b'No submissions match' in empty.data
    url = '/posters/submissions/selection'
    payload = dict(csrf=field(listing, 'csrf'), submission=[ids['add']+':1', ids['replace']+':1'])
    review = studio.author.post(url, base_url=ORIGIN, data=dict(payload, operation='review'))
    assert b'Test add' in review.data and b'Test replace' in review.data
    assert 'Add · Genre'.encode() in review.data and 'Modify · Playlist'.encode() in review.data
    stale = studio.author.post(url, base_url=ORIGIN, data=dict(payload, operation='confirm_withdraw',
                               submission=[ids['add']+':1', ids['replace']+':2']))
    assert stale.status_code == 409 and studio.store.item(ids['add'])['status'] == 'ready_for_review'
    unauthorized = studio.author.post(url, base_url=ORIGIN, data=dict(payload, operation='confirm_withdraw',
                                      submission=[ids['add']+':1', ids['private']+':1']))
    assert unauthorized.status_code == 403 and studio.store.item(ids['add'])['status'] == 'ready_for_review'
    assert studio.author.post(url, base_url=ORIGIN, data=dict(payload, operation='confirm_withdraw')).status_code == 302
    assert [row['status'] for row in (studio.store.item(ids['add']), studio.store.item(ids['replace']))] == ['withdrawn', 'withdrawn']
    assert studio.store.item(ids['delete'])['status'] == 'ready_for_review'


def test_delete_disk_error_keeps_the_reason_on_the_review_form(studio, monkeypatch):
    studio.remote.put(RETIRED, image_bytes('JPEG', 'green'))
    gallery = studio.author.get('/posters/new?action=delete&category=genre', base_url=ORIGIN)
    target = studio.remote.default_files[RETIRED] + ':' + RETIRED
    monkeypatch.setattr('poster_server.storage.shutil.disk_usage', lambda path: SimpleNamespace(free=0))
    reason = 'Retire this artwork.'
    response = studio.author.post('/posters/delete/genre/selection', base_url=ORIGIN,
                                  data=dict(csrf=field(gallery, 'csrf'), step='submit',
                                            target=target, reason=reason))
    assert response.status_code == 409
    assert b'Studio host is low on free disk space' in response.data
    assert reason.encode() in response.data
    assert b'Submit deletion request' in response.data
    assert not studio.store.list(studio.store.logscan_user(MAINTAINER))

def test_maintainer_approves_own_deletion_and_plans_publication(studio):
    path = 'genre/1001 Movies You Must See Before You Die.jpg'
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    studio.author = studio.reviewer
    gallery = studio.author.get('/posters/new?action=delete&category=genre', base_url=ORIGIN)
    outcome = studio.author.post('/posters/delete/genre/selection', base_url=ORIGIN, data={
        'csrf': field(gallery, 'csrf'), 'target': studio.remote.default_files[path] + ':' + path,
        'step': 'submit', 'reason': 'Retire this poster.',
    })
    assert outcome.status_code == 201, outcome.text
    item, = studio.store.list(studio.store.logscan_user(MAINTAINER))
    identity = item['id']
    url = '/posters/submissions/' + identity
    detail = studio.author.get(url, base_url=ORIGIN)
    assert b'Maintainer decision' in detail.data
    assert b'Catalog retirement included' in detail.data
    approval = studio.reviewer.get(url + '/destination', base_url=ORIGIN)
    assert b'Approve catalog retirement and artwork deletion' in approval.data
    assert b'>Approve</button>' in detail.data
    assert studio.decision(url, page=detail).status_code == 302
    assert studio.store.history(identity)[-1]['actor'] == item['owner']
    plan = studio.plan(identity)
    assert b'1 planned GitHub pull requests' in plan.data and b'1 additional DIC' in plan.data
    studio.confirm(plan)
    assert studio.remote.pr_writes == 0

def test_submission_filter_counts_include_all_pages_and_respect_permissions(studio):
    from uuid import uuid4

    owner = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    reviewer = studio.store.logscan_user(MAINTAINER)
    # One item has both a failed preview and a warning, plus a color exception.
    rows = [('add', 'genre', owner, 'failed', {'warnings': ['check preview']}, 'original')]
    rows.extend(('add', 'genre', owner, 'ready_for_review', {}, 'white') for _ in range(23))
    rows.extend([
        ('add', 'genre', owner, 'draft', {}, 'white'),
        ('add', 'genre', owner, 'approved', {}, 'white'),
        ('replace', 'genre', owner, 'failed', {'error': 'render failed'}, 'white'),
        ('delete', 'playlist', owner, 'ready_for_review', {}, None),
        ('add', 'genre', reviewer, 'ready_for_review', {}, 'white'),
    ])
    with studio.store.db() as db:
        for index, (action, category, actor, status, report, logo_color) in enumerate(rows):
            identity = uuid4().hex
            db.execute('INSERT INTO submissions VALUES(?,?,1)', (identity, actor['id']))
            metadata = dict(kind='default', title=f'Count submission {index}', guided=dict(
                action=action, category=category, logo_color=logo_color))
            db.execute("INSERT INTO revisions VALUES(?,1,?,'test',NULL,NULL,?,?,?)",
                       (identity, json.dumps(metadata), json.dumps(report), status, index))

    page = studio.author.get('/posters/?page=2', base_url=ORIGIN)
    for label in ('All actions (28)', 'Add (26)', 'Modify (1)', 'Delete (1)', 'All categories (28)',
                  'Genre (27)', 'Playlist (1)', 'Studio (0)', 'All checks (28)', 'No issues (26)',
                  'Ready for approval (24)', 'Needs attention (2)',
                  'Color exceptions (1)', 'Validation issues (2)', 'Translation issues (0)'):
        assert label.encode() in page.data, label
    assert b'Page 2 of 2' in page.data

    filtered = studio.author.get('/posters/?action=add&category=genre&issue=validation', base_url=ORIGIN)
    for label in ('All actions (2)', 'Add (1)', 'Modify (1)', 'Delete (0)', 'All categories (1)',
                  'Genre (1)', 'Playlist (0)', 'All checks (26)', 'No issues (25)',
                  'Ready for approval (23)', 'Needs attention (1)',
                  'Color exceptions (1)', 'Validation issues (1)'):
        assert label.encode() in filtered.data, label
    assert b'Count submission 0' in filtered.data and b'Count submission 26' not in filtered.data

    clear = studio.author.get('/posters/?issue=none&page=2', base_url=ORIGIN)
    assert b'No issues (26)' in clear.data and b'All actions (26)' in clear.data
    assert b'Page 2 of 2' in clear.data and b'Count submission 1' in clear.data
    assert b'Count submission 0' not in clear.data

    ready = studio.author.get('/posters/?issue=ready', base_url=ORIGIN)
    assert b'Ready for approval (24)' in ready.data and b'All actions (24)' in ready.data
    assert b'Count submission 23' in ready.data and b'Count submission 27' in ready.data
    for excluded in (0, 24, 25, 26):
        assert f'Count submission {excluded}'.encode() not in ready.data

    maintainer = studio.reviewer.get('/posters/?issue=ready', base_url=ORIGIN)
    assert b'Ready for approval (25)' in maintainer.data and b'All actions (25)' in maintainer.data
    assert b'Count submission 28' in maintainer.data
