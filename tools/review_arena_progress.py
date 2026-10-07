"""Focused independent checks against an exported, fixed integration tree."""
import argparse
from collections import deque
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument('--checkout', required=True)
parser.add_argument('--inventory', action='store_true')
args = parser.parse_args()
root = Path(args.checkout).resolve()
sys.dont_write_bytecode = True
sys.path[:0] = [str(root), str(root / 'tests')]

from novel_blind_eval import db, llm, models, long_context_tasks as tasks
from novel_blind_eval import model_governance as governance
import test_long_context_tasks as named


class ProgressAcceptance(unittest.TestCase):
    setUp = named.NamedTasksTest.setUp
    create = named.NamedTasksTest.create
    get = named.NamedTasksTest.get

    def test_real_admission_busy_budget_pause_and_resume_do_not_double_charge(self):
        # Local reservations are deliberately conservative, including not_sent.
        # Leave room for the separate Busy, budget and pause attempts below.
        task = self.create('independent-capacity', max_calls=12)
        with patch.object(llm, '_legacy_chat', return_value='已确认的合成章节。') as wire:
            # Exercise the real capacity rejection, scope and llm.chat. Only
            # seed queue occupancy; never replace the slot or budget function.
            with patch.object(models, '_waiting', deque((object(), 'background') for _ in range(64))):
                self.assertTrue(tasks.tick())
            self.assertEqual(self.get(task['id'])['status'], 'waiting')
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 0)
                self.assertEqual(c.execute('SELECT status FROM long_context_calls').fetchone()[0], 'not_sent')
            wire.assert_not_called()
            with db.connect() as c:
                governance.configure(c, {'daily_calls': 1})
            self.assertTrue(tasks.tick())
            self.assertTrue(tasks.tick())
            self.assertEqual(wire.call_count, 1)
            self.assertEqual(self.get(task['id'])['progress']['completed_turns'], 1)
            with db.connect() as c:
                governance.configure(c, {'daily_calls': 5, 'paused': True})
            tasks.tick()
            self.assertEqual(wire.call_count, 1)
            with db.connect() as c:
                governance.configure(c, {'paused': False})
            self.assertTrue(tasks.tick())
            self.assertEqual(self.get(task['id'])['status'], 'completed')
            self.assertFalse(tasks.tick())
            self.assertEqual(wire.call_count, 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_runs').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_steps').fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 2)
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 2)
            self.assertFalse(c.execute("SELECT 1 FROM long_context_calls WHERE status IN ('sending','uncertain')").fetchone())


class ConfirmedHttpAcceptance(unittest.TestCase):
    def test_chapters_are_admin_only_confirmed_and_readable_during_slow_drive_commit(self):
        import test_admin_account_security
        from novel_blind_eval import cloud
        fx = test_admin_account_security.CloudAccountSecurity()
        fx.setUp(); self.addCleanup(fx.doCleanups)
        with patch.object(llm, 'endpoint', return_value=dict(model='synthetic', base_url='http://localhost:1/v1', key='fake')):
            code, task = fx.primary.call('POST', '/api/admin/long-context/tasks', dict(name='confirmed-chapter', request_key='confirmed-chapter', enabled=True, spec=dict(source_mode='manual', source='合成前文。', turns=1, output_tokens=100)))
            self.assertEqual(code, 200, task)
            with patch.object(llm, '_legacy_chat', return_value='已确认正文。') as wire:
                self.assertTrue(tasks.tick())
                wire.assert_called_once()
        path = '/api/admin/long-context/tasks/' + task['id']
        entered, release = threading.Event(), threading.Event()
        original = cloud.store.client.save_primary
        failures = []
        def slow(data):
            entered.set()
            if not release.wait(6):
                raise TimeoutError('test failed to release fake Drive')
            return original(data)
        def write():
            try:
                with db.connect() as c:
                    c.execute("UPDATE long_context_steps SET response='未确认正文。'")
            except Exception as exc:
                failures.append(exc)
        with patch.object(cloud.store.client, 'save_primary', side_effect=slow):
            writer = threading.Thread(target=write)
            writer.start()
            try:
                self.assertTrue(entered.wait(2))
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(1) as pool:
                    def read():
                        self.assertEqual(fx.reader.call('GET', path + '/content')[0], 403)
                        code, story = fx.primary.call('GET', path + '/content')
                        self.assertEqual(code, 200, story)
                        self.assertEqual(story['stories'][0]['chapters'][0]['content'], '已确认正文。')
                        code, status = fx.primary.call('GET', path)
                        self.assertEqual(code, 200, status)
                        self.assertEqual(status['progress']['completed_turns'], 1)
                        self.assertNotIn('已确认正文。', json.dumps(status, ensure_ascii=False))
                        self.assertNotIn('未确认正文。', json.dumps(status, ensure_ascii=False))
                    future = pool.submit(read)
                    try:
                        future.result(timeout=2)
                        self.assertFalse(release.is_set())
                    finally:
                        release.set()
            finally:
                release.set(); writer.join(4)
        self.assertFalse(writer.is_alive())
        self.assertEqual(failures, [])
        self.assertIn('未确认正文。', json.dumps(fx.primary.call('GET', path + '/content')[1], ensure_ascii=False))


