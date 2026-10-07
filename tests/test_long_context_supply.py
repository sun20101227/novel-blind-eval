import copy
import json
import unittest
from unittest.mock import patch

import test_long_context_tasks as fixture
from novel_blind_eval import auth, blind_protocol as blind, db, llm
from novel_blind_eval import long_context_arena as arena, long_context_tasks as tasks
from novel_blind_eval import long_context_supply as supply, long_context_review as review


def descriptor(key, prompt):
    value = dict(id=key, revision='1', prompt=prompt)
    return dict(value, fingerprint=blind.digest(value))


class SupplyTest(unittest.TestCase):
    setUp = fixture.NamedTasksTest.setUp

    def payload(self, **kw):
        return dict(request_key='candidate-new', baseline=descriptor('base', '以行动刻画人物。'),
                    candidate=descriptor('candidate', '先铺设冲突，再用行动和对话刻画人物。'),
                    source='雨夜中，信使拿着尚未拆封的信站在门外。', source_authorized=True,
                    task='续写下一章，保持因果与人物动机一致。', model_snapshot=blind.snapshot(self.ep),
                    split='training', turns=2, output_tokens=100, minimum_readers=1, **kw)

    def create(self, body=None):
        with db.connect() as c:
            return supply.request_review(c, body or self.payload())

    def state(self, rid):
        with db.read() as c:
            return supply.evidence(c, rid)

    def finish(self, item):
        with patch.object(llm, 'chat', return_value='信使走进屋内，决定先询问信件的来历。') as model:
            for _ in range(4):
                self.assertTrue(tasks.tick())
            self.assertEqual(model.call_count, 4)
        self.assertEqual(self.state(item['review_id'])['status'], 'awaiting_reviews')

    def ballot(self, reader='reader'):
        with db.connect() as c:
            pair = review.next_pair(c, reader)
            self.assertNotIn('comparison_id', pair)
            self.assertNotIn('candidate', json.dumps(pair))
            out = review.vote(c, reader, dict(id=pair['id'], a={k: 4 for k in arena.DIMENSIONS}, b={k: 3 for k in arena.DIMENSIONS}))
            self.assertTrue(out['counted'])
            return pair

    def test_new_runs_new_votes_fresh_evidence_and_scope(self):
        first = self.create(); self.finish(first)
        self.assertFalse(self.state(first['review_id'])['ready_for_decision'])
        self.assertEqual(self.ballot()['scope'], 'chapter')
        self.assertEqual(self.state(first['review_id'])['chapters']['independent_readers'], 0)
        self.assertEqual(self.ballot()['chapter'], 2)
        self.assertFalse(self.state(first['review_id'])['ready_for_decision'])
        self.assertEqual(self.ballot()['scope'], 'overall')
        done = self.state(first['review_id'])
        self.assertTrue(done['usable_for_training'])
        self.assertEqual(done['overall']['independent_readers'], 1)
        newer = self.payload(); newer['request_key'] = 'next-revision'
        newer['candidate'] = descriptor('candidate', '更清楚地铺设动机与事件因果。')
        second = self.create(newer)
        self.assertFalse(set(first['run_ids']) & set(second['run_ids']))
        self.assertEqual(second['chapters']['independent_readers'], 0)
        self.assertFalse(second['ready_for_decision'])
        with db.connect() as c:
            self.assertEqual(supply.request_review(c, newer)['review_id'], second['review_id'])
            newer['task'] += '新要求'
            with self.assertRaisesRegex(auth.AuthError, '请求键'):
                supply.request_review(c, newer)

    def test_fingerprints_authorization_axes_and_untrusted_source_evidence(self):
        for change in ({'source_authorized': False}, {'source_evidence': {'book_keys': []}},
                       {'strategies': ['full', 'tail']}, {'baseline': descriptor('x', '相同提示'), 'candidate': descriptor('y', '相同提示')}):
            with self.subTest(change=change), self.assertRaises(auth.AuthError):
                self.create({**self.payload(), **change})
        bad = self.payload(); bad['candidate']['fingerprint'] = '0' * 64
        with self.assertRaisesRegex(auth.AuthError, '指纹'):
            self.create(bad)

    def test_holdout_cannot_be_bypassed_by_supplied_evidence(self):
        sealed = self.payload(); sealed['split'] = 'evaluation'
        self.create(sealed)
        training = self.payload(); training['request_key'] = 'training'; training['source_evidence'] = {}
        with self.assertRaisesRegex((auth.AuthError, tasks.Error, ValueError), '留出|训练|评测'):
            self.create(training)

    def test_unknown_restart_pause_and_confirmed_steps_are_not_replayed(self):
        item = self.create(); rid = item['review_id']
        with patch.object(llm, 'chat', side_effect=TimeoutError()) as chat:
            tasks.tick(); tasks.tick()
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.state(rid)['status'], 'needs_review')
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '未确认'):
                supply.action(c, rid, 'resume')
            supply.action(c, rid, 'resume', True)
        with patch.object(llm, 'chat', return_value='已确认的一章正文。') as chat:
            tasks.tick()
            with db.connect() as c:
                supply.action(c, rid, 'pause')
            tasks.tick()
            self.assertEqual(chat.call_count, 1)
            with db.connect() as c:
                supply.action(c, rid, 'resume')
                c.execute("UPDATE long_context_runs SET status='running' WHERE id=?", (item['run_ids'][0],))
            for _ in range(4):
                tasks.tick()
            self.assertEqual(chat.call_count, 4)
        self.assertEqual(self.state(rid)['status'], 'awaiting_reviews')
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 5)

    def test_local_source_rechecked_at_vote_and_evaluation_not_training(self):
        item = self.create(); self.finish(item)
        with db.connect() as c:
            pair = review.next_pair(c, 'r')
            supply.action(c, item['review_id'], 'cancel')
            with self.assertRaises(Exception):
                review.vote(c, 'r', dict(id=pair['id'], a={k: 4 for k in arena.DIMENSIONS}, b={k: 3 for k in arena.DIMENSIONS}))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_reader_scores').fetchone()[0], 0)
        payload = self.payload(); payload.update(request_key='evaluation', split='evaluation', source='山城的清晨，她收到一束没有署名的鲜花。')
        item = self.create(payload); self.finish(item)
        for _ in range(3):
            self.ballot('independent')
        state = self.state(item['review_id'])
        self.assertTrue(state['ready_for_decision'])
        self.assertFalse(state['usable_for_training'])

    def test_budget_fair_turns_and_different_strategy_axis(self):
        body = self.payload(); body.update(axis='strategy', strategies=['full', 'tail'], candidate=body['baseline'], max_calls=1)
        item = self.create(body)
        with patch.object(llm, 'chat', return_value='继续行走。') as chat:
            for _ in range(4):
                tasks.tick()
            self.assertEqual(chat.call_count, 2)
        with db.read() as c:
            self.assertEqual([c.execute('SELECT COUNT(*) FROM long_context_steps WHERE run_id=?', (r,)).fetchone()[0] for r in item['run_ids']], [1, 1])
            self.assertFalse(c.execute('SELECT 1 FROM long_context_publications').fetchone())
        self.assertEqual(self.state(item['review_id'])['status'], 'needs_review')
