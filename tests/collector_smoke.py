"""Run inside the built collector image, --network none; not a unittest module.

Real Java consumes a synthetic local site. The loopback allowance is confined to
this test's function patch, never exposed as a production configuration option.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, '/opt/collector')
import service


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def do_GET(self):
        if self.path == '/book/1':
            body = '<h1 id="title">合成测试作品</h1><p id="author">测试作者</p><p id="intro">测试简介</p><div id="toc">' + ''.join(
                f'<a href="/chapter/{i}">第{i}章 夜归</a>' for i in range(1, 4)) + '</div>'
        elif self.path.startswith('/chapter/'):
            n = int(self.path.rsplit('/', 1)[-1])
            body = f'<h1>第{n}章 夜归</h1><div class="content"><p>' + f'这是第{n}章的合成测试正文，墙外的脚步声停了。' * 60 + '</p></div>'
        else:
            self.send_error(404); return
        raw = ('<!doctype html><html><head><meta charset="utf-8"></head><body>' + body + '</body></html>').encode()
        self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)


site = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
proxy = ThreadingHTTPServer(('127.0.0.1', 0), service.EgressProxy)
for server in (site, proxy):
    threading.Thread(target=server.serve_forever, daemon=True).start()
service.PROXY_PORT = proxy.server_port


def local_addresses(host, port):
    if host != 'books.example' or port != 80:
        raise service.Error(403, 'Fixture rejects non-fixture destinations')
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', site.server_port))]


try:
    with tempfile.TemporaryDirectory(dir='/work', prefix='fixture-') as tmp:
        home = Path(tmp)
        (home / 'app.jar').symlink_to('/opt/sonovel/app.jar')
        shutil.copy('/opt/sonovel/config.ini', home / 'config.ini')
        (home / 'rules').mkdir()
        rule = dict(url='http://books.example/', name='Synthetic test',
                    book=dict(bookName='#title', author='#author', intro='#intro'),
                    toc=dict(item='#toc a'), chapter=dict(title='h1', content='.content',
                                                         paragraphTag='p', paragraphTagClosed=True,
                                                         filterTxt='', filterTag='script'))
        (home / 'rules' / 'main.json').write_text(json.dumps([rule]), encoding='utf-8')
        actual_run = service.subprocess.run
        def run_with_diagnostics(cmd, **kwargs):
            kwargs.update(stdout=service.subprocess.PIPE, stderr=service.subprocess.STDOUT)
            result = actual_run(cmd, **kwargs)
            print(result.stdout.decode('utf-8', errors='replace')[-12000:])
            return result
        with patch.dict(os.environ, SONOVEL_HOME=str(home), COLLECTOR_ALLOWED_HOSTS='books.example'), patch.object(service, 'addresses', side_effect=local_addresses), patch.object(service.subprocess, 'run', side_effect=run_with_diagnostics):
            raw = service.download('http://books.example/book/1')
        text = raw.decode('utf-8-sig')
        assert '合成测试作品' in text, text[:300]
        for n in range(1, 4):
            assert f'第{n}章' in text and f'这是第{n}章的合成测试正文' in text, text[:500]
        assert not list(Path('/work').glob('book-*')), 'Task workspace leaked'
        print(f'PASS: real So Novel → 3 synthetic chapters → {len(raw)} TXT bytes → tmpfs cleanup')
finally:
    for server in (site, proxy):
        server.shutdown(); server.server_close()
