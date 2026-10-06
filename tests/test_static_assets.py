"""Real HTTP caching/compression checks; no real services or account data."""
import gzip
import hashlib
import http.client
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('STORAGE_BACKEND', 'local')
os.environ.setdefault('ADMIN_TOKEN', 'synthetic-static-test')
import test_auth
from novel_blind_eval import config, server, static_assets


class StaticAssetsTest(unittest.TestCase):
    def setUp(self):
        test_auth.AccountTest.setUp(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.static = Path(directory.name)
        self.raw = b'/* public synthetic bundle */\n' * 100
        (self.static / 'app.js').write_bytes(self.raw)
        (self.static / 'app.css').write_text('body { color: black; }')
        (self.static / 'login.html').write_text('<head></head><body>Login</body>')
        (self.static / 'index.html').write_text('<head></head><body>Private reading page</body>')
        setting = patch.object(config, 'STATIC_DIR', self.static)
        setting.start(); self.addCleanup(setting.stop)
        static_assets._read.cache_clear()
        self.addCleanup(static_assets._read.cache_clear)

    def get(self, path, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=3)
        try:
            c.request('GET', path, headers=headers or {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_versioned_asset_is_immutable_only_for_current_content(self):
        version = hashlib.sha256(self.raw).hexdigest()[:12]
        status, headers, body = self.get('/static/app.js?v=' + version)
        self.assertEqual((status, body), (200, self.raw))
        self.assertIn('immutable', headers['Cache-Control'])
        for url in ('/static/app.js', '/static/app.js?v=stale', '/static/app.js?v='+version+'&v=other'):
            self.assertNotIn('immutable', self.get(url)[1]['Cache-Control'])
        changed = self.raw + b'changed'
        (self.static / 'app.js').write_bytes(changed)
        _, fresh, body = self.get('/static/app.js?v=' + version, {'If-None-Match': headers['ETag']})
        self.assertNotEqual(fresh['ETag'], headers['ETag'])
        self.assertNotIn('immutable', fresh['Cache-Control'])
        self.assertEqual(body, changed)

    def test_conditional_get_has_no_body_and_handles_weak_list(self):
        _, headers, _ = self.get('/static/app.js')
        for value in (headers['ETag'], 'W/'+headers['ETag'], '"old", W/'+headers['ETag'], '*'):
            status, cached, body = self.get('/static/app.js', {'If-None-Match': value})
            self.assertEqual(status, 304)
            self.assertEqual(body, b'')
            self.assertEqual(cached['ETag'], headers['ETag'])

    def test_gzip_negotiation_and_representation_etag(self):
        _, plain, body = self.get('/static/app.js')
        status, compressed, packed = self.get('/static/app.js', {'Accept-Encoding': 'br, gzip'})
        self.assertEqual(status, 200)
        self.assertEqual(gzip.decompress(packed), body)
        self.assertLess(len(packed), len(body))
        self.assertEqual(compressed['Vary'], 'Accept-Encoding')
        self.assertEqual(compressed['Content-Encoding'], 'gzip')
        self.assertNotEqual(compressed['ETag'], plain['ETag'])
        self.assertEqual(self.get('/static/app.js', {'Accept-Encoding': 'gzip', 'If-None-Match': compressed['ETag']})[0], 304)
        self.assertEqual(self.get('/static/app.js', {'If-None-Match': compressed['ETag']})[0], 200)
        for encoding in ('gzip;q=0, *;q=1', 'gzip;q=invalid', 'gzip;q=2', 'br'):
            self.assertNotIn('Content-Encoding', self.get('/static/app.js', {'Accept-Encoding': encoding})[1])

    def test_pages_and_auth_responses_remain_uncached(self):
        for url in ('/login', '/static/login.html', '/api/auth/me'):
            status, headers, body = self.get(url, {'If-None-Match': '*', 'Accept-Encoding': 'gzip'})
            self.assertEqual(status, 200)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertNotIn('ETag', headers)
            self.assertNotIn('Content-Encoding', headers)
            self.assertTrue(body)
        self.assertEqual(self.get('/read', {'If-None-Match': '*'})[0], 302)

    def test_bundled_fonts_use_current_content_versions(self):
        from tools.version_font_assets import versioned_css
        source, versioned = versioned_css(Path(__file__).resolve().parents[1] / 'static' / 'fonts')
        self.assertEqual(source, versioned, 'Refresh font URLs after changing a font')


if __name__ == '__main__':
    unittest.main()
