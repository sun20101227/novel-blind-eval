"""Fixed-history evaluation material stays out of proposals and public AI tasks."""
import hashlib
import json
import unittest
from unittest.mock import patch

import test_continuous_evolution as evolution_fixture
import test_evolution_feedback as feedback_fixture
import test_human_ai_tasks as human_fixture
from test_human_ai import SOURCE
from novel_blind_eval import db, evolution_feedback as feedback, evolution_worker as worker
from novel_blind_eval import human_ai_tasks, llm, models


def save_request(c, request):
    c.execute("INSERT INTO long_context_runs(name,status,request,source_digest,model_snapshot) VALUES('holdout','finished',?,'unrelated-source','{}')",
              (json.dumps(request, ensure_ascii=False),))


class FixedHistoryFeedback(unittest.TestCase):
    setUp = evolution_fixture.ContinuousEvolution.setUp
    feedback = evolution_fixture.ContinuousEvolution.feedback
    reply = evolution_fixture.ContinuousEvolution.reply

    def test_reference_strings_and_legacy_split_are_sealed_without_character_pollution(self):
        with db.connect() as c:
            for request in (
                dict(split='evaluation', source='独立开篇正文', reference_chapters=['共同参考第一章', '  共同参考第二章  ', None, 3, {}, ['nested-invalid']]),
                dict(source='旧记录开篇正文', reference_chapters=['旧记录共同参考正文']),
                dict(split='training', source='训练开篇正文', reference_chapters=['正常训练参考正文']),
                dict(source=[], reference_chapters='无效字符串不能拆成单字'),
                dict(source={}, reference_chapters={'wrong': '无效对象参考'}),
                dict(source='没有参考章节的旧记录'),
                None, [], 'legacy scalar',
            ):
                save_request(c, request)
            hashes, material = feedback.holdout_material(c)
        for text in ('共同参考第一章', '共同参考第二章', '旧记录共同参考正文', '独立开篇正文', '没有参考章节的旧记录'):
            self.assertIn(text, material)
            self.assertIn(hashlib.sha256(text.encode()).hexdigest(), hashes)
            self.assertIn(hashlib.sha256(models.encode(text).encode()).hexdigest(), hashes)
        for text in ('正', '无', '无效对象参考', 'nested-invalid', '正常训练参考正文', '训练开篇正文'):
            self.assertNotIn(text, material)

    def test_reference_feedback_is_excluded_but_unrelated_training_still_proposes(self):
        secret = 'FIXED_HISTORY_REFERENCE_CHAPTER_SECRET'
        with db.connect() as c:
            c.execute('DELETE FROM judgments')
            save_request(c, dict(split='evaluation', source='distinct opening', history_mode='fixed_history', reference_chapters=[secret]))
            feedback_fixture.FeedbackContracts.seed_reviews(self, c, 'training', secret)
            self.assertEqual(feedback.collect(c), [])
            self.assertIsNone(worker.enqueue(c))
            feedback_fixture.FeedbackContracts.seed_reviews(self, c, 'training', 'HEALTHY_DEVELOPMENT_CHAPTER')
            self.assertTrue(feedback.collect(c))
        captured = []
        def reply(messages, **kwargs):
            if '提出可复用小说写作策略' in messages[0]['content']:
                captured.append(json.dumps(messages, ensure_ascii=False))
            return self.reply(messages, **kwargs)
        with patch.object(llm, 'chat', side_effect=reply):
            worker.tick()
        self.assertEqual(len(captured), 1)
        self.assertIn('HEALTHY_DEVELOPMENT_CHAPTER', captured[0])
        self.assertNotIn(secret, captured[0])

    def test_queued_proposal_is_rechecked_after_reference_becomes_holdout(self):
        secret = '开发反馈中后来被共同历史封存的章节内容'
        with db.connect() as c:
            c.execute('UPDATE premises SET text=? WHERE id=?', (secret, self.dev))
            rid = worker.enqueue(c)
            self.assertIsNotNone(rid)
            save_request(c, dict(source='legacy opening', reference_chapters=[secret]))
        with patch.object(llm, 'chat') as model:
            worker.tick()
        model.assert_not_called()


class FixedHistoryPublicSource(unittest.TestCase):
    storage = human_fixture.TasksTest.storage
    setUp = human_fixture.TasksTest.setUp
    reader = human_fixture.TasksTest.reader
    request = human_fixture.TasksTest.request
    status = human_fixture.TasksTest.status

    def test_public_human_ai_cannot_send_a_sealed_reference_chapter(self):
        with db.connect() as c:
            save_request(c, dict(split='evaluation', source='different opening', history_mode='fixed_history', reference_chapters=[SOURCE]))
        tid = self.request('sealed-reference')['task']['id']
        with patch.object(llm, 'chat') as model:
            human_ai_tasks.process(tid)
        model.assert_not_called()
        self.assertEqual(self.status(tid)['status'], 'failed')
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_battles').fetchone()[0], 0)
