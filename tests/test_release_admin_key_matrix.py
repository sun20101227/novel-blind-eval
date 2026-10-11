"""Independent administrator-key matrix: real HTTP gates, no external effects."""
import base64
import http.client
import json
import unittest
from unittest.mock import patch

import test_auth_integration_regression as fixture
import test_auth
import test_cloud
import test_release_audit_regressions as audit
from novel_blind_eval import (
    accounts, admin_keys, auth, automation, cloud, config, db, downloads, drive,
    evolution_runtime, evolution_worker, generation_control, human_ai_tasks,
    long_context_arena, model_governance, model_transport, models,
    recovery_jobs, server, updater, user_keys,
)


KEY_ROOT = '/api/admin/system/admin-api-key'
READ_PATHS = (
    '/api/admin/jobs', '/api/admin/generation-schedules',
    '/api/admin/long-context', '/api/admin/long-context/tasks',
    '/api/admin/long-context/reviews', '/api/admin/human-ai/inventory',
    '/api/admin/human-ai/plans', '/api/admin/automation/settings',
    '/api/admin/evolution/plans', '/api/admin/model-governance',
    '/api/admin/recovery', '/api/admin/accounts', '/api/admin/settings',
    '/api/admin/model-groups', '/api/admin/system',
    '/api/admin/system/books', '/api/admin/system/downloads', KEY_ROOT,
)


