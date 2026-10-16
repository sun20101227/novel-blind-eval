"""Public inventory acceptance: isolated SQLite/HTTP and synthetic model transport."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch
from unittest.mock import Mock

import test_human_ai as fixture
from novel_blind_eval import auth, blind_protocol as blind, db, llm, models, config
from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks, public_inventory as stock
from novel_blind_eval import schedules, workspace_inventory

EP = dict(fixture.ENDPOINT, model='gpt-6-astra')
WINDOW = dict(utc_offset=480, weekdays=list(range(7)), start='17:00', end='21:00')


class PublicInventoryTest(unittest.TestCase):
    storage = fixture.HumanAITest.storage
    reader = fixture.HumanAITest.reader

    def setUp(self):
        fixture.HumanAITest.setUp(self)
        self.enterContext(patch.object(llm, 'endpoint', return_value=EP))
        self.enterContext(patch.object(schedules, 'current_window', return_value=('open', 'close')))

    def source(self, n):
        with db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by) VALUES('公共','book-'||?,1,'standard','{}')", (n,)).lastrowid
            vid = db.human_variant_id(c)
            body = str(n) + fixture.SOURCE
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)', (pid, vid, body, body, len(body)))

    def plan(self, key='A', **kw):
        with db.connect() as c:
            return plans.create(c, dict(dict(request_key=key, name=key, enabled=True, target_inventory=12, interval_seconds=1,schedule=WINDOW), **kw))

    def tick(self):
        with db.connect() as c:
            c.execute('UPDATE human_ai_plans SET next_due=0')
            db.set_meta(c, 'human_ai_inventory_next', '0')
        return plans.tick()

    def task(self, tid=None):
        with db.read() as c:
            return dict(c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (tid,)).fetchone() if tid else
                        c.execute('SELECT * FROM human_ai_tasks ORDER BY rowid DESC LIMIT 1').fetchone())

    def prepare(self):
        code, out = self.client.call('POST', '/api/human-ai', {'request_key': 'A'})
        self.assertEqual(code, 202, out)
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]):
            tasks.process(out['task']['id'])
        return out['task']['id']

    def test_two_readers_share_saved_pair_votes_and_no_model_configuration_needed(self):
        tid = self.prepare()
        other = self.reader()
        with patch.object(llm, 'enabled', return_value=False), patch.object(llm, 'endpoint', side_effect=ValueError('disabled')), patch.object(llm, 'chat') as model:
            a = self.client.call('POST', '/api/human-ai', {'request_key': 'A'})
            b = other.call('POST', '/api/human-ai', {'request_key': 'B'})
            self.assertEqual((a[0], b[0]), (200, 200), (a, b))
            model.assert_not_called()
        self.assertEqual({a[1]['battle'][s]['id'] for s in ('a','b')}, {b[1]['battle'][s]['id'] for s in ('a','b')})
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues').fetchone()[0], 2)
            c.execute('UPDATE issues SET issued_at=issued_at-120')
            self.assertEqual(stock.summary(c)['prepared'], 1)
        for client, out in ((self.client, a), (other, b)):
            battle = out[1]['battle']
            vote = dict(a=battle['a']['id'], b=battle['b']['id'], winner='a', seconds=60)
            self.assertEqual(client.call('POST', '/api/battle', vote)[0], 200)
            self.assertEqual(client.call('POST', '/api/battle', vote)[0], 200)
            self.assertEqual(client.call('POST', '/api/battle', dict(vote, winner='b'))[0], 409)
            self.assertEqual(client.call('POST', '/api/human-ai/tasks/' + tid + '/cancel', {})[0], 403)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM battles').fetchone()[0], 2)
            self.assertEqual(stock.candidates(c, self.client.pid), [])
            dashboard = workspace_inventory.response(workspace_inventory.snapshot(c, self.client.pid))
            self.assertEqual(dashboard['human_ai']['prepared'], 1)
            self.assertEqual(dashboard['human_ai']['personal']['prepared'], 0)

    def test_parallel_first_claim_has_one_pair_and_two_private_tickets(self):
        self.prepare(); other = self.reader()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda item: item[0].call('POST', '/api/human-ai', {'request_key': item[1]}), [(self.client,'A'),(other,'B')]))
        self.assertEqual([r[0] for r in results], [200,200], results)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_battles').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_issues').fetchone()[0], 2)

    def test_legacy_eleven_owners_migrate_unchanged_and_fill_healthy_gap(self):
        plan = self.plan()
        with db.connect() as c:
            db.set_meta(c, 'personal_config', 'PRIVATE')
        for n, status in enumerate(['ready']*7 + ['failed']*3 + ['uncertain']):
            self.source(n)
            case = blind.select_case('old-owner-' + str(n), 'legacy', blind.snapshot(EP), extraction_snapshot=blind.snapshot(EP))
            with db.connect() as c:
                t = tasks.adopt(c, case, blind.snapshot(EP))
                c.execute('UPDATE human_ai_tasks SET status=? WHERE id=?', (status,t['id']))
                c.execute('DELETE FROM human_ai_public_tasks WHERE task_id=?', (t['id'],))
                if status == 'ready':
                    c.execute('INSERT INTO blind_outputs VALUES(?,?,?,?,?)', ('out'+str(n),case['id'],blind.encode(blind.snapshot(EP)),fixture.DRAFT,db.now()))
                if status == 'uncertain':
                    c.execute("INSERT INTO blind_calls(id,case_id,stage,attempt,endpoint,messages,max_tokens,status,created_at) VALUES('unknown',?,'extract',1,'{}','[]',1600,'uncertain',?)", (case['id'],db.now()))
        with db.read() as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM human_ai_tasks ORDER BY id')]
            cases = [tuple(r) for r in c.execute('SELECT * FROM blind_cases ORDER BY id')]
        with patch.object(llm, 'chat') as model:
            db.init(); db.init()
            self.assertTrue(self.tick())
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual([tuple(r) for r in c.execute("SELECT * FROM human_ai_tasks WHERE owner LIKE 'old-owner-%' ORDER BY id")], before)
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM blind_cases ORDER BY id')], cases)
            self.assertEqual(c.execute('SELECT status FROM blind_calls WHERE id=\'unknown\'').fetchone()[0], 'uncertain')
            self.assertEqual(db.get_meta(c, 'personal_config'), 'PRIVATE')
            view = plans.status(c, plan['plan']['id'])
            self.assertEqual(view['public_inventory']['prepared'], 7)
            self.assertEqual(view['public_inventory']['generating'], 1)
            self.assertEqual(view['public_inventory']['failed'], 3)
            self.assertEqual(view['public_inventory']['uncertain'], 1)

    def test_multiple_plans_atomically_share_global_target_and_source_reservation(self):
        self.plan('A', target_inventory=2); self.plan('B', target_inventory=2)
        # Competing notifications intentionally coalesce: one nonblocking tick
        # cannot promise one admission per caller. Force that branch, then
        # prove later scheduler passes fill both plans without exceeding two.
        with tasks._lock:
            with ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(lambda _: plans.tick(), range(8))), [False] * 8)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 0)
        for _ in range(3):
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda _: plans.tick(), range(8)))
            with db.read() as c:
                self.assertLessEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0], 2)
        with db.read() as c:
            rows = list(c.execute('SELECT * FROM human_ai_tasks'))
            self.assertEqual(len(rows), 2)
            self.assertEqual(len({r[0] for r in c.execute('SELECT plan_id FROM human_ai_plan_tasks')}), 2)
        before = [tuple(r) for r in rows]
        with db.connect() as c:
            c.execute('UPDATE human_ai_plans SET next_due=0')
            db.set_meta(c,'human_ai_inventory_next','0')
        with patch.object(llm,'chat') as no_send, ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: plans.tick(),range(8)))
            no_send.assert_not_called()
        with db.read() as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM human_ai_tasks')],before)
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT,fixture.DRAFT]) as model:
            tasks.process(rows[0]['id']); tasks.process(rows[1]['id'])
            self.assertEqual(model.call_count, 2)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_cases').fetchone()[0], 1)
            self.assertEqual(stock.summary(c)['failed'], 1)

    def test_failed_supply_backoff_daily_attempt_bound_and_unknown_not_replayed(self):
        self.plan(); self.tick(); first = self.task()
        with patch.object(llm, 'chat', side_effect=TimeoutError()) as model:
            tasks.process(first['id']); self.assertFalse(self.tick())
            model.assert_called_once()
        with db.connect() as c:
            c.execute("UPDATE human_ai_tasks SET updated_at='2000-01-01T00:00:00+00:00'")
        self.source(2)
        self.assertTrue(self.tick()); second=self.task()
        self.assertNotEqual(second['id'], first['id'])
        with patch.object(llm, 'chat', side_effect=[fixture.PROMPT, fixture.DRAFT]) as model:
            tasks.process(second['id']); self.assertEqual(model.call_count,2)
        self.assertEqual(self.task(first['id'])['status'],'uncertain')
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls WHERE case_id=?',(self.task(first['id'])['case_id'],)).fetchone()[0],1)
        with patch.object(stock, 'DAILY_ATTEMPTS', 2):
            self.assertFalse(self.tick())

    def test_configured_window_edges_and_same_profile(self):
        # Test the real pure time function separately from this fixture's open window.
        original = self._real_window
        for hour, minute, expected in ((8,59,False),(9,0,True),(12,59,True),(13,0,False)):
            self.assertEqual(bool(original(WINDOW,datetime(2026,10,11,hour,minute,tzinfo=timezone.utc))),expected)
        with db.connect() as c:
            snap = dict(blind.snapshot(EP),profile_id='astra-profile')
            with patch.object(blind,'profile_snapshot',return_value=snap):
                saved=plans.create(c,dict(request_key='astra',enabled=True,profile_id='astra-profile',extraction_profile_id='astra-profile',schedule=WINDOW))
            self.assertEqual(saved['plan']['model_snapshot'],saved['plan']['extraction_snapshot'])
            self.assertEqual(saved['plan']['model_snapshot']['model'],'gpt-6-astra')
            self.assertEqual(saved['plan']['schedule'],WINDOW)
            with patch.object(llm,'endpoint',return_value=dict(EP,model='other')):
                self.assertTrue(plans.create(c,dict(request_key='legal-other',enabled=True,schedule=None))['plan']['enabled'])

    _real_window = staticmethod(schedules.current_window)

    def test_window_rechecked_after_model_slot_and_confirmed_final_response_saved(self):
        self.plan(); self.tick(); tid=self.task()['id']
        entered=threading.Event()
        def waiting(*args,**kwargs):
            entered.set()
            with models.slot():
                from novel_blind_eval import generation_control
                generation_control.guard()
                self.fail('must not send outside window')
        with patch.object(config,'LLM_CONCURRENCY',1),patch.object(llm,'chat',side_effect=waiting):
            with models.slot():
                worker=threading.Thread(target=tasks.process,args=(tid,));worker.start()
                self.assertTrue(entered.wait(3))
                schedules.current_window.return_value=None
            worker.join(5);self.assertFalse(worker.is_alive())
        self.assertEqual(self.task(tid)['status'],'budget_wait')
        schedules.current_window.return_value=('open','close')
        self.assertTrue(self.tick())
        def reply(messages,**kw):
            if kw['max_tokens']==1600: return fixture.PROMPT
            schedules.current_window.return_value=None
            return fixture.DRAFT
        with patch.object(llm,'chat',side_effect=reply): tasks.process(tid)
        self.assertEqual(self.task(tid)['status'],'ready')

    def test_pausing_plan_preserves_ready_stock_and_provenance(self):
        p=self.plan(); self.tick(); tid=self.task()['id']
        with patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]): tasks.process(tid)
        with db.connect() as c:
            plans.save(c,dict(revision=1,enabled=False),p['plan']['id'],require_revision=True)
        self.assertEqual(self.task(tid)['status'],'ready')
        self.assertEqual(self.client.call('POST','/api/human-ai',{'request_key':'after-pause'})[0],200)

    def test_source_wait_is_stable_and_status_get_does_not_read_models_or_remote_books(self):
        p=self.plan()
        with db.connect() as c: c.execute('UPDATE premises SET active=0')
        self.tick(); tid=self.task()['id']
        with patch.object(llm,'chat') as model:
            tasks.process(tid); model.assert_not_called()
        from novel_blind_eval import cloud_books
        with patch.object(tasks,'_thread',Mock(is_alive=lambda:True)), patch.object(cloud_books,'read',side_effect=AssertionError('no network')):
            with db.read() as c:
                before=c.total_changes
                view=plans.status(c,p['plan']['id'])
                self.assertEqual(c.total_changes,before)
        self.assertEqual(view['service_state'],'source_wait')
        self.assertTrue(view['stop_reason']); self.assertIsNotNone(view['retry_at'])
        self.assertEqual(view['public_inventory']['available'],0)

    def test_migration_never_adopts_plot_experiments_or_private_protocol_drafts(self):
        case=blind.select_case(self.client.pid,'plot:private',blind.snapshot(EP))
        with db.connect() as c:
            c.execute('UPDATE blind_cases SET protocol=? WHERE id=?',('private-draft',case['id']))
            db.set_meta(c,'private_key','DO NOT PUBLISH')
        db.init()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],0)
            self.assertEqual(db.get_meta(c,'private_key'),'DO NOT PUBLISH')
        with db.connect() as c:c.execute('UPDATE blind_cases SET protocol=? WHERE id=?',(blind.VERSION,case['id']))
        db.init()
        with db.read() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],0)


if __name__ == '__main__':
    unittest.main()
