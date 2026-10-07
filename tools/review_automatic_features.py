"""Small independent acceptance suite against a supplied fixed candidate checkout."""
import argparse
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument('--checkout', type=Path, required=True)
parser.add_argument('--area', choices=('long', 'pool'), required=True)
args = parser.parse_args()
root = args.checkout.resolve()
sys.dont_write_bytecode = True
sys.path[:0] = [str(root), str(root / 'tests')]
import test_long_context_http
import test_human_ai
from novel_blind_eval import auth, config, db, llm, models


class NamedTaskAcceptance(unittest.TestCase):
    setUp = test_long_context_http.LongContextHttpTest.setUp
    client = test_long_context_http.LongContextHttpTest.client
    path = '/api/admin/long-context/tasks'

    def body(self, key):
        return dict(request_key=key, name='task-' + key, enabled=True,
                    spec=dict(source_mode='manual', source='独立故事开篇。' + key,
                              turns=2, output_tokens=100, max_runs=1, split='training'))

    def create(self, key):
        code, item = self.admin.call('POST', self.path, self.body(key))
        self.assertEqual(code, 200, item)
        return item

    def test_http_identity_idempotency_and_migration_preserve_two_tasks(self):
        from novel_blind_eval import long_context_tasks as tasks
        a, b = self.create('alpha'), self.create('beta')
        self.assertNotEqual(a['id'], b['id'])
        self.assertEqual(self.create('alpha')['id'], a['id'])
        changed = dict(self.body('alpha'), name='changed')
        self.assertEqual(self.admin.call('POST', self.path, changed)[0], 409)
        for client, headers in ((self.reader, {}), (self.admin, {'X-CSRF-Token': ''})):
            self.assertEqual(client.call('PUT', self.path + '/' + a['id'], {'enabled': False}, headers)[0], 403)
        self.assertEqual(self.reader.call('GET', self.path)[0], 403)
        self.assertEqual(self.admin.call('PUT', self.path + '/' + a['id'], {'enabled': False})[0], 200)
        before = self.admin.call('GET', self.path)[1]
        db.init(); db.init()  # Repeated startup must not overwrite named plans.
        self.assertEqual(self.admin.call('GET', self.path)[1], before)
        with patch.object(llm, 'chat', return_value='本章人物作出决定。') as model:
            tasks.tick()
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(tasks.get(c, a['id'])['progress']['calls'], 0)
            self.assertEqual(tasks.get(c, b['id'])['progress']['calls'], 1)

    def test_shared_daily_budget_is_not_multiplied_by_tasks_or_restart(self):
        from novel_blind_eval import long_context_tasks as tasks
        self.create('quota-a'); self.create('quota-b')
        self.assertEqual(self.admin.call('PUT', '/api/admin/long-context/task-limits', {'daily_calls': 1})[0], 200)
        with patch.object(llm, 'chat', return_value='本章人物作出决定。') as model:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: tasks.tick(), range(2)))
            tasks.tick()
            db.init()
            tasks.tick()
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 1)

    def test_unknown_call_stays_blocked_after_restart_but_other_task_runs(self):
        from novel_blind_eval import long_context_tasks as tasks
        a = self.create('uncertain')
        with patch.object(llm, 'chat', side_effect=TimeoutError('synthetic response lost')) as model:
            tasks.tick()
            self.assertEqual(model.call_count, 1)
        db.init()
        with patch.object(llm, 'chat') as model:
            tasks.tick()
            code, _ = self.admin.call('POST', self.path + '/' + a['id'] + '/retry', {})
            self.assertIn(code, (400, 409))
            model.assert_not_called()
        b = self.create('healthy')
        with patch.object(llm, 'chat', return_value='健康任务完成本章。') as model:
            tasks.tick()
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(tasks.get(c, a['id'])['progress']['calls'], 1)
            self.assertEqual(tasks.get(c, b['id'])['progress']['calls'], 1)

    def test_pause_during_model_slot_wait_stops_send_without_stopping_other_task(self):
        from novel_blind_eval import long_context_tasks as tasks
        a = self.create('pause-at-slot')
        @contextmanager
        def pause_at_slot():
            with db.connect() as c:
                tasks.save(c, {'enabled': False}, a['id'])
            yield
        with patch.object(models, 'slot', pause_at_slot), patch.object(llm, '_legacy_chat', return_value='must-not-send') as wire:
            tasks.tick()
            wire.assert_not_called()
        self.create('unaffected')
        with patch.object(llm, 'chat', return_value='其他任务继续写作。') as model:
            tasks.tick()
            self.assertEqual(model.call_count, 1)


