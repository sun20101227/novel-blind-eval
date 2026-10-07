import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import db, long_context_arena


class LongContextArenaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = patch('novel_blind_eval.config.DB_PATH', Path(self.tmp.name) / 'arena.db')
        self.db.start(); self.addCleanup(self.db.stop)
        self.storage = patch('novel_blind_eval.config.STORAGE_BACKEND', 'local')
        self.storage.start(); self.addCleanup(self.storage.stop)
        db.init()
        self.snap = {'model': 'synthetic', 'group_id': 'g', 'profile_id': 'p', 'base_url': 'http://model', 'protocol': 'openai'}

    def test_bounded_snapshots_are_reproducible_for_each_strategy(self):
        source = ('人物在雨夜回到旧宅，门后留下一个未寄出的信。\n\n' * 300)
        calls = []
        def chat(messages, **kwargs):
            prompt = messages[-1]['content']; calls.append(prompt)
            self.assertLessEqual(len(prompt.replace(' ', '')), long_context_arena.MAX_CONTEXT_CHARS + 3000)
            return '她没有拆信，只把钥匙放回口袋。'
        with patch.object(long_context_arena.models, 'resolve', return_value={'model':'synthetic'}), patch.object(long_context_arena.llm, 'chat', side_effect=chat):
            for strategy in long_context_arena.STRATEGIES:
                with db.connect() as c:
                    run = long_context_arena.create(c, dict(name=strategy, source=source, turns=2, strategy=strategy, model_snapshot=self.snap))
                result = long_context_arena.run(run['id'])
                self.assertEqual(result['status'], 'finished')
                self.assertEqual(len(result['steps']), 2)
                self.assertEqual({s['strategy'] for s in result['steps']}, {strategy})
                self.assertTrue(all(len(s['compressed_context']) <= 10000 for s in result['steps']))
        self.assertEqual(len(calls), len(long_context_arena.STRATEGIES) * 2)

    def test_failed_turn_keeps_checkpoint_and_retry_resumes_without_replaying(self):
        replies = ['第一轮续写。', RuntimeError('synthetic timeout'), '第二轮续写。']
        with patch.object(long_context_arena.models, 'resolve', return_value={'model':'synthetic'}), patch.object(long_context_arena.llm, 'chat', side_effect=replies) as chat:
            with db.connect() as c:
                run = long_context_arena.create(c, dict(name='recover', source='前文。' * 100, turns=2, strategy='rolling_summary', model_snapshot=self.snap))
            with self.assertRaises(RuntimeError):
                long_context_arena.run(run['id'])
            failed = long_context_arena.get(run['id'])
            self.assertEqual(failed['status'], 'failed')
            self.assertEqual(len(failed['steps']), 1)
            with db.connect() as c:
                self.assertEqual(long_context_arena.retry(c, run['id'], acknowledge_uncertain=True)['status'], 'queued')
            done = long_context_arena.run(run['id'])
        self.assertEqual(done['status'], 'finished')
        self.assertEqual(len(done['steps']), 2)
        self.assertEqual(chat.call_count, 3)
        self.assertEqual(done['steps'][0]['result']['chars'], len('第一轮续写。'))
        self.assertIn('compression_ratio', done['steps'][0]['result'])
        self.assertIn('elapsed_ms', done['steps'][0]['result'])


if __name__ == '__main__':
    unittest.main()
