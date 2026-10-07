"""Independent integration checks; production guards/slots stay intact."""
import argparse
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

import test_evolution_plans as fixture
from novel_blind_eval import config, db, llm, models
from novel_blind_eval import evolution_plans as plans, evolution_reader as reader
from novel_blind_eval import generation_control as control
from novel_blind_eval import long_context_supply as supply, long_context_tasks as tasks


class GovernanceAcceptance(unittest.TestCase):
    setUp = fixture.HumanEvolution.setUp
    feedback = fixture.HumanEvolution.feedback
    create = fixture.HumanEvolution.create
    get = fixture.HumanEvolution.get
    reply = fixture.HumanEvolution.reply
    wire_reply = fixture.HumanEvolution.wire_reply

    def prepare(self):
        plan = self.create()
        with patch.object(llm, '_legacy_chat', side_effect=self.wire_reply) as wire:
            plans.tick()
            plans.tick()
        self.assertEqual(wire.call_count, 4)
        state = self.get(plan['id'])
        self.assertEqual(state['status'], 'generating_reviews')
        return plan, state

    def test_production_adapter_delegates_once_without_second_charge(self):
        _, state = self.prepare()
        link = state['cycles'][0]['reviews'][0]
        with db.write(), db.connect() as c:
            run_id = c.execute('SELECT baseline_run FROM long_context_reviews WHERE id=?',
                               (link['review_id'],)).fetchone()[0]
            before = c.total_changes
            # Observe the real callbacks; do not inject an adapter or call a
            # callback ourselves to make a missing production hook pass.
            with patch.object(reader, 'check_request', wraps=reader.check_request) as checked:
                supply.check_request(c, run_id)
                checked.assert_called_once_with(c, link['review_id'], sending=True)
            with patch.object(reader, 'reserve_check', wraps=reader.reserve_check) as reserved:
                supply.reserve_check(c, run_id, 100)
                reserved.assert_called_once_with(c, link['review_id'], 100)
            self.assertEqual(c.total_changes, before)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 4)

    def test_real_slot_wait_rechecks_pause_without_unknown_or_capacity_leak(self):
        plan, _ = self.prepare()
        failures = []

        def advance():
            try:
                tasks.tick()
            except BaseException as exc:
                failures.append(exc)

        worker = None
        with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, '_legacy_chat') as wire:
            try:
                # Occupy the actual queue. No slot, scope or guard replacements.
                with models.slot():
                    worker = threading.Thread(target=advance)
                    worker.start()
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        with models._slots:
                            waiting = len(models._waiting)
                        if waiting:
                            break
                        time.sleep(.01)
                    self.assertTrue(waiting, 'the model never entered the real waiting queue')
                    with db.write(), db.connect() as c:
                        plans.save(c, self.user, {'enabled': False}, plan['id'])
                    worker.join(3)
                    self.assertFalse(worker.is_alive(), 'paused waiter retained its queue ticket')
                    wire.assert_not_called()
            finally:
                if worker:
                    worker.join(5)
            self.assertFalse(worker and worker.is_alive())
            self.assertEqual(failures, [])
            with db.read() as c:
                self.assertEqual(c.execute('SELECT status FROM long_context_calls').fetchone()[0], 'not_sent')
                for table in ('model_calls', 'site_model_calls'):
                    self.assertEqual(c.execute(f"SELECT COUNT(*) FROM {table} WHERE status IN ('sending','uncertain')").fetchone()[0], 0)
            self.assertEqual(models._inflight, 0)
            self.assertEqual(len(models._waiting), 0)
            wire.return_value = 'healthy synthetic response'
            with control.request_scope(subsystem='analysis', task_id='healthy-control', operation_id='one'):
                result = llm.chat([{'role': 'user', 'content': 'synthetic request'}], max_tokens=100)
            self.assertEqual(result, 'healthy synthetic response')
            wire.assert_called_once()


suite = unittest.defaultTestLoader.loadTestsFromTestCase(GovernanceAcceptance)
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
