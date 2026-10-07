"""Real auto-generation admission with synthetic protocol responses only."""
import importlib.util
import unittest
from unittest.mock import patch

import test_auto_generation as fixture
from novel_blind_eval import config, db, generation_control as control, llm
from novel_blind_eval import model_transport as transport


@unittest.skipUnless(importlib.util.find_spec('novel_blind_eval.model_governance'),
                     'requires resource governance fixed combination')
class AutoGenerationGovernance(unittest.TestCase):
    setUpCloud = fixture.Supply.setUpCloud
    tearDownCloud = fixture.Supply.tearDownCloud
    attach = fixture.Supply.attach
    setUp = fixture.Supply.setUp
    tearDown = fixture.Supply.tearDown
    wait = fixture.Supply.wait
    window = fixture.Supply.window
    reply = fixture.Supply.reply

    def test_global_cap_resumes_same_checkpoints_and_keeps_local_counts(self):
        from novel_blind_eval import model_governance as governance, schedules
        wid = self.window(3)
        with db.connect() as c:
            governance.configure(c, {'daily_calls': 1})
        with patch.object(transport, 'complete', side_effect=self.reply) as wire:
            jid = schedules.run_window(wid)[0]
            self.assertEqual(self.wait(jid)['done'], 0)
            self.assertEqual(wire.call_count, 1)
            with db.read() as c:
                self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?', (wid,)).fetchone()[0], 1)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0], 1)
                self.assertEqual(c.execute('SELECT status FROM site_model_calls').fetchone()[0], 'succeeded')
                charged = governance.totals(c, db.now()[:10])
            self.attach()
            with db.connect() as c:
                self.assertEqual(governance.totals(c, db.now()[:10]), charged)
                governance.configure(c, {'daily_calls': 3})
            self.assertEqual(self.wait(control.retry(jid))['done'], 1)
            self.assertEqual(wire.call_count, 3)
            with db.read() as c:
                self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 3)
                self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?', (wid,)).fetchone()[0], 3)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0], 3)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status!='succeeded'").fetchone()[0], 0)
            with self.assertRaises(control.Paused):
                schedules.run_window(wid)
            self.assertEqual(wire.call_count, 3)

    def test_confirmed_response_without_usage_preserves_reserved_budget(self):
        from novel_blind_eval import model_governance as governance
        response = transport.Result('故事。' * 120, 'synthetic', None, 'stop')
        with patch.object(transport, 'complete', return_value=response) as wire:
            self.assertEqual(self.wait(llm.start_job(self.vid, [self.pid]))['done'], 1)
            self.assertEqual(wire.call_count, 3)
        with db.read() as c:
            rows = c.execute('SELECT status,actual_tokens,reserved_tokens FROM site_model_calls').fetchall()
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(r['status'] == 'succeeded' and r['actual_tokens'] is None for r in rows))
            self.assertEqual(governance.totals(c, db.now()[:10])['tokens'], sum(r['reserved_tokens'] for r in rows))

    def test_known_invalid_output_does_not_replay_from_global_success_cache(self):
        from novel_blind_eval import model_governance as governance
        with db.connect() as c:
            c.execute("UPDATE variants SET workflow='reviewed',pre_steps='[]',post_steps='[]' WHERE id=?", (self.vid,))
        def response(text):
            return transport.Result(text, 'synthetic', {'total_tokens': 4}, 'stop')
        with patch.object(config, 'EXCERPT_CHARS', 100):
            with patch.object(transport, 'complete', return_value=response('not JSON')) as wire:
                jid = llm.start_job(self.vid, [self.pid])
                self.assertEqual(self.wait(jid)['failed'], 1)
                self.assertEqual(wire.call_count, 1)
            with db.read() as c:
                self.assertEqual(c.execute('SELECT status FROM model_calls').fetchone()[0], 'rejected')
                rejected_id = c.execute('SELECT id FROM site_model_calls').fetchone()[0]
                self.assertEqual(c.execute('SELECT status FROM site_model_calls').fetchone()[0], 'rejected')
                used = governance.totals(c, db.now()[:10])
            self.attach()
            answers = ['{"scenes":["out","home"]}', '她沿着街道慢慢走。'*40,
                       '她终于慢慢走回家。'*40, '{"passed":true,"issues":[]}', '{"passed":true,"issues":[]}']
            with patch.object(transport, 'complete', side_effect=[response(x) for x in answers]) as wire:
                self.assertEqual(self.wait(control.retry(jid))['done'], 1)
                self.assertEqual(wire.call_count, 5)
            with db.read() as c:
                old = c.execute('SELECT status,result FROM site_model_calls WHERE id=?', (rejected_id,)).fetchone()
                self.assertEqual(tuple(old), ('rejected', 'not JSON'))
                self.assertEqual(governance.totals(c, db.now()[:10])['calls'], used['calls'] + 5)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0], 6)

    def test_rejection_after_local_reservation_is_not_unknown_and_healthy_task_runs(self):
        from novel_blind_eval import model_governance as governance
        begin, guard = control.begin, control.guard
        entered = False
        def reserve(*args, **kwargs):
            nonlocal entered
            cid = begin(*args, **kwargs)
            entered = True
            return cid
        def reject_before_wire(*args, **kwargs):
            guard(*args, **kwargs)
            if entered:
                raise ValueError('synthetic pre-send eligibility rejection')
        with patch.object(control, 'begin', side_effect=reserve), patch.object(control, 'guard', side_effect=reject_before_wire), patch.object(transport, 'complete') as wire:
            jid = llm.start_job(self.vid, [self.pid])
            self.assertEqual(self.wait(jid)['done'], 0)
            wire.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM site_model_calls').fetchone()[0], 'not_sent')
            self.assertEqual(c.execute('SELECT status FROM model_calls').fetchone()[0], 'failed')
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 0)
        with patch.object(transport, 'complete', side_effect=self.reply) as wire:
            self.assertEqual(self.wait(control.retry(jid))['done'], 1)
            self.assertEqual(wire.call_count, 3)
        with db.read() as c:
            self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 3)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status IN ('sending','uncertain')").fetchone()[0], 0)
