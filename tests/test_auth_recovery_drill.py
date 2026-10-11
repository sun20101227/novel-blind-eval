"""Small HTTP fault drill; synthetic credentials and memory-only fake Drive."""
import threading
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, admin_keys, auth, automation, config, db, integrations, maintenance, server, user_keys


class AuthRecoveryDrill(unittest.TestCase):
    def setUp(self):
        saved = {key: getattr(config, key) for key in integrations.CONFIG_TYPES}
        saved['PRIVATE'] = config.PRIVATE
        settings = patch.dict(config.__dict__, saved)
        settings.start(); self.addCleanup(settings.stop)
        self.fx = test_cloud.CloudTest()
        self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        rates = patch.object(server, '_rate', defaultdict(list))
        rates.start(); self.addCleanup(rates.stop)
        with db.connect() as c:
            integrations.save(c, {'INVITE_REQUIRED': '1', 'ACCESS_TOKEN': 'drill-invite',
                                  'EMAIL_VERIFICATION_REQUIRED': '0'})
        with accounts.connect() as c:
            self.uid = auth.create_user(c, 'drill-reader', 'reader@example.test', 'reader-password', verified=True)
            self.reader_row = dict(c.execute('SELECT * FROM users WHERE id=?', (self.uid,)).fetchone())
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'

    def client(self):
        return test_auth.Client(self.base)

    def offline(self):
        self.fx.remote.fail = True
        self.fx.store.error = 'synthetic Drive outage'

    def register(self, name, email, invitation='drill-invite'):
        return self.client().call('POST', '/api/auth/register', {
            'username': name, 'email': email, 'password': 'drill-password', 'invitation_code': invitation})

    def test_outage_invitation_and_concurrent_normalized_registrations(self):
        self.offline()
        before = self.fx.remote.data
        with patch.object(db, 'connect', side_effect=AssertionError('identity touched Drive')):
            self.assertEqual(self.register('denied', 'denied@example.test', 'wrong')[0], 403)
            gate = threading.Barrier(4)
            def register(i):
                gate.wait(timeout=5)
                return self.register(['Race', 'Ｒａｃｅ', 'RACE', 'race'][i], f'race{i}@example.test')[0]
            with ThreadPoolExecutor(4) as pool:
                result = list(pool.map(register, range(4)))
            self.assertEqual(sorted(result), [200, 409, 409, 409])
            for name, password in [('RACE', 'drill-password'), ('admin', 'test-token')]:
                status, body = self.client().login(name, password)
                self.assertEqual(status, 200, body)
                self.assertFalse(body['storage_ready'])
        with accounts.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE username_key='race'").fetchone()[0], 1)
            self.assertFalse(c.execute("SELECT 1 FROM users WHERE username='denied'").fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM participants p LEFT JOIN users u ON u.participant_id=p.id '
                                       'WHERE u.id IS NULL').fetchone())
        self.assertEqual(before, self.fx.remote.data)
        self.assertFalse(config.DB_PATH.exists())

    def test_legacy_repair_session_reuses_identity_connection_and_logout_revokes(self):
        self.offline()
        result, raw = maintenance.login({'username': 'admin', 'password': 'test-token'}, 'drill')
        client = self.client()
        client.cookie = 'novel-blind-eval_session=' + raw
        client.csrf = result['csrf']
        original_connect = accounts.sqlite3.connect
        def short_timeout(*args, **kwargs):
            kwargs['timeout'] = 0.05  # A nested writer must fail promptly in the regression.
            return original_connect(*args, **kwargs)
        with patch.object(accounts.sqlite3, 'connect', side_effect=short_timeout):
            status, result = client.call('GET', '/api/auth/me')
            self.assertEqual(status, 200, result)
            self.assertIsNotNone(result['user'])
            self.assertTrue(result['user']['maintenance'])
            self.assertEqual(client.call('GET', '/api/admin/system')[0], 200)
            self.assertEqual(client.call('POST', '/api/auth/logout', {}, {'X-CSRF-Token': ''})[0], 403)
            self.assertIsNotNone(maintenance.session(raw))
            cookie = client.cookie
            self.assertEqual(client.call('POST', '/api/auth/logout', {})[0], 200)
            client.cookie = cookie
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
            self.assertIsNone(maintenance.session(raw))

    def test_password_revocation_survives_drive_reconnect_and_old_restore(self):
        backup = self.fx.remote.data
        clients = [self.client(), self.client()]
        self.offline()
        for client in clients:
            self.assertEqual(client.login('drill-reader', 'reader-password')[0], 200)
        cookies = [client.cookie for client in clients]
        self.assertEqual(clients[0].call('POST', '/api/auth/password', {
            'current': 'reader-password', 'password': 'drill-new-password'})[0], 200)
        for client, cookie in zip(clients, cookies):
            client.cookie = cookie
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
        self.fx.remote.fail = False
        self.fx.attach()
        self.fx.store.restore(backup)
        for client in clients:
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.client().login('drill-reader', 'reader-password')[0], 401)
        self.assertEqual(self.client().login('READER@example.test', 'drill-new-password')[0], 200)

    def test_api_credentials_cannot_bypass_invitation_or_promote_accounts(self):
        key = admin_keys.regenerate()['key']
        personal = user_keys.regenerate(self.reader_row)['key']
        bearer = automation.rotate_token()
        primary = self.client()
        self.assertEqual(primary.login('admin', 'test-token')[0], 200)
        self.offline()
        before = self.fx.remote.data
        for headers in ({'X-API-Key': key}, {'X-API-Key': personal},
                        {'X-Admin-Token': config.ADMIN_TOKEN}, {'Authorization': 'Bearer ' + bearer}):
            with self.subTest(credential=tuple(headers)):
                result = self.client().call('POST', '/api/auth/register', {
                    'username': 'bypass', 'email': 'bypass@example.test', 'password': 'drill-password'}, headers)
                self.assertIn(result[0], (401, 403), result)
                if headers.get('X-API-Key') == key:
                    continue    # 管理员 API 密钥本身就有主管理员权限，见 test_admin_account_security
                # A cookie with a different explicit API credential cannot inherit role authority.
                actor = self.client() if 'Authorization' in headers else primary
                result = actor.call('PUT', f'/api/admin/users/{self.uid}', {'role': 'admin'}, headers)
                self.assertIn(result[0], (401, 403), result)
        with accounts.connect() as c:
            self.assertEqual(c.execute('SELECT role FROM users WHERE id=?', (self.uid,)).fetchone()[0], 'reader')
            self.assertFalse(c.execute("SELECT 1 FROM users WHERE username='bypass'").fetchone())
        self.assertEqual(before, self.fx.remote.data)

    def test_lost_identity_store_retains_token_rescue_and_revoked_keys_stay_rejected(self):
        key = admin_keys.regenerate()['key']
        admin_keys.revoke()
        self.offline()
        missing = accounts.path().with_name('missing.sqlite3')
        with patch.object(accounts, 'path', return_value=missing):
            client = self.client()
            self.assertEqual(client.login('admin', 'test-token')[0], 503)
            self.assertEqual(self.register('newuser', 'newuser@example.test')[0], 503)
            self.assertEqual(client.call('GET', '/settings')[0], 200)
            status, body = client.call('GET', '/api/admin/system', headers={'X-Admin-Token': config.ADMIN_TOKEN})
            self.assertEqual(status, 200, body)
            self.assertFalse(body['storage']['ready'])
            self.assertEqual(client.call('GET', '/api/admin/system', headers={
                'X-API-Key': key, 'X-Admin-Token': config.ADMIN_TOKEN})[0], 401)
        self.assertFalse(missing.exists())


if __name__ == '__main__':
    unittest.main()
