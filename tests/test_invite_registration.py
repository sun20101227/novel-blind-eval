"""Invitation registration policy: legacy-safe, explicit, and fail closed."""
import unittest
from unittest.mock import patch

import test_auth
from novel_blind_eval import config, db, integrations


class InviteRegistrationTest(unittest.TestCase):
    def setUp(self):
        self.backend = patch.object(config, 'STORAGE_BACKEND', 'local')
        self.backend.start(); self.addCleanup(self.backend.stop)
        self.fx = test_auth.AccountTest()
        self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.admin = self.fx.client
        self.assertEqual(self.admin.login()[0], 200)
        self.reader = test_auth.Client(self.fx.base)

    def save(self, **body):
        code, result = self.admin.call('PUT', '/api/admin/settings', body)
        self.assertEqual(code, 200, result)

    def register(self, name='invite-reader', **extra):
        body = {'username': name, 'email': name + '@example.test', 'password': 'reader-password'}
        body.update(extra)
        return self.reader.call('POST', '/api/auth/register', body)

    def test_closed_invitation_allows_public_registration(self):
        self.save(INVITE_REQUIRED='0', ACCESS_TOKEN='')
        code, result = self.register()
        self.assertEqual(code, 200, result)

    def test_enabled_invitation_requires_header_or_body_code(self):
        self.save(INVITE_REQUIRED='1', ACCESS_TOKEN='invite-secret')
        self.assertEqual(self.register('missing')[0], 403)
        self.assertEqual(self.reader.call('POST', '/api/auth/register', {
            'username': 'header-reader', 'email': 'header@example.test', 'password': 'reader-password'},
            {'X-Access-Token': 'invite-secret'})[0], 200)
        self.assertEqual(self.register('body-reader', invitation_code='invite-secret')[0], 200)
        self.assertEqual(self.register('bad-body', invitation_code='wrong')[0], 403)

    def test_unknown_registration_fields_are_rejected(self):
        self.save(INVITE_REQUIRED='0', ACCESS_TOKEN='')
        self.assertEqual(self.register('unknown', invitation='legacy')[0], 400)
        self.assertEqual(self.register('unknown2', invitation_code='')[0], 200)

    def test_legacy_token_without_policy_keeps_invitation_gate(self):
        self.save(ACCESS_TOKEN='legacy-secret')
        with db.connect() as c:
            c.execute("DELETE FROM integration_settings WHERE key='INVITE_REQUIRED'")
            values = integrations.settings(c)
            self.assertEqual(values['INVITE_REQUIRED'], '1')
        self.assertEqual(self.register('legacy-missing')[0], 403)
        self.assertEqual(self.register('legacy-ok', invitation_code='legacy-secret')[0], 200)


if __name__ == '__main__':
    unittest.main()
