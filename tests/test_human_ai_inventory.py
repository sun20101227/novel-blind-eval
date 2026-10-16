import json
import threading
import unittest
from unittest.mock import patch

import test_human_ai as fixture
from novel_blind_eval import auth, db, llm, models, config
from novel_blind_eval import human_ai_inventory as inventory, human_ai_tasks as tasks


class InventoryTest(unittest.TestCase):
    setUp = fixture.HumanAITest.setUp
    storage = fixture.HumanAITest.storage
    reader = fixture.HumanAITest.reader

    def plan(self, owners=None, **kw):
        with db.connect() as c:
            return inventory.save(c, dict(enabled=True, owners=owners or [self.client.pid], interval_seconds=1, **kw))

    def tick(self):
        with db.connect() as c:
            db.set_meta(c, 'human_ai_inventory_next', '0')
        return inventory.tick()

    def row(self, owner=None):
        with db.read() as c:
            return dict(c.execute('SELECT * FROM human_ai_tasks ORDER BY rowid DESC LIMIT 1').fetchone())

    def test_default_off_global_target_without_browser_or_reader_ownership(self):
        self.assertFalse(self.tick())
        second = self.reader()
        self.plan([self.client.pid, second.pid], max_pending=1, target_inventory=1)
        self.assertTrue(self.tick())
        first = self.row()
        self.assertFalse(self.tick())
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]) as chat:
            tasks.process(first['id'])
            self.assertEqual(self.row()['status'], 'ready')
            self.assertFalse(self.tick())
            self.assertEqual(chat.call_count, 2)
        # Claiming does not consume public stock or trigger another paid copy.
        code, result = self.client.call('POST', '/api/human-ai', {'request_key': 'stock'})
        self.assertEqual(code, 200, result)
        self.assertFalse(self.tick())
        self.assertEqual(second.call('POST', '/api/human-ai', {'request_key': 'same-stock'})[0], 200)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM human_ai_tasks WHERE status IN ('queued','running','ready')").fetchone()[0], 1)

    def test_disable_plan_while_waiting_slot_prevents_send(self):
        second = self.reader()
        self.plan(); self.tick(); tid = self.row()['id']
        entered, sent = threading.Event(), []
        def chat(*a, **kw):
            entered.set()
            with models.slot():
                sent.append(True)
                return fixture.PROMPT
        with patch.object(config, 'LLM_CONCURRENCY', 1), patch.object(llm, 'chat', side_effect=chat):
            with models.slot():
                thread = threading.Thread(target=tasks.process, args=(tid,)); thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    with db.connect() as c: inventory.save(c, {'enabled':False})
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
                finally:
                    thread.join(3)
        self.assertFalse(sent)
        self.assertEqual(self.row()['status'], 'cancelled')

    def test_reader_cannot_cancel_shared_inventory_and_admin_can_pause(self):
        self.plan(); self.tick(); tid = self.row()['id']
        with self.assertRaises(auth.AuthError) as rejected: tasks.control(self.client.pid, tid, 'cancel')
        self.assertEqual(rejected.exception.status,403)
        tasks.control('', tid, 'cancel', admin=True)
        tasks.control('', tid, 'retry', admin=True)
        self.assertEqual(self.row()['status'], 'queued')
        with db.connect() as c:
            inventory.save(c, {'enabled': False})
        self.assertEqual(self.row()['status'], 'cancelled')
        self.assertFalse(self.tick())

    def test_unknown_results_do_not_refill_or_replay(self):
        self.plan(); self.tick(); tid = self.row()['id']
        with patch.object(llm, 'chat', side_effect=TimeoutError()) as chat:
            tasks.process(tid)
            for _ in range(3):
                self.assertFalse(self.tick())
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.row()['status'], 'uncertain')

    def test_day_budget_retains_extraction_and_resumes_next_utc_day(self):
        self.plan(daily_calls=1); self.tick(); tid = self.row()['id']
        with patch.object(llm, 'chat', return_value=fixture.PROMPT) as chat:
            tasks.process(tid)
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.row()['status'], 'budget_wait')
        self.assertFalse(self.tick())
        with db.connect() as c:
            c.execute("UPDATE blind_calls SET created_at='2000-01-01'")
            c.execute("UPDATE human_ai_tasks SET updated_at='2000-01-01'")
        self.assertTrue(self.tick())
        with patch.object(llm, 'chat', return_value=fixture.DRAFT) as chat:
            tasks.process(tid)
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.row()['status'], 'ready')

    def test_configuration_requires_primary_session_and_csrf(self):
        path = '/api/admin/human-ai/inventory'
        self.assertFalse(self.client.call('GET', path)[1]['can_edit'])
        self.assertEqual(self.client.call('PUT', path, {'enabled': False})[0], 403)
        with db.connect() as c:
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid, self.client.pid]))
        self.assertEqual(self.client.call('PUT', path, {'enabled': False}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.client.call('PUT', path, {'enabled': False})[0], 409)
        self.assertEqual(self.client.call('PUT', path, {'enabled': False, 'revision': 0})[0], 200)
        self.assertTrue(self.client.call('GET', path)[1]['can_edit'])
        self.assertEqual(self.client.call('PUT', path, {'enabled': True, 'owners': ['unregistered'], 'revision': 1})[0], 400)

    def test_new_configuration_preserves_ready_unknown_snapshots_and_ledgers(self):
        second = self.reader()
        with db.connect() as c:
            source=c.execute('SELECT * FROM texts WHERE content=?',(fixture.SOURCE,)).fetchone()
            premise=c.execute("INSERT INTO premises(text,source) VALUES('第二部合成书','second-public-book#1')").lastrowid
            body=fixture.SOURCE.replace('她','他').replace('门','窗')
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                      (premise,source['variant_id'],body,body,len(body)))
        self.plan([self.client.pid, second.pid]); self.tick(); ready=self.row(); self.tick(); unknown=self.row()
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT, TimeoutError('private provider body')]):
            tasks.process(ready['id']); tasks.process(unknown['id'])
        with db.read() as c:
            before = [tuple(r) for r in c.execute('SELECT id,status,target,case_id FROM human_ai_tasks ORDER BY id')]
            models_before = [tuple(r) for r in c.execute('SELECT id,generator,target FROM blind_cases ORDER BY id')]
            used = inventory.usage(c)
        with patch.object(llm, 'endpoint', return_value=dict(fixture.ENDPOINT, model='new-model')):
            view = self.plan([self.client.pid, second.pid], profile_id=None)
        self.assertEqual(view['plan']['model_snapshot']['model'], 'new-model')
        self.assertEqual({t['status'] for t in view['tasks']}, {'ready', 'uncertain'})
        self.assertEqual({t['generation_model'] for t in view['tasks']}, {'synthetic'})
        self.assertEqual({t['extraction_model'] for t in view['tasks']}, {'synthetic'})
        serialized = json.dumps(view, ensure_ascii=False)
        for hidden in (fixture.SOURCE.strip(), fixture.PROMPT, fixture.DRAFT.strip(), 'private provider body', '"fake"'):
            self.assertNotIn(hidden, serialized)
        with patch.object(llm, 'chat') as chat:
            self.assertFalse(self.tick()); chat.assert_not_called()
        with db.read() as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT id,status,target,case_id FROM human_ai_tasks ORDER BY id')], before)
            self.assertEqual([tuple(r) for r in c.execute('SELECT id,generator,target FROM blind_cases ORDER BY id')], models_before)
            self.assertEqual(inventory.usage(c), used)


if __name__ == '__main__':
    unittest.main()
