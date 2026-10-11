"""Independent HTTP acceptance: Google outage must not replace HTML with JSON.

Only loopback HTTP, temporary identities and synthetic Google responses are used.
These are normal acceptance assertions, intentionally red on main 32adf0a.
"""
import http.client
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor, wait
from unittest.mock import patch

import test_cloud
from novel_blind_eval import (accounts, admin_keys, auth, cloud, config, credentials,
                             db, drive, integrations, llm, maintenance, server, user_keys)


SYNTHETIC_GOOGLE = dict(google_client_id='outage-test.apps.googleusercontent.com',
                        google_client_secret='synthetic-secret-marker',
                        google_refresh_token='synthetic-refresh-marker')
FAULTS = ('network', 'invalid_grant')


class HttpClient:
    """No automatic redirects; inspect the actual document Content-Type."""
    def __init__(self, port):
        self.port, self.cookie, self.csrf = port, '', ''

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=8)
        try:
            c.request(method, path, None if body is None else json.dumps(body).encode(),
                      {'Content-Type': 'application/json', 'Cookie': self.cookie,
                       'X-CSRF-Token': self.csrf, **(headers or {})})
            response = c.getresponse()
            raw = response.read().decode()
            result = dict(status=response.status, content_type=response.getheader('Content-Type', ''),
                          location=response.getheader('Location', ''), body=raw)
            cookie = response.getheader('Set-Cookie')
            if cookie:
                self.cookie = cookie.split(';')[0]
            if 'application/json' in result['content_type']:
                result['json'] = json.loads(raw)
                self.csrf = result['json'].get('csrf', self.csrf)
            return result
        finally:
            c.close()

    def login(self, name, password):
        return self.call('POST', '/api/auth/login', dict(username=name, password=password))


def google_failure(kind):
    def fail(request, *args, **kwargs):
        if request.full_url != 'https://oauth2.googleapis.com/token':
            raise AssertionError('Unexpected external transport in outage drill')
        if kind == 'network':
            raise urllib.error.URLError('synthetic network unreachable')
        raise urllib.error.HTTPError(request.full_url, 400, 'synthetic rejection', {},
                                     io.BytesIO(b'{"error":"invalid_grant",'
                                                b'"error_description":"synthetic-provider-secret"}'))
    return fail


def loopback_only(original):
    def connect(sock, address):
        if not isinstance(address, tuple) or address[0] != '127.0.0.1':
            raise AssertionError('External socket blocked by acceptance fixture')
        return original(sock, address)
    return connect


