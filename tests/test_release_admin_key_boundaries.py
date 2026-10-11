"""Independent coverage of the new key-only page and deferred-action boundaries."""
import http.client
import unittest
from urllib.parse import quote
from unittest.mock import patch

import test_release_admin_key_matrix as matrix
from novel_blind_eval import admin_keys, db, generation_control, models, server


class AdminKeyBoundaries(unittest.TestCase):
    setUp = matrix.AdminKeyMatrix.setUp
    request = matrix.AdminKeyMatrix.request
    expect = matrix.AdminKeyMatrix.expect

    def page(self, query, headers=None):
        connection = http.client.HTTPConnection(*self.fx.http.server_address, timeout=5)
        try:
            connection.putrequest('GET', '/api/admin/page?' + query)
            for key, value in ([('X-API-Key', self.key)] if headers is None else headers):
                connection.putheader(key, value)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode('utf-8')
        finally:
            connection.close()

    def test_page_whitelist_and_aliases_work_offline_without_cookie(self):
        self.fx.offline()
        with patch.object(db, 'connect', side_effect=AssertionError('page shell touched business DB')), \
                patch.object(db, 'read', side_effect=AssertionError('page shell touched business DB')):
            for path, target in (('/jobs', '/jobs'), ('/static/jobs.html', '/jobs'), ('/users', '/users'),
                                 ('/integrations', '/settings#mail'), ('/update', '/settings#updates'),
                                 ('/operations', '/settings#files')):
                with self.subTest(path=path):
                    code, headers, html = self.page('path=' + quote(path, safe=''))
                    self.assertEqual(code, 200, html[:100])
                    self.assertTrue(headers['Content-Type'].startswith('text/html'))
                    self.assertEqual(headers['Cache-Control'], 'no-store')
                    self.assertEqual(headers['X-App-Revision'], server.ASSET_REVISION)
                    self.assertEqual(headers['X-Page-Target'], target)
                    self.assertIn('name="app-revision"', html)
                    self.assertNotIn(self.key, html)
            for path in ('/account', '/static/app.js', '/static/../jobs.html', '/jobs?x=1', '//foreign.invalid/jobs'):
                with self.subTest(path=path):
                    self.assertEqual(self.page('path=' + quote(path, safe=''))[0], 404)
            self.assertEqual(self.page('path=/jobs&path=/settings')[0], 400)
            self.assertEqual(self.page('path=/jobs&file=server.py')[0], 400)
        admin_keys.revoke()
        code, _, _ = self.page('path=/jobs', [('X-API-Key', self.key), ('Cookie', self.fx.primary.cookie)])
        self.assertEqual(code, 401)

    def test_revocation_after_dispatch_blocks_deferred_action_and_frees_drive_claims(self):
        original = server.Handler.admin
        def revoke(handler, *args):
            result = original(handler, *args)
            admin_keys.revoke()
            return result
        for path, body, owner, name in (
                ('/api/admin/jobs/42/resume', {'confirm_retry': True}, generation_control, 'retry'),
                ('/api/admin/model-groups', {'name': 'audit-deferred', 'api_key': 'synthetic'}, models, 'save_group')):
            with self.subTest(path=path):
                self.key = admin_keys.regenerate()['key']
                before = self.fx.fx.store.active_tasks
                with patch.object(server.Handler, 'admin', revoke), patch.object(owner, name) as action:
                    self.expect('POST', path, body, code=401)
                action.assert_not_called()
                self.assertEqual(self.fx.fx.store.active_tasks, before)

    def test_restore_after_slow_backup_read_revalidates_rotated_key(self):
        def backup(*args):
            admin_keys.regenerate()
            return b'audit-only-backup'
        with patch.object(self.fx.fx.store.client, 'read_file', side_effect=backup), \
                patch.object(self.fx.fx.store, 'restore') as restore:
            self.expect('POST', '/api/admin/system/restore', {'file_id': 'audit', 'confirm': '恢复'}, code=401)
        restore.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
