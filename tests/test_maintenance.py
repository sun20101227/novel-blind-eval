import threading
import unittest
import base64
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import cloud, drive, maintenance, server


class MaintenanceAccess(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest(); self.fx.setUp(); self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.client = test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')

    def test_admin_account_enters_maintenance_when_drive_is_down(self):
        self.fx.store.error = 'Google Drive 暂时不可用'
        code, login = self.client.login('admin', 'test-token')
        self.assertEqual(code, 200)
        self.assertFalse(login['storage_ready'])
        self.assertEqual(self.client.call('GET', '/settings')[0], 200)
        status, result = self.client.call('GET', '/api/admin/system')
        self.assertEqual(status, 200)
        self.assertFalse(result['storage']['ready'])
        with patch.object(drive, 'Client', return_value=test_cloud.FakeDrive(self.fx.remote)):
            self.assertEqual(self.client.call('POST', '/api/admin/system/reconnect', {})[0], 200)
        self.assertTrue(self.fx.store.status()['ready'])
        # Full account sessions retain their identity when the business store recovers.
        self.assertEqual(self.client.call('POST', '/api/admin/system/books', {
            'name': 'book.txt', 'data': base64.b64encode(b'book').decode()})[0], 200)
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)

    def test_legacy_maintenance_cookie_still_has_recovery_only_scope(self):
        out, raw = maintenance.login({'username': 'admin', 'password': 'test-token'}, 'legacy-recovery')
        self.client.cookie = 'novel-blind-eval_session=' + raw
        self.client.csrf = out['csrf']
        self.assertTrue(self.client.call('GET', '/api/auth/me')[1]['user']['maintenance'])
        self.assertEqual(self.client.call('GET', '/api/admin/system')[0], 200)
        self.assertEqual(self.client.call('POST', '/api/admin/system/books', {
            'name': 'book.txt', 'data': base64.b64encode(b'book').decode()})[0], 403)

    def test_wrong_password_is_rejected_during_outage(self):
        self.fx.store.error = 'Google Drive 暂时不可用'
        self.assertEqual(self.client.login('admin', 'wrong-password')[0], 401)

    def test_recovery_login_can_upload_backup_while_drive_store_is_unavailable(self):
        backup = self.fx.remote.data
        self.fx.store.error = 'Google Drive 暂时不可用'
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        code, result = self.client.call('POST', '/api/admin/system/restore', {
            'confirm': '恢复', 'data': base64.b64encode(backup).decode()})
        self.assertEqual(code, 200, result)
        self.assertTrue(self.fx.store.ready())

    def test_password_change_refreshes_recovery_verifier(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        self.assertEqual(self.client.call('POST', '/api/auth/password', {'current':'test-token','password':'new-maintenance-password'})[0], 200)
        self.fx.store.error = '保存未确认'
        new_client = test_auth.Client(self.client.base)
        self.assertEqual(new_client.login('admin', 'new-maintenance-password')[0], 200)
        old_client = test_auth.Client(self.client.base)
        self.assertEqual(old_client.login('admin', 'test-token')[0], 401)


if __name__ == '__main__':
    unittest.main()
