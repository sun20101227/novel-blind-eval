"""Independent cross-task contracts; fake Drive, real ledgers, no external models."""
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch

import test_automation
from novel_blind_eval import automation as auto, db, llm, models


class AutomaticTaskAcceptance(unittest.TestCase):
    setUp = test_automation.AutomationTest.setUp

    def two_inputs(self):
        ids = [auto.submit({**self.payload, 'title': 'isolated-book-' + str(i),
                            'source_id': 'acceptance:' + str(i),
                            'text': self.original + str(i)}, 'acceptance-' + str(i))['id']
               for i in range(2)]
        with db.connect() as c:
            c.executemany("UPDATE automation_inputs SET status='running' WHERE id=?", [(sid,) for sid in ids])
            return [auto.get(c, sid) for sid in ids]

    def test_two_tasks_share_daily_reservations_and_restart_does_not_reset_budget(self):
        tasks = self.two_inputs()
        auto.update_settings({'daily_calls': 1})
        ready = threading.Barrier(2)
        def send(item):
            ready.wait(3)
            try:
                return auto.call(item, 'independent-stage', [{'role': 'user', 'content': item['id']}])
            except auto.Budget:
                return 'budget-reached'
        with patch.object(llm, 'chat', return_value='confirmed-output') as model, ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(send, tasks))
            self.assertCountEqual(outcomes, ['confirmed-output', 'budget-reached'])
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM automation_calls').fetchone()[0], 1)
        self.fx.attach()
        auto.recover()
        with patch.object(llm, 'chat') as model:
            auto.tick()
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM automation_calls').fetchone()[0], 1)

    def test_uncertain_task_does_not_replay_or_poison_other_tasks_after_reconnect(self):
        a, b = self.two_inputs()
        with patch.object(llm, 'chat', side_effect=TimeoutError('synthetic lost response')) as model:
            with self.assertRaises(auto.Uncertain):
                auto.call(a, 'independent-stage', [{'role': 'user', 'content': 'first'}])
            self.assertEqual(model.call_count, 1)
        self.fx.attach()
        auto.recover()
        with db.connect() as c:
            c.execute("UPDATE automation_inputs SET status='running' WHERE id=?", (b['id'],))
        with patch.object(llm, 'chat', return_value='second-confirmed') as model:
            with self.assertRaises(auto.Error):
                auto.action(a['id'], 'retry')
            self.assertEqual(auto.call(b, 'independent-stage', [{'role': 'user', 'content': 'second'}]), 'second-confirmed')
            self.assertEqual(model.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM automation_calls WHERE input_id=?', (a['id'],)).fetchone()[0], 'uncertain')
            self.assertEqual(c.execute('SELECT output FROM automation_steps WHERE input_id=?', (b['id'],)).fetchone()[0], 'second-confirmed')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM automation_steps WHERE input_id=?', (a['id'],)).fetchone()[0], 0)

    def test_pause_while_waiting_for_model_slot_prevents_send_and_other_task_still_works(self):
        a, b = self.two_inputs()
        @contextmanager
        def paused_before_slot_acquired():
            auto.action(a['id'], 'pause')
            yield
        # Simulate admission of a waiting request after the administrator pauses.
        # Keep llm.chat's actual slot/guard path, mock only the wire transport.
        with patch.object(models, 'slot', paused_before_slot_acquired), patch.object(llm, '_legacy_chat', return_value='must-not-send') as wire:
            try:
                auto.call(a, 'independent-stage', [{'role': 'user', 'content': 'first'}])
            except (auto.Error, ValueError):
                pass
            wire.assert_not_called()
        with patch.object(llm, 'chat', return_value='healthy-task') as model:
            self.assertEqual(auto.call(b, 'independent-stage', [{'role': 'user', 'content': 'second'}]), 'healthy-task')
            self.assertEqual(model.call_count, 1)
