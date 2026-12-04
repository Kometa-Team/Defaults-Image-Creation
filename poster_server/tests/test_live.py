"""Actual local Waitress HTTP, authentication, production rendering and review."""
import hashlib
import io
import re
import threading

from PIL import Image
import pytest
import requests
from waitress import create_server

from poster_server.adapters import choices
from poster_server.tests.test_server import account_seed, setup, PASSWORD, png


@pytest.mark.parametrize('selection',['people:transparent','default:playlist'])
def test_running_http_submission_preview_and_maintainer_approval(setup,selection):
    app,store = setup
    server = create_server(app,host='127.0.0.1',port=0,threads=4)
    thread = threading.Thread(target=server.run,daemon=True)
    thread.start()
    base = 'http://127.0.0.1:'+str(server.effective_port)
    author,reviewer = requests.Session(),requests.Session()
    author.trust_env = reviewer.trust_env = False
    def token(client,path):
        response=client.get(base+path,timeout=10)
        assert response.status_code==200
        return re.search(r'name="csrf" value="([^"]+)"',response.text).group(1)
    try:
        for client,name in ((author,'author'),(reviewer,'reviewer')):
            result=client.post(base+'/login',data={'csrf':token(client,'/login'),'name':name,'password':PASSWORD},timeout=10)
            assert result.status_code==200
        if selection.startswith('default'):
            selection='default:'+next(c['key'] for c in choices() if c['kind']=='default' and c['key'].startswith('playlist.'))
        response=author.post(base+'/new',data={'csrf':token(author,'/new'),'selection':selection,'title':'HTTP Example'},
                             files={'source':('portrait.png',png(),'image/png')},allow_redirects=False,timeout=15)
        assert response.status_code==302,response.text
        path=response.headers['Location']; identity=path.rsplit('/',1)[1]
        response=author.post(base+path+'/process',data={'csrf':token(author,path)},timeout=100)
        assert response.status_code==200
        item=store.inspect(identity)
        assert item['status']=='preview',item['report']
        actual=author.get(base+path+'/1/poster',timeout=10)
        assert hashlib.sha256(actual.content).hexdigest()==item['artifact_hash']
        with Image.open(io.BytesIO(actual.content)) as image:
            assert image.size==(2000,3000)
        response=author.post(base+path+'/decide',data={'csrf':token(author,path),'revision':'1','binding':item['binding'],'decision':'submit'},timeout=15)
        assert response.status_code==200
        page=reviewer.get(base+path,timeout=10)
        assert 'Maintainer decision' in page.text and item['artifact_hash'] in page.text
        response=reviewer.post(base+path+'/decide',data={'csrf':token(reviewer,path),'revision':'1','binding':item['binding'],
            'decision':'approved','reason':'Reviewed actual full-resolution staged bytes over HTTP'},timeout=15)
        assert response.status_code==200
        assert store.inspect(identity)['status']=='approved'
        assert store.history(identity)[-1]['actor_name']=='reviewer'
        print('REAL HTTP PASS:',selection,item['artifact_hash'])
    finally:
        author.close();reviewer.close()
        server.close()
        server.task_dispatcher.shutdown()
        thread.join(timeout=2)