class AdminKeyMatrix(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(model_transport, 'open_request', side_effect=AssertionError('real model forbidden')))
        self.fx = fixture.AuthIntegrationRegression()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        code, result = self.fx.primary.call('POST', KEY_ROOT + '/regenerate', {})
        self.assertEqual(code, 200, result)
        self.key = result['key']

    def request(self, method, path, body=None, *, headers=None):
        connection = http.client.HTTPConnection(self.fx.http.server_address[0], self.fx.http.server_port, timeout=5)
        payload = json.dumps(body).encode() if body is not None else b''
        try:
            connection.putrequest(method, path)
            connection.putheader('Content-Type', 'application/json')
            connection.putheader('Content-Length', str(len(payload)))
            # A fresh HTTP connection has neither cookies nor CSRF. A list keeps
            # duplicate headers intact for credential-confusion checks.
            for name, value in ([('X-API-Key', self.key)] if headers is None else headers):
                connection.putheader(name, value)
            connection.endheaders(payload)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def expect(self, method, path, body=None, code=200, **kwargs):
        status, result = self.request(method, path, body, **kwargs)
        self.assertEqual(status, code, (method, path, result))
        return result

    def test_key_reads_every_task_and_settings_family_without_cookie(self):
        for path in READ_PATHS:
            with self.subTest(path=path):
                self.expect('GET', path)

    def test_invalid_duplicate_revoked_and_personal_keys_never_fall_back_to_cookie(self):
        stale = self.key
        self.key = self.expect('POST', KEY_ROOT + '/regenerate', {})['key']
        # Even a primary administrator's personal upload key has no admin scope.
        personal = user_keys.regenerate(self.fx.users['admin'])['key']
        for path in READ_PATHS:
            for name, values in (
                    ('invalid', ['nbe_admin_invalid']), ('duplicate', [self.key, self.key]),
                    ('revoked', [stale]), ('personal', [personal])):
                with self.subTest(path=path, credential=name):
                    headers = [('Cookie', self.fx.primary.cookie), ('X-CSRF-Token', self.fx.primary.csrf)]
                    headers.extend(('X-API-Key', value) for value in values)
                    status, _ = self.request('GET', path, headers=headers)
                    self.assertIn(status, (401, 403))

    def test_only_primary_session_or_existing_admin_key_can_rotate_or_revoke(self):
        for action, method in (('/regenerate', 'POST'), ('', 'DELETE')):
            for name, headers in (
                    ('secondary', [('Cookie', self.fx.operator.cookie), ('X-CSRF-Token', self.fx.operator.csrf)]),
                    ('legacy', [('X-Admin-Token', config.ADMIN_TOKEN)])):
                with self.subTest(action=action, credential=name):
                    self.expect(method, KEY_ROOT + action, {} if method == 'POST' else None, code=403, headers=headers)
                    self.assertTrue(admin_keys.authorized(self.key))

    def test_rejected_keys_cannot_use_cookie_to_reach_task_or_settings_writes(self):
        stale = self.key
        self.key = self.expect('POST', KEY_ROOT + '/regenerate', {})['key']
        personal = user_keys.regenerate(self.fx.users['admin'])['key']
        paths = (
            ('POST', '/api/admin/jobs/42/resume', {'confirm_retry': True}),
            ('POST', '/api/admin/long-context/runs/42/retry', {'acknowledge_uncertain': True}),
            ('POST', '/api/admin/human-ai/tasks/audit/retry', {'acknowledge_uncertain': True}),
            ('POST', '/api/admin/automation/texts/audit/retry', {'confirm_retry': True}),
            ('POST', '/api/admin/evolution/runs/42/retry', {'confirm_retry': True}),
            ('POST', '/api/admin/recovery', {'job_ids': [42], 'confirm_retry': True}),
            ('PUT', '/api/admin/model-governance', {'daily_calls': 17}),
            ('PUT', '/api/admin/settings', {'INVITE_REQUIRED': '0'}),
            ('PUT', '/api/admin/accounts/' + str(self.fx.users['Reader']['id']),
             {'action': 'disabled', 'value': True, 'confirm': True, 'revision': 1}),
            ('POST', '/api/admin/system/reconnect', {}),
            ('POST', '/api/admin/system/downloads/check', {}),
            ('POST', '/api/admin/system/update/install', {'confirm': '更新', 'sha': 'a' * 40}),
        )
        for owner, name in ((generation_control, 'retry'), (long_context_arena, 'retry'),
                            (human_ai_tasks, 'control'), (automation, 'action'),
                            (evolution_runtime, 'retry'), (recovery_jobs, 'start'),
                            (cloud.store, 'attach'), (downloads, 'health'), (updater, 'install')):
            self.enterContext(patch.object(owner, name, side_effect=AssertionError('Rejected credential reached action')))
        for method, path, body in paths:
            for name, values in (('invalid', ['nbe_admin_invalid']), ('duplicate', [self.key, self.key]),
                                 ('revoked', [stale]), ('personal', [personal])):
                with self.subTest(path=path, credential=name):
                    headers = [('Cookie', self.fx.primary.cookie), ('X-CSRF-Token', self.fx.primary.csrf)]
                    headers.extend(('X-API-Key', value) for value in values)
                    status, _ = self.request(method, path, body, headers=headers)
                    self.assertIn(status, (401, 403))

    def test_legacy_token_and_personal_key_do_not_gain_primary_authority(self):
        personal = user_keys.regenerate(self.fx.users['admin'])['key']
        for headers in ([('X-Admin-Token', config.ADMIN_TOKEN)], [('X-API-Key', personal)]):
            for method, path, body in (
                    ('PUT', '/api/admin/model-governance', {'daily_calls': 17}),
                    ('POST', '/api/admin/human-ai/tasks/audit/retry', {'acknowledge_uncertain': True}),
                    ('POST', '/api/admin/evolution/runs/42/retry', {'confirm_retry': True})):
                with self.subTest(path=path, credential=headers[0][0]):
                    self.expect(method, path, body, code=403, headers=headers)

    def test_rotation_revoke_and_secret_storage(self):
        self.assertNotIn('key', self.expect('GET', KEY_ROOT))
        previous = self.key
        self.key = self.expect('POST', KEY_ROOT + '/regenerate', {})['key']
        self.assertFalse(admin_keys.authorized(previous))
        self.assertTrue(admin_keys.authorized(self.key))
        self.assertNotIn(self.key, admin_keys._path().read_text(encoding='utf-8'))
        self.assertNotIn(self.key.encode(), self.fx.fx.remote.data)
        self.expect('DELETE', KEY_ROOT)
        self.assertFalse(admin_keys.authorized(self.key))
        self.expect('GET', '/api/admin/model-governance', code=401,
                    headers=[('X-API-Key', self.key), ('Cookie', self.fx.primary.cookie)])

    def test_settings_account_revision_and_budget_writes_keep_business_guards(self):
        self.expect('PUT', '/api/admin/settings', {'INVITE_REQUIRED': '1', 'ACCESS_TOKEN': 'audit-only-invite'})
        self.expect('PUT', '/api/admin/model-governance', {'daily_calls': 17})
        self.assertEqual(self.expect('GET', '/api/admin/model-governance')['limits']['daily_calls'], 17)
        with patch.object(models, 'start_discovery'):
            group = self.expect('POST', '/api/admin/model-groups', {'name': 'audit-only', 'api_key': 'synthetic'})
        self.assertTrue(group['id'])
        path = '/api/admin/accounts/' + str(self.fx.users['Reader']['id'])
        revision = self.expect('GET', path)['user']['revision']
        body = dict(action='disabled', value=True, revision=revision)
        self.expect('PUT', path, body, code=400)
        self.expect('PUT', path, {**body, 'confirm': True})
        self.expect('PUT', path, {**body, 'confirm': True}, code=409)
        self.assertTrue(self.expect('GET', path)['user']['disabled'])
        self.expect('PUT', '/api/admin/model-governance', {'daily_calls': 18}, code=403,
                    headers=[('X-API-Key', self.key), ('Origin', 'https://foreign.invalid')])
        self.assertEqual(self.expect('GET', '/api/admin/model-governance')['limits']['daily_calls'], 17)

    def test_key_revoked_after_account_body_read_cannot_commit(self):
        path = '/api/admin/accounts/' + str(self.fx.users['Reader']['id'])
        revision = self.expect('GET', path)['user']['revision']
        original = server.Handler.read_body
        def revoke(handler, route):
            original(handler, route)
            if route == path:
                admin_keys.revoke()
        with patch.object(server.Handler, 'read_body', revoke):
            self.expect('PUT', path, dict(action='disabled', value=True, revision=revision, confirm=True), code=401)
        with accounts.connect() as c:
            self.assertFalse(c.execute('SELECT disabled FROM users WHERE id=?', (self.fx.users['Reader']['id'],)).fetchone()[0])

    def test_key_rotated_during_password_hash_cannot_reset_account(self):
        uid = self.fx.users['Reader']['id']
        path = '/api/admin/accounts/' + str(uid)
        revision = self.expect('GET', path)['user']['revision']
        with accounts.connect() as c:
            before = tuple(c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone())
        original = auth.password_hash
        def rotate(password):
            result = original(password)
            admin_keys.regenerate()
            return result
        with patch.object(auth, 'password_hash', side_effect=rotate) as hashed:
            status, body = self.request('PUT', path,
                dict(action='reset_password', delivery='manual', revision=revision, confirm=True))
        hashed.assert_called_once()
        self.assertEqual(status, 401, body)
        with accounts.connect() as c:
            self.assertEqual(tuple(c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()), before)

    def test_key_can_reach_task_actions_and_confirm_only_target_unknown(self):
        # Real routing, auth, body validation and actor checks; replace the final
        # action where it would start a worker or invoke a third party.
        cases = (
            ('/api/admin/jobs/42/resume', {'confirm_retry': True}, generation_control, 'retry', 43),
            ('/api/admin/human-ai/tasks/audit-task/retry', {'acknowledge_uncertain': True}, human_ai_tasks, 'control', {'status': 'queued'}),
            ('/api/admin/automation/texts/audit-input/retry', {'confirm_retry': True}, automation, 'action', None),
            ('/api/admin/evolution/runs/42/retry', {'confirm_retry': True}, evolution_runtime, 'retry', {'id': 42}),
            ('/api/admin/recovery', {'confirm_retry': True, 'job_ids': [42], 'request_id': 'audit'}, recovery_jobs, 'start', {'id': 'audit'}),
        )
        with patch.object(evolution_worker._wake, 'set'):
            for path, body, owner, name, value in cases:
                with self.subTest(path=path), patch.object(owner, name, return_value=value) as action:
                    self.expect('POST', path, body)
                    action.assert_called_once()
        with db.write(), db.connect() as c:
            rid = long_context_arena.create(c, dict(source='合成信使送信。', task='继续', turns=1, output_tokens=100,
                strategy='tail', context_limit=1200, max_calls=4,
                model_snapshot={'model': 'synthetic', 'base_url': 'https://synthetic.invalid/v1'}))['id']
        mine, other = audit.unknown(rid), audit.unknown('other')
        used = audit.ledger()[1]
        with patch.object(long_context_arena, 'start', return_value={'id': rid}) as start:
            self.expect('POST', f'/api/admin/long-context/runs/{rid}/retry', {'acknowledge_uncertain': True})
            start.assert_called_once_with(rid)
        with db.read() as c:
            rows = dict(c.execute('SELECT id,status FROM site_model_calls'))
        self.assertEqual(rows[mine], 'acknowledged')
        self.assertEqual(rows[other], 'uncertain')
        self.assertEqual(audit.ledger()[1], used)
        # Internal business confirmation remains mandatory with highest authority.
        with patch.object(generation_control, 'retry') as retry:
            self.expect('POST', '/api/admin/jobs/42/resume', {}, code=400)
            retry.assert_not_called()

    def test_drive_download_update_actions_are_offline_and_require_confirmation(self):
        with patch.object(cloud.store, 'restore') as restore:
            body = {'data': base64.b64encode(b'synthetic database').decode()}
            self.expect('POST', '/api/admin/system/restore', body, code=400)
            restore.assert_not_called()
            self.expect('POST', '/api/admin/system/restore', {**body, 'confirm': '恢复'})
            restore.assert_called_once_with(b'synthetic database')
        for action, word, target, result in (
                ('install', '更新', 'install', {'queued': True}),
                ('rollback', '回滚', 'rollback', {'queued': True})):
            with self.subTest(action=action), patch.object(updater, target, return_value=result) as operation:
                self.expect('POST', '/api/admin/system/update/' + action, {}, code=400)
                operation.assert_not_called()
                self.expect('POST', '/api/admin/system/update/' + action, {'confirm': word, 'sha': 'a' * 40})
                operation.assert_called_once()
        with patch.object(downloads, 'health', return_value={'ready': True}) as check:
            self.expect('POST', '/api/admin/system/downloads/check', {})
            check.assert_called_once()
        self.expect('POST', '/api/admin/system/downloads/pause', {})
        self.expect('POST', '/api/admin/system/downloads/resume', {})

    def test_host_management_and_key_lifecycle_remain_reachable_during_drive_outage(self):
        self.fx.offline()
        with patch.object(db, 'connect', side_effect=AssertionError('host management touched business DB')):
            self.expect('GET', KEY_ROOT)
            self.expect('GET', '/api/admin/accounts')
            status = self.expect('GET', '/api/admin/system')
            self.assertFalse(status['storage']['ready'])
            self.expect('GET', '/api/admin/runtime-logs')
            self.expect('PUT', '/api/admin/system/credentials', {'github_token': 'synthetic-only'})
            with patch.object(cloud.store, 'attach') as reconnect:
                self.expect('POST', '/api/admin/system/reconnect', {})
                reconnect.assert_called_once()
            self.expect('POST', '/api/admin/system/recovery/cancel', {})
            self.key = self.expect('POST', KEY_ROOT + '/regenerate', {})['key']
            self.expect('DELETE', KEY_ROOT)


