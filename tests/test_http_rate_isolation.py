"""Isolation for fake sites, with the production HTTP/account limiters enabled."""
import threading
import time
import unittest
from collections import defaultdict
from contextlib import contextmanager
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import accounts, config, server


class HttpRateIsolation(unittest.TestCase):
    @contextmanager
    def site(self):
        fixture = test_cloud.CloudTest()
        fixture.setUp()
        http = None
        try:
            fixture.attach()
            http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            yield fixture, test_auth.Client(f'http://127.0.0.1:{http.server_port}')
        finally:
            if http:
                http.shutdown()
                http.server_close()
                thread.join(3)
            fixture.tearDown()

    def test_fake_site_does_not_inherit_or_erase_previous_site_quota(self):
        old = defaultdict(list, {'127.0.0.1': [time.time()] * 1000})
        with patch.object(server, '_rate', old):
            with self.site() as (_, client):
                self.assertIsNot(server._rate, old)
                self.assertEqual(client.call('GET', '/api/auth/me')[0], 200)
            self.assertIs(server._rate, old)
            self.assertEqual(len(old['127.0.0.1']), 1000)

    def test_real_http_limiter_returns_429_until_window_expires(self):
        with self.site() as (_, client), patch.object(config, 'RATE_LIMIT_PER_MIN', 3):
            for _ in range(3):
                self.assertEqual(client.call('GET', '/api/auth/me')[0], 200)
            self.assertEqual(client.call('GET', '/api/auth/me')[0], 429)
            server._rate['127.0.0.1'] = [stamp - 61 for stamp in server._rate['127.0.0.1']]
            self.assertEqual(client.call('GET', '/api/auth/me')[0], 200)

    def test_account_throttle_survives_outage_and_reconnect_then_expires(self):
        with self.site() as (fixture, client):
            for _ in range(10):
                self.assertEqual(client.login('admin', 'wrong-password')[0], 401)
            self.assertEqual(client.login('admin', 'test-token')[0], 429)
            fixture.store.error = 'synthetic outage'
            self.assertEqual(client.login('admin', 'test-token')[0], 429)
            fixture.attach()
            self.assertEqual(client.login('admin', 'test-token')[0], 429)
            with accounts.connect() as c:
                c.execute("UPDATE auth_limits SET stamp=stamp-901 WHERE key LIKE 'login-%'")
            self.assertEqual(client.login('admin', 'test-token')[0], 200)
