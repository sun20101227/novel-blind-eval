"""Actual worker/state transitions; model transport remains synthetic and offline."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, credentials, db, evolution, evolution_runtime as evaluation, evolution_worker as worker, llm, runtime


class ContinuousEvolution(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.patches = [patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=root / 'test.db', BACKUP_DIR=root / 'backups',
                                      LLM_BASE_URL='http://127.0.0.1:1/v1', LLM_MODEL='synthetic', LLM_API_KEY='synthetic-key', OTHER_LLM_API_KEY='synthetic-key'),
                        patch.object(credentials, 'path', return_value=root / 'secrets.json')]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(worker.stop)
        db.init()
        self.user = {'id': 1, 'username': 'admin', 'role': 'admin'}
        with db.connect() as c:
            self.base = c.execute("INSERT INTO variants(kind,name,status,system_prompt) VALUES('prompt','基线','approved','BASELINE')").lastrowid
            self.dev = c.execute("INSERT INTO premises(text,source,genre) VALUES('开发情境','development-book','fiction')").lastrowid
            self.hold = c.execute("INSERT INTO premises(text,source,genre) VALUES('HOLDOUT_SECRET','unseen-book','fiction')").lastrowid
            self.text = c.execute("INSERT INTO texts(premise_id,variant_id,content,source_note) VALUES(?,?,?,?)", (self.dev, self.base, '历史正文' * 20, '开发情境')).lastrowid
            self.feedback(c, 'reader1')
            ds = evolution.create_holdout(c, self.user, {'premise_ids': [self.hold]})
            self.hid = ds['dataset']['id']
            evolution.approve_dataset(c, self.user, self.hid)
            worker.configure(c, self.user, dict(enabled=True, base_variant_id=self.base, holdout_dataset_id=self.hid, max_cases=1, interval_seconds=1))
        self.requests = []

    def feedback(self, c, participant):
        c.execute("INSERT INTO judgments(participant_id,text_id,human,read,comment,quality_source,split,created_at) VALUES(?,?,1,1,'少用解释句','issued-v1','development',?)", (participant, self.text, db.now()))

    def reply(self, messages, **kwargs):
        self.requests.append(messages)
        llm._usage.tokens = 12
        instruction = messages[0]['content']
        if '提出可复用小说写作策略' in instruction:
            self.assertNotIn('HOLDOUT_SECRET', json.dumps(messages))
            return json.dumps({'name': '候选', 'system_prompt': 'CANDIDATE', 'workflow': 'classic'})
        if '对两篇匿名小说' in instruction:
            pair = json.loads(messages[1]['content'])
            return json.dumps({side: {d: 4 if pair[side].startswith('候选') else 2 for d in evaluation.DIMENSIONS} for side in ('A', 'B')})
        return ('候选正文。' if instruction == 'CANDIDATE' else '基础正文。') * 40

    def last(self):
        with db.read() as c:
            row = c.execute('SELECT id FROM evolution_runs ORDER BY id DESC LIMIT 1').fetchone()
            return evaluation.load(c, row[0]) if row else (None, {})

    def wait_count(self, count):
        end = time.monotonic() + 7
        while time.monotonic() < end:
            with db.read() as c:
                done = c.execute("SELECT COUNT(*) FROM evolution_runs WHERE status='succeeded'").fetchone()[0]
            if done >= count and not worker._lock.locked():
                return
            time.sleep(.02)
        self.fail(str(self.last()))

    def test_real_worker_runs_twice_from_new_human_feedback_without_manual_trigger(self):
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.start()
            self.wait_count(1)
            first, state = self.last()
            with db.connect() as c:
                self.assertIsNone(worker.status(c)['runs'][0]['plan_id'])
                managed = dict(state, plan_id='independent-plan')
                c.execute('UPDATE evolution_runs SET checkpoint=? WHERE id=?', (json.dumps(managed), first['id']))
                self.assertEqual(worker.status(c)['runs'][0]['plan_id'], 'independent-plan')
                c.execute('UPDATE evolution_runs SET checkpoint=? WHERE id=?', (json.dumps(state), first['id']))
            self.assertFalse(state['assessment']['quality_proven'])
            self.assertTrue(state['assessment']['eligible'])
            self.assertTrue(state['offline_run_id'])
            with db.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM variants').fetchone()[0], 2)
                self.feedback(c, 'reader2')
            self.wait_count(2)
            worker.stop()
            self.assertEqual(calls.call_count, 8)
            self.assertFalse(worker._worker.is_alive())
            before = calls.call_count
            worker.tick()
            self.assertEqual(calls.call_count, before)
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_datasets').fetchone()[0], 3)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM self_evolution_runs').fetchone()[0], 2)

    def test_restart_reuses_confirmed_reply_and_unknown_never_replays(self):
        with db.connect() as c:
            rid = worker.enqueue(c)
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.propose(rid)
            with db.read() as c:
                _, state = evaluation.load(c, rid)
            case = state['cases'][0]
            evaluation.generate(rid, str(case['id']) + ':baseline', state['baseline'], case['input_text'])
            self.assertEqual(calls.call_count, 2)
        # New executor pass models a restart between paid reply and result publication.
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.tick()
            self.assertEqual(calls.call_count, 2)
        with db.connect() as c:
            self.feedback(c, 'reader2')
            db.set_meta(c, 'evolution_loop_state', json.dumps({'next_cycle': 0}))
            rid = worker.enqueue(c)
            c.execute("INSERT INTO model_calls(id,run_id,request_hash,stage,status,created_at) VALUES('unknown',?,'x','proposal','sending',?)", ('evolution:' + str(rid), db.now()))
        with patch.object(llm, 'chat') as calls:
            worker.tick()
            worker.tick()
            calls.assert_not_called()
        row, state = self.last()
        self.assertEqual(state['failure'], 'uncertain')
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '未确认'):
                evaluation.retry(c, rid)

    def test_budget_reserved_before_call_and_not_reset_on_retry(self):
        with db.connect() as c:
            worker.configure(c, self.user, {'max_calls': 4, 'daily_calls': 2})
        with patch.object(llm, 'chat', side_effect=self.reply) as calls:
            worker.tick()
            self.assertEqual(calls.call_count, 2)
        row, state = self.last()
        self.assertEqual(row['calls'], 2)
        self.assertGreater(state['reserved_tokens'], 0)
        with patch.object(llm, 'chat') as calls:
            worker.tick()
            calls.assert_not_called()
        self.assertEqual(self.last()[0]['calls'], 2)

    def test_length_and_bad_or_regressing_scores_cannot_approve(self):
        for answer in ['正文' * 100, json.dumps({side: {d: 2 for d in evaluation.DIMENSIONS} for side in ('A', 'B')})]:
            with self.subTest(answer=answer[:10]):
                with db.connect() as c:
                    db.set_meta(c, 'evolution_loop_state', '{}')
                    c.execute("UPDATE evolution_runs SET status='cancelled'")
                def reply(messages, **kwargs):
                    return answer if '对两篇匿名小说' in messages[0]['content'] else self.reply(messages, **kwargs)
                with patch.object(llm, 'chat', side_effect=reply):
                    worker.tick()
                row, _ = self.last()
                with db.connect() as c:
                    with self.assertRaises(ValueError):
                        evolution.approve(c, self.user, row['candidate_id'])

    def test_publish_uses_real_variant_and_rollback_excludes_it_from_generation(self):
        with patch.object(llm, 'chat', side_effect=self.reply):
            worker.tick()
        row, state = self.last()
        self.assertEqual(row['status'], 'succeeded', row)
        with db.connect() as c:
            evolution.approve(c, self.user, row['candidate_id'])
            release = evolution.publish(c, self.user, row['candidate_id'])['release']
            vid = release['variant_id']
            v = dict(c.execute('SELECT * FROM variants WHERE id=?', (vid,)).fetchone())
            self.assertEqual(v['system_prompt'], 'CANDIDATE')
            self.assertTrue(v['strategy_version_id'])
            self.assertGreater(llm.generation_plan(c, vid, [self.dev])['total'], 0)
            with patch.object(llm, 'chat', side_effect=self.reply):
                _, generated, _ = llm.generate(db.row(c.execute('SELECT * FROM variants WHERE id=?', (vid,)).fetchone()),
                                               {'text': '正式执行器测试', 'target_chars': 100})
            self.assertTrue(generated.startswith('候选正文'))
            evolution.rollback(c, self.user, release['id'], 'synthetic regression')
            with self.assertRaises(ValueError):
                llm.generation_plan(c, vid, [self.dev])
            self.assertEqual(c.execute('SELECT status FROM variants WHERE id=?', (self.base,)).fetchone()[0], 'approved')

    def test_model_cannot_change_endpoints_or_submit_code_components(self):
        with patch.object(llm, 'chat', return_value=json.dumps({'system_prompt': 'x', 'code': 'raise Exception()', 'base_url': 'http://example.invalid'})) as calls:
            worker.tick()
            worker.tick()
            self.assertEqual(calls.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM variants').fetchone()[0], 2)
        self.assertEqual(self.last()[0]['status'], 'failed')

    def test_idle_feedback_dedupe_and_enqueue_rollback_are_atomic(self):
        with db.connect() as c:
            with patch.object(evolution, 'start_evaluation', side_effect=ValueError('synthetic enqueue failure')):
                with self.assertRaises(ValueError):
                    worker.enqueue(c)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_datasets').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_candidates').fetchone()[0], 0)
            rid = worker.enqueue(c)
        with patch.object(llm, 'chat', side_effect=self.reply):
            worker.tick()
            for _ in range(3):
                worker.tick()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_datasets').fetchone()[0], 2)

    def test_proposal_known_429_backs_off_and_stops_after_three_attempts(self):
        exc = llm.LLMError('synthetic rate limit')
        exc.code = 429
        with patch.object(llm, 'chat', side_effect=exc) as calls:
            worker.tick()
            worker.tick()
            self.assertEqual(calls.call_count, 1)
            for _ in range(3):
                with db.connect() as c:
                    row, state = self.last()
                    state['next_attempt'] = 0
                    evaluation.save(c, row['id'], state)
                worker.tick()
            self.assertEqual(calls.call_count, 3)
        self.assertEqual(self.last()[0]['calls'], 3)

    def test_pause_and_configuration_change_do_not_send_old_work(self):
        with db.connect() as c:
            rid = worker.enqueue(c)
            worker.configure(c, self.user, {'enabled': False})
        with patch.object(llm, 'chat') as calls:
            worker.tick()
            calls.assert_not_called()
        with db.connect() as c:
            worker.configure(c, self.user, {'enabled': True, 'daily_calls': 1})
        with patch.object(llm, 'chat') as calls:
            worker.tick()
            calls.assert_not_called()
        self.assertEqual(self.last()[0]['status'], 'failed')

    def test_slow_background_model_does_not_hold_http_read_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        from novel_blind_eval import server
        entered, release = threading.Event(), threading.Event()
        http = server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        def slow(messages, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError('synthetic transport timed out')
            return self.reply(messages, **kwargs)
        # Import alias avoids shadowing the server instance.
        import http.client as client
        def request(_):
            values=[]
            for path in ('/api/health','/api/config') * 4:
                con=client.HTTPConnection('127.0.0.1',http.server_port,timeout=2)
                started=time.monotonic()
                try:
                    con.request('GET',path)
                    response=con.getresponse();response.read()
                    self.assertEqual(response.status,200)
                finally:
                    con.close()
                values.append(time.monotonic()-started)
            return values
        with patch.object(llm,'chat',side_effect=slow), patch.object(config,'PRIVATE',False):
            thread=threading.Thread(target=worker.tick)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                with ThreadPoolExecutor(max_workers=3) as pool:
                    values=sorted(t for batch in pool.map(request,range(3)) for t in batch)
                self.assertTrue(thread.is_alive())
                print(f'continuous synthetic HTTP: clients=3 requests={len(values)} p95={values[int(.95*(len(values)-1))]*1000:.2f}ms max={values[-1]*1000:.2f}ms')
            finally:
                release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())

    def test_stratum_regression_blocks_approval_despite_positive_overall_mean(self):
        with db.connect() as c:
            c.execute("UPDATE evolution_cases SET tags=? WHERE dataset_id=?", (json.dumps({'stratum':'short'}),self.hid))
            c.execute("INSERT INTO evolution_cases(dataset_id,premise_id,input_text,tags,source_hash,created_at) SELECT dataset_id,premise_id,input_text,?,source_hash || '-long',created_at FROM evolution_cases WHERE dataset_id=?",
                      (json.dumps({'stratum':'long'}),self.hid))
            worker.configure(c, self.user, {'max_cases':2})
        count = 0
        def reply(messages, **kwargs):
            nonlocal count
            answer = self.reply(messages, **kwargs)
            if '对两篇匿名小说' in messages[0]['content']:
                count += 1
                if count == 2:
                    pair = json.loads(messages[1]['content'])
                    return json.dumps({side:{d:1.5 if pair[side].startswith('候选') else 2 for d in evaluation.DIMENSIONS} for side in ('A','B')})
            return answer
        with patch.object(llm, 'chat', side_effect=reply):
            worker.tick()
        row, state = self.last()
        self.assertGreater(sum(state['assessment']['strata'].values()),0)
        self.assertFalse(state['assessment']['eligible'])
        with db.connect() as c:
            with self.assertRaises(ValueError):
                evolution.approve(c,self.user,row['candidate_id'])


if __name__ == '__main__':
    unittest.main()
