import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, llm, long_context_arena as lc, blind_protocol


class LongContextExecutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(self.tmp.name) / 'runs.db'))
        db.init()
        self.ep = {'model': 'fixture', 'base_url': 'http://localhost:1/v1', 'key': 'not-a-secret'}
        self.enterContext(patch.object(llm, 'endpoint', return_value=self.ep))
        self.payload = dict(source='雨夜她回到旧宅。\n\n门后有一封信。', turns=3, model_snapshot=blind_protocol.snapshot(self.ep))

    def create(self, **kw):
        with db.connect() as c:
            return lc.create(c, dict(self.payload, **kw))['id']

    def test_full_is_complete_or_fails_before_call_and_budget_is_reserved(self):
        rid = self.create(strategy='full', context_limit=200, source='前文' * 150)
        with patch.object(llm, 'chat') as chat, self.assertRaisesRegex(ValueError, '完整上下文'):
            lc.run(rid)
        chat.assert_not_called()
        rid = self.create(strategy='tail', max_tokens=100)
        with patch.object(llm, 'chat') as chat, self.assertRaisesRegex(ValueError, '预算'):
            lc.run(rid)
        chat.assert_not_called()
        self.assertEqual(lc._compress('前情\n\n后文', 'full', 200), '前情\n\n后文')

    def test_pause_after_chapter_then_resume_reuses_confirmed_output(self):
        rid = self.create(strategy='rolling_summary')
        def chat(*args, **kw):
            with db.connect() as c:
                lc.pause(c, rid)
            return '第一章：她拿起信。'
        with patch.object(llm, 'chat', side_effect=chat) as model:
            paused = lc.run(rid)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(paused['status'], 'paused')
        with db.connect() as c:
            lc.retry(c, rid)
        with patch.object(llm, 'chat', side_effect=['第二章：她打开信。', '第三章：她终于明白。']) as model:
            done = lc.run(rid)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(done['status'], 'finished')
        self.assertIn('第一章', done['steps'][1]['context_snapshot'])
        self.assertIn('第二章', done['steps'][2]['context_snapshot'])
        with patch.object(llm, 'chat') as model:
            self.assertEqual(lc.run(rid)['status'], 'finished')
        model.assert_not_called()

    def test_unknown_call_requires_acknowledgement_and_retains_reserved_budget(self):
        rid = self.create(turns=1)
        with patch.object(llm, 'chat', side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            lc.run(rid)
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '未确认'):
                lc.retry(c, rid)
            lc.retry(c, rid, acknowledge_uncertain=True)
        with patch.object(llm, 'chat', return_value='已确认的新正文。'):
            lc.run(rid)
        with db.connect() as c:
            self.assertEqual([r[0] for r in c.execute('SELECT status FROM long_context_calls ORDER BY id')], ['acknowledged', 'succeeded'])
            self.assertGreater(c.execute('SELECT SUM(reserved_tokens) FROM long_context_calls').fetchone()[0], 10000)

    def test_comparison_freezes_same_source_model_and_budget_and_is_split_isolated(self):
        with db.connect() as c:
            group = lc.create_comparison(c, self.payload)
        self.assertEqual(len(group['runs']), 7)
        with patch.object(llm, 'chat', return_value='下一章保持因果和时间线。') as model:
            results = [lc.run(r['id']) for r in group['runs']]
        self.assertEqual(model.call_count, 21)
        for key in ('source_digest', 'model_snapshot'):
            self.assertEqual(len({json.dumps(r[key], sort_keys=True) for r in results}), 1)
        for key in ('seed', 'max_tokens', 'output_tokens', 'task'):
            self.assertEqual(len({r['request'][key] for r in results}), 1)
        self.assertEqual({r['request']['strategy'] for r in results}, set(lc.STRATEGIES))
        with self.assertRaisesRegex(ValueError, '留出'):
            self.create(split='training')

    def test_actual_legacy_resolver_rejects_changed_model_without_network(self):
        rid = self.create()
        with patch.object(llm, 'endpoint', return_value=dict(self.ep, model='changed')), patch.object(llm, 'chat') as chat:
            with self.assertRaisesRegex(Exception, '配置已改变'):
                lc.run(rid)
        chat.assert_not_called()

    def test_restart_reuses_paid_output_saved_before_chapter_checkpoint(self):
        rid = self.create(turns=1)
        with db.connect() as c:
            c.execute("UPDATE long_context_runs SET status='running' WHERE id=?", (rid,))
            c.execute("INSERT INTO long_context_calls(run_id,turn,status,reserved_tokens,prompt,response,created_at) VALUES(?,0,'succeeded',5000,'saved request','已支付并保存的正文。',?)", (rid, db.now()))
        # A new connection represents reopening the durable database after restart.
        with db.connect() as c:
            lc.retry(c, rid, acknowledge_uncertain=True)
        with patch.object(llm, 'chat') as chat:
            result = lc.run(rid)
        chat.assert_not_called()
        self.assertEqual(result['steps'][0]['response'], '已支付并保存的正文。')

    def test_summary_retains_early_evidence_and_usage_uses_nested_transport_shape(self):
        source = '早年她留下蓝色钥匙。\n\n' + '许多年后她回家。\n\n' * 60
        summary = lc._compress(source, 'rolling_summary', 400)
        self.assertIn('蓝色钥匙', summary)
        self.assertNotEqual(summary, lc._compress(source, 'tail', 400))
        rid = self.create(turns=1, pricing={'input_per_million': 1, 'output_per_million': 2})
        def chat(*a, **k):
            llm._usage.last_result = {'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}}
            return '正文。'
        with patch.object(llm, 'chat', side_effect=chat):
            metrics = lc.run(rid)['steps'][0]['result']
        self.assertEqual(metrics['total_tokens'], 120)
        self.assertAlmostEqual(metrics['estimated_cost'], .00014)
