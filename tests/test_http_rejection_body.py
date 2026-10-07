"""Early HTTP rejections survive split writes without waiting on large bodies."""
import http.client
import io
import json
import threading
import time
import unittest
from collections import defaultdict
from email.message import Message
from unittest.mock import patch

from novel_blind_eval import config, server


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

    def request_headers(self, length):
        connection = http.client.HTTPConnection(*self.site.server_address, timeout=2)
        self.addCleanup(connection.close)
        connection.putrequest('PUT', '/api/admin/users/2')
        connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(length))
        connection.putheader('Connection', 'keep-alive')
        connection.putheader('X-API-Key', 'synthetic-duplicate')
        connection.putheader('X-API-Key', 'synthetic-duplicate')
        connection.endheaders()
        return connection

    def test_delayed_body_keeps_duplicate_credentials_rejected(self):
        body = b'{"role":"admin"}'
        with patch.object(server.Handler, 'admin') as mutate:
            for _ in range(10):
                self.finished.clear()
                connection = self.request_headers(len(body))
                time.sleep(.01)  # Headers and body arrive in separate TCP writes.
                connection.send(body)
                response = connection.getresponse()
                self.assertEqual(response.status, 401)
                self.assertEqual(response.getheader('Connection'), 'close')
                self.assertTrue(response.will_close)
                self.assertEqual(json.loads(response.read())['error'], 'API 密钥头重复')
                self.assertTrue(self.finished.wait(1))
                connection.close()
            mutate.assert_not_called()

    def test_missing_large_body_does_not_hold_handler_or_delay_rejection(self):
        started = time.monotonic()
        connection = self.request_headers(1024 ** 3)
        response = connection.getresponse()
        self.assertEqual(response.status, 401)
        response.read()
        self.assertTrue(self.finished.wait(.75), 'Slow body retained a request worker')
        self.assertLess(time.monotonic() - started, 1)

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
