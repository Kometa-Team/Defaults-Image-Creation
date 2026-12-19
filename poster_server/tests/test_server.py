"""Small real-rendering vertical slices and authorization/tamper negatives."""
import io
import json
from pathlib import Path
import re
import shutil
import time

from PIL import Image, ImageDraw
import pytest

from poster_server.app import create_app
from poster_server import app as web
from poster_server import storage
from poster_server.adapters import choices

PASSWORD = 'isolated-test-password-42'


def png():
    image = Image.new('RGBA',(240,360))
    ImageDraw.Draw(image).ellipse((40,40,210,350),fill=(60,140,210,255))
    out = io.BytesIO();image.save(out,'PNG');return out.getvalue()


def csrf(client, path='/'):
    page = client.get(path,follow_redirects=True)
    token = re.search(rb'name="csrf" value="([^"]+)"',page.data)
    assert token, page.data[:1000]
    return token.group(1).decode()


def login(app, name):
    client = app.test_client()
    response = client.post('/login',data={'csrf':csrf(client,'/login'),'name':name,'password':PASSWORD})
    assert response.status_code == 302
    return client


@pytest.fixture(scope='module')
def account_seed(tmp_path_factory):
    root=tmp_path_factory.mktemp('accounts')/'private'
    app = create_app(root)
    app.config['TESTING'] = True
    store = app.extensions['poster_store']
    for name,role in [('author','contributor'),('reviewer','maintainer'),('another','contributor')]:
        store.create_user(name,PASSWORD,role)
    return root


@pytest.fixture
def setup(tmp_path,account_seed):
    root=tmp_path/'private'
    shutil.copytree(account_seed,root)
    app=create_app(root)
    app.config['TESTING']=True
    return app,app.extensions['poster_store']


def draft(app, kind='people', selection='transparent', filename='source.png', data=None, revise=None):
    client = login(app,'author')
    path = '/new'+('?revise='+revise if revise else '')
    response = client.post(path,data={'csrf':csrf(client,path),'selection':kind+':'+selection,
        'title':'Example Person','caption':'','source':(io.BytesIO(png() if data is None else data),filename)})
    return client,response


def rendered(app, kind='people', style='transparent'):
    client,response = draft(app,kind,style)
    assert response.status_code == 302,response.data
    identity = response.location.rsplit('/',1)[1]
    response = client.post('/submissions/'+identity+'/process',data={'csrf':csrf(client,'/submissions/'+identity)})
    assert response.status_code == 302,response.data
    item = app.extensions['poster_store'].inspect(identity)
    assert item['status'] == 'preview', item['report']
    return client,identity,item


def decision(client,identity,item,action,reason=''):
    return client.post('/submissions/'+identity+'/decide',data={
        'csrf':csrf(client,'/submissions/'+identity),'revision':str(item['revision']),
        'binding':item['binding'],'decision':action,'reason':reason})


@pytest.fixture(scope='module')
def rendered_seed(tmp_path_factory,account_seed):
    root=tmp_path_factory.mktemp('real-render')/'private'
    shutil.copytree(account_seed,root)
    app=create_app(root)
    _,identity,_=rendered(app)
    return root,identity


@pytest.fixture
def review_case(tmp_path,rendered_seed):
    original,identity=rendered_seed
    root=tmp_path/'review'
    shutil.copytree(original,root)
    app=create_app(root);app.config['TESTING']=True
    store=app.extensions['poster_store']
    return app,store,login(app,'author'),identity,store.inspect(identity)


def test_start_authentication_csrf_roles_and_private_files(setup):
    app,store = setup
    anonymous = app.test_client()
    assert b'Sign in' in anonymous.get('/',follow_redirects=True).data
    assert anonymous.post('/login',data={'name':'reviewer','password':PASSWORD}).status_code == 400
    author,response = draft(app)
    identity = response.location.rsplit('/',1)[1]
    assert b'Your submissions' in author.get('/').data
    other = login(app,'another')
    assert other.get('/submissions/'+identity).status_code == 403
    assert other.get('/submissions/'+identity+'/1/source').status_code == 403
    assert author.post('/submissions/'+identity+'/decide',data={
        'csrf':csrf(author),'revision':'1','binding':store.item(identity)['binding'],
        'decision':'approved','role':'maintainer'}).status_code == 409
    assert author.get('/publish').status_code == 404
    assert author.post('/cleanup',data={'csrf':csrf(author)}).status_code == 404


@pytest.mark.parametrize('filename,data',[
    ('../escape.png',b'bad'),('nested\\escape.png',b'bad'),('bad.svg',b'<svg/>'),
    ('fake.png',b'not an image'),('wrong.jpg',png()),('huge.png',b'x'*(8*1024**2+1)),
],ids=['traversal','windows-path','svg','malformed','wrong-format','oversize'])
def test_upload_rejections(setup,filename,data):
    app,store = setup
    _,response = draft(app,filename=filename,data=data)
    assert response.status_code in {409,413}
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM submissions').fetchone()[0] == 0