if args.inventory:
    import test_human_ai_inventory as inventory_fixture
    import test_human_ai as human_fixture
    from novel_blind_eval import human_ai_inventory as inventory, human_ai_tasks as human_tasks

    class InventoryIncrementAcceptance(unittest.TestCase):
        setUp = inventory_fixture.InventoryTest.setUp
        storage = inventory_fixture.InventoryTest.storage
        reader = inventory_fixture.InventoryTest.reader
        plan = inventory_fixture.InventoryTest.plan
        tick = inventory_fixture.InventoryTest.tick
        row = inventory_fixture.InventoryTest.row

        def test_permissions_and_real_call_snapshots_survive_model_change(self):
            operator = self.reader()
            ordinary = self.reader()
            with db.connect() as c:
                uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
                db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))
                c.execute("UPDATE users SET role='reader' WHERE participant_id=?", (ordinary.pid,))
            path = '/api/admin/human-ai/inventory'
            self.assertEqual(ordinary.call('GET', path)[0], 403)
            self.assertEqual(operator.call('GET', path)[0], 200)
            self.assertFalse(operator.call('GET', path)[1]['can_edit'])
            self.assertEqual(operator.call('PUT', path, {'enabled': False})[0], 403)
            self.assertEqual(self.client.call('PUT', path, {'enabled': False}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(self.client.call('PUT', path, {'enabled': False})[0], 200)
            view = self.client.call('GET', path)[1]
            self.assertEqual(view['plan_mode'], 'singleton')
            self.assertTrue(view['can_edit'])
            self.plan([self.client.pid, operator.pid]); self.tick(); self.tick()
            ready, unknown = self.row(), self.row(operator.pid)
            with patch.object(llm, '_legacy_chat', side_effect=[human_fixture.PROMPT, human_fixture.DRAFT, TimeoutError('private payload')]) as wire:
                human_tasks.process(ready['id']); human_tasks.process(unknown['id'])
                self.assertEqual(wire.call_count, 3)
            def snapshot():
                with db.read() as c:
                    return [[tuple(r) for r in c.execute(sql)] for sql in (
                        'SELECT id,status,target,case_id FROM human_ai_tasks ORDER BY id',
                        'SELECT id,generator,target FROM blind_cases ORDER BY id',
                        'SELECT * FROM blind_calls ORDER BY id',
                        'SELECT * FROM site_model_calls ORDER BY id')]
            before = snapshot()
            with patch.object(llm, 'endpoint', return_value=dict(human_fixture.ENDPOINT, model='new-model')):
                view = self.plan([self.client.pid, operator.pid])
            self.assertEqual(view['plan']['model_snapshot']['model'], 'new-model')
            self.assertEqual({t['status'] for t in view['tasks']}, {'ready', 'uncertain'})
            self.assertEqual({t['generation_model'] for t in view['tasks']}, {'synthetic'})
            self.assertEqual({t['extraction_model'] for t in view['tasks']}, {'synthetic'})
            with patch.object(llm, '_legacy_chat') as wire:
                self.assertFalse(self.tick()); wire.assert_not_called()
            self.assertEqual(snapshot(), before)
            for hidden in (human_fixture.PROMPT, human_fixture.SOURCE.strip(), 'private payload', '"fake"'):
                self.assertNotIn(hidden, json.dumps(view, ensure_ascii=False))

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(InventoryIncrementAcceptance)
else:
    suite = unittest.TestSuite([
        unittest.defaultTestLoader.loadTestsFromTestCase(ProgressAcceptance),
        unittest.defaultTestLoader.loadTestsFromTestCase(ConfirmedHttpAcceptance),
        unittest.defaultTestLoader.loadTestsFromName('test_arena_resource_integration.ResourceIntegration.test_business_ack_alone_cannot_bypass_unknown_site_call'),
    ])
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
