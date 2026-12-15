"""Server-rendered authenticated contributor and maintainer interface."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from io import BytesIO
import json
import os
import re
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import urlencode

from flask import Flask, abort, g, redirect, render_template, request, send_file, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.exceptions import NotFound, SecurityError
from werkzeug.middleware.dispatcher import DispatcherMiddleware

from create_defaults.regular_files import regular
from create_defaults.bulk.common import sha256
from create_people_posters.people_process import run_process
from .adapters import ROOT, choices
from .logscan_identity import LogscanIdentity
from .storage import Store, Invalid, MAX_UPLOAD


def process(store, identity):
    item = store.item(identity)
    revision = item['revision']
    store.claim(identity,revision)
    folder = store.directory(identity,revision)
    # No dotenv, Python injection variables, credentials, model settings or
    # production paths are inherited by the worker. A fixed trusted script runs.
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','LANG','LC_ALL'}}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    try:
        if json.loads(regular(folder,'request.json').read_bytes()) != item['request']:
            raise Invalid('Request identity changed')
        # The production guard treats PWD as a password alias on POSIX. Keep
        # the script argument fixed and relative to trusted source, rather than
        # weakening its credential filter to admit an absolute PWD-prefixed path.
        result = run_process([os.path.abspath(sys.executable),'-I','-B','poster_server/worker.py',str(folder)],
                             cwd=ROOT,env=env,timeout=90)
        if result.returncode != 0:
            raise Invalid('Processing failed')
        data = regular(folder,'result.json').read_bytes()
        if len(data) > 32_768:
            raise Invalid('Unexpected processing result')
        value = json.loads(data)
        if (value['artifact'] not in {'poster.jpg','poster.png'}
                or value['template_hash'] != item['request']['template_hash']
                or value['publication_authorized'] is not False
                or sha256(regular(folder,'source')) != item['source_hash']
                or sha256(regular(folder,value['artifact'])) != value['artifact_hash']):
            raise Invalid('Processing evidence changed')
        store.finish(identity,revision,value)
    except Exception:
        store.finish(identity,revision)


def create_app(storage=None, *, secure_cookie=None, url_prefix=None, logscan_origin=None):
    if url_prefix is None:
        url_prefix = os.environ.get('POSTER_URL_PREFIX', '')
    if url_prefix and not re.fullmatch(r'(?:/[a-zA-Z0-9_-]+)+', url_prefix):
        raise Invalid('Poster URL prefix must be an absolute path without a trailing slash')
    if secure_cookie is None:
        secure_cookie = os.environ.get('POSTER_SECURE_COOKIE') == '1'
    if logscan_origin is None:
        logscan_origin = os.environ.get('POSTER_LOGSCAN_ORIGIN', '')
    if logscan_origin and (not url_prefix or not secure_cookie):
        raise Invalid('Logscan sign-in requires a URL prefix and secure cookies')
    authority = LogscanIdentity(logscan_origin) if logscan_origin else None
    publish_enabled = bool(authority and os.environ.get('POSTER_PUBLICATION_ENABLED') == '1')
    if any(os.environ.get(k) for k in ('PEOPLE_OUTPUT_CONTRACT','POSTER_FONT_DIR','POSTER_ASSET_DIR')):
        raise Invalid('Clear production People output/resource overrides before starting this staging server')
    store = Store(storage or os.environ.get('POSTER_STORAGE',str(Path.home()/'.kometa-posters')))
    app = Flask(__name__)
    app.config.update(SECRET_KEY=store.secret,MAX_CONTENT_LENGTH=MAX_UPLOAD+64*1024,
        MAX_FORM_MEMORY_SIZE=32*1024,MAX_FORM_PARTS=12,
        SESSION_COOKIE_NAME='kometa_poster_session',SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',SESSION_COOKIE_SECURE=secure_cookie,
        APPLICATION_ROOT=url_prefix or '/', POSTER_LOGSCAN_SIGN_IN=bool(authority),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        TRUSTED_HOSTS=os.environ.get('POSTER_HOSTS','localhost,127.0.0.1,[::1]').split(','))
    app.extensions['poster_store'] = store
    app.jinja_env.filters['fromjson'] = json.loads
    app.jinja_env.filters['timestamp'] = lambda t: datetime.fromtimestamp(t,timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    dummy = generate_password_hash(secrets.token_urlsafe(24))

    @app.before_request
    def authenticate():
        g.user = None
        if request.routing_exception is not None:
            raise request.routing_exception
        if authority and request.endpoint == 'static':
            return None
        if authority and request.endpoint == 'login':
            return None
        if authority:
            status, member = authority.actor(request.cookies.get('session'))
            if status == 401:
                session.clear()
                if request.method == 'GET':
                    return redirect(url_for('login'))
                abort(401)
            if status != 200:
                abort(status)
            if session.get('logscan_actor') != member['id']:
                session.clear()
                session['logscan_actor'] = member['id']
            g.user = store.logscan_user(member)
        session.setdefault('csrf',secrets.token_urlsafe(32))
        if not authority and 'user' in session:
            with store.db() as db:
                row = db.execute('SELECT id,name,role FROM users WHERE id=?',(session['user'],)).fetchone()
            g.user = dict(row) if row else None
        if request.method == 'POST':
            if not hmac.compare_digest(request.form.get('csrf','').encode(),session['csrf'].encode()):
                abort(400,description='The form expired. Reload and try again.')
        if request.endpoint not in {'login','static'} and g.user is None:
            return redirect(url_for('login'))

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'X-Frame-Options':'DENY','Referrer-Policy':'same-origin',
            'Content-Security-Policy':"default-src 'self'; img-src 'self'; style-src 'self'; script-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"})
        return response

    @app.errorhandler(Invalid)
    def invalid(error):
        return render_template('error.html',message=str(error)),409

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(503)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(500)
    def error_page(error):
        if isinstance(error,SecurityError):
            # An invalid Host has no trusted URL adapter. Do not build links or
            # redirects from that request while rendering its rejection.
            return 'Invalid host.',400
        messages = {400:'Invalid or expired request.',401:'Sign in again to continue.',
                    403:'This account cannot access this workspace or submission.',
                    503:'Logscan sign-in is temporarily unavailable.',
                    404:'Submission not found.',413:'The upload exceeds the 8 MiB limit.',
                    500:'The request could not be completed. Contact the maintainer.'}
        return render_template('error.html',message=messages[error.code]),error.code

    def accessible(identity, revision=None):
        item = store.item(identity,revision)
        if authority and item['request']['kind'] != 'default':
            abort(404)
        if g.user['role'] != 'maintainer' and item['owner'] != g.user['id']:
            abort(403)
        return store.inspect(identity,revision)

    @app.route('/login',methods=['GET','POST'])
    def login():
        if authority:
            if request.method != 'GET':
                abort(405)
            return redirect('/support/authorize?' + urlencode({'next': url_for('index')}))
        error = None
        if request.method == 'POST':
            name = request.form.get('name','')[:48]
            identity = hashlib.sha256((request.remote_addr or '').encode()).hexdigest()
            with store.db() as db:
                db.execute('DELETE FROM login_attempts WHERE created<?',(time.time()-900,))
                count = db.execute('SELECT COUNT(*) FROM login_attempts WHERE identity=?',(identity,)).fetchone()[0]
                row = db.execute('SELECT * FROM users WHERE name=?',(name,)).fetchone()
            password = request.form.get('password','')
            if count < 5 and len(password) <= 256 and check_password_hash(row['password'] if row else dummy,password) and row:
                session.clear()
                session.update(user=row['id'],csrf=secrets.token_urlsafe(32))
                session.permanent = True
                with store.db() as db:
                    db.execute('DELETE FROM login_attempts WHERE identity=?',(identity,))
                return redirect(url_for('index'))
            with store.db() as db:
                db.execute('INSERT INTO login_attempts VALUES(?,?)',(identity,time.time()))
            error = 'Sign-in failed or temporarily rate limited. Try again later.'
        return render_template('login.html',error=error)

    @app.post('/logout')
    def logout():
        if authority:
            abort(405)
        session.clear()
        return redirect(url_for('login'))

    @app.get('/')
    def index():
        return render_template('index.html',items=store.list(g.user, kind='default' if authority else None))

    @app.route('/publication', methods=['GET', 'POST'])
    def publication():
        if not authority:
            abort(404)
        if g.user['role'] != 'maintainer':
            abort(403)
        from .publication_plan import preview
        from .publication_queue import confirm, receipts, retry
        result = None
        if request.method == 'POST':
            if 'retry' in request.form:
                if not publish_enabled:
                    abort(403)
                retry(store,g.user,request.form['retry'])
                return redirect(url_for('publication'))
            scope = request.form.get('scope')
            if scope not in {'all', 'selected'}:
                raise Invalid('Choose Publish selected or Publish all eligible')
            selected = None if scope == 'all' else request.form.getlist('poster')
            result = preview(store, g.user, selected)
            if 'confirm' in request.form:
                if not publish_enabled:
                    abort(403)
                confirm(store, g.user, result['plan'], request.form['confirm'])
                return redirect(url_for('publication'))
        items = [item for item in store.list(g.user, kind='default') if item['status'] == 'approved']
        return render_template('publication.html', items=items, result=result,
                               receipts=receipts(store), publish_enabled=publish_enabled)

    @app.route('/new',methods=['GET','POST'])
    def new():
        previous = request.args.get('revise')
        item = accessible(previous) if previous else None
        if item and item['owner'] != g.user['id']:
            abort(403)
        if request.method == 'POST':
            parts = request.form.get('selection','').split(':',1)
            if len(parts) != 2 or 'source' not in request.files:
                raise Invalid('Choose an existing template and source image')
            if authority and parts[0] != 'default':
                abort(403)
            metadata = dict(kind=parts[0],template=parts[1],title=request.form.get('title',''),caption=request.form.get('caption',''))
            try:
                identity = store.create(g.user,metadata,request.files['source'],previous)
            except (ValueError,OSError) as error:
                if isinstance(error,Invalid):
                    raise
                raise Invalid('That selection or its required resources are unavailable') from error
            return redirect(url_for('detail',identity=identity))
        selections = [choice for choice in choices() if not authority or choice['kind'] == 'default']
        return render_template('new.html',choices=selections,item=item)

    @app.get('/submissions/<identity>')
    def detail(identity):
        number = request.args.get('revision',type=int)
        item = accessible(identity,number)
        return render_template('detail.html',item=item,history=store.history(identity))

    @app.post('/submissions/<identity>/process')
    def generate(identity):
        item = accessible(identity)
        if item['owner'] != g.user['id']:
            abort(403)
        process(store,identity)
        return redirect(url_for('detail',identity=identity))

    def reviewed_destination(item, token):
        signer = URLSafeTimedSerializer(store.secret, salt='poster-studio-destination')
        try:
            value = signer.loads(token,max_age=900)
        except BadData:
            raise Invalid('Review the current destination again') from None
        if (value['id'],value['revision'],value['binding']) != (item['id'],item['revision'],item['binding']):
            raise Invalid('The revision changed after destination review')
        return value['previous']

    @app.get('/submissions/<identity>/destination')
    def destination_review(identity):
        if not authority or g.user['role'] != 'maintainer':
            abort(403)
        item = accessible(identity)
        if item['status'] != 'ready_for_review' or item['owner'] == g.user['id']:
            raise Invalid('A separate Maintainer must review a submitted revision')
        from .publication_plan import destination_for
        from .replacement import current
        path = destination_for(item)
        previous = current(path)
        signer = URLSafeTimedSerializer(store.secret, salt='poster-studio-destination')
        target = signer.dumps(dict(id=identity,revision=item['revision'],binding=item['binding'],previous=previous))
        return render_template('destination.html', item=item, path=path, previous=previous, target=target)

    @app.get('/submissions/<identity>/canonical')
    def canonical_preview(identity):
        if not authority or g.user['role'] != 'maintainer':
            abort(403)
        item = accessible(identity)
        previous = reviewed_destination(item,request.args.get('target',''))
        if previous is None:
            abort(404)
        from .replacement import image_from
        return send_file(BytesIO(image_from(previous)),mimetype='image/jpeg',conditional=False,etag=False)

    @app.post('/submissions/<identity>/decide')
    def decide(identity):
        item = accessible(identity)
        try:
            revision = int(request.form.get('revision',''))
        except ValueError:
            raise Invalid('An exact revision is required')
        decision = request.form.get('decision')
        replacement = None
        if authority and decision == 'approved':
            if g.user['role'] != 'maintainer' or item['owner'] == g.user['id']:
                abort(403)
            from .publication_plan import destination_for
            from .replacement import current, same_image
            replacement = reviewed_destination(item,request.form.get('target',''))
            observed = current(destination_for(item))
            if (replacement is None and observed is not None) or (replacement and not same_image(replacement,observed)):
                raise Invalid('The canonical destination changed. Review it again.')
        store.decide(identity,g.user,decision,revision,request.form.get('binding',''),
                     request.form.get('reason',''),replacement=replacement)
        return redirect(url_for('detail',identity=identity))

    @app.get('/submissions/<identity>/<int:revision>/<asset>')
    def image(identity,revision,asset):
        item = accessible(identity,revision)
        if asset == 'source':
            name = 'source'
        elif asset == 'poster' and item['artifact'] and item['status'] not in {'stale','failed','processing'}:
            name = item['artifact']
        else:
            abort(404)
        path = regular(store.directory(identity,revision),name)
        # Input format is decoded again, not chosen from a client MIME header.
        from PIL import Image
        with Image.open(path) as img:
            mime = 'image/png' if img.format == 'PNG' else 'image/jpeg'
        return send_file(path,mimetype=mime,conditional=False,etag=False)

    if url_prefix:
        app.wsgi_app = DispatcherMiddleware(NotFound(), {url_prefix: app.wsgi_app})
    return app