class GoogleOutageAcceptance(unittest.TestCase):
    def setUp(self):
        state = patch.dict(config.__dict__, {key: getattr(config, key) for key in integrations.CONFIG_TYPES})
        state.start(); self.addCleanup(state.stop)
        network = patch.object(socket.socket, 'connect', loopback_only(socket.socket.connect))
        network.start(); self.addCleanup(network.stop)
        model = patch.object(llm, 'chat', side_effect=AssertionError('Model calls forbidden in outage drill'))
        self.model = model.start(); self.addCleanup(model.stop)
        self.fx = test_cloud.CloudTest()
        self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        with db.connect() as c:
            integrations.save(c, {'EMAIL_VERIFICATION_REQUIRED': '0', 'INVITE_REQUIRED': '0'})
        with accounts.connect() as c:
            self.uid = auth.create_user(c, 'outage-reader', 'reader@example.test', 'reader-password', verified=True)
            self.oid = auth.create_user(c, 'outage-operator', 'operator@example.test', 'operator-password', role='admin', verified=True)
            self.primary_id = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)

    def client(self):
        return HttpClient(self.http.server_port)

    def signed_in(self, name='admin', password='test-token'):
        client = self.client()
        result = client.login(name, password)
        self.assertEqual(result['status'], 200, result)
        return client

    def role_change_body(self, primary):
        detail = primary.call('GET', f'/api/admin/accounts/{self.uid}')
        self.assertEqual(detail['status'], 200, detail)
        return dict(action='role', value='admin', revision=detail['json']['user']['revision'], confirm=True)

    def outage(self, kind):
        # Exercise real Client.authorize -> token_exchange -> request error
        # classification -> Store.attach, rather than assigning store.error.
        with patch.object(drive.urllib.request, 'urlopen', side_effect=google_failure(kind)) as transport:
            with self.assertRaises((cloud.Unavailable, drive.DriveError)):
                self.fx.store.attach(drive.Client(SYNTHETIC_GOOGLE))
        self.assertEqual(transport.call_count, 1)
        self.assertFalse(self.fx.store.ready())
        self.assertIn('Google' if kind == 'network' else '令牌', self.fx.store.error)
        self.assertNotIn('synthetic-provider-secret', self.fx.store.error)

    def assert_shell(self, response):
        self.assertEqual(response['status'], 200, response)
        self.assertIn('text/html', response['content_type'])
        self.assertIn('<html', response['body'].lower())
        self.assertIn('/static/app.js', response['body'])
        for secret in (*SYNTHETIC_GOOGLE.values(), 'synthetic-provider-secret'):
            self.assertNotIn(secret, response['body'])

    def test_existing_recovery_documents_and_static_dependencies(self):
        for kind in FAULTS:
            self.outage(kind)
            for actor in (self.client(), self.signed_in('outage-reader', 'reader-password'), self.signed_in()):
                for path in ('/login', '/settings', '/static/login.html', '/static/settings.html'):
                    with self.subTest(fault=kind, page=path):
                        self.assert_shell(actor.call('GET', path))
                for path in ('/static/app.js', '/static/app.css', '/api/config'):
                    with self.subTest(fault=kind, asset=path):
                        self.assertEqual(actor.call('GET', path)['status'], 200)
            reader = self.signed_in('outage-reader', 'reader-password')
            self.assert_shell(reader.call('GET', '/account'))
            self.assert_shell(reader.call('GET', '/static/account.html'))
            self.assertFalse(reader.call('GET', '/api/auth/me')['json']['storage_ready'])

    def test_anonymous_root_reaches_login_without_drive(self):
        for kind in FAULTS:
            self.outage(kind)
            for path in ('/', '/read', '/static/arena.html', '/account'):
                with self.subTest(fault=kind, page=path):
                    result = self.client().call('GET', path)
                    self.assertEqual(result['status'], 302, result)
                    self.assertTrue(result['location'].startswith('/login?next='), result)
                    self.assert_shell(self.client().call('GET', result['location']))

    def test_login_then_root_document_and_spa_remain_html(self):
        for kind in FAULTS:
            self.outage(kind)
            for name, password in (('outage-reader', 'reader-password'), ('outage-operator', 'operator-password'), ('admin', 'test-token')):
                actor = self.signed_in(name, password)
                for path in ('/', '/read', '/static/arena.html'):
                    for headers in ({}, {'X-Page-Navigation': '1'}):
                        with self.subTest(fault=kind, actor=name, page=path, spa=bool(headers)):
                            self.assert_shell(actor.call('GET', path, headers=headers))

    def test_business_reads_and_writes_fail_closed_without_remote_or_model_changes(self):
        before, version = self.fx.remote.data, self.fx.remote.version
        for kind in FAULTS:
            self.outage(kind)
            for name, password in (('outage-reader', 'reader-password'), ('outage-operator', 'operator-password'), ('admin', 'test-token')):
                actor = self.signed_in(name, password)
                for method, path, body in (('GET', '/api/results', None), ('GET', '/api/battle', None),
                                          ('GET', '/api/user/books', None), ('GET', '/api/admin/overview', None),
                                          ('POST', '/api/judge', {}), ('POST', '/api/human-ai', {'content': '合成原文。' * 60}),
                                          ('POST', '/api/admin/premises', {'text': 'must not be saved'})):
                    with self.subTest(fault=kind, actor=name, path=path):
                        response = actor.call(method, path, body)
                        self.assertEqual(response['status'], 503, response)
                        self.assertIn('application/json', response['content_type'])
        self.assertEqual((self.fx.remote.data, self.fx.remote.version), (before, version))
        self.assertFalse(config.DB_PATH.exists())
        self.model.assert_not_called()

    def test_drive_writer_lock_does_not_block_session_config_or_recovery_status(self):
        actor = self.signed_in()
        self.outage('network')
        with ThreadPoolExecutor(4) as pool:
            with self.fx.store.lock:
                started = time.monotonic()
                futures = {path: pool.submit(actor.call, 'GET', path) for path in
                           ('/api/auth/me', '/api/config', '/account', '/api/admin/system')}
                done, pending = wait(futures.values(), timeout=3)
            # Always release the held lock before asserting/cleaning up workers.
            self.assertFalse(pending, 'Identity/recovery request waited for Drive writer lock')
            self.assertLess(time.monotonic() - started, 3)
            for path, future in futures.items():
                with self.subTest(path=path):
                    self.assertEqual(future.result()['status'], 200)
            self.assertFalse(futures['/api/auth/me'].result()['json']['storage_ready'])

    def test_identity_lock_contention_returns_bounded_unavailable_without_revoking_cookie(self):
        actor = self.signed_in()
        cookie = actor.cookie
        self.outage('network')
        for kind in ('process_lock', 'sqlite_writer'):
            with ThreadPoolExecutor(3) as pool:
                lock = accounts._lock if kind == 'process_lock' else sqlite3.connect(accounts.path())
                if kind == 'process_lock':
                    lock.acquire()
                else:
                    lock.execute('BEGIN EXCLUSIVE')
                try:
                    futures = {path: pool.submit(actor.call, 'GET', path) for path in
                               ('/api/auth/me', '/api/config', '/account')}
                    done, pending = wait(futures.values(), timeout=3)
                finally:
                    if kind == 'process_lock':
                        lock.release()
                    else:
                        lock.rollback(); lock.close()
                for path, future in futures.items():
                    with self.subTest(lock=kind, path=path):
                        self.assertIn(future, done, 'Identity request exceeded 3s while lock remained held')
                        self.assertEqual(future.result()['status'], 503)
                self.assertEqual(actor.cookie, cookie)
                result = actor.call('GET', '/api/auth/me')
                self.assertEqual(result['status'], 200)
                self.assertEqual(result['json']['user']['username'], 'admin')

    def test_real_authorized_recovery_actions_and_denied_actor_side_effects(self):
        primary = self.signed_in()
        reader = self.signed_in('outage-reader', 'reader-password')
        operator = self.signed_in('outage-operator', 'operator-password')
        expired = self.signed_in()
        with accounts.connect() as c:
            c.execute('DELETE FROM sessions WHERE token_hash=?', (auth.digest(expired.cookie.split('=', 1)[1]),))
        self.outage('network')
        initial = self.fx.store.recovery.snapshot()
        with patch.object(drive, 'Client', side_effect=lambda: test_cloud.FakeDrive(self.fx.remote)) as client:
            for actor, headers in ((self.client(), {}), (reader, {}), (expired, {}),
                                   (primary, {'X-CSRF-Token': ''}), (primary, {'Origin': 'https://foreign.example.invalid'})):
                for path in ('/api/admin/system/reconnect', '/api/admin/system/recovery/cancel'):
                    with self.subTest(path=path, headers=tuple(headers)):
                        self.assertIn(actor.call('POST', path, {}, headers)['status'], (401, 403))
                        self.assertEqual(self.fx.store.recovery.snapshot(), initial)
            client.assert_not_called()
            # Ordinary admin retains existing recovery capability, never role authority.
            self.assertEqual(operator.call('POST', '/api/admin/system/recovery/cancel', {})['status'], 200)
            self.assertEqual(self.fx.store.recovery.snapshot()['state'], 'paused')
            self.assertEqual(primary.call('POST', '/api/admin/system/reconnect', {})['status'], 200)
            client.assert_called_once_with()
        self.assertTrue(primary.call('GET', '/api/admin/system')['json']['storage']['ready'])
        self.assertTrue(primary.call('GET', '/api/auth/me')['json']['storage_ready'])

    def test_offline_settings_does_not_grant_admin_or_role_authority(self):
        primary = self.signed_in()
        reader = self.signed_in('outage-reader', 'reader-password')
        operator = self.signed_in('outage-operator', 'operator-password')
        admin_key = admin_keys.regenerate()['key']
        with accounts.connect() as c:
            row = dict(c.execute('SELECT * FROM users WHERE id=?', (self.primary_id,)).fetchone())
        personal_key = user_keys.regenerate(row)['key']
        path = f'/api/admin/users/{self.uid}'
        before = self.fx.remote.data
        for kind in FAULTS:
            self.outage(kind)
            role_body = self.role_change_body(primary)
            for actor, expected in ((self.client(), 401), (reader, 403), (operator, 200), (primary, 200)):
                with self.subTest(fault=kind, system_status=expected):
                    self.assert_shell(actor.call('GET', '/settings'))
                    self.assertEqual(actor.call('GET', '/api/admin/system')['status'], expected)
            rescue_data, raw = maintenance.login({'username': 'admin', 'password': 'test-token'}, 'acceptance')
            rescue = self.client()
            rescue.cookie, rescue.csrf = 'novel-blind-eval_session=' + raw, rescue_data['csrf']
            for actor, headers in ((self.client(), {}), (reader, {}), (operator, {}), (rescue, {}),
                                   (primary, {'X-CSRF-Token': ''}), (primary, {'Origin': 'https://foreign.example.invalid'}),
                                   # 管理员 API 密钥单独使用时等同主管理员，不在这里的拒绝名单里
                                   (primary, {'X-Admin-Token': 'test-token'}),
                                   (primary, {'X-API-Key': personal_key}), (primary, {'X-API-Key': 'invalid'})):
                with self.subTest(fault=kind, headers=tuple(headers), rescue=actor is rescue):
                    result = actor.call('PUT', path, role_body, headers)
                    self.assertIn(result['status'], (401, 403), result)
                    if actor is operator:
                        self.assertEqual(result['status'], 403, 'Valid role payload must be denied by operator authorization')
                    with accounts.connect() as c:
                        self.assertEqual(c.execute('SELECT role FROM users WHERE id=?', (self.uid,)).fetchone()[0], 'reader')
        self.assertEqual(before, self.fx.remote.data)

    def test_only_live_primary_session_can_grant_roles_and_revoke_target_sessions(self):
        self.outage('invalid_grant')
        primary = self.signed_in()
        reader = self.signed_in('outage-reader', 'reader-password')
        path = f'/api/admin/users/{self.uid}'
        role_body = self.role_change_body(primary)
        for operation in ('expire', 'revoke', 'must_change_password'):
            with accounts.connect() as c:
                if operation == 'expire':
                    c.execute('UPDATE sessions SET expires=0 WHERE user_id=?', (self.primary_id,))
                elif operation == 'revoke':
                    c.execute('DELETE FROM sessions WHERE user_id=?', (self.primary_id,))
                else:
                    c.execute('UPDATE users SET must_change_password=1 WHERE id=?', (self.primary_id,))
            with self.subTest(operation=operation):
                self.assertIn(primary.call('PUT', path, role_body)['status'], (401, 403))
            with accounts.connect() as c:
                c.execute('UPDATE users SET must_change_password=0 WHERE id=?', (self.primary_id,))
            primary = self.signed_in()
        self.assertEqual(primary.call('PUT', path, self.role_change_body(primary))['status'], 200)
        self.assertIsNone(reader.call('GET', '/api/auth/me')['json']['user'])
        with accounts.connect() as c:
            self.assertEqual(c.execute('SELECT role FROM users WHERE id=?', (self.uid,)).fetchone()[0], 'admin')
        self.assertFalse(self.fx.store.ready())

    def test_missing_or_corrupt_identity_store_has_recovery_html_but_no_auth_fallback(self):
        self.outage('network')
        for kind in ('missing', 'corrupt'):
            path = self.fx.root / 'secrets' / ('identity-' + kind + '.sqlite3')
            if kind == 'corrupt':
                path.write_bytes(b'not a database')
            with patch.object(accounts, 'path', return_value=path):
                actor = self.client()
                for method, target, body in (('GET', '/api/auth/me', None),
                                             ('POST', '/api/auth/login', {'username': 'admin', 'password': 'test-token'})):
                    with self.subTest(identity=kind, api=target):
                        self.assertEqual(actor.call(method, target, body)['status'], 503)
                self.assert_shell(actor.call('GET', '/settings'))
                self.assertEqual(actor.call('GET', '/api/admin/system', headers={'X-Admin-Token': 'test-token'})['status'], 200)
                self.assertIn(actor.call('PUT', f'/api/admin/users/{self.uid}', {'role': 'admin'},
                                         {'X-Admin-Token': 'test-token'})['status'], (401, 403, 503))
                with self.subTest(identity=kind, page='/'):
                    response = actor.call('GET', '/')
                    if response['status'] == 302:
                        self.assertTrue(response['location'].startswith('/login'), response)
                        response = actor.call('GET', response['location'])
                    self.assertIn(response['status'], (200, 503), response)
                    self.assertIn('text/html', response['content_type'], response)

    def test_fresh_interpreter_keeps_session_and_shell_without_business_fallback(self):
        actor = self.signed_in('outage-reader', 'reader-password')
        env = {**os.environ, 'STORAGE_BACKEND': 'drive', 'ADMIN_TOKEN': 'test-token',
               'SECRETS_FILE': str(credentials.path()), 'PYTHONPATH': str(config.ROOT),
               'DATA_DIR': str(self.fx.root / 'restart-no-business'),
               'DB_PATH': str(self.fx.root / 'restart-no-business' / 'business.sqlite3')}
        for kind in FAULTS:
            result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--restart-probe'],
                                    input=json.dumps(dict(cookie=actor.cookie, fault=kind)),
                                    env=env, cwd=config.ROOT, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertNotEqual(report['pid'], os.getpid())
            self.assertFalse(report['storage_ready'])
            self.assertFalse(report['business_file'])
            self.assertEqual(report['me']['json']['user']['username'], 'outage-reader')
            self.assertEqual(report['login']['status'], 200)
            for path, response in report['pages'].items():
                with self.subTest(fault=kind, process='fresh', page=path):
                    self.assert_shell(response)
            for path, response in report['business'].items():
                with self.subTest(fault=kind, process='fresh', api=path):
                    self.assertEqual(response['status'], 503, response)


