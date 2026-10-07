import json
import unittest
from unittest.mock import patch

import test_long_context_tasks as fixture
from novel_blind_eval import db, llm
from novel_blind_eval import long_context_arena as arena, long_context_memory as memory
from novel_blind_eval import long_context_tasks as tasks


class MemoryTest(unittest.TestCase):
    setUp = fixture.NamedTasksTest.setUp
    source = '信使从雨夜归来，怀里藏着一封没有署名的信。'

    def run_pair(self, strategy, **extra):
        with db.connect() as c:
            return arena.create_comparison(c, dict(source=self.source, task='继续写故事', strategies=['full', strategy],
                turns=2, context_limit=1200, output_tokens=100, model_snapshot={k:v for k,v in self.ep.items() if k != 'key'},
                history_mode='fixed_history', reference_chapters=['信使把信交给守门人。'], **extra))

    def reply(self, messages, **kw):
        llm._usage.last_result = dict(usage=dict(prompt_tokens=20, completion_tokens=10, total_tokens=30))
        if messages[0]['content'].startswith('为小说'):
            return json.dumps(dict(records=[dict(subject='信使', fact='藏着一封信', quote=self.source)]), ensure_ascii=False)
        return '守门人看着信封，迟疑地问起寄信人的名字。'

    def test_three_model_memories_citations_snapshots_and_shared_history(self):
        for strategy in memory.STRATEGIES:
            pair = self.run_pair(strategy)
            with patch.object(llm, 'chat', side_effect=self.reply) as chat:
                for run in pair['runs']:
                    arena.run(run['id'])
                self.assertEqual(chat.call_count, 6)
            with db.read() as c:
                left, right = [r['id'] for r in pair['runs']]
                self.assertEqual([r[0] for r in c.execute('SELECT context_snapshot FROM long_context_steps WHERE run_id=? ORDER BY turn', (left,))],
                                 [r[0] for r in c.execute('SELECT context_snapshot FROM long_context_steps WHERE run_id=? ORDER BY turn', (right,))])
                record = memory.evidence(c, right, 1)
                self.assertEqual(record['records'][0]['quote'], self.source)
                self.assertFalse(record['metrics']['quality_proxy'])
                self.assertEqual(record['metrics']['memory_input_tokens'], 20)
                self.assertNotIn('key', record['model_snapshot'])
                self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls WHERE run_id=?', (right,)).fetchone()[0], 4)

    def test_invalid_citation_stops_before_prose_and_preserves_bill(self):
        pair = self.run_pair('model_summary')
        rid = pair['runs'][1]['id']
        with patch.object(llm, 'chat', return_value=json.dumps(dict(records=[dict(subject='人物', fact='事实', quote='原文不存在的引用。')]), ensure_ascii=False)) as chat:
            with self.assertRaisesRegex(ValueError, '引用约束'):
                arena.run(rid)
            self.assertEqual(chat.call_count, 1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM long_context_calls WHERE run_id=?', (rid,)).fetchone()[0], 'rejected')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_steps WHERE run_id=?', (rid,)).fetchone()[0], 0)

    def test_memory_budget_unknown_and_checkpoint_reuse(self):
        pair = self.run_pair('model_event_memory', max_calls=1)
        rid = pair['runs'][1]['id']
        with patch.object(llm, 'chat', side_effect=self.reply) as chat:
            with self.assertRaisesRegex(ValueError, '预算'):
                arena.run(rid)
            self.assertEqual(chat.call_count, 1)
            with db.connect() as c:
                arena.retry(c, rid)
            with self.assertRaisesRegex(ValueError, '预算'):
                arena.run(rid)
            self.assertEqual(chat.call_count, 1)
        pair = self.run_pair('model_summary')
        rid = pair['runs'][1]['id']
        with patch.object(llm, 'chat', side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                arena.run(rid)
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '未确认'):
                arena.retry(c, rid)

    def test_automatic_policy_generates_pair_and_publishes_without_browser(self):
        with db.connect() as c:
            task = tasks.save(c, dict(name='自动供评', request_key='auto-review', enabled=True, spec=dict(
                source_mode='manual', source=self.source, turns=2, output_tokens=100, strategy='tail',
                max_calls=4, review_policy=dict(enabled=True, strategy='full', scope='both', minimum_readers=1, max_pending=1))))
        with patch.object(llm, 'chat', return_value='守门人看了看信封。') as chat:
            for _ in range(4):
                self.assertTrue(tasks.tick())
            self.assertEqual(chat.call_count, 4)
        with db.read() as c:
            result = tasks.get(c, task['id'])
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(result['progress']['completed_turns'], 2)
            self.assertEqual(result['progress']['calls'], 4)
            self.assertEqual(result['reviews'][0]['status'], 'awaiting_reviews')
            self.assertTrue(c.execute('SELECT 1 FROM long_context_publications').fetchone())

    def test_evaluation_reference_chapters_are_sealed_from_training(self):
        self.run_pair('tail', split='evaluation')
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '留出'):
                tasks.safe_source(c, '信使把信交给守门人。', 'training')


if __name__ == '__main__':
    unittest.main()
