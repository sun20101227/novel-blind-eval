"""Independent additive audit against ACCEPTANCE_SOURCE; no candidate edits."""
import os
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from unittest.mock import patch
import unittest

source = Path(os.environ['ACCEPTANCE_SOURCE']).resolve()
sys.path[:0] = [str(source), str(source / 'tests')]
import test_google_outage_acceptance as fixture
from novel_blind_eval import accounts, auth, config


class AccountOutageAudit(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.GoogleOutageAcceptance()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.client = self.fx.client
        self.login = self.fx.signed_in

    def test_users_documents_preserve_login_and_role_gates_during_google_faults(self):
        for fault in fixture.FAULTS:
            self.fx.outage(fault)
            for path in ('/users', '/static/user-management.html'):
                for name, password in (('admin', 'test-token'), ('outage-operator', 'operator-password')):
                    with self.subTest(fault=fault, path=path, role=name):
                        self.fx.assert_shell(self.login(name, password).call('GET', path))
                with self.subTest(fault=fault, path=path, role='reader'):
                    self.assertEqual(self.login('outage-reader', 'reader-password').call('GET', path)['status'], 403)
                with self.subTest(fault=fault, path=path, role='anonymous'):
                    response = self.client().call('GET', path)
                    self.assertEqual(response['status'], 302, response)
                    self.assertTrue(response['location'].startswith('/login?next='), response)

    def test_users_identity_busy_returns_recovery_html_while_api_remains_503(self):
        actor = self.login()
        cookie = actor.cookie
        self.fx.outage('network')
        with ThreadPoolExecutor(3) as pool:
            with accounts._lock:
                futures = {path: pool.submit(actor.call, 'GET', path) for path in
                           ('/users', '/static/user-management.html', '/api/admin/accounts')}
                done, pending = wait(futures.values(), timeout=3)
            self.assertFalse(pending, 'Account access must be bounded while the lock remains held')
            for path, future in futures.items():
                with self.subTest(path=path):
                    response = future.result()
                    self.assertEqual(response['status'], 503, response)
                    if path.startswith('/api/'):
                        self.assertIn('application/json', response['content_type'])
                    else:
                        self.assertIn('text/html', response['content_type'], response)
                        self.assertIn('/settings', response['body'])
            self.assertEqual(actor.cookie, cookie)
            self.assertEqual(actor.call('GET', '/api/auth/me')['json']['user']['username'], 'admin')
            self.fx.assert_shell(actor.call('GET', '/users'))

    def test_public_reset_shell_is_independent_of_identity_and_google(self):
        self.fx.outage('invalid_grant')
        missing = self.fx.fx.root / 'secrets' / 'missing-reset-identity.sqlite3'
        with patch.object(accounts, 'path', return_value=missing):
            for path in ('/reset-password', '/static/account-reset.html'):
                with self.subTest(path=path):
                    response = self.client().call('GET', path)
                    self.assertEqual(response['status'], 200, response)
                    self.assertIn('text/html', response['content_type'])
                    self.assertIn('resetAccountForm', response['body'])
                    self.assertIn('no-referrer', response['body'])
                    self.assertNotIn('/static/app.js', response['body'])
            response = self.client().call('POST', '/api/auth/admin-reset', {'token': 'x' * 43, 'password': 'new-synthetic-password'})
            self.assertEqual(response['status'], 503)
        self.assertFalse(missing.exists())

    def test_new_and_legacy_account_api_require_live_primary_and_confirmed_revision(self):
        self.fx.outage('invalid_grant')
        primary = self.login()
        operator = self.login('outage-operator', 'operator-password')
        reader = self.login('outage-reader', 'reader-password')
        for prefix in ('/api/admin/accounts/', '/api/admin/users/'):
            path = prefix + str(self.fx.uid)
            detail = primary.call('GET', path)
            self.assertEqual(detail['status'], 200, detail)
            revision = detail['json']['user']['revision']
            body = dict(action='role', value='admin', revision=revision, confirm=True)
            for actor, headers in ((operator, {}), (reader, {}), (self.client(), {}),
                                   (primary, {'X-CSRF-Token': ''}), (primary, {'X-Admin-Token': 'test-token'}),
                                   (primary, {'X-API-Key': 'invalid'})):
                with self.subTest(alias=prefix, actor=actor is primary, headers=tuple(headers)):
                    self.assertIn(actor.call('PUT', path, body, headers)['status'], (401, 403))
            self.assertEqual(primary.call('PUT', path, {'role': 'admin'})['status'], 400)
            self.assertEqual(primary.call('PUT', path, {**body, 'confirm': False})['status'], 400)
            self.assertEqual(primary.call('PUT', path, {**body, 'revision': 'stale'})['status'], 409)
        self.assertEqual(primary.call('PUT', '/api/admin/accounts/' + str(self.fx.uid), body)['status'], 200)
        self.assertIsNone(reader.call('GET', '/api/auth/me')['json']['user'])
        with accounts.connect() as c:
            self.assertEqual(c.execute('SELECT role FROM users WHERE id=?', (self.fx.uid,)).fetchone()[0], 'admin')
        self.assertFalse(self.fx.fx.store.ready())

    def test_reset_works_once_during_drive_outage_without_granting_business_access(self):
        self.fx.outage('network')
        primary = self.login()
        old_reader = self.login('outage-reader', 'reader-password')
        path = '/api/admin/accounts/' + str(self.fx.uid)
        detail = primary.call('GET', path)['json']['user']
        before = self.fx.fx.remote.data
        response = primary.call('PUT', path, dict(action='reset_password', revision=detail['revision'], confirm=True, delivery='manual'))
        self.assertEqual(response['status'], 200, response)
        raw = response['json']['reset_url'].split('#token=', 1)[1]
        self.assertEqual(len(raw), 43)
        self.assertIsNone(old_reader.call('GET', '/api/auth/me')['json']['user'])
        self.assertEqual(self.client().login('outage-reader', 'reader-password')['status'], 401)
        fresh = self.client()
        body = dict(token=raw, password='new-synthetic-password')
        self.assertEqual(fresh.call('POST', '/api/auth/admin-reset', body)['status'], 200)
        self.assertEqual(fresh.cookie, '', 'Reset does not automatically establish a session')
        self.assertIn(fresh.call('POST', '/api/auth/admin-reset', body)['status'], (400, 409))
        self.assertEqual(fresh.login('outage-reader', 'new-synthetic-password')['status'], 200)
        self.assertEqual(fresh.call('GET', '/api/results')['status'], 503)
        self.assertEqual(fresh.call('GET', '/users')['status'], 403)
        self.assertEqual(self.fx.fx.remote.data, before)
        self.assertFalse(config.DB_PATH.exists())


if __name__ == '__main__':
    unittest.main()
