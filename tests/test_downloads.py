"""Download queue/API with synthetic text and fake Drive; no real books or LLMs."""
import json
import concurrent.futures
import os
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import cloud, cloud_books, config, db, downloads, drive, llm, server

TOKEN = 'synthetic-collector-token-123456'
TEXT = ('书名：合成测试作品\n作者：测试\n' + ''.join(f'第{i}章 夜归\n' + '这是测试生成的合成文本，窗外传来脚步声。' * 60 + '\n' for i in range(1, 7))).encode()


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        p = patch.dict(os.environ, NOVEL_COLLECTOR_URL='http://collector:8787', NOVEL_COLLECTOR_TOKEN=TOKEN)
        p.start(); self.addCleanup(p.stop)

    def submit(self, **updates):
        return downloads.submit({**dict(books=[{'url': 'https://books.example/book/1', 'title': '测试小说'}], rights_confirmed=True), **updates})['items'][0]['id']

    def item(self):
        return downloads.listing()['items'][0]

    def test_roundtrip_dedup_and_no_local_text_or_model_calls(self):
        sid = self.submit()
        self.assertEqual(self.submit(), sid)
        with patch.object(downloads, 'request', return_value=TEXT), patch.object(llm, 'chat') as model:
            self.assertTrue(downloads.tick())
            self.assertFalse(downloads.tick())
        model.assert_not_called()
        item = self.item()
        self.assertEqual(item['status'], 'saved')
        self.assertEqual(item['chapters'], 6)
        self.assertEqual(item['title'], '合成测试作品')
        self.assertEqual(item['file_name'], '合成测试作品.txt')
        self.assertEqual(cloud_books.read(item['file_id'])[1], TEXT)
        self.assertFalse(config.DB_PATH.exists())
        self.assertEqual(list(self.fx.root.rglob('*.txt')), [])
        self.assertEqual(cloud.store.active_tasks, 0)
        self.fx.attach()
        self.assertEqual(self.item()['status'], 'saved')

    def test_validation_and_atomic_batch(self):
        for books in [[], [dict(url='file:///etc/passwd')], [dict(url='https://a:b@books.example/1')],
                      [dict(url='https://books.example:9999/1')], [dict(url='https://books.example/1\n')],
                      [dict(url='https://books.example/1')] * 21,
                      [dict(url='https://books.example/1'), dict(url='invalid')]]:
            with self.subTest(books=books), self.assertRaises(server.ApiError):
                self.submit(books=books)
        with self.assertRaises(server.ApiError):
            downloads.submit(dict(books=[dict(url='https://books.example/1')], rights_confirmed=False))
        self.assertEqual(downloads.listing()['items'], [])

    def test_dry_run_disable_enable_and_interval(self):
        preview = downloads.submit(dict(books=[dict(url='https://books.example/one')], rights_confirmed=True, dry_run=True))
        self.assertTrue(preview['dry_run']); self.assertEqual(preview['new'], 1)
        self.assertEqual(downloads.listing()['items'], [])
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM download_events').fetchone()[0], 0)
        self.assertFalse(downloads.set_enabled(False)['enabled'])
        self.assertFalse(downloads.enabled())
        with self.assertRaises(server.ApiError): self.submit()
        self.assertFalse(downloads.tick())
        downloads.set_enabled(True)
        self.assertTrue(downloads.enabled())

    def test_authorization_and_event_log_are_persisted_without_payloads(self):
        sid = self.submit()
        with db.connect() as c:
            row = c.execute('SELECT rights_confirmed,rights_confirmed_at FROM download_jobs WHERE id=?', (sid,)).fetchone()
            self.assertEqual(row['rights_confirmed'], 1)
            self.assertTrue(row['rights_confirmed_at'])
            self.assertEqual([r['event'] for r in c.execute(
                'SELECT event FROM download_events WHERE job_id=? ORDER BY id', (sid,))], ['queued'])

        with patch.object(downloads, 'request', side_effect=RuntimeError('collector-token-and-body-must-not-be-stored')):
            self.assertFalse(downloads.tick())
        events = downloads.job_log(sid)['events']
        self.assertEqual([e['event'] for e in events], ['queued', 'running', 'failed'])
        joined = json.dumps(events, ensure_ascii=False)
        self.assertNotIn('collector-token', joined)
        self.assertNotIn('books.example', joined)

        downloads.action(sid, 'retry')
        with patch.object(downloads, 'request', return_value=TEXT):
            self.assertTrue(downloads.tick())
        self.assertEqual(downloads.listing()['items'][0]['status'], 'saved')
        self.assertEqual([e['event'] for e in downloads.job_log(sid)['events']],
                         ['queued', 'running', 'failed', 'retry', 'running', 'saved'])

    def test_configured_scheduler_pause_resume_and_due_window(self):
        state = downloads.set_schedule({'enabled': True, 'interval_seconds': 60})
        self.assertTrue(state['enabled']); self.assertFalse(state['paused'])
        self.assertEqual(state['interval_seconds'], 60)
        sid = self.submit(books=[dict(url='https://books.example/scheduled')])
        with patch.object(downloads, 'request', return_value=TEXT) as request:
            downloads.set_scheduler_paused(True)
            self.assertFalse(downloads.tick())
            request.assert_not_called()
            downloads.set_scheduler_paused(False)
            self.assertTrue(downloads.tick())
            self.assertFalse(downloads.tick())
            self.assertEqual(request.call_count, 1)
        self.assertEqual(downloads.listing()['items'][0]['id'], sid)
        self.assertEqual(downloads.listing()['items'][0]['status'], 'saved')

    def test_recovery_keeps_checkpoint_and_explicit_resume_releases_lease(self):
        sid = self.submit(books=[dict(url='https://books.example/recover')])
        with db.write(), db.connect() as c:
            c.execute("UPDATE download_jobs SET status='running',checkpoint='validated',lease_token='secret-lease',lease_until=?,message='采集中' WHERE id=?",
                      (time.time() + 600, sid))
        downloads.recover()
        item = downloads.listing()['items'][0]
        self.assertEqual(item['status'], 'interrupted')
        self.assertEqual(item['checkpoint'], 'validated')
        self.assertEqual(item['resume_count'], 0)
        with db.connect() as c:
            row = c.execute('SELECT lease_token,lease_until FROM download_jobs WHERE id=?', (sid,)).fetchone()
            self.assertEqual(row['lease_token'], '')
            self.assertEqual(row['lease_until'], 0)
        downloads.action(sid, 'resume')
        item = downloads.listing()['items'][0]
        self.assertEqual(item['status'], 'queued')
        self.assertEqual(item['checkpoint'], 'queued')
        self.assertEqual(item['resume_count'], 1)
        with patch.object(downloads, 'request', return_value=TEXT):
            self.assertTrue(downloads.tick())

    def test_operations_failure_alert_can_be_acknowledged_and_success_clears_streak(self):
        sid = self.submit(books=[dict(url='https://books.example/alert')])
        for attempt in range(3):
            with patch.object(downloads, 'request', side_effect=RuntimeError('collector secret')):
                self.assertFalse(downloads.tick())
            if attempt < 2:
                downloads.action(sid, 'retry')
        ops = downloads.operations_status()
        self.assertTrue(ops['alert']['active'])
        self.assertEqual(ops['alert']['streak'], 3)
        self.assertEqual(ops['alert']['total_failures'], 3)
        self.assertEqual(ops['alert']['last_code'], 'collector_failure')
        self.assertFalse(downloads.acknowledge_alert()['alert']['active'])
        downloads.action(sid, 'retry')
        with patch.object(downloads, 'request', return_value=TEXT):
            self.assertTrue(downloads.tick())
        ops = downloads.operations_status()
        self.assertEqual(ops['alert']['streak'], 0)
        self.assertEqual(ops['alert']['total_failures'], 3)
        self.assertFalse(ops['alert']['active'])

    def test_event_retention_and_expired_lease_are_bounded_and_fail_closed(self):
        sid = self.submit(books=[dict(url='https://books.example/retention')])
        with patch.object(downloads, 'EVENTS_PER_JOB', 3), patch.object(downloads, 'EVENTS_TOTAL', 4):
            for i in range(10):
                downloads._record(sid, 'synthetic-' + str(i), 'safe event')
            self.assertEqual(len(downloads.job_log(sid)['events']), 3)
            with db.connect() as c:
                self.assertLessEqual(c.execute('SELECT COUNT(*) FROM download_events').fetchone()[0], 4)
        with db.write(), db.connect() as c:
            c.execute("UPDATE download_jobs SET status='running',checkpoint='collecting',lease_token='expired',lease_until=? WHERE id=?",
                      (time.time() - 1, sid))
        with patch.object(downloads, 'request') as request:
            self.assertFalse(downloads.tick())
            request.assert_not_called()
        self.assertEqual(downloads.listing()['items'][0]['status'], 'interrupted')

    def test_admin_error_detail_is_actionable_and_redacted(self):
        sid = self.submit(books=[dict(url='https://books.example/detail')])
        with patch.object(downloads, 'request', side_effect=RuntimeError('collector-token-and-url')):
            self.assertFalse(downloads.tick())
        detail = downloads.job_error(sid)
        self.assertEqual(detail['error_code'], 'collector_failure')
        self.assertEqual(detail['stage'], 'collector')
        self.assertTrue(detail['retryable'])
        self.assertRegex(detail['error_id'], r'^[a-f0-9]{12}$')
        self.assertNotIn('collector-token', json.dumps(detail, ensure_ascii=False))
        self.assertNotIn('books.example', json.dumps(detail, ensure_ascii=False))

    def test_one_click_recovery_is_idempotent_and_skips_uncertain_checkpoint(self):
        safe = self.submit(books=[dict(url='https://books.example/safe')])
        uncertain = self.submit(books=[dict(url='https://books.example/uncertain')])
        with db.write(), db.connect() as c:
            c.execute("UPDATE download_jobs SET status='running',checkpoint='collecting',lease_until=? WHERE id=?", (time.time() - 1, safe))
            c.execute("UPDATE download_jobs SET status='interrupted',checkpoint='validated' WHERE id=?", (uncertain,))
        result = downloads.recover_all({'request_id': 'recover-request-0001'})
        self.assertEqual(result['recovered'], 1)
        self.assertEqual(downloads.listing()['items'][1]['status'], 'queued')
        self.assertEqual(downloads.listing()['items'][0]['status'], 'interrupted')
        self.assertEqual(downloads.recover_all({'request_id': 'recover-request-0001'}), result)
        second = downloads.recover_all({'request_id': 'recover-request-0002'})
        self.assertEqual(second['recovered'], 0)

    def test_request_interval_blocks_second_claim_before_collector_call(self):
        first = self.submit(books=[dict(url='https://books.example/first')])
        self.submit(books=[dict(url='https://books.example/second')])
        with patch.dict(os.environ, NOVEL_DOWNLOAD_INTERVAL_SECONDS='60'):
            with patch.object(downloads, 'request', return_value=TEXT) as request:
                self.assertTrue(downloads.tick())
                self.assertFalse(downloads.tick())
                self.assertEqual(request.call_count, 1)
        self.assertEqual(downloads.listing()['items'][1]['id'], first)

    def test_synthetic_hot_discovery_to_public_cloud_library_preserves_source(self):
        downloads.configure_discovery({'sources': [{
            'id': 'synthetic-hot', 'name': '合成热门来源', 'adapter': 'collector-discover-v1',
            'enabled': True, 'rights_scope': '测试来源已授权公共评测', 'category': 'synthetic-hot',
            'interval_seconds': 300, 'max_batch': 5, 'update_existing': True,
        }]})
        with patch.object(downloads, 'request_json', return_value={'items': [
            {'item_id': 'book-1', 'title': '合成热门书', 'url': 'https://books.example/hot/1'},
        ]}) as discover:
            result = downloads.discover_due()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['discovered'], 1)
        self.assertEqual(result['queued'], 1)
        discover.assert_called_once_with('/discover', {'category': 'synthetic-hot', 'limit': 5})
        item = downloads.listing()['items'][0]
        self.assertEqual(item['source_id'], 'synthetic-hot')
        self.assertEqual(item['source_item_id'], 'book-1')
        with patch.object(downloads, 'request', return_value=TEXT):
            self.assertTrue(downloads.tick())
        saved = downloads.listing()['items'][0]
        self.assertEqual(saved['status'], 'saved')
        remote = self.fx.remote.files[saved['file_id']]
        self.assertEqual(remote['appProperties']['upload_source'], 'discovery')
        self.assertEqual(remote['appProperties']['source_id'], 'synthetic-hot')
        self.assertEqual(remote['appProperties']['source_item_id'], 'book-1')

        with db.write(), db.connect() as c:
            c.execute('UPDATE download_sources SET next_run_at=0')
        with patch.object(downloads, 'request_json', return_value={'items': [
            {'item_id': 'book-1', 'title': '合成热门书（更新）', 'url': 'https://books.example/hot/1'},
        ]}):
            refreshed = downloads.discover_due()
        self.assertEqual(refreshed['queued'], 1)
        self.assertEqual(downloads.listing()['items'][0]['status'], 'queued')

    def test_concurrent_duplicate_submissions_share_one_durable_job(self):
        body = dict(books=[dict(url='https://books.example/concurrent')], rights_confirmed=True)
        def submit_once():
            return downloads.submit(body)['items'][0]['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: submit_once(), range(8)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(downloads.listing()['items']), 1)

    def test_claim_lease_and_dedup_are_not_exposed(self):
        sid = self.submit(books=[dict(url='https://books.example/locked')])
        with patch.object(downloads, 'request', return_value=TEXT):
            self.assertTrue(downloads.tick())
        item = downloads.listing()['items'][0]
        self.assertEqual(item['status'], 'saved')
        self.assertEqual(item['checkpoint'], 'saved')
        self.assertNotIn('lease_token', item)
        self.assertNotIn('lease_until', item)
        self.assertEqual(self.submit(books=[dict(url='https://books.example/locked')]), sid)

    def test_cancel_retry_and_queue_limit(self):
        sid = self.submit()
        downloads.action(sid, 'cancel')
        self.assertEqual(self.item()['status'], 'cancelled')
        with patch.object(downloads, 'MAX_PENDING', 0), self.assertRaises(server.ApiError):
            downloads.action(sid, 'retry')
        downloads.action(sid, 'retry')
        self.assertEqual(self.item()['status'], 'queued')
        with patch.object(downloads, 'MAX_PENDING', 1), self.assertRaises(server.ApiError):
            self.submit(books=[dict(url='https://books.example/book/2')])

    def test_failure_retry_and_reconnect_recovery(self):
        sid = self.submit()
        with patch.object(downloads, 'request', side_effect=RuntimeError('private-token-message')):
            self.assertFalse(downloads.tick())
        self.assertEqual(self.item()['status'], 'failed')
        self.assertNotIn('private-token', self.item()['message'])
        downloads.action(sid, 'retry')
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET status='running' WHERE id=?", (sid,))
        self.fx.attach()
        self.assertEqual(self.item()['status'], 'interrupted')
        downloads.action(sid, 'retry')
        with patch.object(downloads, 'request', return_value=TEXT):
            downloads.tick()
        self.assertEqual(self.item()['status'], 'saved')
        with self.assertRaises(server.ApiError):
            downloads.action(sid, 'retry')

    def test_reject_html_and_invalid_utf8(self):
        sid = self.submit()
        for raw in [b'', b'<html>challenge</html>', b'\xff\xfe', b'\x00junk']:
            if self.item()['status'] == 'failed':
                downloads.action(sid, 'retry')
            with patch.object(downloads, 'request', return_value=raw):
                downloads.tick()
            self.assertEqual(self.item()['status'], 'failed')
        self.assertEqual(self.fx.remote.files, {})

    def test_save_error_and_ambiguous_commit_never_report_success(self):
        sid = self.submit()
        with patch.object(downloads, 'request', return_value=TEXT), patch.object(cloud_books, 'reconcile_original', side_effect=drive.DriveError('offline')):
            downloads.tick()
        self.assertEqual(self.item()['status'], 'interrupted')
        with self.assertRaises(server.ApiError):
            downloads.action(sid, 'retry')
        downloads.action(sid, 'reconcile')
        self.fx.remote.ambiguous = True
        with patch.object(downloads, 'request') as request:
            self.assertFalse(downloads.tick())
            request.assert_not_called()
        self.assertFalse(cloud.store.ready())
        self.fx.remote.ambiguous = False
        self.fx.attach()
        # Remote confirmed neither to caller nor UI; reconcile remote truth on reconnect.
        self.assertIn(self.item()['status'], ('saved', 'interrupted'))
        self.assertEqual(cloud.store.active_tasks, 0)

    def test_only_one_worker_can_claim_a_task(self):
        self.submit()
        entered, release = threading.Event(), threading.Event()
        def download(*args):
            entered.set(); release.wait(5); return TEXT
        with patch.object(downloads, 'request', side_effect=download) as request:
            t = threading.Thread(target=downloads.tick)
            t.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(downloads.tick())
                with self.assertRaises(cloud.Unavailable):
                    self.fx.attach()
            finally:
                release.set(); t.join(5)
            self.assertEqual(request.call_count, 1)

    def test_http_admin_boundary_and_real_collector_protocol(self):
        class Collector(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(s):
                if s.headers.get('Authorization') != 'Bearer ' + TOKEN:
                    s.send_error(401); return
                body = json.loads(s.rfile.read(int(s.headers['Content-Length'])))
                assert body['url'].startswith('https://books.example/')
                s.send_response(200); s.send_header('Content-Type', 'text/plain; charset=utf-8')
                s.send_header('Content-Length', str(len(TEXT))); s.end_headers(); s.wfile.write(TEXT)
        collector = ThreadingHTTPServer(('127.0.0.1', 0), Collector)
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        for service in (collector, http):
            threading.Thread(target=service.serve_forever, daemon=True).start()
            self.addCleanup(service.server_close); self.addCleanup(service.shutdown)
        client = test_auth.Client(f'http://127.0.0.1:{http.server_port}')
        base = '/api/admin/system/downloads'
        self.assertEqual(client.call('GET', base)[0], 401)
        self.assertEqual(client.call('GET', base + '/missing/log')[0], 401)
        self.assertEqual(client.call('GET', base + '/schedule')[0], 401)
        body = dict(books=[dict(url='https://books.example/book/1')], rights_confirmed=True)
        self.assertEqual(client.call('POST', base, body)[0], 401)
        headers = {'X-Admin-Token': config.ADMIN_TOKEN}
        self.assertEqual(client.call('POST', base, body, {**headers, 'Origin': 'https://untrusted.example'})[0], 403)
        with patch.dict(os.environ, NOVEL_COLLECTOR_URL=f'http://127.0.0.1:{collector.server_port}'):
            code, result = client.call('POST', base, body, headers)
            self.assertEqual(code, 200, result)
            sid = result['items'][0]['id']
            self.assertTrue(downloads.tick())
        code, result = client.call('GET', base, headers=headers)
        self.assertEqual(code, 200, result)
        self.assertEqual(result['items'][0]['status'], 'saved')
        code, schedule = client.call('GET', base + '/schedule', headers=headers)
        self.assertEqual(code, 200, schedule)
        code, schedule = client.call('PUT', base + '/schedule', {'enabled': True, 'interval_seconds': 30}, headers)
        self.assertEqual(code, 200, schedule)
        self.assertEqual(schedule['interval_seconds'], 30)
        code, operations = client.call('GET', base + '/ops', headers=headers)
        self.assertEqual(code, 200, operations)
        self.assertIn('worker_alive', operations)
        code, acknowledged = client.call('POST', base + '/ops/ack-alert', {}, headers)
        self.assertEqual(code, 200, acknowledged)
        code, log = client.call('GET', f'{base}/{sid}/log', headers=headers)
        self.assertEqual(code, 200, log)
        self.assertEqual([e['event'] for e in log['events']], ['queued', 'running', 'saved'])
        self.assertNotIn(TOKEN, json.dumps(log, ensure_ascii=False))
        file_id = result['items'][0]['file_id']
        code, preview = client.call('POST', '/api/admin/system/books/preview', dict(file_id=file_id), headers)
        self.assertEqual(code, 200, preview)
        self.assertEqual(preview['chapters'], 6)


if __name__ == '__main__':
    unittest.main()
