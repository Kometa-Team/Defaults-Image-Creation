"""Host-mounted Poster Studio and live-role authorization boundaries."""

from contextlib import contextmanager
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from werkzeug.datastructures import MultiDict

from poster_server.app import create_app
from poster_server.logscan_identity import LogscanIdentity


class MountAndIdentityTests(unittest.TestCase):
    def make_app(self, **kwargs):
        with tempfile.TemporaryDirectory(prefix='poster-studio-') as directory:
            app = create_app(Path(directory) / 'state', **kwargs)
            yield app.test_client()

    app_client = contextmanager(make_app)

    def test_mount_routes_and_cookie_are_scoped(self):
        base = 'https://localhost'
        with self.app_client(url_prefix='/posters', secure_cookie=True) as client:
            self.assertEqual(client.get('/login', base_url=base).status_code, 404)
            self.assertEqual(client.get('/posters-extra/login', base_url=base).status_code, 404)
            self.assertEqual(client.get('/posters/', base_url=base).location, '/posters/login')
            page = client.get('/posters/login', base_url=base, headers={'X-Forwarded-Prefix': '/forged'})
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'/posters/static/studio.css', page.data)
            self.assertNotIn(b'/static/logscan.png', page.data)
            self.assertNotIn(b'class="site-header"', page.data)
            self.assertNotIn(b'class="footer-brand"', page.data)
            self.assertIn(b'<form method="post"', page.data)
            session_cookie = client.get_cookie('kometa_poster_session', path='/posters')
            self.assertTrue(session_cookie.secure)
            self.assertTrue(session_cookie.http_only)

    def test_live_logscan_actor_controls_visibility_and_csrf(self):
        base = 'https://localhost'
        with self.app_client(url_prefix='/posters', secure_cookie=True, logscan_origin='https://logscan.example') as client:
            self.assertEqual(client.get('/posters/', base_url=base).location, '/posters/login')
            self.assertEqual(client.get('/posters/login', base_url=base).location,
                             '/support/authorize?next=%2Fposters%2F')
            self.assertEqual(client.post('/posters/login', base_url=base).status_code, 405)
            client.set_cookie('session', 'test.actor')
            actor = {'id': '111', 'name': 'Discord Reviewer', 'maintainer': True}
            with patch.object(LogscanIdentity, 'actor', return_value=(200, actor)) as fetch:
                page = client.get('/posters/', base_url=base)
                fetch.assert_called_once_with('test.actor', read_only=True)
                self.assertIn(b'Review queue', page.data)
                self.assertIn(b'href="/static/styles.css"', page.data)
                self.assertIn(b'src="/static/logscan.png"', page.data)
                self.assertIn(b'class="site-header"', page.data)
                self.assertIn(b'href="/" aria-label="Kometa Logscan home"', page.data)
                self.assertNotIn(b'My uploads', page.data)
                self.assertIn(b'href="/people">People Posters</a>', page.data)
                self.assertIn(b'class="header-avatar" src="/support/avatar" alt="Signed in as Discord Reviewer"', page.data)
                self.assertRegex(page.data, rb'class="site-nav-account">\s*<img src="/support/avatar" alt="">')
                self.assertLess(page.data.index(b'studio-workspace-title'), page.data.index(b'studio-workspace-nav'))
                self.assertLess(page.data.index(b'studio-workspace-nav'), page.data.index(b'<h1>Review queue'))
                for action, label in (('add', 'New'), ('replace', 'Replace'), ('delete', 'Delete')):
                    href = f'href="/posters/new?action={action}"'.encode()
                    self.assertIn(href + f'>{label}</a>'.encode(), page.data)
                    step = client.get(f'/posters/new?action={action}', base_url=base)
                    self.assertEqual(step.status_code, 200)
                    self.assertIn(href + b' aria-current="page"', step.data)
                    self.assertIn(b'Choose an English category', step.data)
                self.assertIn(b'href="/posters/" aria-current="page">Poster Studio', page.data)
                self.assertIn(b'href="/support/logs?view=all">Support Console', page.data)
                self.assertIn(b'action="/support/logout"', page.data)
                self.assertIn(b'class="footer-brand"', page.data)
                self.assertIn(b'Join Discord', page.data)
                self.assertNotIn(b'deleted after 48 hours', page.data)
                self.assertIn(b'href="/posters/publication"', page.data)
                start = client.get('/posters/new', base_url=base)
                self.assertIn(b'What do you want to do?', start.data)
                self.assertNotIn(b'value="people:', start.data)
                add_path = '/posters/new?action=add&category=genre&propose=1'
                form = client.get(add_path, base_url=base)
                csrf = re.search(rb'name="csrf" value="([^"]+)"', form.data)[1].decode()
            actor['maintainer'] = False
            with patch.object(LogscanIdentity, 'actor', return_value=(200, actor)):
                page = client.get('/posters/', base_url=base, headers={'X-Maintainer': 'true'})
                self.assertIn(b'Your submissions', page.data)
                self.assertNotIn(b'href="/support/logs?view=all"', page.data)
                self.assertNotIn(b'href="/posters/publication"', page.data)
            actor['id'] = '222'
            with patch.object(LogscanIdentity, 'actor', return_value=(200, actor)):
                response = client.post(add_path, base_url=base, data={'csrf': csrf})
                self.assertEqual(response.status_code, 400)
            for status in (403, 503):
                with patch.object(LogscanIdentity, 'actor', return_value=(status, None)):
                    self.assertEqual(client.get('/posters/', base_url=base).status_code, status)

    def test_membership_cooldown_preserves_session_and_blocks_changes(self):
        base = 'https://localhost'
        actor = {'id': '111', 'name': 'Discord Reviewer', 'maintainer': True}
        with self.app_client(url_prefix='/posters', secure_cookie=True, logscan_origin='https://logscan.example') as client:
            client.set_cookie('session', 'test.actor')
            with patch.object(LogscanIdentity, 'actor', return_value=(200, actor)):
                self.assertEqual(client.get('/posters/', base_url=base).status_code, 200)
            cookie = client.get_cookie('kometa_poster_session', path='/posters')
            self.assertIsNotNone(cookie)

            with patch.object(LogscanIdentity, 'actor', return_value=(429, 137)) as fetch:
                response = client.get('/posters/', base_url=base)
                self.assertEqual(response.status_code, 429)
                self.assertEqual(response.headers['Retry-After'], '137')
                self.assertIn(b'Try again in 137 seconds.', response.data)
                self.assertNotIn(b'Sign in with Discord', response.data)
                response = client.post('/posters/publication', base_url=base, data={'confirm': 'test'})
                self.assertEqual(response.status_code, 429)
                self.assertEqual(fetch.call_args.kwargs, {'read_only': False})

            with patch.object(LogscanIdentity, 'actor', return_value=(503, None)):
                response = client.get('/posters/', base_url=base)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(b'Sign in with Discord', response.data)
            self.assertEqual(client.get_cookie('kometa_poster_session', path='/posters'), cookie)

            with patch.object(LogscanIdentity, 'actor', return_value=(200, actor)):
                self.assertEqual(client.get('/posters/', base_url=base).status_code, 200)

    def test_draft_work_uses_cached_identity_but_review_and_publication_require_live_check(self):
        base = 'https://localhost'
        identity = '0' * 32
        actor = {'id': '111', 'name': 'Discord Reviewer', 'maintainer': True}
        with self.app_client(url_prefix='/posters', secure_cookie=True, logscan_origin='https://logscan.example') as client:
            client.set_cookie('session', 'test.actor')

            def check(cookie, *, read_only=False):
                self.assertEqual(cookie, 'test.actor')
                return (200, actor) if read_only else (429, 137)

            with patch.object(LogscanIdentity, 'actor', side_effect=check):
                page = client.get('/posters/new?action=add&category=genre&propose=1', base_url=base)
                csrf = re.search(rb'name="csrf" value="([^"]+)"', page.data)[1].decode()
                # These intentionally invalid requests reach their normal Studio validation.
                for path, data in (
                    ('/posters/new', {}),
                    (f'/posters/submissions/{identity}/process', {}),
                    (f'/posters/submissions/{identity}/decide', {'decision': 'submit'}),
                    ('/posters/publication', {}),
                ):
                    response = client.post(path, base_url=base, data={'csrf': csrf, **data})
                    self.assertEqual(response.status_code, 409, response.text)
                for path, data in (
                    (f'/posters/submissions/{identity}/decide', {'decision': 'approved'}),
                    (f'/posters/submissions/{identity}/decide', {'decision': 'rejected'}),
                    (f'/posters/submissions/{identity}/decide', {'decision': 'changes_requested'}),
                    ('/posters/publication?access=read', {'confirm': 'test'}),
                    ('/posters/publication', {'retry': 'test'}),
                    (f'/posters/submissions/{identity}/withdraw', {}),
                ):
                    response = client.post(path, base_url=base, data={'csrf': csrf, **data})
                    self.assertEqual(response.status_code, 429, response.text)
                ambiguous = client.post(
                    f'/posters/submissions/{identity}/decide', base_url=base,
                    data=MultiDict([('csrf', csrf), ('decision', 'submit'), ('decision', 'approved')]),
                )
                self.assertEqual(ambiguous.status_code, 429, ambiguous.text)
                self.assertEqual(client.get('/posters/', base_url=base).status_code, 200)

    def test_requires_safe_hosting_and_identity_transport(self):
        with self.assertRaisesRegex(ValueError, 'absolute path'):
            next(self.make_app(url_prefix='//posters'))
        with self.assertRaisesRegex(ValueError, 'secure cookies'):
            next(self.make_app(url_prefix='/posters', secure_cookie=False, logscan_origin='https://logscan.example'))
        for origin in ('http://logscan.example', 'https://user@logscan.example', 'https://logscan.example/path'):
            with self.assertRaises(ValueError):
                LogscanIdentity(origin)
        source = LogscanIdentity('https://logscan.example')
        error = HTTPError(source.endpoint, 302, 'Redirect', {'Location': 'https://other.example'}, None)
        with patch.object(source.client, 'open', side_effect=error) as outbound:
            self.assertEqual(source.actor('bad; cookie'), (401, None))
            outbound.assert_not_called()
            self.assertEqual(source.actor('test.actor'), (503, None))
            request = outbound.call_args.args[0]
            self.assertEqual(request.full_url, 'https://logscan.example/api/poster-studio/actor')
            self.assertEqual(request.get_header('Cookie'), 'session=test.actor')

        error = HTTPError(source.endpoint, 429, 'Rate limited', {'Retry-After': '137'}, None)
        with patch.object(source.client, 'open', side_effect=error) as outbound:
            self.assertEqual(source.actor('test.actor', read_only=True), (429, 137))
            self.assertEqual(outbound.call_args.args[0].full_url, source.endpoint + '?access=read')
