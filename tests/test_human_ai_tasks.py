"""Bounded preparation lifecycle; synthetic models and Drive only."""
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_human_ai as fixture
from test_human_ai import PROMPT, DRAFT, ENDPOINT
from novel_blind_eval import auth, blind_protocol as blind, db, human_ai_tasks as tasks, llm, models, runtime


class TasksTest(unittest.TestCase):
    storage = fixture.HumanAITest.storage
    setUp = fixture.HumanAITest.setUp
    reader = fixture.HumanAITest.reader

    def request(self, key=None):
        code, out = self.client.call('POST', '/api/human-ai' + ('' if key else '/warm'), {'request_key': key} if key else {})
        self.assertIn(code, (200, 202), out)
        return out

    def status(self, tid):
        code, out = self.client.call('GET', '/api/human-ai/tasks/' + tid)
        self.assertEqual(code, 200, out)
        return out['task']

    def control(self, tid, action):
        # Shared tasks are maintained by administrators, not the first reader.
        try:
            return 200, tasks.control('', tid, action, admin=True)
        except auth.AuthError as exc:
            return exc.status, {'error': str(exc)}

    def test_warm_claim_refill_and_old_key_replay(self):
        tid = self.request()['task']['id']
        self.assertEqual(self.request()['task']['id'], tid)
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as model:
            tasks.process(tid)
            self.assertEqual(self.status(tid)['status'], 'ready')
            first = self.request('claim')
            self.assertIn('battle', first)
            self.assertEqual(self.request('claim')['battle'], first['battle'])
            self.assertEqual(model.call_count, 2)
        refill = self.request()['task']
        self.assertNotEqual(refill['id'], tid)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM human_ai_tasks WHERE status IN ('queued','running')").fetchone()[0], 1)

    def test_concurrent_admission_and_claim_only_generate_once(self):
        with ThreadPoolExecutor(8) as pool:
            responses = list(pool.map(lambda i: self.request('key-' + str(i)), range(8)))
        self.assertEqual(len({r['task']['id'] for r in responses}), 1)
        self.assertEqual(len({r['request_key'] for r in responses}), 1)
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as model:
            tasks.process(responses[0]['task']['id'])
            with ThreadPoolExecutor(8) as pool:
                battles = list(pool.map(lambda _: self.request(responses[0]['request_key'])['battle'], range(8)))
            self.assertTrue(all(b == battles[0] for b in battles))
            self.assertEqual(model.call_count, 2)

    def test_empty_pool_stage_permissions_and_cancel_running(self):
        tid = self.request('empty')['task']['id']
        other = self.reader()
        self.assertEqual(other.call('GET', '/api/human-ai/tasks/' + tid)[0], 200)
        self.assertEqual(other.call('POST', '/api/human-ai/tasks/' + tid + '/cancel', {})[0], 403)
        self.assertEqual(self.client.call('POST', '/api/human-ai/tasks/' + tid + '/cancel', {}, {'X-CSRF-Token': ''})[0], 403)
        entered, release = threading.Event(), threading.Event()
        def reply(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return PROMPT
        with patch.object(llm, 'chat', side_effect=reply) as model:
            worker = threading.Thread(target=tasks.process, args=(tid,))
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.status(tid)['stage'], 'extracting')
                self.assertEqual(self.request('empty')['task']['id'], tid)
                self.assertEqual(self.client.call('GET', '/api/me')[0], 200)
                self.assertEqual(self.control(tid, 'cancel')[0], 200)
                self.assertEqual(self.control(tid, 'retry')[0], 409)
            finally:
                release.set(); worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(model.call_count, 1)
        self.assertEqual(self.status(tid)['status'], 'cancelled')
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_battles').fetchone()[0], 0)

    def test_failed_retry_reuses_extraction_and_scrubs_error(self):
        tid = self.request('retry')['task']['id']
        error = llm.LLMError('SECRET provider text')
        error.uncertain = False
        with patch.object(llm, 'chat', side_effect=[PROMPT, error]):
            tasks.process(tid)
        state = self.status(tid)
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['stage'], 'generating')
        self.assertNotIn('SECRET', json.dumps(state))
        self.assertTrue(state['error_code'])
        self.assertEqual(self.control(tid, 'retry')[0], 200)
        with patch.object(llm, 'chat', return_value=DRAFT) as model:
            tasks.process(tid)
            self.assertIn('battle', self.request('retry'))
            self.assertEqual(model.call_count, 1)

    def test_unknown_requires_primary_admin_ack_even_after_cancel(self):
        tid = self.request('unknown')['task']['id']
        with patch.object(llm, 'chat', side_effect=TimeoutError('secret')):
            tasks.process(tid)
        self.assertTrue(self.status(tid)['needs_ack'])
        self.assertEqual(self.control(tid, 'cancel')[0], 200)
        self.assertEqual(self.request('another')['task']['id'], tid)
        self.assertEqual(self.control(tid, 'retry')[0], 409)
        path = '/api/admin/human-ai/tasks/' + tid + '/retry'
        self.assertEqual(self.client.call('POST', path, {'acknowledge_uncertain': True})[0], 403)
        with db.write(), db.connect() as c:
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))
        self.assertEqual(self.client.call('POST', path, {})[0], 400)
        self.assertEqual(self.client.call('POST', path, {'acknowledge_uncertain': True})[0], 200)
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            tasks.process(tid)
        self.assertEqual(self.status(tid)['status'], 'ready')

    def test_restart_reuses_confirmed_output_and_stops_unknown(self):
        tid = self.request('restart')['task']['id']
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            tasks.process(tid)
        pool = runtime.Pool(1, 0, 'human-ai-test')
        self.addCleanup(pool.close)
        with db.write(), db.connect() as c:
            c.execute("UPDATE human_ai_tasks SET status='running' WHERE id=?", (tid,))
        with patch.object(runtime, 'background', return_value=pool), patch.object(llm, 'chat') as model:
            self.assertTrue(tasks.tick())
            deadline = time.monotonic() + 4
            while pool.snapshot()['active'] + pool.snapshot()['queued'] and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(self.status(tid)['status'], 'ready')
            model.assert_not_called()
        with db.write(), db.connect() as c:
            c.execute("UPDATE human_ai_tasks SET status='running' WHERE id=?", (tid,))
            c.execute("UPDATE blind_calls SET status='sending' WHERE stage='extract'")
        with patch.object(llm, 'chat') as model:
            self.assertFalse(tasks.tick())
            self.assertEqual(self.status(tid)['status'], 'uncertain')
            model.assert_not_called()

    def test_cancel_while_waiting_for_model_slot_never_sends(self):
        tid = self.request('waiting')['task']['id']
        entered = threading.Event()
        sent = []
        def reply(*args, **kwargs):
            entered.set()
            with models.slot():
                sent.append(True)
                return PROMPT
        from novel_blind_eval import config
        with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, 'chat', side_effect=reply):
            with models.slot():
                worker = threading.Thread(target=tasks.process, args=(tid,))
                worker.start()
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(self.control(tid, 'cancel')[0], 200)
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                finally:
                    worker.join(3)
        self.assertFalse(sent)
        self.assertEqual(self.status(tid)['status'], 'cancelled')
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 1)

    def test_ready_source_invalidation_and_budget_refuse_without_model(self):
        tid = self.request('invalid')['task']['id']
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            tasks.process(tid)
        with db.write(), db.connect() as c:
            c.execute("UPDATE premises SET active=0 WHERE mode='standard'")
        with patch.object(llm, 'chat') as model:
            self.assertEqual(self.request('invalid')['task']['status'], 'failed')
            model.assert_not_called()
        self.control(tid, 'cancel')
        with db.write(), db.connect() as c:
            c.execute("UPDATE premises SET active=1 WHERE source='public-book#1'")
            source = c.execute('SELECT * FROM texts WHERE content=?', (fixture.SOURCE,)).fetchone()
            premise = c.execute("INSERT INTO premises(text,source) VALUES('另一部合成书','another-public-book#1')").lastrowid
            body = fixture.SOURCE.replace('她','他').replace('门','窗')
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                      (premise,source['variant_id'],body,body,len(body)))
        tid = self.request('budget')['task']['id']
        with patch.object(tasks, 'DAILY_CALLS', 0), patch.object(llm, 'chat') as model:
            tasks.process(tid)
            self.assertEqual(self.status(tid)['status'], 'budget_wait')
            model.assert_not_called()

    def test_legacy_case_and_battle_use_original_key(self):
        target = blind.snapshot(ENDPOINT)
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            battle = blind.human_request(self.client.pid, 'legacy', target)
        with patch.object(llm, 'chat') as model:
            self.assertEqual(self.request('legacy')['battle'], battle['battle'])
            model.assert_not_called()

    def test_alias_key_stays_idempotent_after_claim_and_refill(self):
        tid = self.request('first')['task']['id']
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]) as model:
            tasks.process(tid)
            first = self.request('alias')['battle']
            self.assertEqual(self.request('alias')['battle'], first)
            self.assertEqual(self.request('first')['battle'], first)
            self.assertEqual(model.call_count, 2)
        self.assertNotEqual(self.request()['task']['id'], tid)

    def test_legacy_unknown_is_adopted_and_never_automatically_replayed(self):
        with patch.object(llm, 'chat', side_effect=TimeoutError()):
            with self.assertRaises(auth.AuthError):
                blind.human_request(self.client.pid, 'old-unknown', blind.snapshot(ENDPOINT))
        with patch.object(llm, 'chat') as model:
            tid = self.request('new-key')['task']['id']
            self.assertEqual(self.request('old-unknown')['task']['id'], tid)
            self.assertFalse(tasks.tick())
            self.assertEqual(self.status(tid)['status'], 'uncertain')
            model.assert_not_called()

    def test_ready_new_holdout_and_retry_capacity(self):
        tid = self.request('holdout')['task']['id']
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            tasks.process(tid)
        with db.write(), db.connect() as c:
            pid = c.execute("SELECT id FROM premises WHERE source='public-book#1'").fetchone()[0]
            c.execute("INSERT INTO batch_premises VALUES(1,?,'holdout','public-book','test')", (pid,))
        with patch.object(llm, 'chat') as model:
            self.assertEqual(self.request('holdout')['task']['status'], 'failed')
            self.assertIn('留出', self.status(tid)['error'])
            model.assert_not_called()
        with patch.object(tasks, 'MAX_PENDING', 0):
            self.assertEqual(self.control(tid, 'retry')[0], 429)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_battles').fetchone()[0], 0)


