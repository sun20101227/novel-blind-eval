"""Independent multi-plan checks with real resource governance and synthetic wire."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument('--checkout', required=True)
args = parser.parse_args()
root = Path(args.checkout).resolve()
sys.dont_write_bytecode = True
sys.path[:0] = [str(root), str(root / 'tests')]

import test_human_ai as content
import test_human_ai_plans as fixture
from novel_blind_eval import config, db, llm, models, generation_control as control
from novel_blind_eval import model_governance as governance, human_ai_tasks as tasks, blind_protocol as blind


class MultiPlanGovernance(unittest.TestCase):
    setUp = fixture.PlanTest.setUp
    storage = fixture.PlanTest.storage
    reader = fixture.PlanTest.reader
    update = fixture.PlanTest.update
    tick = fixture.PlanTest.tick
    task = fixture.PlanTest.task
    view = fixture.PlanTest.view

    def create(self, name, **extra):
        body = dict(name=name, request_key=name, enabled=True, owners=[self.client.pid], interval_seconds=1)
        body.update(extra)
        code, view = self.client.call('POST', '/api/admin/human-ai/plans', body)
        self.assertEqual(code, 200, view)
        return view

    def two_plans(self, *, same_owner=False):
        other = self.client if same_owner else self.reader()
        a = self.create('independent-A', daily_calls=20)
        b = self.create('independent-B', owners=[other.pid], daily_calls=20)
        self.tick(); self.tick()
        return a, b

    @staticmethod
    def reply(messages, temperature=None, max_tokens=8000, model=None, ep=None, timeout=None, attempts=3, stream=None):
        return content.PROMPT if max_tokens == 1600 else content.DRAFT

    def path(self, plan, task, action):
        return f'/api/admin/human-ai/plans/{plan["plan"]["id"]}/tasks/{task["id"]}/{action}'

    def retry(self, plan, task, acknowledge=False):
        code, data = self.client.call('POST', self.path(plan, task, 'retry'), {'acknowledge_uncertain': True} if acknowledge else {})
        self.assertEqual(code, 200, data)

    def test_two_plans_share_one_site_call_then_resume_with_nested_scopes(self):
        a, b = self.two_plans()
        pending = [self.task(v['plan']['id']) for v in (a, b)]
        gate = threading.Barrier(3)
        checks = []
        def process(task):
            gate.wait(4)
            with control.request_scope(subsystem='human_ai', task_id=task['id'], operation_id='outer-prepare',
                                       owner_id=task['owner'], check=lambda: checks.append(task['id'])):
                tasks.process(task['id'])
        with db.connect() as c:
            governance.configure(c, {'daily_calls': 1})
        with patch.object(llm, '_legacy_chat', side_effect=self.reply) as wire:
            with ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(process, task) for task in pending]
                gate.wait(4)
                for future in futures: future.result(timeout=8)
            self.assertEqual(wire.call_count, 1)
            with db.read() as c:
                self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 1)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 1)
                self.assertEqual(c.execute('SELECT status FROM site_model_calls').fetchone()[0], 'succeeded')
            self.assertEqual(set(checks), {task['id'] for task in pending})
            with db.connect() as c:
                governance.configure(c, {'daily_calls': 10})
            for plan, task in zip((a, b), pending):
                self.retry(plan, task)
                with control.request_scope(subsystem='human_ai', task_id=task['id'], operation_id='outer-resume', owner_id=task['owner']):
                    tasks.process(task['id'])
                self.assertEqual(self.task(plan['plan']['id'])['status'], 'ready')
            self.assertEqual(wire.call_count, 4)
        with db.read() as c:
            operations = set()
            for task in pending:
                case = c.execute('SELECT case_id FROM human_ai_tasks WHERE id=?', (task['id'],)).fetchone()[0]
                for stage in ('extract', 'generate:' + blind.digest(json.loads(task['target']))):
                    operations.add(governance.scope_identity(dict(subsystem='human_ai', task_id=task['id'], operation_id=case+':'+stage, owner_id=task['owner'])))
            rows = c.execute('SELECT operation,status FROM site_model_calls').fetchall()
            self.assertEqual(len(rows), 4)
            self.assertEqual({r['operation'] for r in rows}, operations)
            self.assertEqual({r['status'] for r in rows}, {'succeeded'})
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 2)

    def test_unknown_cancel_restart_and_resave_keep_identity_and_both_gates(self):
        a, b = self.two_plans(same_owner=True)
        owner, waiter = (a, b) if self.view(a['plan']['id'])['tasks'] else (b, a)
        task = self.task(owner['plan']['id'])
        with patch.object(llm, '_legacy_chat', side_effect=TimeoutError('synthetic unknown')) as wire:
            tasks.process(task['id']); wire.assert_called_once()
        frozen = self.task(owner['plan']['id'])
        with db.read() as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM site_model_calls')]
            used = governance.totals(c, db.now()[:10])
            call_id = c.execute('SELECT id FROM site_model_calls').fetchone()[0]
        with patch.object(llm, '_legacy_chat', side_effect=self.reply) as wire:
            code, data = self.client.call('POST', self.path(owner, task, 'cancel'), {'acknowledge_uncertain': True})
            self.assertEqual(code, 200, data)
            db.init()
            revision = self.view(waiter['plan']['id'])
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda name: self.update(revision, name=name, owners=[task['owner']]), ('revision-A', 'revision-B')))
            self.assertEqual(sorted(r[0] for r in results), [200, 409])
            self.assertFalse(self.tick())
            self.assertFalse(tasks.tick())
            state = self.task(owner['plan']['id'])
            self.assertEqual((state['status'], state['stage'], state['case_id']), ('uncertain', 'cancelled', frozen['case_id']))
            with db.read() as c:
                self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM site_model_calls')], before)
                self.assertEqual(governance.totals(c, db.now()[:10]), used)
                self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0], 'uncertain')
                self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 1)
            wire.assert_not_called()
            # The normal local acknowledgement cannot clear the global gate,
            # even though there is no live request in this process.
            self.retry(owner, task, acknowledge=True)
            tasks.process(task['id'])
            wire.assert_not_called()
            self.assertEqual(self.task(owner['plan']['id'])['status'], 'uncertain')
            with db.read() as c:
                self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM site_model_calls')], before)
            ack_path = '/api/admin/model-governance/' + call_id + '/acknowledge'
            body = {'acknowledge_uncertain': True}
            self.assertEqual(self.client.call('POST', ack_path, body, {'X-CSRF-Token': ''})[0], 403)
            code, data = self.client.call('POST', ack_path, body)
            self.assertEqual(code, 200, data)
            with db.read() as c:
                self.assertEqual(governance.totals(c, db.now()[:10]), used)
            self.retry(owner, task, acknowledge=True)
            tasks.process(task['id'])
            self.assertEqual(wire.call_count, 2)
        after = self.task(owner['plan']['id'])
        self.assertEqual(after['status'], 'ready')
        self.assertEqual((after['id'], after['case_id'], after['target']), (frozen['id'], frozen['case_id'], frozen['target']))
        with db.read() as c:
            rows = c.execute('SELECT operation,status FROM site_model_calls ORDER BY rowid').fetchall()
            self.assertEqual([r['status'] for r in rows], ['acknowledged', 'succeeded', 'succeeded'])
            self.assertEqual(rows[0]['operation'], rows[1]['operation'])
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 3)

    def test_disabling_plan_in_real_slot_queue_prevents_send_and_other_plan_runs(self):
        a, b = self.two_plans()
        first, second = self.task(a['plan']['id']), self.task(b['plan']['id'])
        worker = None
        with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, '_legacy_chat', side_effect=self.reply) as wire:
            try:
                with models.slot():
                    worker = threading.Thread(target=tasks.process, args=(first['id'],))
                    worker.start()
                    deadline = time.monotonic() + 4
                    waiting = False
                    while time.monotonic() < deadline:
                        with models._slots:
                            waiting = bool(models._waiting)
                        if waiting: break
                        time.sleep(.01)
                    self.assertTrue(waiting, 'real model queue was never entered')
                    self.assertEqual(self.update(a, enabled=False)[0], 200)
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    wire.assert_not_called()
            finally:
                if worker: worker.join(4)
            self.assertEqual(self.task(a['plan']['id'])['status'], 'cancelled')
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 0)
                self.assertFalse(c.execute("SELECT 1 FROM blind_calls WHERE status IN ('sending','uncertain')").fetchone())
            tasks.process(second['id'])
            self.assertEqual(self.task(b['plan']['id'])['status'], 'ready')
            self.assertEqual(wire.call_count, 2)
            self.assertEqual(models._inflight, 0)
            self.assertEqual(len(models._waiting), 0)


suite = unittest.defaultTestLoader.loadTestsFromTestCase(MultiPlanGovernance)
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