def restart_probe():
    incoming = json.load(sys.stdin)
    with patch.object(socket.socket, 'connect', loopback_only(socket.socket.connect)), \
            patch.object(llm, 'chat', side_effect=AssertionError('Model calls forbidden')), \
            patch.object(drive.urllib.request, 'urlopen', side_effect=google_failure(incoming['fault'])):
        try:
            cloud.store.attach(drive.Client(SYNTHETIC_GOOGLE))
        except (cloud.Unavailable, drive.DriveError):
            pass
        http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        try:
            actor = HttpClient(http.server_port)
            actor.cookie = incoming['cookie']
            me = actor.call('GET', '/api/auth/me')
            pages = {p: actor.call('GET', p) for p in ('/', '/login', '/account', '/settings')}
            login = HttpClient(http.server_port).login('outage-reader', 'reader-password')
            business = {p: actor.call(m, p, b) for m, p, b in
                        (('GET', '/api/results', None), ('POST', '/api/judge', {}))}
            print(json.dumps(dict(pid=os.getpid(), storage_ready=cloud.store.ready(),
                                  business_file=config.DB_PATH.exists(), me=me, login=login,
                                  pages=pages, business=business)))
        finally:
            http.shutdown(); http.server_close()


def browser_fixture():
    """Stdin-only control plane for a browser hitting the real HTTP handler."""
    suite = GoogleOutageAcceptance()
    release, entered = threading.Event(), threading.Event()
    holder = None
    try:
        suite.setUp()
        origin = patch.object(config, 'PUBLIC_URL', f'http://127.0.0.1:{suite.http.server_port}')
        origin.start(); suite.addCleanup(origin.stop)
        suite.outage('network')
        # Reconnect uses the same synthetic confirmed remote, with real Store
        # recovery and account/session validation. It cannot call Google.
        with patch.object(drive, 'Client', side_effect=lambda: test_cloud.FakeDrive(suite.fx.remote)):
            print(json.dumps(dict(port=suite.http.server_port)), flush=True)
            for line in sys.stdin:
                command = json.loads(line)['command']
                if command == 'stop':
                    break
                if command == 'hold_identity':
                    release.clear(); entered.clear()
                    def hold():
                        with accounts._lock:
                            entered.set(); release.wait(60)
                    holder = threading.Thread(target=hold, daemon=True)
                    holder.start()
                    if not entered.wait(3):
                        raise RuntimeError('Identity lock fixture did not start')
                elif command == 'release_identity':
                    release.set()
                    if holder:
                        holder.join(3)
                elif command == 'offline':
                    suite.fx.store.error = '无法连接 Google，稍后在网页重试'
                    suite.fx.store.read_available = False
                    suite.fx.store.recovery.failure(drive.DriveError('synthetic outage', category='network', retryable=True))
                else:
                    raise ValueError('Unknown fixture command')
                print(json.dumps(dict(ok=True, command=command)), flush=True)
    finally:
        release.set()
        if holder:
            holder.join(3)
        suite.doCleanups()


if __name__ == '__main__':
    if '--restart-probe' in sys.argv:
        restart_probe()
    elif '--browser-fixture' in sys.argv:
        browser_fixture()
    else:
        unittest.main()
