import threading
import unittest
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
        self.addCleanup(self.http.shutdown); self.addCleanup(self.http.server_close)
        self.client = test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')

    def test_admin_account_enters_maintenance_when_drive_is_down(self):
        self.fx.store.error = 'Google Drive 暂时不可用'
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        status, result = self.client.call('GET', '/api/admin/system')
        self.assertEqual(status, 200)
        self.assertFalse(result['storage']['ready'])
        with patch.object(drive, 'Client', return_value=test_cloud.FakeDrive(self.fx.remote)):
            self.assertEqual(self.client.call('POST', '/api/admin/system/reconnect', {})[0], 200)
        self.assertTrue(self.fx.store.status()['ready'])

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
