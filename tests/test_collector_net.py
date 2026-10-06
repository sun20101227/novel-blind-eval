"""Real local HTTP fixtures behind a test-only connection; no source traffic."""
import gzip
import http.client
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from collector import net


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        try:
            if self.path.startswith('/redirect/'):
                self.send_response(int(self.path.rsplit('/', 1)[-1]))
                self.send_header('Location', '/target')
                self.end_headers(); return
            if self.path in ('/denied', '/rate'):
                self.send_response(403 if self.path == '/denied' else 429)
                self.end_headers(); return
            if self.path == '/headers':
                self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: ')
                for _ in range(60):
                    self.wfile.write(b'x'); self.wfile.flush(); time.sleep(.02)
                return
            body = gzip.compress(b'{"ok": true}') if self.path == '/gzip' else b'{"ok": true}'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html' if self.path == '/html' else 'application/json')
            if self.path == '/chunk':
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                self.wfile.write(b'100;')
                for _ in range(60):
                    self.wfile.write(b'x'); self.wfile.flush(); time.sleep(.02)
                return
            self.send_header('Content-Length', str(100 if self.path == '/disconnect' else len(body)))
            if self.path == '/gzip':
                self.send_header('Content-Encoding', 'gzip')
            self.end_headers()
            if self.path == '/slow':
                for byte in body:
                    self.wfile.write(bytes([byte])); self.wfile.flush(); time.sleep(.06)
            else:
                self.wfile.write(body)
        except (OSError, ValueError):
            pass


class CollectorTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
        cls.httpd.paths = []
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close(); cls.thread.join(2)

    def setUp(self):
        target = self.httpd.server_address
        class LocalConnection(http.client.HTTPConnection):
            def __init__(self, host, deadline):
                super().__init__(host, timeout=deadline.check())
                self.deadline = deadline
            def connect(self):
                self.sock = self.deadline.watch(socket.socket())
                self.sock.connect(target)
        patcher = patch.object(net, 'HTTPSConnection', LocalConnection)
        patcher.start(); self.addCleanup(patcher.stop)

    def request(self, path, timeout=2, limit=1024):
        return net.request('allowed.example', path, None, {}, timeout, limit, {'allowed.example'})

    def test_json_and_http_gzip(self):
        for path in ('/json', '/gzip'):
            self.assertEqual(self.request(path), b'{"ok": true}')

    def test_redirects_are_never_followed(self):
        for status in (301, 302, 303, 307, 308):
            before = len(self.httpd.paths)
            with self.subTest(status=status), self.assertRaises(net.Error):
                self.request('/redirect/' + str(status))
            self.assertEqual(self.httpd.paths[before:], ['/redirect/' + str(status)])

    def test_slow_headers_body_and_chunk_header_obey_total_deadline(self):
        for path in ('/headers', '/slow', '/chunk'):
            start = time.monotonic()
            with self.subTest(path=path), self.assertRaises(net.Error) as err:
                self.request(path, timeout=.25)
            self.assertEqual(err.exception.status, 504)
            self.assertLess(time.monotonic() - start, 1.2)

    def test_incomplete_html_oversize_denied_and_rate_limit(self):
        for path, status, limit in (('/disconnect', 422, 1024), ('/html', 422, 1024),
                                    ('/json', 413, 2), ('/denied', 403, 1024), ('/rate', 429, 1024)):
            with self.subTest(path=path), self.assertRaises(net.Error) as err:
                self.request(path, limit=limit)
            self.assertEqual(err.exception.status, status)

    def test_decompression_bomb_truncated_and_concatenated_gzip(self):
        raw = gzip.compress(b'x' * 2000)
        for value in (raw, raw[:-1], raw + raw):
            with self.assertRaises(net.Error):
                net.decompress(value, 'gzip', 100)
        with self.assertRaises(net.Error):
            net.decompress(gzip.compress(b'ok') * 2, 'gzip', 100)

    def test_destination_and_dns_rebinding_guards(self):
        with self.assertRaises(net.Error):
            net.request('other.example', '/', None, {}, 1, 100, {'allowed.example'})
        for ip in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1'):
            deadline = net.Deadline(1)
            try:
                answers = [(2, 1, 6, '', ('93.184.216.34', 443)), (2, 1, 6, '', (ip, 443))]
                with patch.object(socket, 'getaddrinfo', return_value=answers), patch.object(socket, 'socket') as create, self.assertRaises(net.Error):
                    deadline.connect(('allowed.example', 443))
                create.assert_not_called()
            finally:
                deadline.close()
        deadline = net.Deadline(1)
        sock = MagicMock()
        try:
            with patch.object(socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]) as resolve, \
                    patch.object(socket, 'socket', return_value=sock):
                self.assertIs(deadline.connect(('allowed.example', 443)), sock)
            resolve.assert_called_once()
            sock.connect.assert_called_once_with(('93.184.216.34', 443))
        finally:
            deadline.close()

    def test_slow_dns_cannot_issue_late_request(self):
        release, finished = threading.Event(), threading.Event()
        def lookup(*a, **kw):
            release.wait(2)
            finished.set()
            return [(2, 1, 6, '', ('93.184.216.34', 443))]
        deadline = net.Deadline(.1)
        try:
            with patch.object(socket, 'getaddrinfo', side_effect=lookup), patch.object(socket, 'socket') as create, self.assertRaises(net.Error):
                deadline.connect(('allowed.example', 443))
            create.assert_not_called()
        finally:
            deadline.close(); release.set(); finished.wait(2)


if __name__ == '__main__':
    unittest.main()