@pytest.mark.parametrize('kind,style,mode',[
    ('people','transparent','RGBA'),('people','bw','L'),
    ('default','genre.action.3c1486b3','RGB'),
])
def test_actual_production_adapter_and_validator(setup,kind,style,mode):
    app,store = setup
    if kind == 'default':
        style = next(c['key'] for c in choices() if c['label']=='Genre · Action')
    client,identity,item = rendered(app,kind,style)
    response = client.get('/submissions/'+identity+'/1/poster')
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.data)) as image:
        image.load()
        assert image.size == (2000,3000) and image.mode == mode
    assert 'validator' in item['report']
    assert len(item['artifact_hash']) == 64
    assert b'Artifact SHA-256' in client.get('/submissions/'+identity).data


@pytest.mark.parametrize('action',['approved','rejected','changes_requested'])
def test_authenticated_exact_revision_decisions_and_restart(review_case,action):
    app,store,author,identity,item = review_case
    assert decision(author,identity,item,'submit').status_code == 302
    assert decision(author,identity,item,'approved').status_code == 409
    reviewer = login(app,'reviewer')
    assert b'Maintainer decision' in reviewer.get('/submissions/'+identity).data
    if action != 'approved':
        blank = decision(reviewer,identity,item,action)
        assert blank.status_code == 409
        assert b'Maintainer decision' in blank.data and b'A reason is required' in blank.data
        assert b'Unable to complete this request' not in blank.data
        assert store.item(identity)['status'] == 'ready_for_review'
    assert decision(reviewer,identity,item,action,'Reviewed exact staged image').status_code == 302
    restarted = create_app(store.root)
    assert restarted.extensions['poster_store'].inspect(identity)['status'] == action
    event = store.history(identity)[-1]
    assert event['actor_name']=='reviewer' and event['binding']==item['binding']
    assert b'Revision 1' in reviewer.get('/submissions/'+identity).data


@pytest.mark.parametrize('attack',['source','artifact','request','template'])
def test_changed_review_bytes_or_template_invalidates_approval(review_case,monkeypatch,attack):
    app,store,author,identity,item = review_case
    decision(author,identity,item,'submit')
    reviewer = login(app,'reviewer')
    assert decision(reviewer,identity,item,'approved').status_code == 302
    folder = store.directory(identity,1)
    if attack == 'template':
        monkeypatch.setattr(storage,'template',lambda *args:{'changed':'template'})
    else:
        name = item['artifact'] if attack == 'artifact' else 'request.json' if attack == 'request' else 'source'
        path = folder/name
        path.write_bytes(path.read_bytes()+b' changed')
    assert store.inspect(identity)['status'] == 'stale'
    assert reviewer.get('/submissions/'+identity+'/1/poster').status_code == 404
    assert decision(reviewer,identity,item,'approved').status_code == 409


def test_new_revision_and_stale_review_binding(review_case):
    app,store,author,identity,item = review_case
    decision(author,identity,item,'submit')
    reviewer = login(app,'reviewer')
    decision(reviewer,identity,item,'approved')
    _,response = draft(app,revise=identity)
    assert response.status_code == 302
    assert store.item(identity)['revision'] == 2 and store.item(identity)['status']=='draft'
    assert store.item(identity,1)['status']=='superseded'
    assert decision(reviewer,identity,item,'approved').status_code == 409
    assert store.item(identity,1)['artifact_hash'] == item['artifact_hash']


