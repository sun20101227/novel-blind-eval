"""Run with the resource branch present; transport is always synthetic."""
import importlib.util
import json
import unittest
from unittest.mock import patch

import test_long_context_tasks as fixture
from novel_blind_eval import db, llm, generation_control as control
from novel_blind_eval import long_context_arena as arena


@unittest.skipUnless(importlib.util.find_spec('novel_blind_eval.model_governance'), 'requires resource governance integration')
class ResourceIntegration(unittest.TestCase):
    setUp = fixture.NamedTasksTest.setUp
    source = '信使从雨夜归来，怀里藏着一封没有署名的信。'

    def create(self, strategy='tail'):
        with db.connect() as c:
            return arena.create(c, dict(source=self.source, task='继续写', turns=1, output_tokens=100,
                        strategy=strategy, context_limit=1200, max_calls=4,
                        model_snapshot={k: v for k, v in self.ep.items() if k != 'key'}))['id']

    def test_nested_scope_memory_and_prose_each_charge_once_and_reuse(self):
        rid = self.create('model_summary')
        memory = json.dumps({'records': [dict(subject='信使', fact='怀里藏信', quote=self.source)]}, ensure_ascii=False)
        with patch.object(llm, '_legacy_chat', side_effect=[memory, '信使敲响了门。']) as wire:
            with control.request_scope(subsystem='long_context', task_id='outer', operation_id='wrapper'):
                arena.run(rid)
            arena.run(rid)
            self.assertEqual(wire.call_count, 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(DISTINCT operation) FROM site_model_calls').fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status='succeeded'").fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 2)

    def test_business_ack_alone_cannot_bypass_unknown_site_call(self):
        from novel_blind_eval import model_governance as governance
        rid = self.create()
        with patch.object(llm, '_legacy_chat', side_effect=TimeoutError()) as wire:
            with self.assertRaises(TimeoutError):
                arena.run(rid)
            self.assertEqual(wire.call_count, 1)
        with db.connect() as c:
            arena.retry(c, rid, True)
        with patch.object(llm, '_legacy_chat', return_value='信使敲响了门。') as wire:
            with self.assertRaises(governance.Uncertain):
                arena.run(rid)
            wire.assert_not_called()
            with db.connect() as c:
                call = c.execute('SELECT id FROM site_model_calls').fetchone()[0]
                governance.acknowledge(c, call, 'synthetic-admin', True)
                arena.retry(c, rid, True)
            arena.run(rid)
            self.assertEqual(wire.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 2)
