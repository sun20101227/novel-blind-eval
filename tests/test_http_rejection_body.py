"""Early HTTP rejections survive split writes without waiting on large bodies."""
import http.client
import io
import json
import threading
import time
import unittest
from collections import defaultdict
from contextlib import ExitStack
from email.message import Message
from unittest.mock import patch

from novel_blind_eval import config, server
from novel_blind_eval import account_management as management
from novel_blind_eval import account_management_http as management_http


class RejectionBody(unittest.TestCase):
    def setUp(self):
        self.finished = threading.Event()
        finished = self.finished

        class Handler(server.Handler):
            def finish(self):
                try:
                    super().finish()
                finally:
                    finished.set()

        self.site = server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.site.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        for context in (patch.object(server, '_rate', defaultdict(list)),
                        patch.object(config, 'RATE_LIMIT_PER_MIN', 1000)):
            context.start()
            self.addCleanup(context.stop)

    def close(self):
        self.site.shutdown()
        self.site.server_close()
        self.thread.join(2)

    def request_headers(self, path, length):
        connection = http.client.HTTPConnection(*self.site.server_address, timeout=2)
        self.addCleanup(connection.close)
        connection.putrequest('PUT', path)
        connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(length))
        connection.putheader('Connection', 'keep-alive')
        connection.putheader('X-API-Key', 'synthetic-duplicate')
        connection.putheader('X-API-Key', 'synthetic-duplicate')
        connection.endheaders()
        return connection

    def assert_early_rejection(self, path, status, error, *, delayed_body):
        body = b'{"role":"admin"}'
        with ExitStack() as stack:
            guards = [stack.enter_context(patch.object(owner, name,
                      side_effect=AssertionError(f'early rejection must not call {name}')))
                      for owner, name in ((server.Handler, 'body'),
                                          (server.Handler, 'read_body'),
                                          (server.Handler, 'admin'),
                                          (management, 'change'),
                                          (management_http, 'identity'))]
            for attempt in range(10 if delayed_body else 1):
                with self.subTest(path=path, attempt=attempt):
                    self.finished.clear()
                    started = time.monotonic()
                    connection = self.request_headers(path, len(body) if delayed_body else 1024 ** 3)
                    if delayed_body:
                        time.sleep(.01)  # Headers and body arrive in separate TCP writes.
                        connection.send(body)
                    response = connection.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertEqual(response.getheader('Connection'), 'close')
                    self.assertTrue(response.will_close)
                    self.assertEqual(json.loads(response.read())['error'], error)
                    self.assertTrue(self.finished.wait(1 if delayed_body else .75),
                                    'Slow body retained a request worker')
                    if not delayed_body:
                        self.assertLess(time.monotonic() - started, 1)
                    connection.close()
            for guard in guards:
                guard.assert_not_called()

    def test_delayed_body_keeps_duplicate_credentials_rejected(self):
        # A real business PUT retains the generic duplicate-key contract.
        self.assert_early_rejection('/api/admin/variants/2', 401, 'API 密钥头重复', delayed_body=True)

    def test_missing_large_body_does_not_hold_handler_or_delay_rejection(self):
        self.assert_early_rejection('/api/admin/variants/2', 401, 'API 密钥头重复', delayed_body=False)

    def test_delayed_body_keeps_account_management_session_only(self):
        # Both account routes reject bad explicit credentials before generic auth
        # (duplicate X-API-Key headers are not a valid administrator key).
        for path in ('/api/admin/accounts/2', '/api/admin/users/2'):
            self.assert_early_rejection(path, 401, '管理员 API 密钥无效', delayed_body=True)

    def test_missing_large_body_does_not_hold_account_management_handler(self):
        for path in ('/api/admin/accounts/2', '/api/admin/users/2'):
            self.assert_early_rejection(path, 401, '管理员 API 密钥无效', delayed_body=False)

    def test_cleanup_caps_bytes_and_does_not_parse_untrusted_content(self):
        handler = object.__new__(server.Handler)
        handler._response_status = 401
        handler._body_bytes_read = 0
        handler.headers = Message()
        handler.headers['Content-Length'] = str(1024 ** 3)
        handler.rfile = io.BufferedReader(io.BytesIO(b'x' * 131072))
        handler.wfile = io.BytesIO()
        with patch.object(server.Handler, 'body', side_effect=AssertionError('must not parse')):
            from unittest.mock import Mock
            handler.connection = Mock()
            handler.discard_rejected_body()
        self.assertEqual(handler.rfile.tell(), 65536)
        self.assertTrue(handler.close_connection)

    def test_bodyless_get_still_returns_normally(self):
        with patch.object(config, 'STORAGE_BACKEND', 'local'):
            connection = http.client.HTTPConnection(*self.site.server_address, timeout=2)
            self.addCleanup(connection.close)
            connection.request('GET', '/api/health')
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(json.loads(response.read())['ok'])
            self.assertTrue(self.finished.wait(.75))


if __name__ == '__main__':
    unittest.main()
