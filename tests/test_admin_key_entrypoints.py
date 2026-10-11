"""Admin-key page shells and last-moment authorization, using loopback only."""
import http.client
import json
import unittest
from urllib.parse import quote, urlsplit
from unittest.mock import patch

import test_uncertain_confirmation_http as fixtures
from novel_blind_eval import accounts, admin_keys, config, db, evolution
from novel_blind_eval import generation_control, models, plot_logic, server


class AdminKeyEntrypoints(unittest.TestCase):
    cloud_mode = True
    setUp = fixtures.ConfirmationChecks.setUp
    login = fixtures.ConfirmationChecks.login

    def request(self, method, path, headers):
        conn = http.client.HTTPConnection(urlsplit(self.base).netloc, timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest(method, path)
        for key, value in headers:
            conn.putheader(key, value)
        conn.endheaders()
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode('utf-8')

    def test_admin_page_whitelist_aliases_and_revision_work_without_drive(self):
        pages = {path: name for path, name in server.PAGES.items() if name in server.ADMIN_PAGE_NAMES}
        pages['/users'] = 'user-management.html'
        self.fx.store.error = 'Synthetic Drive outage'
        with patch.object(db, 'read', side_effect=AssertionError('business read')), \
                patch.object(db, 'connect', side_effect=AssertionError('business write')):
            for path, name in pages.items():
                for requested in (path, '/static/' + name):
                    with self.subTest(path=requested):
                        code, headers, html = self.request('GET', '/api/admin/page?path=' + quote(requested, safe=''),
                            [('X-API-Key', self.key)])
                        self.assertEqual(code, 200, html)
                        self.assertTrue(headers['Content-Type'].startswith('text/html'))
                        self.assertEqual(headers['X-App-Revision'], server.ASSET_REVISION)
                        self.assertIn('name="app-revision"', html)
                        self.assertEqual(headers['Cache-Control'], 'no-store')
                        target = {'/integrations': '/settings#mail', '/operations': '/settings#files',
                                  '/update': '/settings#updates'}.get(path, path)
                        self.assertEqual(headers['X-Page-Target'], target)
                        self.assertNotIn(self.key, html)

    def test_admin_page_rejects_path_expansion_and_explicit_bad_credentials(self):
        root = '/api/admin/page?path='
        for path in ('/', '/account', '/uploads', '/login', '/static/app.js', '/static/../jobs.html',
                     '../server.py', 'https://example.test/jobs', '//example.test/jobs', '/jobs?x=1',
                     '/jobs#x', '/jobs;alias', '/jobs/', '/%6aobs'):
            with self.subTest(path=path):
                self.assertEqual(self.request('GET', root + quote(path, safe=''), [('X-API-Key', self.key)])[0], 404)
        for query in ('', '?path=', '?path=/jobs&path=/settings', '?path=/jobs&file=server.py'):
            self.assertEqual(self.request('GET', '/api/admin/page' + query, [('X-API-Key', self.key)])[0],
                404 if query == '?path=' else 400)
        self.assertEqual(self.request('POST', root + '/jobs', [('X-API-Key', self.key)])[0], 405)
        cookie = ('Cookie', self.primary.cookie)
        for headers in ([('X-API-Key', 'invalid'), cookie], [('X-API-Key', self.key), ('X-API-Key', self.key), cookie]):
            self.assertEqual(self.request('GET', root + '/jobs', headers)[0], 401)
        self.assertEqual(self.request('GET', root + '/jobs', [])[0], 401)
        self.assertEqual(self.request('GET', root + '/jobs', [('Cookie', self.reader.cookie)])[0], 403)
        self.assertEqual(self.request('GET', root + '/jobs', [cookie])[0], 200)
        # No expansion of the administrator key's URL namespace.
        for path in ('/jobs', '/static/jobs.html', '/api/auth/me'):
            self.assertEqual(self.request('GET', path, [('X-API-Key', self.key)])[0], 401)
        admin_keys.revoke()
        self.assertEqual(self.request('GET', root + '/jobs', [('X-API-Key', self.key), cookie])[0], 401)

    def test_revocation_before_deferred_execution_releases_nested_drive_claims(self):
        original = server.Handler.admin
        def revoke_after_dispatch(handler, *args):
            result = original(handler, *args)
            admin_keys.revoke()
            return result
        for path, body, module, name in (
                ('/api/admin/jobs/1/resume', {'confirm_retry': True}, generation_control, 'retry'),
                ('/api/admin/model-groups', {'name': 'synthetic'}, models, 'save_group')):
            with self.subTest(path=path):
                key = admin_keys.regenerate()['key']
                before = self.fx.store.active_tasks
                with patch.object(server.Handler, 'admin', revoke_after_dispatch), \
                        patch.object(module, name) as action:
                    code, result = self.anonymous.call('POST', path, body, {'X-API-Key': key})
                self.assertEqual(code, 401, result)
                action.assert_not_called()
                self.assertEqual(self.fx.store.active_tasks, before)

    def test_restore_rechecks_key_after_remote_backup_read(self):
        def backup(*args):
            admin_keys.regenerate()
            return b'synthetic backup'
        with patch.object(self.fx.store.client, 'read_file', side_effect=backup), \
                patch.object(self.fx.store, 'restore') as restore:
            code, result = self.anonymous.call('POST', '/api/admin/system/restore',
                {'confirm': '恢复', 'file_id': 'synthetic'}, {'X-API-Key': self.key})
        self.assertEqual(code, 401, result)
        restore.assert_not_called()

    def test_key_owns_audit_identity_and_can_create_admin_plot_generation(self):
        with patch.object(evolution, 'handle', side_effect=lambda c, method, parts, actor, body, deferred: actor):
            code, result = self.reader.call('GET', '/api/admin/evolution/candidates', headers={'X-API-Key': self.key})
        self.assertEqual(code, 200, result)
        self.assertEqual(result['username'], 'admin-api-key')
        with accounts.connect() as c:
            primary = c.execute("SELECT participant_id FROM users WHERE username='admin'").fetchone()[0]
        with patch.object(plot_logic, 'public_request', return_value={'id': 7}) as generate:
            code, result = self.anonymous.call('POST', '/api/admin/plot-logic/runs',
                {'request_key': 'synthetic', 'candidates': [{'key': 'test', 'name': 'synthetic'}]},
                {'X-API-Key': self.key})
        self.assertEqual(code, 200, result)
        self.assertEqual(generate.call_args.args[0], primary)
        self.assertNotIn(self.key, json.dumps(result))

    def test_key_manages_multiple_human_ai_plans_and_inventory_with_revisions(self):
        headers = {'X-API-Key': self.key}
        root = '/api/admin/human-ai/plans'
        plans = []
        for name in ('first', 'second'):
            code, result = self.anonymous.call('POST', root,
                {'name': name, 'request_key': name, 'enabled': False}, headers)
            self.assertEqual(code, 200, result)
            plans.append(result['plan'])
        self.assertNotEqual(plans[0]['id'], plans[1]['id'])
        target = root + '/' + plans[0]['id']
        body = {'revision': plans[0]['revision'], 'name': 'renamed'}
        code, result = self.anonymous.call('PUT', target, body, headers)
        self.assertEqual(code, 200, result)
        self.assertEqual(self.anonymous.call('PUT', target, body, headers)[0], 409)
        self.assertEqual(self.anonymous.call('DELETE', target,
            {'revision': result['plan']['revision']}, headers)[0], 200)
        code, inventory = self.anonymous.call('GET', '/api/admin/human-ai/inventory', headers=headers)
        self.assertEqual(code, 200, inventory)
        code, saved = self.anonymous.call('PUT', '/api/admin/human-ai/inventory',
            {'revision': inventory['plan']['revision'], 'daily_calls': 19}, headers)
        self.assertEqual(code, 200, saved)
        self.assertEqual(saved['plan']['daily_calls'], 19)
        self.chat.assert_not_called()
        self.wire.assert_not_called()


if __name__ == '__main__':
    unittest.main()
