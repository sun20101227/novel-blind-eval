"""Real HTTP entry points with isolated identities and failing Google transport."""
import concurrent.futures
import http.client
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
from contextlib import contextmanager
from unittest.mock import patch

import test_auth
import test_cloud
import test_cloud_accounts
from novel_blind_eval import accounts, cloud, config, credentials, db, drive


class DrivePageAccess(unittest.TestCase):
    setUp = test_cloud_accounts.AccountsOutage.setUp

    def request(self, path, *, client=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=4)
        try:
            connection.request('GET', path, headers={
                'Cookie': (client or self.client).cookie, **(headers or {})})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    @contextmanager
    def locked(self, lock):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with lock:
                entered.set()
                release.wait(10)
        worker = threading.Thread(target=hold)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            yield
        finally:
            release.set()
            worker.join(3)

    def google_failure(self, store=None):
        credentials.save(dict(google_client_id='fake-client', google_client_secret='fake-secret',
                              google_refresh_token='fake-refresh'))
        with patch.object(drive.urllib.request, 'urlopen', side_effect=urllib.error.URLError('offline')):
            cloud.bootstrap()
        self.assertIn('无法连接 Google', (store or self.fx.store).error)

    def test_root_alias_and_spa_do_not_read_business_storage(self):
        self.google_failure()
        with patch.object(db, 'read', side_effect=AssertionError('HTML touched Drive')), \
                patch.object(db, 'connect', side_effect=AssertionError('HTML touched Drive')):
            for path in ('/', '/static/arena.html', '/read?batch_id=1'):
                status, headers, _ = self.request(path, headers={'X-Page-Navigation': '1'})
                self.assertEqual(status, 302)
                self.assertTrue(headers['Location'].startswith('/login?next='))
            self.assertEqual(self.client.login('reader', 'reader-password')[0], 200)
            for path in ('/', '/static/arena.html', '/read', '/results', '/uploads', '/account'):
                status, headers, _ = self.request(path, headers={'X-Page-Navigation': '1'})
                self.assertEqual(status, 200, path)
                self.assertIn('text/html', headers['Content-Type'])
            for path in ('/workspace', '/jobs', '/admin', '/static/admin.html', '/integrations'):
                self.assertEqual(self.request(path)[0], 403, path)
            self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
            for path in ('/workspace', '/jobs', '/admin', '/static/admin.html'):
                self.assertEqual(self.request(path)[0], 200, path)
            status, headers, _ = self.request('/operations', headers={'X-Page-Navigation': '1'})
            self.assertEqual(status, 200)
            self.assertEqual(headers['X-Page-Target'], '/settings#files')

    def test_cold_store_account_session_to_recovery_is_independent_of_google(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        cold = cloud.Store()
        with patch.object(cloud, 'store', cold):
            self.google_failure(cold)
            before = self.fx.remote.version
            self.assertEqual(self.request('/')[0], 200)
            self.assertEqual(self.request('/settings')[0], 200)
            self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['role'], 'admin')
            self.assertFalse(self.client.call('GET', '/api/config')[1]['storage_ready'])
            self.assertFalse(self.client.call('GET', '/api/admin/system')[1]['storage']['ready'])
            self.assertEqual(self.client.call('GET', '/api/results')[0], 503)
            self.assertEqual(self.client.call('POST', '/api/judge', {}, self.access)[0], 503)
            self.assertEqual(self.fx.remote.version, before)
            self.assertEqual(self.client.call('POST', '/api/admin/system/reconnect', {},
                                              {'X-CSRF-Token': ''})[0], 403)
            try:
                with patch.object(drive, 'Client', return_value=test_cloud.FakeDrive(self.fx.remote)):
                    self.assertEqual(self.client.call('POST', '/api/admin/system/reconnect', {})[0], 200)
                self.assertTrue(self.client.call('GET', '/api/admin/system')[1]['storage']['ready'])
            finally:
                if cold.read_memory:
                    cold.read_memory.close()
                if cold.memory:
                    cold.memory.close()

    def test_revoked_sessions_password_change_and_tokens_do_not_bypass_pages(self):
        self.assertEqual(self.client.login('reader', 'reader-password')[0], 200)
        self.fx.store.error = 'offline'
        with accounts.connect() as c:
            c.execute("UPDATE users SET must_change_password=1 WHERE username='reader'")
        self.assertEqual(self.request('/')[0], 403)
        self.assertEqual(self.request('/account')[0], 200)
        with accounts.connect() as c:
            c.execute('DELETE FROM sessions')
        self.assertEqual(self.request('/')[0], 302)
        self.assertEqual(self.request('/admin', headers={'X-Admin-Token': config.ADMIN_TOKEN})[0], 302)
        self.assertEqual(self.request('/admin', headers={'X-API-Key': 'not-a-page-cookie'})[0], 401)

    def test_identity_mutex_contention_returns_bounded_503_without_logout(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        cookie = self.client.cookie
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            with self.locked(accounts._lock):
                status, data = pool.submit(self.client.call, 'GET', '/api/auth/me').result(3)
                self.assertEqual(status, 503)
                self.assertIn('账户', data['error'])
        self.assertEqual(self.client.cookie, cookie)
        self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['role'], 'admin')

    def test_external_identity_writer_is_bounded_and_does_not_reset_identities(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        writer = sqlite3.connect(str(accounts.path()))
        try:
            writer.execute('BEGIN EXCLUSIVE')
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                try:
                    status, result = pool.submit(self.client.call, 'GET', '/api/auth/me').result(3)
                    self.assertEqual(status, 503)
                finally:
                    writer.rollback()
        finally:
            writer.close()
        self.assertEqual(self.client.call('GET', '/api/auth/me')[1]['user']['role'], 'admin')

    def test_business_read_lock_does_not_block_identity_config_or_recovery_status(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            with self.locked(self.fx.store.read_lock):
                for path in ('/account', '/api/auth/me', '/api/config', '/api/admin/system'):
                    status, result = pool.submit(self.client.call, 'GET', path).result(3)
                    self.assertEqual(status, 200, path)
        self.assertTrue(self.fx.store.ready())

    def test_real_cold_process_accepts_admin_while_google_transport_is_blocked(self):
        self.assertEqual(self.client.login('admin', 'test-token')[0], 200)
        credentials.save(dict(google_client_id='fake', google_client_secret='fake', google_refresh_token='fake'))
        marker = self.fx.root / 'google-blocked'
        program = '''import os,runpy,sys,time,urllib.error
from pathlib import Path
from novel_blind_eval import drive
def blocked(*args,**kwargs):
    Path(os.environ['TEST_GOOGLE_MARKER']).touch()
    time.sleep(30)
    raise urllib.error.URLError('synthetic Google outage')
drive.urllib.request.urlopen = blocked
sys.argv = ['run.py', '--host', '127.0.0.1', '--port', os.environ['TEST_PORT']]
runpy.run_path('run.py', run_name='__main__')
'''
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        env = {**os.environ, 'STORAGE_BACKEND': 'drive', 'ADMIN_TOKEN': 'test-token',
               'SECRETS_FILE': str(credentials.path()), 'TEST_GOOGLE_MARKER': str(marker),
               'TEST_PORT': str(port), 'PUBLIC_URL': f'http://127.0.0.1:{port}'}
        env.pop('NOVEL_BLIND_EVAL_RECOVER_BACKUP', None)
        process = subprocess.Popen([sys.executable, '-B', '-c', program], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 8
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(marker.exists(), 'bootstrap did not reach the synthetic Google transport')
            admin = test_auth.Client(f'http://127.0.0.1:{port}')
            admin.cookie, admin.csrf = self.client.cookie, self.client.csrf
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                self.assertEqual(pool.submit(admin.call, 'GET', '/api/auth/me').result(3)[1]['user']['role'], 'admin')
                self.assertEqual(pool.submit(admin.call, 'GET', '/').result(3)[0], 200)
                self.assertEqual(pool.submit(admin.call, 'GET', '/api/config').result(3)[0], 200)
                status = pool.submit(admin.call, 'GET', '/api/admin/system').result(3)[1]
                self.assertFalse(status['storage']['ready'])
                self.assertEqual(status['storage']['recovery']['state'], 'probing')
                self.assertEqual(pool.submit(admin.call, 'POST', '/api/admin/system/recovery/cancel', {}).result(3)[0], 200)
        finally:
            process.terminate()
            process.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
