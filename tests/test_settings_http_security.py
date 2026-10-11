"""Real HTTP validation and authorization with isolated identity and fake Drive."""
import unittest
from unittest.mock import patch

import test_admin_account_security
from novel_blind_eval import generation_control, schedules


class SettingsHttpSecurity(unittest.TestCase):
    def setUp(self):
        self.fx = test_admin_account_security.CloudAccountSecurity()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.admin = self.fx.primary

    def test_site_and_evaluation_settings_round_trip_and_reject_invalid_types_atomically(self):
        path = '/api/admin/system/settings'
        patch_values = {'SITE_NAME': 'HTTP audit', 'ARENA_REVEAL': False, 'INVITE_REQUIRED': False,
                        'REVEAL_AFTER': '12', 'ARENA_MIN_SECONDS': 20, 'LLM_CONCURRENCY': 3,
                        'LLM_TEMPERATURE': '0.7'}
        self.assertEqual(self.admin.call('PUT', path, patch_values)[0], 200)
        before = self.admin.call('GET', '/api/admin/system')[1]['settings']
        for key, value in (('SITE_NAME', {'title': 'bad'}), ('SITE_NAME', None),
                           ('ARENA_REVEAL', 'false'), ('INVITE_REQUIRED', 0),
                           ('LLM_CONCURRENCY', 1.5), ('LLM_CONCURRENCY', True),
                           ('REVEAL_AFTER', []), ('LLM_TEMPERATURE', True)):
            with self.subTest(key=key, value=value):
                body = {'SITE_NAME': 'must not commit', key: value}
                code, result = self.admin.call('PUT', path, body)
                self.assertEqual(code, 400, result)
                self.assertEqual(self.admin.call('GET', '/api/admin/system')[1]['settings'], before)
        self.assertEqual(before['values']['REVEAL_AFTER'], 12)
        self.assertIs(before['values']['ARENA_REVEAL'], False)

    def test_management_requests_need_admin_scope_and_csrf_before_side_effects(self):
        requests = [('PUT', '/api/admin/system/settings', {'LLM_CONCURRENCY': 2}),
                    ('PUT', '/api/admin/generation-schedules/plan', {'enabled': False}),
                    ('POST', '/api/admin/jobs/1/resume', {'confirm_retry': True}),
                    ('POST', '/api/admin/jobs/1/cancel', {}),
                    ('POST', '/api/admin/generation-schedules/window/cancel', {}),
                    ('POST', '/api/admin/system/update/rollback', {}),
                    ('POST', '/api/admin/recovery', {'confirm': True})]
        with patch.object(generation_control, 'retry') as retry, patch.object(generation_control, 'cancel') as cancel, \
                patch.object(schedules, 'save') as save:
            for method, path, body in requests:
                self.assertEqual(self.fx.reader.call(method, path, body)[0], 403, path)
                self.assertEqual(self.admin.call(method, path, body, {'X-CSRF-Token': ''})[0], 403, path)
            retry.assert_not_called()
            cancel.assert_not_called()
            save.assert_not_called()
        for path in ('/api/admin/jobs', '/api/admin/generation-schedules', '/api/admin/runtime-logs', '/api/admin/system'):
            self.assertEqual(self.fx.reader.call('GET', path)[0], 403, path)
            self.assertEqual(self.admin.call('GET', path)[0], 200, path)
        with patch.object(generation_control, 'retry', return_value=17) as retry:
            self.assertEqual(self.fx.operator.call('POST', '/api/admin/jobs/1/resume', {'confirm_retry': True})[0], 403)
            retry.assert_not_called()
            self.assertEqual(self.admin.call('POST', '/api/admin/jobs/1/resume', {'confirm_retry': True})[0], 200)
            retry.assert_called_once_with(1)

    def test_schedule_budget_validation_happens_before_job_creation(self):
        for body in ({'samples': 6}, {'call_limit': 0}, {'call_limit': True},
                     {'utc_offset': 10000}, {'start': '25:00', 'end': '03:00'}):
            code, result = self.admin.call('POST', '/api/admin/generation-schedules', body)
            self.assertEqual(code, 400, result)
        self.assertEqual(self.admin.call('GET', '/api/admin/jobs')[1]['jobs'], [])