class InitialKeyBootstrap(unittest.TestCase):
    def test_legacy_install_token_connects_drive_then_primary_session_mints_first_key(self):
        fx = test_cloud.CloudTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()  # Deliberately no attach and no identity initialization yet.
        self.enterContext(patch.object(model_transport, 'open_request', side_effect=AssertionError('real model forbidden')))
        base = audit.local_http(self)
        client = test_auth.Client(base)
        legacy = {'X-Admin-Token': config.ADMIN_TOKEN}
        self.assertEqual(client.call('POST', KEY_ROOT + '/regenerate', {}, legacy)[0], 403)
        with patch.object(drive, 'Client', return_value=test_cloud.FakeDrive(fx.remote)):
            code, body = client.call('POST', '/api/admin/system/reconnect', {}, legacy)
        self.assertEqual(code, 200, body)
        self.assertTrue(fx.store.ready())
        self.assertEqual(client.login('admin', config.ADMIN_TOKEN)[0], 200)
        code, made = client.call('POST', KEY_ROOT + '/regenerate', {})
        self.assertEqual(code, 200, made)
        client.cookie = client.csrf = ''
        self.assertEqual(client.call('GET', '/api/admin/model-governance', headers={'X-API-Key': made['key']})[0], 200)


if __name__ == '__main__':
    unittest.main(verbosity=2)
