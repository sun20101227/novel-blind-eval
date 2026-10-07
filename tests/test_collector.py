"""Adapter isolation, validation, bounded output and deterministic cleanup."""
import json
import io
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from collector import service


class CollectorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = self.root / 'engine'
        home.mkdir(); (home / 'rules').mkdir()
        (home / 'rules' / 'main.json').write_text(json.dumps([dict(url='https://books.example/', needProxy=False, crawl={'concurrency': 100})]))
        (home / 'config.ini').write_text('[global]\nauto-update=1\n', encoding='utf-8')
        work = self.root / 'work'; work.mkdir()
        self.work = work
        p = patch.dict(os.environ, COLLECTOR_ALLOWED_HOSTS='books.example', COLLECTOR_ALLOW_DISK='1',
                       COLLECTOR_WORK_DIR=str(work), SONOVEL_HOME=str(home), NOVEL_COLLECTOR_TOKEN='private-test-token')
        p.start(); self.addCleanup(p.stop)
        p = patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))])
        p.start(); self.addCleanup(p.stop)

    def output(self, cmd, **kwargs):
        self.assertNotIn('shell', kwargs)
        self.assertNotIn('NOVEL_COLLECTOR_TOKEN', kwargs['env'])
        self.assertEqual(kwargs['timeout'], 600)
        self.assertEqual(cmd[-4:], ['--url', 'https://books.example/book/1', '--ext', 'txt'])
        work = Path(kwargs['cwd'])
        cfg = (work / 'config.ini').read_text()
        self.assertIn('auto-update = 0', cfg)
        self.assertIn('concurrency = 3', cfg)
        rule = json.loads((work / 'rules' / 'main.json').read_text())[0]
        self.assertTrue(rule['needProxy'])
        self.assertEqual(rule['crawl']['concurrency'], 3)
        (work / 'downloads').mkdir()
        (work / 'downloads' / 'book.txt').write_text('书名：测试\n合成测试小说文本', encoding='utf-8')
        return subprocess.CompletedProcess(cmd, 0)

    def test_download_and_cleanup(self):
        with patch.object(subprocess, 'run', side_effect=self.output):
            raw = service.download('https://books.example/book/1')
        self.assertIn('测试', raw.decode())
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertFalse(service.LOCK.locked())

    def test_timeout_failure_partial_and_large_result_cleanup(self):
        for mode in ('timeout', 'error', 'partial', 'large'):
            def run(cmd, **kwargs):
                r = self.output(cmd, **kwargs)
                work = Path(kwargs['cwd'])
                if mode == 'timeout':
                    raise subprocess.TimeoutExpired(cmd, 600)
                if mode == 'error':
                    return subprocess.CompletedProcess(cmd, 1)
                if mode == 'partial':
                    (work / 'chapter.log').write_text('[ERROR] a chapter failed')
                if mode == 'large':
                    with (work / 'downloads' / 'book.txt').open('wb') as f:
                        f.truncate(service.MAX_BYTES + 1)
                return r
            with self.subTest(mode=mode), patch.object(subprocess, 'run', side_effect=run), self.assertRaises(service.Error):
                service.download('https://books.example/book/1')
            self.assertEqual(list(self.work.iterdir()), [])
            self.assertFalse(service.LOCK.locked())

    def test_allowlist_private_addresses_ports_and_credentials(self):
        for url in ('http://127.0.0.1/', 'file:///secret', 'https://books.example:22/',
                    'https://user:pass@books.example/', 'https://evil.example/', 'https://books.example/\n'):
            with self.subTest(url=url), self.assertRaises(service.Error):
                service.validate_url(url)
        for ip in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1'):
            with self.subTest(ip=ip), patch.object(socket, 'getaddrinfo', return_value=[(2, 1, 6, '', (ip, 443))]), self.assertRaises(service.Error):
                service.validate_url('https://books.example/book/1')

    def test_busy_and_tmpfs_requirement(self):
        service.LOCK.acquire()
        try:
            with self.assertRaises(service.Error) as e:
                service.download('https://books.example/book/1')
            self.assertEqual(e.exception.status, 409)
        finally:
            service.LOCK.release()
        with patch.dict(os.environ, COLLECTOR_ALLOW_DISK='0'), self.assertRaises(service.Error):
            service.workspace_root()

    def test_discovery_is_explicitly_unconfigured(self):
        with patch.dict(os.environ, {'COLLECTOR_DISCOVERY_URL': '',
                                     'COLLECTOR_DISCOVERY_TOKEN': '',
                                     'COLLECTOR_DISCOVERY_ALLOWED_HOSTS': ''}):
            state = service.discovery_status()
            self.assertFalse(state['configured'])
            self.assertFalse(state['ready'])
            with self.assertRaises(service.Error) as ctx:
                service.discover('hot', 1)
            self.assertEqual(ctx.exception.status, 503)
            self.assertNotIn('token', ctx.exception.message.lower())

    def test_discovery_health_is_configuration_only_and_does_not_resolve_dns(self):
        with patch.dict(os.environ, COLLECTOR_DISCOVERY_URL='https://ranking.example/books/',
                        COLLECTOR_DISCOVERY_TOKEN='synthetic-ranking-token-123456',
                        COLLECTOR_DISCOVERY_ALLOWED_HOSTS='ranking.example'), \
             patch.object(service, 'PROXY_PORT', 1234), \
             patch.object(service, 'addresses', side_effect=AssertionError('health must not access DNS')):
            self.assertEqual(service.discovery_status(), dict(configured=True, ready=True, state='configured',
                                                             upstream_verified=False, protocol=1))
            self.assertEqual(service.discovery_config(resolve=False)[0], 'https://ranking.example/books/')

    def test_discovery_uses_proxy_and_normalizes_authorized_items(self):
        token = 'discovery-test-token-0123456789'
        response = type('Response', (), {
            'headers': type('Headers', (), {'get_content_type': lambda self: 'application/json'})(),
            'read': lambda self, limit: json.dumps({'items': [{
                'item_id': 'book-1', 'title': '热门书', 'url': 'https://books.example/book/1'
            }]}).encode(),
            '__enter__': lambda self: self,
            '__exit__': lambda self, *args: None,
        })()

        class Opener:
            def open(self, request, timeout):
                self.request, self.timeout = request, timeout
                return response

        opener = Opener()
        with patch.dict(os.environ, COLLECTOR_DISCOVERY_URL='https://ranking.example/api/books',
                        COLLECTOR_DISCOVERY_TOKEN=token,
                        COLLECTOR_DISCOVERY_ALLOWED_HOSTS='ranking.example'):
            with patch.object(service, 'PROXY_PORT', 3210), \
                 patch.object(service.urllib.request, 'build_opener', return_value=opener):
                result = service.discover('hot', 3)
        self.assertEqual(result, [dict(item_id='book-1', title='热门书', url='https://books.example/book/1')])
        self.assertEqual(opener.timeout, service.DISCOVERY_TIMEOUT)
        self.assertEqual(opener.request.full_url, 'https://ranking.example/api/books')
        self.assertEqual(opener.request.get_header('Authorization'), 'Bearer ' + token)
        self.assertEqual(json.loads(opener.request.data), {'category': 'hot', 'limit': 3})

    def test_discovery_rejects_redirect_large_response_and_invalid_item_without_leaking_token(self):
        token = 'discovery-test-token-9876543210'

        class Opener:
            def __init__(self, result): self.result = result
            def open(self, request, timeout):
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result

        headers = type('Headers', (), {'get_content_type': lambda self: 'application/json'})()
        redirect = urllib.error.HTTPError('https://ranking.example/api/books', 302, 'redirect', {}, io.BytesIO())
        with patch.dict(os.environ, COLLECTOR_DISCOVERY_URL='https://ranking.example/api/books',
                        COLLECTOR_DISCOVERY_TOKEN=token,
                        COLLECTOR_DISCOVERY_ALLOWED_HOSTS='ranking.example'):
            with patch.object(service, 'PROXY_PORT', 3210), \
                 patch.object(service.urllib.request, 'build_opener', return_value=Opener(redirect)):
                with self.assertRaises(service.Error) as ctx:
                    service.discover('hot', 1)
                self.assertEqual(ctx.exception.status, 502)
                self.assertNotIn(token, ctx.exception.message)

            oversized = type('Response', (), {
                'headers': headers,
                'read': lambda self, limit: b'x' * (service.DISCOVERY_MAX_BYTES + 1),
                '__enter__': lambda self: self,
                '__exit__': lambda self, *args: None,
            })()
            with patch.object(service, 'PROXY_PORT', 3210), \
                 patch.object(service.urllib.request, 'build_opener', return_value=Opener(oversized)):
                with self.assertRaises(service.Error) as ctx:
                    service.discover('hot', 1)
                self.assertEqual(ctx.exception.status, 413)

            invalid = type('Response', (), {
                'headers': headers,
                'read': lambda self, limit: json.dumps({'items': [{
                    'item_id': 'book-1', 'title': 'bad', 'url': 'https://not-allowed.example/book/1'
                }]}).encode(),
                '__enter__': lambda self: self,
                '__exit__': lambda self, *args: None,
            })()
            with patch.object(service, 'PROXY_PORT', 3210), \
                 patch.object(service.urllib.request, 'build_opener', return_value=Opener(invalid)):
                with self.assertRaises(service.Error) as ctx:
                    service.discover('hot', 1)
                self.assertEqual(ctx.exception.status, 502)
                self.assertNotIn(token, ctx.exception.message)


if __name__ == '__main__':
    unittest.main()
