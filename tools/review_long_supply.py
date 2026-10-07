"""Independent synthetic acceptance against an exported, immutable arena commit."""
import argparse
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument('--checkout', required=True)
args = parser.parse_args()
root = Path(args.checkout).resolve()
sys.dont_write_bytecode = True
sys.path[:0] = [str(root), str(root/'tests')]
import test_long_context_supply as fixture
import test_long_context_http as http_fixture
from novel_blind_eval import auth, db, llm, long_context_arena as arena, long_context_supply as supply, long_context_review as review


class SupplyAcceptance(unittest.TestCase):
    setUp = fixture.SupplyTest.setUp
    payload = fixture.SupplyTest.payload
    create = fixture.SupplyTest.create
    state = fixture.SupplyTest.state

    def finish(self, item):
        with patch.object(llm, 'chat', return_value='合成的复评章节，人物完成了新的行动。') as wire:
            for _ in range(4):
                supply.process(item['review_id'])
            self.assertEqual(wire.call_count, 4)

    def vote_all(self, owner):
        for _ in range(3):
            with db.connect() as c:
                item = review.next_pair(c, owner)
                scores = dict.fromkeys(arena.DIMENSIONS, 4)
                with self.assertRaises(auth.AuthError):
                    review.vote(c, 'other-reader', dict(id=item['id'], a=scores, b=scores))
                review.vote(c, owner, dict(id=item['id'], a=scores, b=scores))

    def test_fresh_votes_are_bound_to_exact_runs_and_evaluation_never_trains(self):
        first = self.create()
        self.finish(first)
        self.vote_all('reader')
        self.assertTrue(self.state(first['review_id'])['usable_for_training'])
        body = self.payload();body.update(request_key='separate', source='清晨的合成港口，船长决定启航。', split='evaluation')
        second = self.create(body)
        self.assertEqual(second['chapters']['independent_readers'], 0)
        self.assertFalse(second['ready_for_decision'])
        self.assertFalse(set(first['run_ids']) & set(second['run_ids']))
        self.finish(second)
        self.vote_all('reader')  # Already finished the earlier comparison.
        result = self.state(second['review_id'])
        self.assertTrue(result['ready_for_decision'])
        self.assertFalse(result['usable_for_training'])

    def text_source(self, book, body):
        with db.connect() as c:
            pid = c.execute('INSERT INTO premises(text,source) VALUES(?,?)', ('synthetic premise', book+'#1')).lastrowid
            vid = c.execute("INSERT INTO variants(name,kind,status) VALUES(?,'human','approved')", (book,)).lastrowid
            return c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content) VALUES(?,?,?,?)', (pid,vid,body,body)).lastrowid

    def test_public_book_evaluation_isolates_other_fragments_from_training(self):
        first = '雨夜的信使站在合成城堡外等待回音。'
        second = '清晨的园丁在合成花园里找到一枚钥匙。'
        tid = self.text_source('synthetic-shared-book', first+'\n'+second)
        body = self.payload();body.update(source=first, split='evaluation', source_evidence={'text_id':tid})
        self.create(body)
        body.update(request_key='same-book-training', source=second, split='training')
        blocked = False
        try:
            self.create(body)
        except (auth.AuthError, ValueError):
            blocked = True
        unrelated = '傍晚的合成山村里，旅人准备寻找新的道路。'
        other = self.text_source('synthetic-other-book', unrelated)
        body.update(request_key='other-book-training', source=unrelated, source_evidence={'text_id':other})
        self.assertTrue(self.create(body)['review_id'])
        self.assertTrue(blocked, 'different fragments of one public evaluation book were admitted to training')

    def test_revoked_text_source_cannot_be_issued_or_voted(self):
        body = self.payload()
        tid = self.text_source('synthetic-revocable', body['source'])
        body['source_evidence'] = {'text_id':tid}
        item = self.create(body);self.finish(item)
        with db.connect() as c:
            pair = review.next_pair(c, 'reader')
            c.execute('UPDATE texts SET active=0 WHERE id=?', (tid,))
        with db.connect() as c:
            self.assertTrue(review.next_pair(c, 'another')['done'])
            with self.assertRaises(auth.AuthError):
                review.vote(c, 'reader', dict(id=pair['id'], a=dict.fromkeys(arena.DIMENSIONS,4), b=dict.fromkeys(arena.DIMENSIONS,4)))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_reader_scores').fetchone()[0], 0)


class SupplyHTTPAcceptance(unittest.TestCase):
    setUp = http_fixture.LongContextHttpTest.setUp
    client = http_fixture.LongContextHttpTest.client

    def test_reader_csrf_and_unknown_ack_require_existing_permissions(self):
        body = dict(request_key='http-review', baseline=fixture.descriptor('base','以行动写人物'),
                    candidate=fixture.descriptor('new','以对话写人物'), source='全新的合成场景，人物正在等待日出。',
                    source_authorized=True, task='续写一章', turns=1, output_tokens=100)
        root = '/api/admin/long-context/reviews'
        self.assertEqual(self.reader.call('POST', root, body)[0], 403)
        self.assertEqual(self.admin.call('POST', root, body, {'X-CSRF-Token':''})[0], 403)
        self.assertEqual(self.admin.call('POST', root, dict(body, source_authorized=False))[0], 400)
        code, item = self.admin.call('POST', root, body)
        self.assertEqual(code, 200, item)
        with db.connect() as c:
            uid = auth.create_user(c, 'helper', 'helper@example.invalid', 'helper-password', role='admin', verified=True)
        helper = self.client();self.assertEqual(helper.login('helper','helper-password')[0], 200)
        path = root+'/'+item['review_id']+'/resume'
        self.assertEqual(helper.call('POST', path, {'acknowledge_uncertain':True})[0], 403)
        self.assertEqual(self.admin.call('POST',path,{'acknowledge_uncertain':True},{'X-Admin-Token':'test-token'})[0],403)


suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(c) for c in (SupplyAcceptance, SupplyHTTPAcceptance)])
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
