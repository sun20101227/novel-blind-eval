"""Document navigation must preserve the established account recovery boundary."""
import http.client
import unittest

import test_account_management_complete as fixtures


class PageChecks:
    def setUp(self):
        self.fx = self.fixture('runTest')
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def request(self, path, client=None, extra=None):
        connection = http.client.HTTPConnection(self.fx.base.removeprefix('http://'), timeout=4)
        try:
            connection.request('GET', path, headers={'Cookie': client.cookie if client else '', **(extra or {})})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    def test_documents_redirect_anonymous_and_deny_readers_and_explicit_credentials(self):
        for path in ('/users', '/static/user-management.html'):
            with self.subTest(path=path):
                status, headers, text = self.request(path + '?review=1')
                self.assertEqual(status, 302)
                self.assertIn('/login?next=', headers['Location'])
                self.assertIn('%3Freview%3D1', headers['Location'])
                for client in (self.fx.primary, self.fx.operator):
                    status, headers, text = self.request(path, client)
                    self.assertEqual(status, 200)
                    self.assertIn('text/html', headers['Content-Type'])
                    self.assertIn('directorySearch', text)
                for client, extra in ((self.fx.reader, {}), (self.fx.primary, {'X-Admin-Token': 'test-token'}),
                                      (self.fx.primary, {'X-API-Key': 'invalid'})):
                    status, headers, text = self.request(path, client, extra)
                    self.assertEqual(status, 403)
                    self.assertNotIn('directorySearch', text)

    def test_expired_revoked_and_must_change_sessions_cannot_load_management_shell(self):
        for state in ('expired', 'revoked', 'must_change'):
            client = self.fx.login('admin', 'test-token' if self.fx.cloud_mode else 'admin')
            with self.fx.identity() as c:
                if state == 'expired':
                    c.execute('UPDATE sessions SET expires=0 WHERE user_id=?', (self.fx.primary_id,))
                elif state == 'revoked':
                    c.execute('DELETE FROM sessions WHERE user_id=?', (self.fx.primary_id,))
                else:
                    c.execute('UPDATE users SET must_change_password=1 WHERE id=?', (self.fx.primary_id,))
            for path in ('/users', '/static/user-management.html'):
                with self.subTest(state=state, path=path):
                    status, headers, text = self.request(path, client, {'X-Page-Navigation': '1'})
                    self.assertEqual(status, 403 if state == 'must_change' else 302)
                    self.assertNotIn('directorySearch', text)
                    if state != 'must_change':
                        self.assertIn('/login?next=', headers['Location'])
            status, headers, text = self.request('/api/admin/accounts', client)
            self.assertEqual(status, 403 if state == 'must_change' else 401)
            self.assertIn('application/json', headers['Content-Type'])


class LocalAccountPages(PageChecks, unittest.TestCase):
    fixture = fixtures.LocalManagement


class DriveAccountPages(PageChecks, unittest.TestCase):
    fixture = fixtures.CloudManagement


if __name__ == '__main__':
    unittest.main()