class CloudTasksTest(unittest.TestCase):
    storage = fixture.HumanAICloudTest.storage
    setUp = fixture.HumanAITest.setUp
    reader = fixture.HumanAITest.reader
    request = TasksTest.request
    status = TasksTest.status

    def test_status_reads_confirmed_snapshot_during_slow_upload(self):
        tid = self.request()['task']['id']
        entered, release = threading.Event(), threading.Event()
        original = self.fixture.store.client.save_primary
        def slow(data):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('fixture release missing')
            original(data)
        with patch.object(self.fixture.store.client, 'save_primary', side_effect=slow):
            worker = threading.Thread(target=tasks.control, args=('', tid, 'cancel'), kwargs={'admin':True})
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                start = time.monotonic()
                self.assertEqual(self.status(tid)['status'], 'queued')
                self.assertLess(time.monotonic() - start, 2)
                self.assertTrue(worker.is_alive())
            finally:
                release.set(); worker.join(5)
        self.assertEqual(self.status(tid)['status'], 'cancelled')

    def test_ready_drive_book_requalification(self):
        tid = self.request()['task']['id']
        with patch.object(llm, 'chat', side_effect=[PROMPT, DRAFT]):
            tasks.process(tid)
        self.fixture.remote.files[self.source_file['id']]['appProperties']['visibility'] = 'private'
        self.assertEqual(self.request('claim-private')['task']['status'], 'failed')
        self.assertEqual(self.fixture.store.active_tasks, 0)


if __name__ == '__main__':
    unittest.main()
