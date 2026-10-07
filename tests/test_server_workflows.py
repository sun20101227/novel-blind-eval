"""Real HTTP stub plus fake Drive: no paid models, mail or cloud credentials."""
import base64
import io
import json
import threading
import time
import urllib.request
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import test_auth
import test_cloud
import test_generation
from novel_blind_eval import cloud_books, config, db, drive, llm, model_diagnostics, server


class ModelTests(unittest.TestCase):
    def setUp(self):
        from model_budget_fixture import isolate_model_budget
        isolate_model_budget(self)
        self.requests = []
        requests = self.requests
        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(b'{"data":[{"id":"actual-model-id"}]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                if body['model'] == 'bad':
                    self.send_response(502); self.end_headers()
                    self.wfile.write(b'secret-provider-body'); return
                self.send_response(200); self.end_headers()
                if body['stream']:
                    self.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"private reasoning"}}]}\n\n')
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"total_tokens":7}}\n\ndata: [DONE]\n\n')
                else:
                    self.wfile.write(b'{"choices":[{"message":{"content":"OK"},"finish_reason":"stop"}]}')
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), Stub)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.ep = dict(base_url=f'http://127.0.0.1:{self.http.server_port}/v1', key='synthetic', model='test')

    def test_json_stream_and_model_ids(self):
        for stream in (True, False):
            self.assertEqual(llm.chat([], ep=self.ep, stream=stream, attempts=1), 'OK')
        self.assertEqual(model_diagnostics.models(self.ep), ['actual-model-id'])
        self.assertEqual([r['stream'] for r in self.requests], [True, False])

    def test_incomplete_or_truncated_responses_never_publish(self):
        with self.assertRaises(ConnectionError):
            llm._response_text(io.BytesIO(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'), time.monotonic()+10)
        with patch('novel_blind_eval.model_transport.open_request', return_value=io.BytesIO(b'{"choices":[{"message":{"content":"partial"},"finish_reason":"length"}]}')):
            with self.assertRaises(llm.LLMError):
                llm.chat([], ep=self.ep)

    def test_upstream_failure_is_sanitized(self):
        with self.assertRaises(llm.LLMError) as caught:
            llm.chat([], ep={**self.ep, 'model':'bad'}, attempts=1)
        self.assertIn('HTTP 502', str(caught.exception))
        self.assertNotIn('secret-provider-body', str(caught.exception))

    def test_background_returns_immediately_and_deduplicates(self):
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set(); release.wait(3)
            return 'OK'
        with patch.object(llm, 'chat', side_effect=slow) as call:
            first = model_diagnostics.start(self.ep)
            try:
                self.assertTrue(entered.wait(1))
                second = model_diagnostics.start(self.ep)
                self.assertEqual(first['task_id'], second['task_id'])
                self.assertEqual(first['status'], 'running')
            finally:
                release.set()
                until = time.monotonic()+3
                while model_diagnostics.get(first['task_id'])['status']=='running' and time.monotonic()<until:
                    time.sleep(.01)
            self.assertEqual(model_diagnostics.get(first['task_id'])['status'], 'succeeded')
            self.assertEqual(call.call_count, 1)
            self.assertGreaterEqual(call.call_args.kwargs['max_tokens'], 1024)


class CloudBookTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_cloud.CloudTest()
        self.fixture.setUp(); self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()
        self.raw = ('第一章 初见\n' + '他沿着街道慢慢走回家。'*100 + '\n') .encode()

    def test_upload_readback_dedupe_and_no_business_files(self):
        client = self.fixture.store.client
        with patch.object(client, 'read_file', wraps=client.read_file) as read:
            item = cloud_books.upload('../../novel.txt', self.raw)
            self.assertTrue(read.called)
        self.assertEqual(cloud_books.upload('again.txt', self.raw)['id'], item['id'])
        self.assertEqual(len(self.fixture.remote.files), 1)
        self.assertEqual(cloud_books.read(item['id']), ('novel.txt', self.raw))
        self.assertEqual(cloud_books.preview(item['id'])['bytes'], len(self.raw))
        self.assertFalse(list(self.fixture.root.rglob('*.txt')))
        self.assertFalse(config.DB_PATH.exists())
        self.assertEqual(self.fixture.store.active_tasks, 0)

    def test_corruption_and_non_book_rejected(self):
        item = cloud_books.upload('novel.txt', self.raw)
        self.fixture.remote.files[item['id']]['data'] = b'changed'
        with self.assertRaises(drive.DriveError):
            cloud_books.read(item['id'])
        other = self.fixture.store.client.create('backup', b'data', 'backup')
        with self.assertRaises(drive.DriveError):
            cloud_books.read(other['id'])
        with self.assertRaises(ValueError):
            cloud_books.upload('novel.exe', b'data')

    def test_dedupe_and_read_do_not_scan_entire_library(self):
        client = self.fixture.store.client
        item = client.create('novel.txt', self.raw, 'raw', properties={'sha256':__import__('hashlib').sha256(self.raw).hexdigest()})
        with patch.object(client, 'files', side_effect=AssertionError('full library scan')), \
             patch.object(client, 'raw_by_hash', return_value=[item]):
            self.assertEqual(cloud_books.upload('again.txt', self.raw)['id'], item['id'])
            self.assertEqual(cloud_books.read(item['id'])[1], self.raw)

    def test_reviewed_stages_survive_drive_reconnect(self):
        with patch.multiple(config, CHAPTER_CHARS=200, EXCERPT_CHARS=100, LLM_BASE_URL='http://localhost:1/v1', LLM_MODEL='test', LLM_API_KEY='test'):
            with db.connect() as c:
                vid=c.execute("INSERT INTO variants(kind,name,status,workflow) VALUES('prompt','reviewed','approved','reviewed')").lastrowid
                pid=c.execute("INSERT INTO premises(text) VALUES('情境')").lastrowid
            def finish(jid):
                until=time.monotonic()+5
                while time.monotonic()<until:
                    with db.connect() as c:
                        row=dict(c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone())
                    if row['status']!='running' and not self.fixture.store.active_tasks:return row
                    time.sleep(.01)
                self.fail('cloud job did not finish')
            with patch.object(llm,'chat',side_effect=['{"scenes":["出门","回家"]}',llm.LLMError('offline')]):
                self.assertEqual(finish(llm.start_job(vid,[pid]))['failed'],1)
            self.fixture.attach()
            with db.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0],1)
            with patch.object(llm,'chat',side_effect=['他慢慢地出门。'*30,'他慢慢地回家。'*30,'{"passed":true,"issues":[]}','{"passed":true,"issues":[]}']) as call:
                self.assertEqual(finish(llm.start_job(vid,[pid]))['done'],1)
                self.assertEqual(call.call_count,4)
            self.assertFalse(config.DB_PATH.exists())

    def test_ambiguous_upload_retry_finds_original(self):
        client = self.fixture.store.client
        create = client.create
        def ambiguous(*args, **kwargs):
            create(*args, **kwargs)
            raise drive.DriveError('reply lost')
        with patch.object(client, 'create', side_effect=ambiguous):
            with self.assertRaises(drive.DriveError):
                cloud_books.upload('novel.txt', self.raw)
        item = cloud_books.upload('novel.txt', self.raw)
        self.assertTrue(item['existing'])
        self.assertEqual(len(self.fixture.remote.files), 1)

    def test_session_settings_and_cloud_import_endpoints(self):
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close); self.addCleanup(http.shutdown)
        base = f'http://127.0.0.1:{http.server_port}'
        client = test_auth.Client(base)
        self.assertEqual(client.login(password='test-token')[0], 200)
        self.assertEqual(client.call('GET','/api/admin/system')[0], 200)
        for source,target in [('/update','/settings#updates'),('/operations','/settings#files')]:
            req=urllib.request.Request(base+source,headers={'Cookie':client.cookie,'X-Page-Navigation':'1'})
            with urllib.request.urlopen(req) as response:
                self.assertEqual(response.headers['X-Page-Target'],target)
                self.assertIn(b'id="settingsLoading"',response.read())
        with patch.multiple(config, LLM_BASE_URL='http://localhost:1/v1', LLM_API_KEY='test', LLM_MODEL='test', LLM_STREAM=True):
            self.assertEqual(client.call('PUT','/api/admin/settings', {'LLM_STREAM':'0'})[0], 200)
            self.assertFalse(config.LLM_STREAM)
            code, uploaded = client.call('POST','/api/admin/system/books', {'name':'novel.txt','data':base64.b64encode(self.raw).decode()})
            self.assertEqual(code, 200, uploaded)
            with patch('novel_blind_eval.novel.chapters', return_value=['chapter']*5), patch('novel_blind_eval.novel.import_content', return_value=2) as importer:
                code, result = client.call('POST','/api/admin/system/import', {'file_id':uploaded['id'], 'n':2})
                self.assertEqual(code, 200, result)
                until = time.monotonic()+5
                while time.monotonic()<until:
                    with db.connect() as c:
                        status = c.execute('SELECT status FROM jobs WHERE id=?',(result['job_id'],)).fetchone()[0]
                    if status != 'running': break
                    time.sleep(.01)
                self.assertEqual(status, 'finished')
                self.assertEqual(importer.call_args.args[1], self.raw)
            self.assertEqual(client.call('POST','/api/admin/settings/model-test', {'background':True}, {'X-CSRF-Token':''})[0],403)


class ReviewedWritingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_generation.GenerationTest()
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.vid, self.pid = self.fixture.vid, self.fixture.pids[0]
        with db.connect() as c:
            c.execute("UPDATE variants SET workflow='reviewed',pre_steps='[]',post_steps='[]' WHERE id=?", (self.vid,))
        self.config = patch.multiple(config, CHAPTER_CHARS=200, EXCERPT_CHARS=100)
        self.config.start(); self.addCleanup(self.config.stop)

    def answer(self, value):
        llm._usage.calls = getattr(llm._usage, 'calls', 0)+1
        llm._usage.tokens = getattr(llm._usage, 'tokens', 0)+10
        if isinstance(value, Exception): raise value
        return value

    def test_network_failure_resumes_saved_stages_then_fill_is_zero_calls(self):
        answers = iter(['{"scenes":["出门","回家"]}', '他慢慢走在街上。'*20, llm.LLMError('offline')])
        with patch.object(llm, 'chat', side_effect=lambda *a,**k:self.answer(next(answers))) as chat:
            first = self.fixture.finish(llm.start_job(self.vid,[self.pid]))
        self.assertEqual((first['failed'], first['calls']), (1,3))
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0],2)
        answers = iter(['他终于回到了家里。'*20,'{"passed":true,"issues":[]}','{"passed":true,"issues":[]}'])
        with patch.object(llm,'chat',side_effect=lambda *a,**k:self.answer(next(answers))) as chat:
            second = self.fixture.finish(llm.start_job(self.vid,[self.pid]))
            self.assertEqual((second['done'],second['calls']), (1,3))
            self.assertEqual(self.fixture.finish(llm.start_job(self.vid,[self.pid]))['total'],0)
            self.assertEqual(chat.call_count,3)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM generation_runs WHERE status='finished'").fetchone()[0],1)
            self.assertIn('reviewed-v1',c.execute('SELECT generation FROM texts').fetchone()[0])

    def test_failed_final_review_does_not_publish_and_manual_retry_starts_new_run(self):
        answers = ['{"scenes":["出门","回家"]}', '他走在街上。'*30,'他回到家里。'*30,
                   '{"passed":false,"issues":["人物瞬移"]}','他慢慢走回家里。'*40,'{"passed":false,"issues":["因果矛盾"]}']
        values = iter(answers)
        with patch.object(llm,'chat',side_effect=lambda *a,**k:self.answer(next(values))):
            self.assertEqual(self.fixture.finish(llm.start_job(self.vid,[self.pid]))['failed'],1)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT status FROM generation_runs').fetchone()[0],'rejected')
        values = iter(['{"scenes":["出门","回家"]}', '他走在街上。'*30,'他回到家里。'*30,
                       '{"passed":true,"issues":[]}','{"passed":true,"issues":[]}'])
        with patch.object(llm,'chat',side_effect=lambda *a,**k:self.answer(next(values))) as chat:
            self.assertEqual(self.fixture.finish(llm.start_job(self.vid,[self.pid]))['done'],1)
            self.assertEqual(chat.call_count,5)

    def test_workflow_change_requires_new_version_and_invalid_outline_stops(self):
        with db.connect() as c:
            v = db.row(c.execute('SELECT * FROM variants WHERE id=?',(self.vid,)).fetchone())
        self.assertNotEqual(llm.generation_record(v, {'text':'task'}),llm.generation_record({**v,'workflow':'classic'},{'text':'task'}))
        with patch.object(llm,'chat',return_value='not JSON') as chat:
            self.assertEqual(self.fixture.finish(llm.start_job(self.vid,[self.pid]))['failed'],1)
            self.assertEqual(chat.call_count,1)

    def test_changed_default_length_archives_result_using_original_task_fingerprint(self):
        def generate(v,p):
            self.assertEqual(llm.target_chars(p),200)
            config.CHAPTER_CHARS=1000
            self.assertEqual(llm.target_chars(p),200)
            return '片段','正文',False
        with patch.object(llm,'generate',side_effect=generate):
            self.assertEqual(self.fixture.finish(llm.start_job(self.vid,[self.pid]))['done'],1)
        with db.connect() as c:
            self.assertEqual(tuple(c.execute('SELECT active,archived FROM texts').fetchone()),(0,1))
