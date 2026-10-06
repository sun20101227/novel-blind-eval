"""On-demand human/AI comparisons with synthetic text, model replies and Drive."""
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_auth
import test_cloud
from account_fixture import reader_session
from novel_blind_eval import arena, cloud, config, db, drive, experiments, llm, models, server, stats, textutil, trainset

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

    def create(self):
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as chat:
            status, result = self.client.call('POST', '/api/human-ai', {'content': SOURCE})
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
        self.assertEqual(result['prompt'], PROMPT)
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
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE archived=0').fetchone()[0], 2)

    def test_private_samples_stay_out_of_all_public_and_training_paths(self):
        before = self.client.call('GET', '/api/results')[1]
        battle = self.create()
        self.assertEqual(self.client.call('GET', '/api/results')[1], before)
        ids = {battle[s]['id'] for s in ('a', 'b')}
        with db.connect() as c:
            pid = battle['premise_id']
            ai = c.execute('SELECT id FROM variants WHERE internal=1').fetchone()[0]
            regular = c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt','regular','approved')").lastrowid
            # Even accidental activation by an administrator cannot put these
            # premises into public generation, issuance, analytics or exports.
            c.execute('UPDATE premises SET active=1 WHERE id=?', (pid,))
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
                    self.assertEqual(snap.execute('SELECT COUNT(*) FROM texts WHERE archived=0').fetchone()[0], 0)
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
        for replies, code in (([llm.Blocked('没有正文')],422), ([PROMPT,llm.LLMError('offline')],502),
                              ([PROMPT,'短。','仍然很短。'],502)):
            with patch.object(llm, 'chat', side_effect=replies):
                status, result = self.client.call('POST', '/api/human-ai', {'content': SOURCE})
                self.assertEqual(status, code, result)
            with db.connect() as c:
                for table in ('premises', 'texts', 'issues'):
                    self.assertEqual(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], before[table])


