"""HTTP user journeys with real schedulers; model replies remain synthetic."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_human_ai as human_fixture
import test_long_context_http as long_fixture
from novel_blind_eval import config, db, llm, long_context_arena as arena
from novel_blind_eval import long_context_tasks as long_tasks, human_ai_tasks as human_tasks
from novel_blind_eval import human_ai_inventory, public_inventory


class LongReviewJourney(unittest.TestCase):
    setUp = long_fixture.LongContextHttpTest.setUp
    client = long_fixture.LongContextHttpTest.client

    def wait_review(self, task_id, *, complete=True):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            code, task = self.admin.call('GET', '/api/admin/long-context/tasks/' + task_id)
            self.assertEqual(code, 200, task)
            reviews = task.get('reviews', [])
            if reviews and (not complete or reviews[0]['status'] == 'awaiting_reviews'):
                return reviews[0]
            time.sleep(.1)
        self.fail('automatic review did not become available: ' + json.dumps(task))

    def create_plan(self, key):
        code, task = self.admin.call('POST', '/api/admin/long-context/tasks', dict(
            name=key, request_key=key, enabled=True, spec=dict(
                source_mode='manual', source='信使在雨夜找到旧宅，敲响紧闭的门。', turns=2,
                output_tokens=100, strategy='tail', max_calls=4, max_runs=1,
                review_policy=dict(enabled=True, strategy='full', scope='both', minimum_readers=1, max_pending=1))))
        self.assertEqual(code, 200, task)
        return task['id']

    def test_admin_plan_to_reader_chapters_overall_and_fresh_admin_evidence(self):
        code, page = self.admin.call('GET', '/long-context')
        self.assertEqual(code, 200); self.assertIn('data-long-tasks', page)
        code, navigation = self.reader.call('GET', '/static/app.js')
        self.assertEqual(code, 200); self.assertIn('["/long-arena", "长篇盲评"', navigation)
        self.assertEqual(self.reader.call('GET', '/long-arena')[0], 200)
        self.assertEqual(self.reader.call('GET', '/api/admin/long-context/reviews')[0], 403)
        with patch.object(llm, 'chat', return_value='信使推门走进旧宅，询问信封上名字的来历。'):
            first_id = self.create_plan('journey-first')
            long_tasks.start()
            try:
                first = self.wait_review(first_id)
                self.assertEqual(first['chapters']['independent_readers'], 0)
                self.assertEqual(first['overall']['independent_readers'], 0)
                for scope in ('chapter', 'chapter', 'overall'):
                    code, pair = self.reader.call('POST', '/api/long-context/next', {})
                    self.assertEqual(code, 200, pair); self.assertEqual(pair['scope'], scope)
                    self.assertFalse({'comparison_id', 'run_ids', 'model_snapshot', 'source_evidence'} & pair.keys())
                    ballot = dict(id=pair['id'], a=dict.fromkeys(arena.DIMENSIONS, 4), b=dict.fromkeys(arena.DIMENSIONS, 3))
                    self.assertEqual(self.reader.call('POST', '/api/long-context/vote', ballot), (200, {'counted': True}))
                self.assertEqual(self.reader.call('POST', '/api/long-context/next', {}), (200, {'done': True}))
                path = '/api/admin/long-context/reviews/' + first['review_id']
                code, evidence = self.admin.call('GET', path)
                self.assertEqual(code, 200, evidence)
                self.assertEqual(evidence['chapters']['independent_readers'], 1)
                self.assertEqual(evidence['overall']['independent_readers'], 1)
                self.assertTrue(evidence['ready_for_decision'])
                # Administrator research scoring is never counted as a new reader vote.
                self.assertEqual(self.admin.call('POST', f"/api/admin/long-context/runs/{first['run_ids'][0]}/steps/0/score", dict.fromkeys(arena.DIMENSIONS, 0))[0], 200)
                self.assertEqual(self.admin.call('GET', path)[1]['chapters'], evidence['chapters'])
                second = self.wait_review(self.create_plan('journey-second'))
                self.assertFalse(set(first['run_ids']) & set(second['run_ids']))
                self.assertEqual(second['chapters']['independent_readers'], 0)
                self.assertEqual(second['overall']['independent_readers'], 0)
                self.assertFalse(second['ready_for_decision'])
            finally:
                long_tasks.stop()


class InventoryJourney(unittest.TestCase):
    setUp = human_fixture.HumanAITest.setUp
    storage = human_fixture.HumanAITest.storage
    reader = human_fixture.HumanAITest.reader

    def wait_ready(self, excluding=''):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            # Observation only: no reader warm/claim request drives the scheduler.
            with db.read() as c:
                rows = c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                                 "WHERE t.status='ready' AND t.id!=?", (excluding,)).fetchall()
            if rows:
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['owner'], public_inventory.SERVER_OWNER)
                return rows[0]['id']
            time.sleep(.05)
        self.fail('server scheduler did not prepare the inventory')

    def test_primary_configuration_no_browser_preparation_claim_and_bounded_refill(self):
        self.enterContext(patch.object(config, 'ADMIN_TOKEN', 'synthetic-inventory-token'))
        path = '/api/admin/human-ai/inventory'
        with db.connect() as c:
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))
            vid = c.execute("SELECT id FROM variants WHERE kind='human' LIMIT 1").fetchone()[0]
            pid = c.execute("INSERT INTO premises(text,source) VALUES('另一部小说','another-book#1')").lastrowid
            source = '清晨，旅人走出山村。他在桥边捡到一封没有署名的信。\n\n' * 25
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)', (pid, vid, source, source, len(source)))
        code, page = self.client.call('GET', '/human-ai-inventory')
        self.assertEqual(code, 200); self.assertIn('inventoryForm', page)
        body = dict(enabled=True, target_inventory=1, max_pending=1, interval_seconds=1, daily_calls=4, revision=0)
        self.assertEqual(self.client.call('PUT', path, body, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.client.call('PUT', path, body, {'X-Admin-Token': 'synthetic-inventory-token'})[0], 403)
        self.assertEqual(self.reader().call('PUT', path, body)[0], 403)
        self.assertEqual(self.client.call('PUT', path, body)[0], 200)
        other = self.reader()
        with db.connect() as c:
            c.execute("UPDATE users SET role='reader' WHERE participant_id=?", (other.pid,))
        with patch.object(llm, 'chat', side_effect=lambda messages, **kw: human_fixture.PROMPT if kw['max_tokens'] == 1600 else human_fixture.DRAFT) as model:
            human_tasks.start()
            try:
                first = self.wait_ready()
                self.assertEqual(model.call_count, 2)
                code, claim = self.client.call('POST', '/api/human-ai', {'request_key': 'journey-claim'})
                self.assertEqual(code, 200, claim); self.assertIn('battle', claim)
                code, shared = other.call('POST', '/api/human-ai', {'request_key': 'other-claim'})
                self.assertEqual(code, 200, shared)
                pair = lambda result: {result['battle'][s]['id'] for s in ('a','b')}
                self.assertEqual(pair(shared), pair(claim))
                self.assertEqual(other.call('POST', '/api/human-ai/tasks/' + first + '/cancel', {})[0], 403)
                with db.connect() as c:
                    self.assertEqual(public_inventory.summary(c)['prepared'], 1)
                    self.assertEqual(public_inventory.candidates(c, self.client.pid), [])
                    self.assertEqual(public_inventory.candidates(c, other.pid), [])
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues').fetchone()[0], 2)
                    c.execute('UPDATE issues SET issued_at=issued_at-120')
                for client, result in ((self.client,claim),(other,shared)):
                    battle = result['battle']
                    ballot = dict(a=battle['a']['id'],b=battle['b']['id'],winner='a',seconds=60)
                    self.assertEqual(client.call('POST','/api/battle',ballot)[0],200)
                    self.assertEqual(client.call('POST','/api/battle',ballot)[0],200)
                # Actual scheduler wake after both claims: shared stock remains
                # full and does not generate a replacement for either reader.
                observed = threading.Event()
                original_tick = human_ai_inventory.tick
                def observe_tick():
                    result = original_tick()
                    observed.set()
                    return result
                with patch.object(human_ai_inventory,'tick',side_effect=observe_tick):
                    human_tasks.kick()
                    self.assertTrue(observed.wait(5), 'scheduler did not respond to a later wake')
                self.assertEqual(model.call_count, 2)
                with db.read() as c:
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],1)
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM battles').fetchone()[0],2)
                # A real global deficit, created by raising the target through
                # the administrator API, refills without a reader warm request.
                code, updated = self.client.call('PUT',path,dict(target_inventory=2,revision=1))
                self.assertEqual(code,200,updated)
                second = self.wait_ready(excluding=first)
                self.assertNotEqual(first, second)
                self.assertEqual(model.call_count, 4)
                with db.read() as c:
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM human_ai_tasks WHERE status IN ('queued','running','ready')").fetchone()[0], 2)
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_inventory_tasks').fetchone()[0], 2)
                    self.assertEqual(public_inventory.summary(c)['prepared'], 2)
                    self.assertEqual(len(public_inventory.candidates(c,self.client.pid)),1)
                self.assertEqual(self.client.call('POST', '/api/human-ai', {'request_key': 'journey-claim'})[1]['battle'], claim['battle'])
                code, next_claim = self.client.call('POST','/api/human-ai',{'request_key':'journey-second'})
                self.assertEqual(code,200,next_claim)
                self.assertFalse(pair(next_claim) & pair(claim))
                self.assertEqual(model.call_count, 4)
                # Disable via the same primary-admin UI API, retaining the exact budget ledger.
                self.assertEqual(self.client.call('PUT', path, {'enabled': False, 'revision': 2})[0], 200)
                self.assertEqual(self.client.call('GET', path)[1]['usage']['calls'], 4)
                with db.read() as c:
                    self.assertEqual(human_tasks.get(c, self.client.pid, second)['status'], 'ready')
                    self.assertEqual(public_inventory.summary(c)['prepared'],2)
            finally:
                human_tasks._stop.set(); human_tasks._wake.set()
                human_tasks._thread.join(5)
                self.assertFalse(human_tasks._thread.is_alive())