def test_interruption_timeout_credentials_and_single_processing(setup,monkeypatch):
    app,store = setup
    client,response = draft(app)
    identity = response.location.rsplit('/',1)[1]
    monkeypatch.setenv('GH_TOKEN','must-not-reach-worker')
    monkeypatch.setenv('GITHUB_TOKEN','must-not-reach-worker')
    monkeypatch.setenv('POSTER_SECURE_COOKIE', '1')
    monkeypatch.setenv('STUDIO_SESSION_COOKIE', 'fixture-session-cookie-value')
    from poster_server.adapters import ROOT
    monkeypatch.setenv('PWD',str(ROOT))
    monkeypatch.setattr(web.sys,'executable',str(ROOT/'..'/'.test-venv'/'bin'/'python'))
    captured=[]
    def interrupted(argv,**kwargs):
        captured.append((argv,kwargs))
        raise TimeoutError()
    monkeypatch.setattr(web,'run_process',interrupted)
    client.post('/submissions/'+identity+'/process',data={'csrf':csrf(client)})
    assert len(captured)==1
    argv,kwargs=captured[0]
    from create_people_posters.people_diagnostics import sanitize_text
    from create_people_posters.people_process import secure_argv
    assert secure_argv(argv)==argv
    assert sanitize_text('fixture-session-cookie-value') == '[REDACTED]'
    assert 'STUDIO_SESSION_COOKIE' not in kwargs['env']
    assert '..' not in argv[0].split('/')
    assert argv[-2]=='poster_server/worker.py' and kwargs['cwd']==ROOT
    assert 'GH_TOKEN' not in kwargs['env'] and 'GITHUB_TOKEN' not in kwargs['env']
    assert 'PEOPLE_OUTPUT_CONTRACT' not in kwargs['env'] and kwargs['timeout']==90
    assert '-I' in argv
    assert store.item(identity)['status']=='failed'
    _,response = draft(app)
    second = response.location.rsplit('/',1)[1]
    store.claim(second,1)
    _,response = draft(app)
    third = response.location.rsplit('/',1)[1]
    with pytest.raises(storage.Invalid,match='Another image'):
        store.claim(third,1)
    with store.db() as db:
        db.execute('UPDATE revisions SET updated=? WHERE id=?',(time.time()-200,second))
    assert store.list({'role':'maintainer','id':2})
    assert store.item(second)['status']=='failed'


def test_changed_request_fails_closed(setup,monkeypatch):
    app,store = setup
    client,response = draft(app)
    identity = response.location.rsplit('/',1)[1]
    (store.directory(identity,1)/'request.json').write_text('{}')
    def forbidden(*args,**kwargs):
        pytest.fail('Changed request reached renderer')
    monkeypatch.setattr(web,'run_process',forbidden)
    client.post('/submissions/'+identity+'/process',data={'csrf':csrf(client)})
    assert store.item(identity)['status']=='failed'


def test_security_headers_hosts_login_limit_and_escaped_title(setup):
    app,store = setup
    client=app.test_client()
    response=client.get('/login')
    assert "script-src 'self'" in response.headers['Content-Security-Policy']
    assert response.headers['X-Content-Type-Options']=='nosniff'
    assert client.get('/login',headers={'Host':'attacker.invalid'}).status_code==400
    for _ in range(6):
        response=client.post('/login',data={'csrf':csrf(client,'/login'),'name':'author','password':'wrong'})
    assert b'rate limited' in response.data
    response=client.post('/login',data={'csrf':csrf(client,'/login'),'name':'author','password':PASSWORD})
    assert response.status_code==200


def test_symlink_cannot_substitute_identical_reviewed_bytes(review_case,tmp_path):
    app,store,author,identity,item=review_case
    artifact=store.directory(identity,1)/item['artifact']
    external=tmp_path/'outside-private-state.png'
    external.write_bytes(artifact.read_bytes())
    artifact.unlink()
    try:
        artifact.symlink_to(external)
    except OSError as error:
        pytest.skip('Native symlink creation unavailable: '+type(error).__name__)
    assert store.inspect(identity)['status']=='stale'
    assert author.get('/submissions/'+identity+'/1/poster').status_code==404


def test_maintainer_can_approve_their_own_submitted_revision(review_case):
    app,store,author,identity,item=review_case
    with store.db() as db:
        db.execute("UPDATE users SET role='maintainer' WHERE name='author'")
    assert decision(author,identity,item,'approved').status_code==409
    assert decision(author,identity,item,'submit').status_code==302
    assert b'Maintainer decision' in author.get('/submissions/'+identity).data
    assert decision(author,identity,item,'approved').status_code==302
    assert store.item(identity)['status']=='approved'
    assert store.history(identity)[-1]['actor']==item['owner']


def test_real_renderer_rejects_opaque_cutout_without_approval(setup):
    app,store=setup
    out=io.BytesIO();Image.new('RGB',(240,360),'blue').save(out,'PNG')
    author,response=draft(app,data=out.getvalue())
    identity=response.location.rsplit('/',1)[1]
    author.post('/submissions/'+identity+'/process',data={'csrf':csrf(author)})
    assert store.item(identity)['status']=='failed'
    assert decision(author,identity,store.item(identity),'submit').status_code==409


def test_title_escaping_and_unknown_template_rejection(setup):
    app,store=setup
    author=login(app,'author')
    response=author.post('/new',data={'csrf':csrf(author,'/new'),'selection':'people:transparent',
        'title':'<script>alert("x")</script>','caption':'','source':(io.BytesIO(png()),'source.png')})
    assert response.status_code==302
    page=author.get(response.location)
    assert b'<script>' not in page.data and b'&lt;script&gt;' in page.data
    response=author.post('/new',data={'csrf':csrf(author,'/new'),'selection':'people:custom-code',
        'title':'Invalid style','source':(io.BytesIO(png()),'source.png')})
    assert response.status_code==409