class BlindInventoryAcceptance(unittest.TestCase):
    storage = test_human_ai.HumanAITest.storage
    setUp = test_human_ai.HumanAITest.setUp
    reader = test_human_ai.HumanAITest.reader

    def prepare(self):
        from novel_blind_eval import human_ai_tasks as tasks, blind_protocol
        target = blind_protocol.snapshot(test_human_ai.ENDPOINT)
        item = tasks.request(self.client.pid, target, 'independent-inventory')
        tid = item['task']['id']
        with patch.object(llm, 'chat', side_effect=[test_human_ai.PROMPT, test_human_ai.DRAFT]) as model:
            tasks.process(tid)
            self.assertEqual(model.call_count, 2)
        return tasks, target, tid

    def test_prepared_inventory_is_private_and_claim_replay_costs_nothing(self):
        tasks, target, tid = self.prepare()
        other_reader = self.reader()
        with db.read() as c:
            status = tasks.status(c, self.client.pid, tid)
            with self.assertRaises(auth.AuthError):
                tasks.status(c, other_reader.pid, tid)
        public = json.dumps(status, ensure_ascii=False)
        for secret in (test_human_ai.PROMPT, 'public-book', 'synthetic', 'case_id', 'owner', 'target'):
            self.assertNotIn(secret, public)
        db.init()
        with patch.object(llm, 'chat') as model:
            first = tasks.request(self.client.pid, target, 'independent-inventory')
            again = tasks.request(self.client.pid, target, 'independent-inventory')
            self.assertEqual(first['battle'], again['battle'])
            model.assert_not_called()
        self.assertNotIn(test_human_ai.PROMPT, json.dumps(first, ensure_ascii=False))
        self.assertNotIn('public-book', json.dumps(first))

    def test_new_holdout_blocks_ready_inventory_claim(self):
        tasks, target, tid = self.prepare()
        with db.connect() as c:
            c.execute("INSERT OR IGNORE INTO book_usage(book,purpose,created_at) VALUES('public-book','holdout',?)", (db.now(),))
        with patch.object(llm, 'chat') as model:
            result = tasks.request(self.client.pid, target, 'independent-inventory')
            self.assertNotIn('battle', result)
            self.assertEqual(result['task']['status'], 'failed')
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM issues').fetchone()[0], 0)

    def test_concurrent_owners_share_one_reservation_and_restart_keeps_limit(self):
        from novel_blind_eval import human_ai_tasks as tasks, blind_protocol
        target = blind_protocol.snapshot(test_human_ai.ENDPOINT)
        other = self.reader()
        ids = [tasks.request(owner, target, 'daily-cap')['task']['id'] for owner in (self.client.pid, other.pid)]
        with patch.object(tasks, 'DAILY_CALLS', 1), patch.object(llm, 'chat', return_value=test_human_ai.PROMPT) as model:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(tasks.process, ids))
            self.assertEqual(model.call_count, 1)
            db.init()
            tasks.tick()
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_battles').fetchone()[0], 0)

    def test_unknown_ack_requires_primary_session_and_csrf_and_keeps_ledger(self):
        from novel_blind_eval import human_ai_tasks as tasks, blind_protocol
        target = blind_protocol.snapshot(test_human_ai.ENDPOINT)
        tid = tasks.request(self.client.pid, target, 'unknown-ack')['task']['id']
        with patch.object(llm, 'chat', side_effect=TimeoutError('private provider marker')):
            tasks.process(tid)
        path = '/api/admin/human-ai/tasks/' + tid + '/retry'
        confirm = {'acknowledge_uncertain': True}
        self.assertEqual(self.client.call('POST', path, confirm)[0], 403)
        with db.connect() as c:
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))
        with patch.object(llm, 'chat') as model:
            for headers in ({'X-CSRF-Token': ''}, {'X-Admin-Token': config.ADMIN_TOKEN}):
                self.assertEqual(self.client.call('POST', path, confirm, headers)[0], 403)
            self.assertEqual(self.client.call('POST', path, {})[0], 400)
            db.init()
            tasks.tick()
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0], 'uncertain')
            public = tasks.status(c, self.client.pid, tid)
            self.assertNotIn('private provider marker', json.dumps(public))
        self.assertEqual(self.client.call('POST', path, confirm)[0], 200)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0], 'acknowledged')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 1)


suite = unittest.defaultTestLoader.loadTestsFromTestCase(NamedTaskAcceptance if args.area == 'long' else BlindInventoryAcceptance)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not result.wasSuccessful())
