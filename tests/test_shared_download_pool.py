"""Real local HTTP chain; synthetic source/Java/model and in-memory fake Drive."""
import base64
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import test_user_uploads
from collector import service
from novel_blind_eval import blind_protocol, cloud_books, config, db, downloads, drive, llm, server, human_ai_tasks

TEXT = ('第1章 雨夜\n' + '她推开旧院的门，窗前亮着一盏灯。' * 80).encode()
TOKEN = 'collector-synthetic-token-123456'
UPSTREAM_TOKEN = 'ranking-synthetic-token-123456'
ENDPOINT = dict(model='synthetic', base_url='http://localhost:1/v1', key='fake')


class SharedPool(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(server, '_rate', defaultdict(list)))
        self.fx = test_user_uploads.UserUploads()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.enterContext(patch.object(llm, 'endpoint', return_value=ENDPOINT))
        self.enterContext(patch.object(llm, 'human_ai_max_chars', return_value=2000))

    def http(self, handler):
        http = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        return http

    def battle(self, key):
        def reply(messages, **kw):
            if messages[-1]['content'].startswith(blind_protocol.EXTRACTION):
                return '人物雨夜返家，发现院中灯光，决定敲门。'
            return '夜色沉在屋檐下。他放下行囊，抬手叩响木门。' * 62
        with patch.object(llm, 'chat', side_effect=reply) as model:
            code, result = self.fx.alice.call('POST', '/api/human-ai', {'request_key': key}, self.fx.access)
            self.assertEqual(code, 202, result)
            human_ai_tasks.process(result['task']['id'])
            code, result = self.fx.alice.call('POST', '/api/human-ai', {'request_key': key}, self.fx.access)
        self.assertEqual(code, 200, result)
        self.assertEqual(model.call_count, 2)
        self.fx.assert_public_book(result)
        self.assertTrue(result['blind'])
        for field in ('file_id', 'source_file_id', 'source_hash', 'source_ref', 'prompt', 'source_id', 'source_name'):
            self.assertNotIn('"' + field + '"', json.dumps(result))
        return result

    def test_real_http_discover_download_drive_and_blind_battle(self):
        test = self
        class Ranking(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                test.assertEqual(self.path, '/authorized-ranking')
                test.assertEqual(self.headers['Authorization'], 'Bearer ' + UPSTREAM_TOKEN)
                test.assertEqual(json.loads(self.rfile.read(int(self.headers['Content-Length']))),
                                 dict(category='synthetic-hot', limit=1))
                if getattr(test, 'upstream_status', 200) != 200:
                    raw = b'PRIVATE-UPSTREAM-BODY'
                    self.send_response(test.upstream_status)
                    self.send_header('Location', 'http://ranking.example/must-not-follow')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers(); self.wfile.write(raw); return
                raw = json.dumps(dict(items=[dict(item_id='synthetic-1', title='合成书',
                                                   url='https://books.example/one')])).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers(); self.wfile.write(raw)

        ranking = self.http(Ranking)
        proxy = self.http(service.EgressProxy)
        collector = self.http(service.Handler)
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp); engine = root / 'engine'; work = root / 'work'
        (engine / 'rules').mkdir(parents=True); work.mkdir()
        (engine / 'rules/main.json').write_text('[]')
        (engine / 'config.ini').write_text('[global]\nauto-update=0\n')
        self.enterContext(patch.dict(os.environ, SONOVEL_HOME=str(engine),
            NOVEL_COLLECTOR_URL=f'http://127.0.0.1:{collector.server_port}', NOVEL_COLLECTOR_TOKEN=TOKEN,
            COLLECTOR_ALLOWED_HOSTS='books.example', COLLECTOR_DISCOVERY_ALLOWED_HOSTS='ranking.example',
            COLLECTOR_DISCOVERY_URL='http://ranking.example/authorized-ranking',
            COLLECTOR_DISCOVERY_TOKEN=UPSTREAM_TOKEN, NO_PROXY='*'))
        self.enterContext(patch.object(service, 'PROXY_PORT', proxy.server_port))
        self.enterContext(patch.object(service, 'workspace_root', return_value=work))

        # Only replace the public-IP dial with our local synthetic host. Real
        # urllib, proxy forwarding, collector routes and platform routes run.
        original_addresses = service.addresses
        def addresses(host, port, hosts=None):
            with patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]):
                return original_addresses(host, port, hosts)
        def dial(host, port):
            test.assertEqual((host, port), ('ranking.example', 80))
            return socket.create_connection(('127.0.0.1', ranking.server_port), timeout=3)
        def java(cmd, **kw):
            self.assertEqual(cmd[-4:], ['--url', 'https://books.example/one', '--ext', 'txt'])
            out = Path(kw['cwd']) / 'downloads'; out.mkdir()
            (out / 'synthetic.txt').write_bytes(TEXT)
            self.assertNotIn('NOVEL_COLLECTOR_TOKEN', kw['env'])
            return subprocess.CompletedProcess(cmd, 0)

        headers = {'X-Admin-Token': 'test-token'}
        base = '/api/admin/system/downloads'
        with patch.object(service, 'addresses', side_effect=addresses), patch.object(service, 'public_socket', side_effect=dial), \
             patch.object(service.subprocess, 'run', side_effect=java), patch.object(llm, 'chat') as model:
            body = dict(sources=[dict(id='hot', name='审计来源', adapter='collector-discover-v1',
                                     enabled=True, rights_scope='合成文本允许测试', category='synthetic-hot',
                                     interval_seconds=300, max_batch=1)])
            self.assertEqual(self.fx.guest.call('PUT', base + '/discovery', body, headers)[0], 200)
            code, found = self.fx.guest.call('POST', base + '/discovery/run', {}, headers)
            self.assertEqual(code, 200, found); self.assertEqual(found['queued'], 1, found)
            self.assertTrue(downloads.tick())
            model.assert_not_called()
            # The entire error round trip is real HTTP too; neither the
            # upstream body nor its credential appears in platform errors.
            for status, expected in [(401, 'discovery_auth'), (403, 'discovery_auth'),
                                     (404, 'discovery_protocol'), (429, 'discovery_rate_limited'),
                                     (503, 'discovery_unavailable'), *[(s, 'discovery_redirect') for s in (301, 302, 303, 307, 308)]]:
                self.upstream_status = status
                with self.subTest(status=status), self.assertRaises(server.ApiError) as error:
                    downloads.request_json('/discover', dict(category='synthetic-hot', limit=1))
                self.assertEqual(error.exception.download_code, expected)
                self.assertNotIn('PRIVATE-UPSTREAM-BODY', str(error.exception))
                self.assertNotIn(UPSTREAM_TOKEN, str(error.exception))
        saved = downloads.listing()['items'][0]
        self.assertEqual(saved['status'], 'saved')
        self.assertEqual(list(work.iterdir()), [])
        self.assertFalse(config.DB_PATH.exists())
        item = self.fx.f.remote.files[saved['file_id']]
        for k, value in dict(upload_source='discovery', source_id='hot', source_item_id='synthetic-1', source_name='审计来源').items():
            self.assertEqual(item['appProperties'][k], value)
        code, catalog = self.fx.call(self.fx.alice, 'GET', '/books')
        self.assertEqual(code, 200); self.assertEqual([x['id'] for x in catalog['books']], [saved['file_id']])
        self.fx.assert_public_book(catalog)
        result = self.battle('discovered-source')
        with db.read() as c:
            case = c.execute('SELECT * FROM blind_cases').fetchone()
            self.assertEqual(case['source_file_id'], saved['file_id'])
            self.assertEqual(case['source_hash'], hashlib.sha256(TEXT).hexdigest())
            self.assertEqual(c.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)
        # A repeated HTTP request reuses the paid result; provenance stays private.
        with patch.object(llm, 'chat', side_effect=AssertionError('must not repeat model call')):
            self.assertEqual(self.fx.alice.call('POST', '/api/human-ai', {'request_key': 'discovered-source'}, self.fx.access), (200, result))

    def test_admin_user_and_system_originals_share_the_pool_and_keep_permissions(self):
        sources = ['admin_web', 'admin_api', 'admin_token', 'user_web', 'user_api', 'download', 'discovery', 'system']
        for i, source in enumerate(sources):
            with self.subTest(source=source):
                raw = TEXT.replace('旧院'.encode(), ('旧院' + str(i)).encode())
                payload = dict(name='book-' + source + '.TxT', data=base64.b64encode(raw).decode())
                if source in ('user_web', 'user_api'):
                    client, headers = (self.fx.bob, self.fx.access) if source == 'user_web' else (self.fx.guest, self.fx.header)
                    code, item = client.call('POST', '/api/user/books', payload, headers)
                    self.assertEqual(code, 200, item)
                elif source == 'admin_token':
                    code, item = self.fx.guest.call('POST', '/api/admin/system/books', payload, {'X-Admin-Token': 'test-token'})
                    self.assertEqual(code, 200, item)
                else:
                    item = cloud_books.upload(payload['name'], raw, uploader=cloud_books.actor(source=source))
                self.assertTrue(cloud_books.shared_allowed(self.fx.f.remote.files[item['id']]))
                self.battle('source-' + source)
                with db.read() as c:
                    self.assertEqual(c.execute('SELECT bc.source_file_id FROM blind_cases bc JOIN human_ai_tasks t ON t.case_id=bc.id JOIN human_ai_requests r ON r.task_id=t.id WHERE r.request_key=?', ('source-' + source,)).fetchone()[0], item['id'])
        code, catalog = self.fx.guest.call('GET', '/api/user/books', headers=self.fx.header)
        self.assertEqual(code, 200); self.assertEqual(len(catalog['books']), len(sources)); self.fx.assert_public_book(catalog)
        self.assertEqual(self.fx.guest.call('DELETE', '/api/user/books', {}, self.fx.header)[0], 403)
        self.assertEqual(self.fx.guest.call('GET', '/api/admin/system/books', headers=self.fx.header)[0], 403)

    def test_holdout_private_ai_nontext_and_corrupt_files_are_excluded(self):
        held = cloud_books.upload('保留书.txt', TEXT, uploader=cloud_books.actor(source='download'))
        renamed = cloud_books.upload('重命名.txt', TEXT, uploader=cloud_books.actor(self.fx.users['bob'], 'user_web'))
        with db.write(), db.connect() as c:
            premise = c.execute('INSERT INTO premises(text,source,source_file_id) VALUES(?,?,?)', ('fixture', '保留书#1', held['id'])).lastrowid
            c.execute("INSERT INTO batch_premises VALUES(1,?,'holdout','保留书','fixture')", (premise,))
        for file_id in (held['id'], renamed['id']):
            for path, extra in (('/books/preview', {}), ('/books/chapters', {}), ('/books/fragment', {'chapter': 0})):
                code, result = self.fx.call(self.fx.alice, 'POST', path, dict(file_id=file_id, **extra))
                self.assertEqual(code, 404, result)
        with patch.object(llm, 'chat') as model:
            code, result = self.fx.alice.call('POST', '/api/human-ai', {'request_key': 'heldout'}, self.fx.access)
            self.assertEqual(code, 202, result)
            task = result['task']['id']
            human_ai_tasks.process(task)
            state = self.fx.alice.call('GET', '/api/human-ai/tasks/' + task, headers=self.fx.access)
            self.assertEqual(state[1]['task']['status'], 'failed', state)
            model.assert_not_called()
            self.assertEqual(self.fx.alice.call('POST', '/api/human-ai/tasks/' + task + '/cancel', {}, self.fx.access)[0], 403)
            with db.read() as c:
                self.assertEqual(human_ai_tasks.get(c, '', task, admin=True)['status'], 'failed')
            # Reader-created public tasks have no plan-maintenance HTTP route;
            # exercise the explicit administrator service boundary for cleanup.
            maintained = human_ai_tasks.control('', task, 'cancel', admin=True)
            self.assertEqual(maintained['task']['status'], 'cancelled')
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 0)
        for name, raw, props in [('private.txt', TEXT, {'visibility': 'private'}),
                                 ('ai.txt', TEXT, {'source_kind': 'ai'}), ('wrong.bin', TEXT, {}),
                                 ('nul.txt', b'\0' * 1000, {}), ('html.txt', b'<html>' + b'x' * 1000, {})]:
            item = self.fx.f.store.client.create(name, raw, 'raw', properties=props)
            with self.subTest(name=name):
                self.assertGreaterEqual(self.fx.call(self.fx.alice, 'POST', '/books/preview', {'file_id': item['id']})[0], 400)
        good = cloud_books.upload('正常书.txt', TEXT + '尾声'.encode(), uploader=cloud_books.actor(source='system'))
        self.battle('good-source')
        with db.read() as c:
            self.assertEqual(c.execute("SELECT bc.source_file_id FROM blind_cases bc JOIN human_ai_tasks t ON t.case_id=bc.id JOIN human_ai_requests r ON r.task_id=t.id WHERE r.request_key='good-source'").fetchone()[0], good['id'])
            self.assertTrue(c.execute("SELECT 1 FROM book_usage WHERE book='正常书'").fetchone())

    def test_drive_query_never_filters_public_provenance(self):
        client = drive.Client({}); client.folder = 'test-folder'
        with patch.object(client, 'json', return_value={}) as request:
            client.books_page('next', shared=True)
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertNotIn('upload_source', query['q'][0]); self.assertNotIn('uploader', query['q'][0])
        self.assertIn("key='kind' and value='raw'", query['q'][0]); self.assertEqual(query['pageToken'], ['next'])
