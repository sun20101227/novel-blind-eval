"""Cross-module account, settings, navigation and Drive-outage contracts."""
import threading
import unittest
from collections import defaultdict
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import auth, cloud, config, db, integrations, server, accounts


class LocalAuthSettings(unittest.TestCase):
    def setUp(self):
        backend = patch.object(config, 'STORAGE_BACKEND', 'local')
        backend.start(); self.addCleanup(backend.stop)
        self.fx = test_auth.AccountTest()
        self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.admin = self.fx.client
        self.assertEqual(self.admin.login()[0], 200)
        self.reader = test_auth.Client(self.fx.base)

    def test_closed_invite_accepts_normal_registration_and_duplicate_usernames_stay_unique(self):
        status, result = self.admin.call('PUT', '/api/admin/settings', {
            'INVITE_REQUIRED': '0',
            'ACCESS_TOKEN': '',
            'EMAIL_VERIFICATION_REQUIRED': '0',
            'REVEAL_AFTER': '12',
            'LLM_TEMPERATURE': '0.7',
        })
        self.assertEqual(status, 200, result)
        status, result = self.reader.call('POST', '/api/auth/register', {
            'username': 'CaseUser', 'email': 'case@example.test', 'password': 'reader-password'})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.reader.call('POST', '/api/auth/register', {
            'username': 'caseuser', 'email': 'other@example.test', 'password': 'reader-password'})[0], 409)
        with db.connect() as c:
            row = c.execute("SELECT id,role FROM users WHERE username_key='caseuser'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['role'], 'reader')

    def test_reader_cannot_change_role_but_admin_can(self):
        self.admin.call('PUT', '/api/admin/settings', {
            'INVITE_REQUIRED': '0', 'ACCESS_TOKEN': '', 'EMAIL_VERIFICATION_REQUIRED': '0'})
        self.assertEqual(self.reader.call('POST', '/api/auth/register', {
            'username': 'role-reader', 'email': 'role@example.test', 'password': 'reader-password'})[0], 200)
        with db.connect() as c:
            uid = c.execute("SELECT id FROM users WHERE username='role-reader'").fetchone()['id']
        self.assertEqual(self.reader.login('role-reader', 'reader-password')[0], 200)
        path = f'/api/admin/users/{uid}'
        self.assertEqual(self.reader.call('PUT', path, {'role': 'admin'})[0], 403)
        self.assertEqual(self.admin.manage_user(path, {'role': 'admin'})[0], 200)

    def test_malformed_settings_are_rejected_without_false_format_errors_or_partial_writes(self):
        before = self.admin.call('GET', '/api/admin/settings')[1]
        status, result = self.admin.call('PUT', '/api/admin/settings', {'INVITE_REQUIRED': 'sometimes'})
        self.assertEqual(status, 400, result)
        status, result = self.admin.call('PUT', '/api/admin/settings', {'REVEAL_AFTER': {'seconds': 12}})
        self.assertEqual(status, 400, result)
        after = self.admin.call('GET', '/api/admin/settings')[1]
        self.assertEqual(after['INVITE_REQUIRED'], before['INVITE_REQUIRED'])
        self.assertEqual(after['REVEAL_AFTER'], before['REVEAL_AFTER'])


class DriveOutageNavigation(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest()
        self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        rates = patch.object(server, '_rate', defaultdict(list))
        rates.start(); self.addCleanup(rates.stop)
        with db.connect() as c:
            integrations.save(c, {'INVITE_REQUIRED': '0', 'ACCESS_TOKEN': '',
                                  'EMAIL_VERIFICATION_REQUIRED': '0'})
            auth.create_user(c, 'nav-reader', 'nav@example.test', 'reader-password', verified=True)
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.client = test_auth.Client(self.base)

    def test_drive_outage_keeps_cookie_across_pages_and_allows_public_registration(self):
        self.fx.store.error = 'synthetic Drive outage'
        self.fx.remote.fail = True
        status, result = self.client.login('nav-reader', 'reader-password')
        self.assertEqual(status, 200, result)
        self.assertFalse(result['storage_ready'])
        expected_id = result['user']['id']
        for path in ('/settings', '/account', '/login'):
            self.assertEqual(self.client.call('GET', path)[0], 200, path)
            status, session = self.client.call('GET', '/api/auth/me')
            self.assertEqual(status, 200, session)
            self.assertEqual(session['user']['id'], expected_id)
        status, result = self.client.call('POST', '/api/auth/register', {
            'username': 'offline-reader', 'email': 'offline@example.test', 'password': 'reader-password'})
        self.assertEqual(status, 200, result)
        self.assertFalse(self.fx.remote.data is None)
        self.assertFalse(config.DB_PATH.exists())


if __name__ == '__main__':
    unittest.main()
