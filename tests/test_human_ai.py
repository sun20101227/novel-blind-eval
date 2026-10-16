"""On-demand human/AI comparisons with synthetic text, model replies and Drive."""
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_auth
import test_cloud
from account_fixture import reader_session
from novel_blind_eval import arena, config, db, experiments, llm, server, stats, textutil, trainset, human_ai_tasks

SOURCE = '她站在门外，没有立即敲门。里面传来熟悉的脚步声。\n\n' * 25
PROMPT = '都市，第三人称。她返家后在门外迟疑，听见亲人走近，终于敲门。'
DRAFT = '门内有人走近，她的手悬在半空，终于落在门板上。\n\n' * 25
ENDPOINT = dict(model='synthetic', base_url='http://localhost:1/v1', key='fake')


class HumanAITest(unittest.TestCase):
    def storage(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp.name)/'arena.db'))
        db.init()

    def setUp(self):
        self.storage()
        self.enterContext(patch.multiple(config, PRIVATE=False, ACCESS_TOKEN='', RATE_LIMIT_PER_MIN=100000,
                                         ARENA_REVEAL=True, ARENA_MIN_SECONDS=20, CONT_MAX_CHARS=5000))
        self.enterContext(patch.object(llm, 'endpoint', return_value=ENDPOINT))
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
            vid = c.execute("SELECT id FROM variants WHERE kind='human' ORDER BY id LIMIT 1").fetchone()[0]
            pid = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by,created_at) VALUES(?,?,?,?,?,?)",
                            ('公共真人片段', 'public-book#1', 1, 'standard', '{}', db.now())).lastrowid
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars,created_at) VALUES(?,?,?,?,?,?)',
                      (pid, vid, SOURCE, SOURCE, textutil.nchars(SOURCE), db.now()))
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.client = self.reader()

    def reader(self):
        client = test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')
        client.cookie, client.csrf, client.pid = reader_session()
        # Cloud fixture permits administrators without a configured invitation token.
        with db.connect() as c:
            c.execute("UPDATE users SET role='admin' WHERE participant_id=?", (client.pid,))
        return client

    def prepared(self, key):
        code, out = self.client.call('POST', '/api/human-ai', {'request_key': key})
        if code == 202 and out['task']['status'] == 'queued':
            human_ai_tasks.process(out['task']['id'])
            code, out = self.client.call('POST', '/api/human-ai', {'request_key': key})
        return code, out

    def create(self):
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as chat:
            status, result = self.prepared('human-ai-test')
        self.assertEqual(status, 200, result)
        self.assertEqual(chat.call_count, 2)
        first, second = chat.call_args_list
        self.assertIn(SOURCE.strip(), first.args[0][-1]['content'])
        self.assertNotIn(SOURCE.strip(), second.args[0][-1]['content'])
        self.assertIn(PROMPT, second.args[0][-1]['content'])
        self.assertIn(f'约{textutil.nchars(SOURCE)}字', second.args[0][-1]['content'])
        self.assertEqual(second.kwargs['ep'], ENDPOINT)
        battle = result['battle']
        self.assertEqual({battle['a']['content'], battle['b']['content']}, {SOURCE.strip(), DRAFT.strip()})
        self.assertTrue(result['blind'])
        self.assertNotIn('prompt', result)
        self.assertEqual(battle['intro'], '')
        self.assertNotIn('public-book', json.dumps(result, ensure_ascii=False))
        self.assertNotIn(PROMPT, json.dumps(result, ensure_ascii=False))
        return battle

    def test_vote_binding_retry_and_complete_fragments(self):
        battle = self.create()
        vote = dict(a=battle['a']['id'], b=battle['b']['id'], winner='a', seconds=60,
                    highlights=[dict(side='a', quote=battle['a']['content'][:10], kind='human')])
        self.assertEqual(self.reader().call('POST', '/api/battle', vote)[0], 410)
        with db.connect() as c:
            c.execute('UPDATE issues SET issued_at=issued_at-120')
        status, result = self.client.call('POST', '/api/battle', vote)
        self.assertEqual(status, 200, result)
        self.assertEqual({result['reveal'][s]['human'] for s in ('a', 'b')}, {True, False})
        self.assertTrue(result['counted'])
        self.assertFalse(result['ranked'])
        self.assertEqual(self.client.call('POST', '/api/battle', vote), (200, result))
        self.assertEqual(self.client.call('POST', '/api/battle', {**vote, 'winner': 'b'})[0], 409)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM battles').fetchone()[0], 1)
            db.archive_stale(c)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE id IN (?,?) AND archived=0',
                                       (battle['a']['id'], battle['b']['id'])).fetchone()[0], 2)

    def test_public_samples_stay_out_of_all_public_and_training_paths(self):
        before = self.client.call('GET', '/api/results')[1]
        battle = self.create()
        self.assertEqual(self.client.call('GET', '/api/results')[1], before)
        ids = {battle[s]['id'] for s in ('a', 'b')}
        with db.connect() as c:
            pid = c.execute('SELECT premise_id FROM texts WHERE id=?', (battle['a']['id'],)).fetchone()[0]
            ai = c.execute('SELECT id FROM variants WHERE internal=1').fetchone()[0]
            regular = c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt','regular','approved')").lastrowid
            # Even accidental activation by an administrator cannot put these
            # premises into public generation, issuance, analytics or exports.
            c.execute('UPDATE premises SET active=1 WHERE id=?', (pid,))
            c.execute("UPDATE premises SET active=0 WHERE mode='standard'")
            self.assertIsNone(arena.pick(c, 'fresh-reader'))
            self.assertEqual(llm.generation_plan(c, regular)['total'], 0)
            self.assertEqual(experiments.generation_request(c, None, [regular], None)[1], [])
            with self.assertRaises(ValueError):
                llm.generation_plan(c, ai)
            with self.assertRaises(experiments.ExperimentError):
                experiments.generation_request(c, None, [regular], [pid])
            # Include real counted feedback so exclusion is tested beyond empty tables.
            c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,quality_source) "
                      "VALUES(?,?,?,?,'a','issued-v1')", (self.client.pid,pid,battle['a']['id'],battle['b']['id']))
            for tid in ids:
                c.execute('INSERT INTO judgments(participant_id,text_id,human,read) VALUES(?,?,1,1)', (self.client.pid,tid))
            self.assertEqual(trainset.text_scores(c, 1), [])
            self.assertEqual(stats.preferences(c)['n_judgments'], 0)
            for purpose in ('ranking', 'feedback', 'training'):
                snap = db.snapshot(c)
                try:
                    db.prepare_snapshot(snap, purpose)
                    self.assertEqual(snap.execute('SELECT COUNT(*) FROM texts WHERE premise_id=? AND archived=0',
                                                  (pid,)).fetchone()[0], 0)
                finally:
                    snap.close()
            c.execute('UPDATE texts SET active=0')
        other = self.reader()
        for path in ('/api/next', '/api/battle'):
            self.assertTrue(other.call('GET', path)[1]['done'])
        for path in ('/api/variants', '/api/results', '/api/arena'):
            status, out = other.call('GET', path)
            self.assertEqual(status, 200, out)
            self.assertNotIn('人工仿写 AI', json.dumps(out, ensure_ascii=False))
        exported = other.call('GET', '/api/export')[1]
        self.assertFalse(ids & {t['id'] for t in exported['texts']})
        self.assertFalse(exported['battles'])
        status, plans = self.client.call('GET', '/api/admin/generation')
        self.assertEqual(status, 200, plans)
        self.assertTrue(all(p['variant_id'] != ai and p['total'] == 0 for p in plans['plans']))

    def test_invalid_or_failed_generation_never_creates_half_a_battle(self):
        with db.connect() as c:
            before = {table: c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                      for table in ('premises', 'texts', 'issues')}
        with patch.object(llm, 'chat') as chat:
            for content in (None, {}, 17, '', '短片段', '字'*5001):
                status, _ = self.client.call('POST', '/api/human-ai', {'content': content})
                self.assertEqual(status, 400)
            chat.assert_not_called()
        for index, (replies, code) in enumerate((([llm.Blocked('没有正文')],502), ([PROMPT,llm.LLMError('offline')],502),
                              ([PROMPT,'短。','仍然很短。'],422))):
            with patch.object(llm, 'chat', side_effect=replies):
                status, result = self.prepared(f'failure-retry-{index}')
                self.assertEqual(status, 202, result)
                self.assertIn(result['task']['status'], ('failed', 'uncertain'))
            with db.connect() as c:
                for table in ('premises', 'texts', 'issues'):
                    self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], before[table])
                c.execute('DELETE FROM human_ai_requests')
                c.execute('DELETE FROM human_ai_public_fragments')
                c.execute('DELETE FROM human_ai_public_groups')
                c.execute('DELETE FROM human_ai_tasks')
                c.execute('DELETE FROM blind_calls')
                c.execute('DELETE FROM blind_cases')

    def test_public_protocol_rejects_source_and_keeps_prompt_private(self):
        status, result = self.client.call('POST', '/api/human-ai', {
            'request_key': 'bad-source', 'content': SOURCE, 'source': 'book-a', 'hidden_prompt': PROMPT,
        })
        self.assertEqual(status, 400)
        self.assertIn('盲测协议', result.get('error', ''))

    def test_request_key_replays_confirmed_battle_without_another_model_call(self):
        first = self.create()
        with patch.object(llm, 'chat') as chat:
            status, replay = self.client.call('POST', '/api/human-ai', {'request_key': 'human-ai-test'})
        self.assertEqual(status, 200, replay)
        self.assertEqual(replay['battle'], first)
        chat.assert_not_called()

    def test_unknown_result_cannot_be_rebilled_by_same_or_new_key(self):
        with patch.object(llm, 'chat', side_effect=TimeoutError()):
            self.assertEqual(self.prepared('unknown')[1]['task']['status'], 'uncertain')
        with patch.object(llm, 'chat') as chat:
            for key in ('unknown', 'different'):
                self.assertEqual(self.client.call('POST', '/api/human-ai', {'request_key': key})[1]['task']['status'], 'uncertain')
        chat.assert_not_called()

    def test_extraction_and_generation_keep_distinct_frozen_endpoints(self):
        from novel_blind_eval import models
        analysis = dict(ENDPOINT, model='synthetic-analysis')
        def resolve(v=None, purpose='generation'):
            return analysis if purpose == 'analysis' else None
        with patch.object(models, 'resolve', side_effect=resolve), patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as chat:
            status, result = self.prepared('separate-models')
        self.assertEqual(status, 200, result)
        self.assertEqual(chat.call_args_list[0].kwargs['ep'], analysis)
        self.assertEqual(chat.call_args_list[1].kwargs['ep'], ENDPOINT)

    def test_plot_logic_uses_hidden_extraction_and_replays_public_case(self):
        body = {'request_key': 'plot-case', 'candidates': [{'key': 'one', 'name': '因果清晰'}]}
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as chat:
            status, result = self.client.call('POST', '/api/admin/plot-logic/runs', body)
        self.assertEqual(status, 200, result)
        self.assertEqual(chat.call_count, 2)
        self.assertIn(SOURCE.strip(), chat.call_args_list[0].args[0][0]['content'])
        self.assertNotIn(SOURCE.strip(), chat.call_args_list[1].args[0][0]['content'])
        self.assertIn(PROMPT, chat.call_args_list[1].args[0][0]['content'])
        self.assertNotIn(PROMPT, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(SOURCE.strip(), json.dumps(result, ensure_ascii=False))
        with patch.object(llm, 'chat') as chat:
            replay = self.client.call('POST', '/api/admin/plot-logic/runs', body)
        self.assertEqual(replay[0], 200, replay)
        self.assertEqual(replay[1]['id'], result['id'])
        chat.assert_not_called()


class HumanAICloudTest(HumanAITest):
    def storage(self):
        self.fixture = test_cloud.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()
        self.source_file = self.fixture.store.client.create(
            'reader-book.txt', SOURCE.encode(), 'raw',
            properties={'uploader_user_id': '42', 'uploader_name': 'hidden-uploader',
                        'upload_source': 'user_web', 'uploader_id': 'other-reader'})

    def test_cloud_reconnect_keeps_battle_and_releases_task(self):
        battle = self.create()
        self.assertEqual(self.fixture.store.active_tasks, 0)
        self.fixture.attach()
        status, result = self.client.call('POST', '/api/battle', dict(a=battle['a']['id'],b=battle['b']['id'],winner='tie'))
        self.assertEqual(status, 200, result)
        self.assertIn('reveal', result)
        self.assertFalse(config.DB_PATH.exists())

    def test_slow_book_read_releases_database_for_other_http_requests(self):
        from novel_blind_eval import cloud_books
        entered, release = threading.Event(), threading.Event()
        original = cloud_books.read
        response = []
        def read(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise TimeoutError('fixture did not release')
            return original(*args, **kwargs)
        with patch.object(cloud_books, 'read', side_effect=read), patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            code, queued = self.client.call('POST', '/api/human-ai', {'request_key': 'slow-read'})
            self.assertEqual(code, 202)
            worker = threading.Thread(target=lambda: (human_ai_tasks.process(queued['task']['id']), response.append(self.client.call('POST', '/api/human-ai', {'request_key': 'slow-read'}))))
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.client.call('GET', '/api/me')[0], 200)
                self.assertFalse(response)
            finally:
                release.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(response[0][0], 200, response)


if __name__ == '__main__':
    unittest.main()
