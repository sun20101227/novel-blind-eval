import http.client
import io
import json
import socket
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

import test_cloud as fixture
from novel_blind_eval import auth, cloud, config, credentials, db, llm, logs, server


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.cookie, self.csrf = '', ''

    def call(self, path, body=None, authenticated=False):
        conn = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=2)
        headers = {'Content-Type': 'application/json'}
        if authenticated:
            headers.update(Cookie=self.cookie, **{'X-CSRF-Token': self.csrf})
        try:
            conn.request('POST' if body is not None else 'GET', path,
                         json.dumps(body) if body is not None else None, headers)
            r = conn.getresponse()
            value = json.loads(r.read())
            if r.getheader('Set-Cookie'):
                self.cookie = r.getheader('Set-Cookie').split(';')[0]
            if 'csrf' in value:
                self.csrf = value['csrf']
            return r.status, value
        finally:
            conn.close()

    def login(self, password='test-token'):
        return self.call('/api/auth/login', {'username': 'admin', 'password': password})

    def test_slow_anonymous_body_does_not_lock_readers(self):
        entered = threading.Event()
        original = server.Handler.read_body
        def read(handler, path):
            entered.set()
            return original(handler, path)
        with patch.object(server.Handler, 'read_body', read):
            sock = socket.create_connection(('127.0.0.1', self.http.server_port), timeout=2)
            try:
                sock.sendall(b'POST /api/auth/login HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 900\r\n\r\n')
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                self.assertEqual(self.call('/api/auth/me')[0], 200)
                self.assertEqual(self.call('/api/health')[0], 200)
                self.assertLess(time.monotonic() - start, 1)
            finally:
                sock.close()

    def test_health_does_not_wait_for_drive_lock(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with cloud.store.lock:
                entered.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            start = time.monotonic()
            self.assertEqual(self.call('/api/health')[0], 200)
            self.assertLess(time.monotonic() - start, 1)
        finally:
            release.set()
            thread.join()

    def test_mail_delivery_releases_database(self):
        entered, release = threading.Event(), threading.Event()
        output = []
        with db.connect() as c:
            c.execute("UPDATE users SET email='owner@example.test' WHERE username='admin'")
        def mail(*args):
            entered.set()
            release.wait(5)
        with patch.object(auth, 'send_mail', mail):
            thread = threading.Thread(target=lambda: output.append(self.call('/api/auth/forgot', {'email': 'owner@example.test'})))
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.call('/api/auth/me')[0], 200)
                self.assertEqual(self.call('/api/health')[0], 200)
            finally:
                release.set()
                thread.join()
        self.assertEqual(output[0][0], 200)

    def test_password_change_revokes_outstanding_reset(self):
        self.assertEqual(self.login()[0], 200)
        with db.connect() as c:
            c.execute("UPDATE users SET email='owner@example.test' WHERE username='admin'")
        with patch.object(auth, 'send_mail'), patch('novel_blind_eval.recovery.secrets.randbelow', return_value=123456):
            self.assertEqual(self.call('/api/auth/forgot', {'email': 'owner@example.test'})[0], 200)
        self.assertEqual(self.call('/api/auth/password', {'current': 'test-token', 'password': 'new-password'}, True)[0], 200)
        self.assertEqual(self.call('/api/auth/reset', {'email': 'owner@example.test', 'code': '123456', 'password': 'attacker-password'})[0], 400)

    def test_cloud_model_test_accepts_settings_and_legacy_urls(self):
        self.assertEqual(self.login()[0], 200)
        version = self.fixture.remote.version
        def snapshot(data):
            c=self.fixture.store.database(data)
            try:
                tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                return {table:[tuple(r) for r in c.execute('SELECT * FROM "'+table+'" ORDER BY rowid')] for table in tables}
            finally:c.close()
        before=snapshot(self.fixture.remote.data)
        saved=[]
        save=self.fixture.store.client.save_primary
        def persist(data):
            save(data)
            # Inspect the actual confirmed Drive image, not a requested write.
            c=self.fixture.store.database(self.fixture.remote.data)
            try:saved.append([dict(r) for r in c.execute('SELECT * FROM site_model_calls ORDER BY rowid')])
            finally:c.close()
        reply = json.dumps({'choices': [{'message': {'content': 'OK'}, 'finish_reason': 'stop'}]}).encode()
        sent=[]
        def respond(*args, **kwargs):
            self.assertEqual(saved[-1][-1]['status'],'sending')
            self.assertEqual(saved[-1][-1]['result'],'')
            self.assertGreater(saved[-1][-1]['reserved_tokens'],1024)
            sent.append(saved[-1][-1]['id'])
            return io.BytesIO(reply)
        with patch.multiple(config, LLM_BASE_URL='https://model.example.test/v1', LLM_MODEL='test-model',
                            LLM_API_KEY='synthetic-model-key'), \
             patch.object(self.fixture.store.client,'save_primary',side_effect=persist), \
             patch('novel_blind_eval.model_transport.open_request', side_effect=respond) as request:
            for route in ('settings', 'ops'):
                with self.subTest(route=route):
                    status, out = self.call('/api/admin/' + route + '/model-test', {}, True)
                    self.assertEqual(status, 200, out)
                    self.assertEqual(out, {'ok': True})
                    self.assertEqual(saved[-1][-1]['status'],'succeeded')
                    self.assertEqual(saved[-1][-1]['result'],'OK')
            self.assertEqual(request.call_count, 2)
            for args, kwargs in request.call_args_list:
                req = args[0]
                self.assertEqual(req.full_url, 'https://model.example.test/v1/chat/completions')
                self.assertEqual(json.loads(req.data)['max_tokens'], 1024)
                self.assertEqual(json.loads(req.data)['model'], 'test-model')
        # Each diagnostic is a paid call: one confirmed reservation before
        # transport and one confirmed result before HTTP success are required.
        self.assertEqual(self.fixture.remote.version, version+4)
        self.assertEqual([records[-1]['status'] for records in saved],['sending','succeeded','sending','succeeded'])
        self.assertEqual(len(set(sent)),2)
        after=snapshot(self.fixture.remote.data)
        self.assertEqual({table for table in after if after[table]!=before[table]}, {'site_model_calls'})
        self.assertEqual(len(after['site_model_calls'])-len(before['site_model_calls']),2)

    def test_cloud_model_test_never_sends_if_budget_reservation_is_not_saved(self):
        self.assertEqual(self.login()[0],200)
        before,version=self.fixture.remote.data,self.fixture.remote.version
        self.fixture.remote.fail=True
        with patch.multiple(config,LLM_BASE_URL='https://model.example.test/v1',LLM_MODEL='test-model',LLM_API_KEY='synthetic-model-key'), \
             patch('novel_blind_eval.model_transport.open_request') as request:
            self.assertEqual(self.call('/api/admin/settings/model-test',{},True)[0],503)
            request.assert_not_called()
        self.assertEqual(self.fixture.remote.data,before)
        self.assertEqual(self.fixture.remote.version,version)
        self.assertFalse(self.fixture.store.ready())

    def test_cloud_model_test_keeps_auth_csrf_and_local_ops_boundaries(self):
        with patch.object(llm, 'chat') as request:
            for route in ('settings', 'ops'):
                self.assertEqual(self.call('/api/admin/' + route + '/model-test', {})[0], 401)
            self.assertEqual(self.login()[0], 200)
            original_csrf, self.csrf = self.csrf, 'invalid'
            for route in ('settings', 'ops'):
                self.assertEqual(self.call('/api/admin/' + route + '/model-test', {}, True)[0], 403)
            self.csrf = original_csrf
            self.assertEqual(self.call('/api/admin/ops/status', authenticated=True)[0], 409)
            self.assertEqual(self.call('/api/admin/ops/jobs', {}, True)[0], 409)
            self.assertEqual(self.call('/api/admin/ops/model-test', authenticated=True)[0], 409)
            with db.connect() as c:
                auth.create_user(c, 'reader-model', 'reader@example.test', 'reader-password', verified=True)
            self.assertEqual(self.call('/api/auth/login', {'username': 'reader-model', 'password': 'reader-password'})[0], 200)
            for route in ('settings', 'ops'):
                self.assertEqual(self.call('/api/admin/' + route + '/model-test', {}, True)[0], 403)
            request.assert_not_called()

    def test_cloud_model_test_does_not_hold_database_lock(self):
        self.assertEqual(self.login()[0], 200)
        entered, release = threading.Event(), threading.Event()
        output = []
        def chat(*args, **kwargs):
            entered.set()
            release.wait(5)
            return 'OK'
        with patch.object(llm, 'enabled', return_value=True), patch.object(llm, 'chat', side_effect=chat):
            thread = threading.Thread(target=lambda: output.append(self.call('/api/admin/settings/model-test', {}, True)))
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                self.assertEqual(self.call('/api/auth/me')[0], 200)
                self.assertEqual(self.call('/api/health')[0], 200)
                self.assertLess(time.monotonic() - start, 1)
            finally:
                release.set()
                thread.join()
        self.assertEqual(output, [(200, {'ok': True})])

    def test_cloud_model_test_reports_configuration_and_safe_connection_errors(self):
        self.assertEqual(self.login()[0], 200)
        with patch.object(llm, 'enabled', return_value=False), patch.object(llm, 'chat') as request:
            self.assertEqual(self.call('/api/admin/settings/model-test', {}, True)[0], 400)
            request.assert_not_called()
        failure = urllib.error.HTTPError('https://model.example.test/v1/chat/completions', 401,
                                         'synthetic-private-error', {}, io.BytesIO(b'synthetic-secret-response'))
        with patch.multiple(config, LLM_BASE_URL='https://model.example.test/v1', LLM_MODEL='test-model',
                            LLM_API_KEY='synthetic-model-key'), patch('novel_blind_eval.model_transport.open_request', side_effect=failure):
            status, out = self.call('/api/admin/settings/model-test', {}, True)
        self.assertEqual(status, 502, out)
        self.assertIn('错误编号', out['error'])
        self.assertNotIn('synthetic-', json.dumps(out) + '\n'.join(logs.tail()))

    def legacy(self, weak=False):
        candidate = cloud.Store.database(self.fixture.remote.data)
        try:
            for key, value in [('SMTP_PASSWORD', 'synthetic-mail-secret'), ('LLM_API_KEY', 'synthetic-model-secret'),
                               ('DRIVE_REFRESH_TOKEN', 'synthetic-old-google'), ('ACCESS_TOKEN', 'reader-gate')]:
                candidate.execute('INSERT OR REPLACE INTO integration_settings VALUES(?,?)', (key, value))
            if weak:
                candidate.execute("UPDATE users SET password_hash=? WHERE username='admin'", (auth.password_hash('admin'),))
            candidate.commit()
            return candidate.serialize()
        finally:
            candidate.close()

    def test_migration_sanitizes_first_upload_and_preserves_target_credentials(self):
        credentials.save({'llm_api_key': 'target-key', 'google_refresh_token': 'target-google'})
        raw = self.legacy()
        uploaded = []
        save = self.fixture.store.client.save_primary
        def record(data):
            uploaded.append(data)
            return save(data)
        with patch.object(self.fixture.store.client, 'save_primary', record):
            self.fixture.store.restore(raw)
            self.fixture.store.backup()
            self.fixture.store.restore(raw)
        self.assertTrue(uploaded)
        for data in uploaded + [f['data'] for f in self.fixture.remote.files.values()]:
            for secret in (b'synthetic-mail-secret', b'synthetic-model-secret', b'synthetic-old-google'):
                self.assertNotIn(secret, data)
        self.assertEqual(credentials.get('smtp_password'), 'synthetic-mail-secret')
        self.assertEqual(credentials.get('llm_api_key'), 'target-key')
        self.assertEqual(credentials.get('google_refresh_token'), 'target-google')
        self.assertTrue(config.PRIVATE)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM users').fetchone()[0], 1)

    def test_credentials_failure_aborts_before_cloud_write(self):
        raw, before = self.legacy(), self.fixture.remote.data
        with patch.object(credentials, 'save', side_effect=OSError('disk denied')):
            with self.assertRaises(OSError):
                self.fixture.store.restore(raw)
        self.assertEqual(self.fixture.remote.data, before)
        self.assertTrue(cloud.store.ready())

    def test_imported_default_admin_must_change_password(self):
        # First migration imports the weak legacy account. An already-migrated
        # host must instead keep its newer password when restoring old data.
        from novel_blind_eval import accounts, maintenance
        candidate = cloud.Store.database(self.legacy(weak=True))
        candidate.execute("DELETE FROM meta WHERE key='requires_host_accounts'")
        candidate.commit()
        legacy = candidate.serialize()
        candidate.close()
        accounts.path().unlink()
        maintenance.path().unlink()  # No previous host identity volume on first migration.
        self.fixture.store.restore(legacy)
        status, value = self.login('admin')
        self.assertEqual(status, 200)
        self.assertTrue(value['user']['must_change_password'])
        self.assertEqual(self.call('/api/admin/overview', authenticated=True)[0], 403)
        self.assertEqual(self.call('/api/auth/password', {'current': 'admin', 'password': 'safe-password'}, True)[0], 200)
        self.assertEqual(self.login('safe-password')[0], 200)
        self.assertEqual(self.call('/api/admin/overview', authenticated=True)[0], 200)

    def test_diagnostics_never_log_exception_payload(self):
        number = logs.event('test.failure', error=ValueError('secret@example.test synthetic-api-key private novel'))
        self.assertIn(number, logs.tail()[-1])
        self.assertNotIn('secret@example.test', '\n'.join(logs.tail()))
        self.assertNotIn('synthetic-api-key', '\n'.join(logs.tail()))
