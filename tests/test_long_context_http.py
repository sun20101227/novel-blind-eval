import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import test_auth
from account_fixture import reader_session
from novel_blind_eval import config, credentials, db, llm, server, cloud, runtime, long_context_arena as lc


class LongContextHttpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name) / 'http.db',
                                        PRIVATE=False, ADMIN_TOKEN='test-token', RATE_LIMIT_PER_MIN=100000))
        self.enterContext(patch.object(credentials, 'path', return_value=Path(tmp.name) / 'credentials.json'))
        self.enterContext(patch.object(llm, 'endpoint', return_value={'model': 'synthetic-http', 'base_url': 'http://localhost:1/v1', 'key': 'fixture'}))
        db.init()
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.url = f'http://127.0.0.1:{self.http.server_port}'
        self.admin = test_auth.Client(self.url)
        self.assertEqual(self.admin.login()[0], 200)
        self.reader = self.client()

    def client(self):
        client = test_auth.Client(self.url)
        client.cookie, client.csrf, _ = reader_session()
        return client

    def comparison(self):
        status, group = self.admin.call('POST', '/api/admin/long-context/comparisons',
                                      {'source': '雨夜的前文。', 'turns': 2, 'strategies': ['full', 'tail']})
        self.assertEqual(status, 200, group)
        with patch.object(llm, 'chat', side_effect=['第一章甲。', '第二章甲。', '第一章乙。', '第二章乙。']):
            for run in group['runs']:
                lc.run(run['id'])
        return group

    def test_reader_page_and_admin_routes_have_correct_permissions(self):
        self.assertEqual(self.reader.call('GET', '/long-arena')[0], 200)
        for path in ('/long-context', '/model-evolution', '/static/long-context.html', '/static/model-evolution.html', '/api/admin/long-context/dashboard'):
            self.assertEqual(self.reader.call('GET', path)[0], 403, path)
            self.assertEqual(self.admin.call('GET', path)[0], 200, path)
        self.assertEqual(test_auth.Client(self.url).call('POST', '/api/long-context/next', {})[0], 401)
        self.assertEqual(self.reader.call('POST', '/api/admin/long-context/comparisons', {})[0], 403)

    def test_staged_blind_review_binds_reader_and_rejects_duplicate_changes(self):
        group = self.comparison()
        self.assertEqual(self.reader.call('POST', '/api/long-context/next', {})[1], {'done': True})
        path = '/api/admin/long-context/comparisons/' + group['comparison_id'] + '/publish'
        self.assertEqual(self.reader.call('POST', path, {})[0], 403)
        self.assertEqual(self.admin.call('POST', path, {})[0], 200)
        status, first = self.reader.call('POST', '/api/long-context/next', {})
        self.assertEqual(status, 200, first)
        self.assertEqual(first['chapter'], 1)
        self.assertEqual(self.reader.call('POST', '/api/long-context/next', {})[1], first)
        for hidden in ('source', 'strategy', 'model', 'run_id', 'comparison_id', 'prompt', 'seed'):
            self.assertNotIn(hidden, json.dumps(first))
        scores = dict.fromkeys(lc.DIMENSIONS, 4)
        ballot = {'id': first['id'], 'a': scores, 'b': scores}
        self.assertEqual(self.client().call('POST', '/api/long-context/vote', ballot)[0], 403)
        for _ in range(2):
            self.assertEqual(self.reader.call('POST', '/api/long-context/vote', ballot), (200, {'counted': True}))
        changed = dict(ballot, a=dict(scores, causality=0))
        self.assertEqual(self.reader.call('POST', '/api/long-context/vote', changed)[0], 409)
        second = self.reader.call('POST', '/api/long-context/next', {})[1]
        self.assertEqual(second['chapter'], 2)
        self.assertIn(first['a']['content'], second['a']['previous'])
        self.assertIn(first['b']['content'], second['b']['previous'])
        detail = self.admin.call('GET', '/api/admin/long-context/runs/' + str(group['runs'][0]['id']))[1]
        self.assertEqual(detail['runs'][0]['reader_scores']['count'], 1)
        self.assertNotIn('第一章', json.dumps(detail, ensure_ascii=False))
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_reader_scores').fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM judgments').fetchone()[0], 0)

    def test_drive_activity_only_releases_acquired_counter(self):
        store, pool, lease = Mock(), Mock(), Mock()
        pool.reserve.return_value = lease
        with patch.object(config, 'STORAGE_BACKEND', 'drive'), patch.object(cloud, 'store', store), patch.object(runtime, 'background', return_value=pool):
            store.begin_task.side_effect = RuntimeError('not ready')
            with self.assertRaises(RuntimeError):
                lc.start(1)
            store.end_task.assert_not_called()
            lease.close.assert_called_once()
            store.begin_task.side_effect = None
            pool.run.side_effect = RuntimeError('executor closed')
            with self.assertRaises(RuntimeError):
                lc.start(1)
            store.end_task.assert_called_once()
            store.reset_mock()
            pool.run.side_effect = lambda lease, fn: fn()
            with patch.object(lc, 'run', side_effect=RuntimeError('model failed')):
                lc.start(1)
            store.end_task.assert_called_once()

    def test_split_is_immutable_over_http_and_cannot_cross_same_source(self):
        group = self.comparison()
        rid = group['runs'][0]['id']
        status, result = self.admin.call('POST', '/api/admin/long-context/comparisons',
                                        {'source': '雨夜的前文。', 'turns': 2, 'split': 'training'})
        self.assertEqual(status, 400, result)
        for method, path, body in (
            ('PUT', f'/api/admin/long-context/runs/{rid}', {'split': 'training'}),
            ('POST', f'/api/admin/long-context/runs/{rid}/steps/0/score', dict.fromkeys(lc.DIMENSIONS, 4) | {'split': 'training'}),
        ):
            self.assertIn(self.admin.call(method, path, body)[0], (400, 404))
        publish = '/api/admin/long-context/comparisons/' + group['comparison_id'] + '/publish'
        self.assertEqual(self.admin.call('POST', publish, {})[0], 200)
        item = self.reader.call('POST', '/api/long-context/next', {})[1]
        ballot = dict(id=item['id'], a=dict.fromkeys(lc.DIMENSIONS, 4), b=dict.fromkeys(lc.DIMENSIONS, 4))
        self.assertEqual(self.reader.call('POST', '/api/long-context/vote', dict(ballot, split='training'))[0], 400)
        self.assertEqual(self.reader.call('POST', '/api/long-context/vote', ballot)[0], 200)
        self.assertEqual(self.admin.call('PUT', f'/api/admin/long-context/runs/{rid}', {'split': 'training'})[0], 404)
        with db.connect() as c:
            self.assertEqual(json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (rid,)).fetchone()[0])['split'], 'evaluation')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_runs').fetchone()[0], 2)
