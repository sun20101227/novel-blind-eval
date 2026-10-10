"""Persistent identities under Drive failures; all services are isolated fakes."""
import concurrent.futures
import os
import re
import subprocess
import sys
import threading
import time
import unittest
from collections import defaultdict
from unittest.mock import patch

import test_cloud
import test_auth
from novel_blind_eval import accounts, auth, cloud, config, db, integrations, llm, server, updater, user_keys


class AccountsOutage(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest(); self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        rates = patch.object(server, '_rate', defaultdict(list))
        rates.start(); self.addCleanup(rates.stop)
        with db.connect() as c:
            integrations.save(c, {'ACCESS_TOKEN': 'test-invitation', 'EMAIL_VERIFICATION_REQUIRED': '0'})
            auth.create_user(c, 'reader', 'reader@example.test', 'reader-password', verified=True)
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.client = test_auth.Client(self.base)
        self.access = {'X-Access-Token': 'test-invitation'}

    def offline(self):
        self.fx.remote.fail = True
        self.fx.store.error = '云盘不可用'

    def reconnect(self):
        self.fx.remote.fail = False
        self.fx.attach()

    def register(self, name='newreader', client=None, **extra):
        return (client or self.client).call('POST', '/api/auth/register', {
            'username': name, 'email': name + '@example.test', 'password': 'reader-password', **extra}, self.access)

    def test_existing_readers_and_admins_can_login_but_business_is_paused(self):
        self.offline()
        version = self.fx.remote.version
        for name, password in [('reader', 'reader-password'), ('admin', 'test-token')]:
            client = test_auth.Client(self.base)
            status, result = client.login(name, password)
            self.assertEqual(status, 200, result)
            self.assertFalse(result['storage_ready'])
            self.assertEqual(client.call('GET', '/api/auth/me')[1]['user']['username'], name)
            self.assertEqual(client.call('GET', '/account')[0], 200)
            self.assertEqual(client.call('GET', '/api/admin/system')[0], 200 if name == 'admin' else 403)
            for method, path, body in [('GET', '/api/battle', None), ('POST', '/api/judge', {}),
                                       ('POST', '/api/human-ai', {'content': '合成小说测试文字。' * 30}),
                                       ('GET', '/api/user/books', None), ('GET', '/api/admin/overview', None)]:
                self.assertEqual(client.call(method, path, body, self.access)[0], 503)
            self.assertEqual(client.call('POST', '/api/auth/logout', {})[0], 200)
            self.assertIsNone(client.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(version, self.fx.remote.version)
        self.assertFalse(config.DB_PATH.exists())

    def test_offline_registration_survives_process_restart_and_syncs_same_identity(self):
        self.offline()
        self.assertEqual(self.register()[0], 200)
        status, logged = self.client.login('newreader', 'reader-password')
        self.assertEqual(status, 200, logged)
        self.assertEqual(logged['user']['role'], 'reader')
        with accounts.connect() as c:
            user = dict(c.execute("SELECT * FROM users WHERE username='newreader'").fetchone())
            self.assertTrue(user['password_hash'].startswith('scrypt$'))
        # A new interpreter only sees the durable credential volume, no in-memory cache.
        program = '''from novel_blind_eval import accounts, auth
with accounts.connect() as c:
    u=c.execute("SELECT * FROM users WHERE username='newreader'").fetchone()
    assert auth.check_password('reader-password',u['password_hash'])
    print(u['id'],u['participant_id'])
'''
        env = {**os.environ, 'STORAGE_BACKEND': 'drive', 'ADMIN_TOKEN': 'test-token',
               'SECRETS_FILE': str(accounts.path().with_name('credentials.json'))}
        result = subprocess.run([sys.executable, '-c', program], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"{user['id']} {user['participant_id']}")
        old_store = self.fx.store
        old_store.memory.close(); old_store.memory = None
        self.fx.store = cloud.Store()
        with patch.object(cloud, 'store', self.fx.store):
            self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['id'], user['id'])
            self.assertEqual(test_auth.Client(self.base).login('newreader', 'reader-password')[0], 200)
            self.reconnect()
            with db.connect() as c:
                saved = dict(c.execute('SELECT * FROM users WHERE id=?', (user['id'],)).fetchone())
                self.assertEqual(saved, user)
            self.assertEqual(self.client.call('GET', '/api/me', headers=self.access)[0], 200)
        with cloud.Store.database(self.fx.remote.data) as remote:
            self.assertEqual(remote.execute('SELECT participant_id FROM users WHERE id=?', (user['id'],)).fetchone()[0], user['participant_id'])

    def test_duplicate_names_emails_passwords_and_role_are_checked_offline(self):
        self.offline()
        self.assertEqual(self.register('alice', role='admin', verified=True)[0], 400)
        self.assertEqual(self.register('alice')[0], 200)
        self.assertEqual(self.register('ALICE')[0], 409)
        self.assertEqual(self.register('other', email='ALICE@example.test')[0], 409)
        self.assertEqual(self.register('bad', password='short')[0], 400)
        self.assertEqual(self.register('admin')[0], 400)
        self.assertEqual(self.client.login('alice', 'wrong-password')[0], 401)
        self.assertEqual(self.client.login('alice', 'reader-password')[1]['user']['role'], 'reader')
        self.assertEqual(self.client.call('GET', '/api/admin/users')[0], 403)
        self.assertEqual(self.client.call('POST', '/api/admin/system/reconnect', {})[0], 403)
        self.assertEqual(self.client.call('POST', '/api/auth/register', {
            'username': 'noinvite', 'email': 'noinvite@example.test', 'password': 'reader-password'})[0], 403)

    def test_simultaneous_duplicate_registration_creates_exactly_one_account(self):
        self.offline()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.register('racing', test_auth.Client(self.base))[0], range(2)))
        self.assertEqual(sorted(results), [200, 409])
        with accounts.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE username='racing'").fetchone()[0], 1)

    def test_verification_and_mail_policy_survive_outage_and_failed_mail_is_retryable(self):
        with db.connect() as c:
            integrations.save(c, {'EMAIL_VERIFICATION_REQUIRED': '1', 'SMTP_HOST': 'smtp.example.test', 'SMTP_FROM': 'owner@example.test'})
        self.offline()
        messages = []
        with patch.object(auth, 'send_mail', side_effect=lambda s, a, h, b: messages.append((s, b))):
            self.assertEqual(self.register()[0], 200)
        self.assertEqual(messages[0][0]['SMTP_HOST'], 'smtp.example.test')
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 403)
        code = re.search(r'\d{6}', messages[0][1])[0]
        self.assertEqual(self.client.call('POST', '/api/auth/verify', {'email': 'newreader@example.test', 'code': 'wrong'})[0], 400)
        self.assertEqual(self.client.call('POST', '/api/auth/verify', {'email': 'newreader@example.test', 'code': code})[0], 200)
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)
        with patch.object(auth, 'send_mail', side_effect=auth.AuthError('邮件故障', 503)):
            self.assertEqual(self.register('mailretry')[0], 503)
        with accounts.connect() as c:
            self.assertIsNotNone(c.execute("SELECT * FROM users WHERE username='mailretry'").fetchone())
            self.assertIsNone(c.execute('SELECT * FROM email_codes').fetchone())

    def test_password_change_revokes_sessions_and_old_business_restore_cannot_undo_it(self):
        backup = self.fx.remote.data
        self.offline()
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 200)
        self.assertEqual(self.client.call('POST', '/api/auth/password', {
            'current': 'reader-password', 'password': 'replacement-password'}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.client.call('POST', '/api/auth/password', {
            'current': 'reader-password', 'password': 'replacement-password'})[0], 200)
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 401)
        self.assertEqual(self.register()[0], 200)
        self.fx.remote.fail = False
        self.fx.store.restore(backup)
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 401)
        self.assertEqual(self.client.login('reader', 'replacement-password')[0], 200)
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)

    def test_auth_does_not_wait_for_drive_lock_or_write_during_registration(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with self.fx.store.lock:
                entered.set(); release.wait(15)
        worker = threading.Thread(target=hold); worker.start()
        try:
            self.assertTrue(entered.wait(2))
            with patch.object(self.fx.store.client, 'save_primary', side_effect=AssertionError('auth touched Drive')):
                before = time.monotonic()
                status, result = self.client.login('reader', 'reader-password')
                self.assertEqual(status, 200)
                self.assertTrue(result['storage_ready'])
                self.assertEqual(self.register()[0], 200)
                self.assertEqual(self.client.call('GET', '/api/auth/me')[0], 200)
                cfg = self.client.call('GET', '/api/config')[1]
                self.assertTrue(cfg['storage_ready'])
                self.assertEqual(cfg['human_ai_preset'], llm.HUMAN_AI_PRESET)
                self.assertEqual(cfg['human_ai_max_chars'], llm.human_ai_max_chars())
                self.assertEqual(self.client.call('GET', '/api/health')[0], 200)
                admin = test_auth.Client(self.base)
                self.assertTrue(admin.login('admin', 'test-token')[1]['storage_ready'])
                self.assertTrue(admin.call('GET', '/api/admin/system')[1]['storage']['ready'])
                self.assertEqual(admin.call('GET', '/api/admin/jobs')[0], 200)
                self.assertEqual(self.client.call('GET', '/api/results', headers=self.access)[0], 200)
                self.assertTrue(self.fx.store.ready())
                self.assertTrue(self.fx.store.status()['ready'])
                self.assertLess(time.monotonic() - before, 3)
                self.assertFalse(release.is_set())
        finally:
            release.set(); worker.join(3)
        self.reconnect()
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)

    def test_human_ai_write_queues_on_busy_lock_while_account_requests_continue(self):
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 200)
        waiting = threading.Event()
        original = self.fx.store.connect
        def observe():
            waiting.set()
            return original()
        with patch.object(self.fx.store, 'connect', observe), patch.object(llm, 'enabled', return_value=False), \
                patch.object(llm, 'generate_human_ai') as generate, concurrent.futures.ThreadPoolExecutor(1) as pool:
            with self.fx.store.lock:
                future = pool.submit(self.client.call, 'POST', '/api/human-ai',
                                     {'content': '合成小说测试文字。' * 30}, self.access)
                self.assertTrue(waiting.wait(2))
                self.assertFalse(future.done())
                other = test_auth.Client(self.base)
                status, out = other.login('reader', 'reader-password')
                self.assertEqual(status, 200)
                self.assertTrue(out['storage_ready'])
                self.assertEqual(self.register(client=other)[0], 200)
            status, out = future.result(5)
            # After the normal write lock is released this reaches the blind
            # protocol validation, rather than being misclassified as a Drive outage.
            self.assertEqual(status, 400, out)
            self.assertIn('盲测协议', out['error'])
            generate.assert_not_called()

    def test_restore_pauses_business_snapshot_but_keeps_accounts_usable(self):
        backup = self.fx.remote.data
        entered, release = threading.Event(), threading.Event()
        original = self.fx.store.client.create
        def slow_backup(*args, **kwargs):
            entered.set()
            if not release.wait(15):
                raise TimeoutError('test failed to release backup')
            return original(*args, **kwargs)
        with patch.object(self.fx.store.client, 'create', slow_backup), concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.fx.store.restore, backup)
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.fx.store.read_available)
                self.assertFalse(self.fx.store.ready())
                status, result = self.client.login('reader', 'reader-password')
                self.assertEqual(status, 200)
                self.assertFalse(result['storage_ready'])
                self.assertFalse(self.client.call('GET', '/api/config')[1]['storage_ready'])
                self.assertEqual(self.client.call('GET', '/api/health')[0], 503)
                self.assertEqual(self.client.call('GET', '/api/results', headers=self.access)[0], 503)
                self.assertEqual(self.register()[0], 200)
            finally:
                release.set()
            future.result(3)
        self.assertTrue(self.fx.store.ready())
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)
        with db.read() as c:
            self.assertIsNotNone(c.execute("SELECT * FROM users WHERE username='newreader'").fetchone())

    def test_slow_drive_ack_cannot_undo_concurrent_password_change(self):
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 200)
        old_cookie = self.client.cookie.split('=', 1)[1]
        entered, release = threading.Event(), threading.Event()
        original = self.fx.store.client.save_primary
        def slow(data):
            entered.set()
            if not release.wait(15):
                raise TimeoutError('test failed to release upload')
            original(data)
        def write():
            with db.connect() as c:
                db.set_meta(c, 'synthetic_checkpoint', 'confirmed')
        with patch.object(self.fx.store.client, 'save_primary', slow), concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(write)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.client.call('POST', '/api/auth/password', {
                    'current': 'reader-password', 'password': 'changed-during-upload'})[0], 200)
                self.assertEqual(self.register()[0], 200)
                self.assertTrue(self.fx.store.ready())
            finally:
                release.set()
            future.result(3)
        self.assertIsNone(accounts.session(old_cookie))
        self.reconnect()
        self.assertIsNone(accounts.session(old_cookie))
        self.assertEqual(self.client.login('reader', 'changed-during-upload')[0], 200)
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)

    def test_disable_user_offline_revokes_session_and_api_key_and_checks_csrf(self):
        self.client.login('reader', 'reader-password')
        with accounts.connect() as c:
            reader = dict(c.execute("SELECT * FROM users WHERE username='reader'").fetchone())
        key = user_keys.regenerate(reader)['key']
        self.offline()
        admin = test_auth.Client(self.base)
        self.assertEqual(admin.login('admin', 'test-token')[0], 200)
        path = '/api/admin/users/' + str(reader['id'])
        self.assertEqual(admin.call('PUT', path, {'disabled': True}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(admin.manage_user(path, {'disabled': True})[0], 200)
        self.assertIsNone(self.client.call('GET', '/api/auth/me')[1]['user'])
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 401)
        with accounts.connect() as c:
            self.assertIsNone(user_keys.authenticate(c, key))
        self.reconnect()
        with db.connect() as c:
            self.assertIsNone(user_keys.authenticate(c, key))
            self.assertTrue(c.execute('SELECT disabled FROM users WHERE id=?', (reader['id'],)).fetchone()[0])
        self.assertEqual(admin.call('PUT', '/api/admin/users/1', {'disabled': True})[0], 400)

    def test_offline_password_reset_rate_limit_and_failed_mail_cleanup(self):
        self.offline()
        with patch.object(auth, 'send_mail', side_effect=auth.AuthError('synthetic delivery failed', 503)):
            self.assertEqual(self.client.call('POST', '/api/auth/forgot', {'email': 'reader@example.test'})[0], 200)
        with accounts.connect() as c:
            self.assertIsNone(c.execute('SELECT * FROM recovery_codes').fetchone())
        messages = []
        with patch.object(auth, 'send_mail', side_effect=lambda s, a, h, b: messages.append(b)):
            self.assertEqual(self.client.call('POST', '/api/auth/forgot', {'email': 'reader@example.test'})[0], 200)
        code = re.search(r'\d{6}', messages[0])[0]
        self.assertEqual(self.client.call('POST', '/api/auth/reset', {
            'email': 'reader@example.test', 'code': code, 'password': 'reset-offline-password'})[0], 200)
        self.assertEqual(self.client.login('reader', 'reset-offline-password')[0], 200)
        for _ in range(9):
            self.assertEqual(test_auth.Client(self.base).login('reader', 'wrong-password')[0], 401)
        self.assertEqual(test_auth.Client(self.base).login('reader', 'reset-offline-password')[0], 429)

    def test_host_schema_contains_no_business_content_and_drive_has_no_sessions(self):
        self.client.login('reader', 'reader-password')
        with db.connect() as c:
            c.execute("UPDATE participants SET nickname='reading activity' WHERE nickname='reader'")
            db.set_meta(c, 'synthetic_checkpoint', 'saved')
        with accounts.connect() as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(tables, {'meta', 'participants', 'users', 'sessions', 'email_codes', 'recovery_codes', 'auth_limits', 'integration_settings', 'account_audit'})
            self.assertIsNone(c.execute("SELECT * FROM participants WHERE nickname='reading activity'").fetchone())
        with db.connect() as c:
            for table in ('sessions', 'email_codes', 'recovery_codes', 'auth_limits'):
                self.assertEqual(c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)

    def test_missing_host_store_never_silently_imports_stale_passwords(self):
        accounts.path().unlink()
        with self.assertRaises(cloud.Unavailable):
            self.reconnect()
        with self.assertRaises(auth.AuthError):
            accounts.ready()
        self.assertFalse(self.fx.store.ready())

    def test_account_store_failure_preserves_token_rescue_without_reviving_old_passwords(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        self.assertEqual(self.client.call('POST', '/api/auth/password', {
            'current': 'test-token', 'password': 'new-admin-password'})[0], 200)
        self.offline()
        for corruption in ('missing', 'unreadable'):
            with self.subTest(corruption=corruption):
                if corruption == 'missing':
                    accounts.path().unlink()
                else:
                    accounts.path().write_bytes(b'not a SQLite database')
                client = test_auth.Client(self.base)
                self.assertEqual(client.call('GET', '/api/auth/me')[0], 503)
                self.assertEqual(client.login('admin', 'test-token')[0], 503)
                self.assertEqual(client.call('GET', '/settings')[0], 200)
                self.assertEqual(client.call('GET', '/api/admin/system', headers={'X-Admin-Token': 'test-token'})[0], 200)
                self.assertEqual(client.call('GET', '/api/admin/system', headers={'X-Admin-Token': 'wrong'})[0], 503)

    def test_projection_conflict_is_atomic_and_reports_unavailable(self):
        self.offline(); self.assertEqual(self.register()[0], 200)
        self.fx.store.error = ''
        with patch.object(accounts, 'upsert', side_effect=RuntimeError('synthetic projection failure')):
            with self.assertRaises(cloud.Unavailable):
                with db.connect():
                    pass
        self.assertFalse(self.fx.store.ready())
        self.assertFalse(self.fx.store.status()['ready'])
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)
        self.assertIsNone(self.fx.store.memory.execute("SELECT * FROM users WHERE username='newreader'").fetchone())

    def test_update_rejects_code_without_account_store_support(self):
        with self.assertRaisesRegex(ValueError, '独立账户库'):
            updater.require_compatible(self.fx.root)

    def test_local_commit_failure_never_returns_success(self):
        self.offline()
        commit = accounts.Connection.commit
        def fail_new_account(c):
            if c.in_transaction and c.execute("SELECT 1 FROM users WHERE username='newreader'").fetchone():
                raise OSError('synthetic disk unavailable')
            return commit(c)
        with patch.object(accounts.Connection, 'commit', fail_new_account):
            self.assertEqual(self.register()[0], 500)
        with accounts.connect() as c:
            self.assertIsNone(c.execute("SELECT * FROM users WHERE username='newreader'").fetchone())

    def test_ambiguous_drive_save_does_not_lose_offline_account(self):
        self.offline(); self.assertEqual(self.register()[0], 200)
        self.fx.remote.fail = False; self.fx.remote.ambiguous = True
        with self.assertRaises(cloud.Unavailable):
            self.fx.attach()
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)
        self.fx.remote.ambiguous = False; self.fx.attach()
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE username='newreader'").fetchone()[0], 1)

    def test_conflicting_remote_identity_stops_business_without_losing_host_accounts(self):
        self.offline(); self.assertEqual(self.register()[0], 200)
        candidate = cloud.Store.database(self.fx.remote.data)
        try:
            auth.create_user(candidate, 'newreader', 'elsewhere@example.test', 'elsewhere-password', verified=True)
            candidate.commit(); self.fx.remote.data = candidate.serialize()
        finally:
            candidate.close()
        self.fx.remote.fail = False
        with self.assertRaises(cloud.Unavailable):
            self.fx.attach()
        self.assertEqual(self.client.login('newreader', 'reader-password')[0], 200)
        self.assertEqual(self.client.login('newreader', 'elsewhere-password')[0], 401)


if __name__ == '__main__':
    unittest.main()