class HumanAICloudTest(HumanAITest):
    def storage(self):
        self.fixture = test_cloud.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()

    def test_cloud_reconnect_keeps_battle_and_releases_task(self):
        battle = self.create()
        self.assertEqual(self.fixture.store.active_tasks, 0)
        self.fixture.attach()
        status, result = self.client.call('POST', '/api/battle', dict(a=battle['a']['id'],b=battle['b']['id'],winner='tie'))
        self.assertEqual(status, 200, result)
        self.assertIn('reveal', result)
        self.assertFalse(config.DB_PATH.exists())

    def wait_for(self, condition, message):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(condition(), message)

    @staticmethod
    def model_reply(messages, *args, **kwargs):
        return PROMPT if '【小说片段开始】' in messages[-1]['content'] else DRAFT

    def test_background_generation_queue_allows_vote_then_next_private_battle(self):
        first = self.create()
        with db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,target_chars) VALUES('background story',600)").lastrowid
            vid = c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt','background','approved')").lastrowid
        entered, release = threading.Event(), threading.Event()

        def reply(messages, *args, **kwargs):
            if 'background story' in messages[-1]['content']:
                entered.set()
                if not release.wait(8):
                    raise TimeoutError('background model was not released')
            return self.model_reply(messages)

        # Patch transport, not chat: the real shared model queue must be used.
        with patch.multiple(config, LLM_CONCURRENCY=1, EXCERPT_CHARS=200), \
                patch.object(llm, '_legacy_chat', side_effect=reply), ThreadPoolExecutor(max_workers=1) as pool:
            job = llm.start_job(vid, [pid])
            try:
                self.assertTrue(entered.wait(3))
                pending = pool.submit(self.client.call, 'POST', '/api/human-ai', {'content': SOURCE})
                self.wait_for(lambda: bool(models._waiting), 'human battle did not queue behind background generation')
                self.assertFalse(pending.done())
                self.assertEqual(self.fixture.store.active_tasks, 2)
                status, vote = self.client.call('POST', '/api/battle',
                                               dict(a=first['a']['id'], b=first['b']['id'], winner='tie'))
                self.assertEqual(status, 200, vote)
                self.assertFalse(vote['ranked'])
                self.assertEqual(self.client.call('GET', '/api/results')[0], 200)
            finally:
                release.set()
                self.wait_for(lambda: job not in llm._active_jobs and not self.fixture.store.active_tasks,
                              'background job or human battle did not finish cleanup')
            status, result = pending.result(5)
            self.assertEqual(status, 200, result)
        second = result['battle']
        self.assertNotEqual(first['premise_id'], second['premise_id'])
        self.assertEqual(result['played'], 1)
        self.assertEqual(self.client.call('POST', '/api/battle',
                                         dict(a=second['a']['id'], b=second['b']['id'], winner='a'))[0], 200)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT done,failed FROM jobs WHERE id=?', (job,)).fetchone()[:], (1, 0))
            self.assertIsNone(arena.pick(c, 'another-reader'))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM premises WHERE mode='human_ai'").fetchone()[0], 2)
        self.assertEqual(self.fixture.store.active_tasks, 0)
        self.assertEqual(models._inflight, 0)
        self.assertFalse(models._waiting)

    def test_slow_private_save_waits_for_confirmation_without_blocking_rankings(self):
        before = self.client.call('GET', '/api/results')[1]
        entered, release = threading.Event(), threading.Event()
        save = self.fixture.store.client.save_primary

        def slow_save(data):
            entered.set()
            if not release.wait(8):
                raise TimeoutError('private checkpoint was not released')
            save(data)

        with patch.object(llm, '_legacy_chat', side_effect=self.model_reply), \
                patch.object(self.fixture.store.client, 'save_primary', side_effect=slow_save), \
                ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(self.client.call, 'POST', '/api/human-ai', {'content': SOURCE})
            try:
                self.assertTrue(entered.wait(3))
                rankings = pool.submit(self.client.call, 'GET', '/api/results').result(2)
                self.assertEqual(rankings, (200, before))
                self.assertFalse(pending.done(), 'must not acknowledge an unconfirmed battle')
                with db.read() as c:
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM premises WHERE mode='human_ai'").fetchone()[0], 0)
            finally:
                release.set()
            status, result = pending.result(5)
        self.assertEqual(status, 200, result)
        self.assertEqual(self.client.call('GET', '/api/results')[1], before)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE premise_id=?',
                                       (result['battle']['premise_id'],)).fetchone()[0], 2)
        self.assertEqual(self.fixture.store.active_tasks, 0)

    def test_cloud_save_failure_releases_task_and_allows_reconnect_retry(self):
        with patch.object(llm, '_legacy_chat', side_effect=self.model_reply), \
                patch.object(self.fixture.store.client, 'save_primary', side_effect=drive.DriveError('offline')):
            status, result = self.client.call('POST', '/api/human-ai', {'content': SOURCE})
        self.assertEqual(status, 503, result)
        self.assertEqual(self.fixture.store.active_tasks, 0)
        with self.assertRaises(cloud.Unavailable):
            db.read()
        self.fixture.attach()
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM premises WHERE mode='human_ai'").fetchone()[0], 0)
        self.create()
        self.assertTrue(self.client.call('GET', '/api/battle')[1]['done'])
        self.assertEqual(self.fixture.store.active_tasks, 0)

    def test_model_failure_after_queue_releases_slot_and_retry_stays_private(self):
        with patch.object(config, 'LLM_CONCURRENCY', 1), \
                patch.object(llm, '_legacy_chat', side_effect=[PROMPT, llm.LLMError('model offline')]), \
                ThreadPoolExecutor(max_workers=1) as pool:
            with models.slot():
                pending = pool.submit(self.client.call, 'POST', '/api/human-ai', {'content': SOURCE})
                self.wait_for(lambda: bool(models._waiting), 'human battle did not queue')
                self.assertFalse(pending.done())
            status, result = pending.result(5)
        self.assertEqual(status, 502, result)
        self.assertEqual(self.fixture.store.active_tasks, 0)
        self.assertEqual(models._inflight, 0)
        self.assertFalse(models._waiting)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM premises WHERE mode='human_ai'").fetchone()[0], 0)
        with patch.object(llm, '_legacy_chat', side_effect=self.model_reply):
            status, result = self.client.call('POST', '/api/human-ai', {'content': SOURCE})
        self.assertEqual(status, 200, result)
        with db.read() as c:
            self.assertIsNone(arena.pick(c, 'another-reader'))
            self.assertEqual(trainset.text_scores(c, 1), [])
        self.assertEqual(self.fixture.store.active_tasks, 0)


if __name__ == '__main__':
    unittest.main()
