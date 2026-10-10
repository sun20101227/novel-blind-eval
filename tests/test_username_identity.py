"""One account name for login/arena, preserving identity and offline authentication."""
import concurrent.futures
import threading
import unittest
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, auth, config, db, integrations, server


class UsernameIdentity(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest(); self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        with db.connect() as c:
            integrations.save(c, {'ACCESS_TOKEN': 'test-invitation', 'EMAIL_VERIFICATION_REQUIRED': '0'})
            auth.create_user(c, 'reader', 'reader@example.test', 'synthetic-password', verified=True)
            auth.create_user(c, '', 'legacy@example.test', 'synthetic-password', verified=True)
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.client = test_auth.Client(self.base)

    def test_valid_existing_names_do_not_require_setup_and_registration_requires_name(self):
        for name, password in [('reader', 'synthetic-password'), ('admin', 'test-token')]:
            client = test_auth.Client(self.base)
            status, result = client.login(name, password)
            self.assertEqual(status, 200)
            self.assertFalse(result['user']['needs_username'])
            self.assertFalse(client.call('GET', '/api/auth/me')[1]['user']['needs_username'])
        for name in ('', '   ', None, 123, 'x', 'has space', 'admin', 'a' * 33):
            with self.subTest(name=name):
                status, result = self.client.call('POST', '/api/auth/register', {
                    'username': name, 'email': 'new@example.test', 'password': 'synthetic-password'},
                    {'X-Access-Token': 'test-invitation'})
                self.assertEqual(status, 400)
                self.assertIn('用户名', result['error'])
        with accounts.connect() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM users WHERE email='new@example.test'").fetchone())

    def test_completing_legacy_name_offline_keeps_history_ids_cookie_and_csrf(self):
        with accounts.connect() as c:
            before = dict(c.execute("SELECT * FROM users WHERE email='legacy@example.test'").fetchone())
        with db.connect() as c:
            c.execute("INSERT INTO battles(participant_id,text_a,text_b,winner,comment,seq) VALUES(?,1,2,'a','history sentinel',1)",
                      (before['participant_id'],))
            history = [tuple(r) for r in c.execute('SELECT * FROM battles')]
        self.fx.store.error = 'synthetic Drive outage'; self.fx.remote.fail = True
        status, result = self.client.login('legacy@example.test', 'synthetic-password')
        self.assertEqual(status, 200)
        self.assertTrue(result['user']['needs_username'])
        csrf, cookie = self.client.csrf, self.client.cookie
        status, result = self.client.call('POST', '/api/auth/username', {'username': '新的用户名'})
        self.assertEqual(status, 200, result)
        self.assertFalse(result['user']['needs_username'])
        self.assertEqual(result['user']['id'], before['id'])
        self.assertTrue(cookie == self.client.cookie and csrf == self.client.csrf)
        self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['username'], '新的用户名')
        # Idempotent retry cannot create another account or change another name.
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': '新的用户名'})[0], 200)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': '另一个名'})[0], 409)
        with accounts.connect() as c:
            after = dict(c.execute('SELECT * FROM users WHERE id=?', (before['id'],)).fetchone())
        expected = {**before, 'username': '新的用户名', 'username_key': auth.identity_key('新的用户名')}
        self.assertEqual(after, expected)
        self.fx.remote.fail = False; self.fx.attach()
        with db.connect() as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM battles')], history)
            self.assertEqual(c.execute('SELECT username FROM users WHERE id=?', (before['id'],)).fetchone()[0], '新的用户名')
        self.assertFalse(config.DB_PATH.exists())
        self.assertEqual(test_auth.Client(self.base).login('新的用户名', 'synthetic-password')[0], 200)

    def test_setup_is_authenticated_csrf_protected_unique_and_not_a_rename_endpoint(self):
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'})[0], 401)
        self.assertEqual(self.client.login('legacy@example.test', 'synthetic-password')[0], 200)
        for headers in ({'X-CSRF-Token': ''}, {'X-CSRF-Token': 'wrong'}, {'Origin': 'https://other.example'}):
            self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'}, headers)[0], 403)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'Reader'})[0], 409)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'admin'})[0], 400)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': '<script>'})[0], 400)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {
            'username': 'newname', 'role': 'admin', 'participant_id': 'other'})[1]['user']['role'], 'reader')
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'renamed'})[0], 409)

    def test_concurrent_completion_changes_the_account_exactly_once(self):
        self.assertEqual(self.client.login('legacy@example.test', 'synthetic-password')[0], 200)
        def complete(name):
            tab = test_auth.Client(self.base)
            tab.cookie, tab.csrf = self.client.cookie, self.client.csrf
            return tab.call('POST', '/api/auth/username', {'username': name})[0]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = list(pool.map(complete, ['first-name', 'second-name']))
        self.assertEqual(sorted(result), [200, 409])
        self.assertFalse(self.client.call('GET', '/api/auth/me')[1]['user']['needs_username'])

    def test_concurrent_registration_normalizes_username_and_email(self):
        def register(i):
            tab = test_auth.Client(self.base)
            return tab.call('POST', '/api/auth/register', {
                'username': '  NewUser  ', 'email': 'Owner@Example.Test', 'password': 'synthetic-password'},
                {'X-Access-Token': 'test-invitation'})[0]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = list(pool.map(register, [1, 2]))
        self.assertEqual(sorted(result), [200, 409])
        with accounts.connect() as c:
            row = c.execute('SELECT username,username_key,email,email_key FROM users WHERE username_key=?',
                            ('newuser',)).fetchone()
            self.assertEqual(tuple(row), ('NewUser', 'newuser', 'owner@example.test', 'owner@example.test'))

    def test_setup_does_not_wait_for_drive_and_old_backup_cannot_undo_name(self):
        backup = self.fx.remote.data
        self.assertEqual(self.client.login('legacy@example.test', 'synthetic-password')[0], 200)
        with self.fx.store.lock:
            self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'})[0], 200)
        self.fx.store.restore(backup)
        self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['username'], 'newname')
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT username FROM users WHERE email='legacy@example.test'").fetchone()[0], 'newname')

    def test_legacy_nickname_cannot_override_registered_identity(self):
        self.assertEqual(self.client.login('reader', 'synthetic-password')[0], 200)
        with db.connect() as c:
            pid = c.execute("SELECT participant_id FROM users WHERE username='reader'").fetchone()[0]
            c.execute('UPDATE participants SET nickname=? WHERE id=?', ('old alias', pid))
        self.assertEqual(self.client.call('GET', '/api/me', headers={'X-Access-Token': 'test-invitation'})[1]['nickname'], 'reader')
        status, result = self.client.call('POST', '/api/me', {'nickname': 'new alias'}, {'X-Access-Token': 'test-invitation'})
        self.assertEqual(status, 200)
        self.assertEqual(result['nickname'], 'reader')
        self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['username'], 'reader')
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT nickname FROM participants WHERE id=?', (pid,)).fetchone()[0], 'old alias')

    def test_password_change_and_disabled_accounts_still_revoke_completed_identity(self):
        self.assertEqual(self.client.login('legacy@example.test', 'synthetic-password')[0], 200)
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'})[0], 200)
        old_cookie = self.client.cookie.split('=', 1)[1]
        self.assertEqual(self.client.call('POST', '/api/auth/password', {
            'current': 'synthetic-password', 'password': 'changed-password'})[0], 200)
        self.assertIsNone(accounts.session(old_cookie))
        self.assertEqual(self.client.login('newname', 'synthetic-password')[0], 401)
        self.assertEqual(self.client.login('newname', 'changed-password')[0], 200)
        uid = self.client.call('GET', '/api/auth/me')[1]['user']['id']
        admin = test_auth.Client(self.base); admin.login('admin', 'test-token')
        self.assertEqual(admin.manage_user('/api/admin/users/' + str(uid), {'disabled': True})[0], 200)
        self.assertIsNone(self.client.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'})[0], 401)

    def test_setup_commit_failure_does_not_report_success(self):
        self.assertEqual(self.client.login('legacy@example.test', 'synthetic-password')[0], 200)
        commit = accounts.Connection.commit
        def fail(c):
            if c.execute("SELECT 1 FROM users WHERE username='newname'").fetchone():
                raise OSError('synthetic credential volume failure')
            return commit(c)
        with patch.object(accounts.Connection, 'commit', fail):
            self.assertEqual(self.client.call('POST', '/api/auth/username', {'username': 'newname'})[0], 500)
        self.assertTrue(self.client.call('GET', '/api/auth/me')[1]['user']['needs_username'])


if __name__ == '__main__':
    unittest.main()
