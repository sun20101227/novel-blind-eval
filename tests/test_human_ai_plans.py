"""Independent plan API, migration, budgets and immutable operation ownership."""
import json
import sqlite3
import threading
import time
import unittest
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_human_ai as fixture
from novel_blind_eval import config, db, llm, models, human_ai_tasks as tasks, human_ai_plans as plans
from novel_blind_eval import arena_governance, human_ai_inventory as inventory


class PlanTest(unittest.TestCase):
    storage = fixture.HumanAITest.storage
    reader = fixture.HumanAITest.reader

    def setUp(self):
        fixture.HumanAITest.setUp(self)
        with db.connect() as c:
            # Public generation deduplicates sources globally, so independent
            # plans need genuinely different books, not two versions of the
            # same chapter (whose coordinates cannot safely be combined).
            original = c.execute('SELECT * FROM texts WHERE content=?', (fixture.SOURCE,)).fetchone()
            second = c.execute("INSERT INTO premises(text,source) VALUES('第二部合成书','second-public-book#1')").lastrowid
            body = fixture.SOURCE.replace('她','他').replace('门','窗')
            c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                      (second,original['variant_id'],body,body,len(body)))
            uid = c.execute('SELECT id FROM users WHERE participant_id=?', (self.client.pid,)).fetchone()[0]
            db.set_meta(c, 'primary_admin_identity', json.dumps([uid,self.client.pid]))

    def create(self, name, **extra):
        code, view = self.client.call('POST', '/api/admin/human-ai/plans', dict(name=name,request_key=name,enabled=True,owners=[self.client.pid],interval_seconds=1,**extra))
        self.assertEqual(code, 200, view)
        return view

    def update(self, view, **extra):
        return self.client.call('PUT', '/api/admin/human-ai/plans/'+view['plan']['id'], dict(revision=view['plan']['revision'],**extra))

    def tick(self):
        with db.connect() as c:
            c.execute('UPDATE human_ai_plans SET next_due=0')
            db.set_meta(c,'human_ai_inventory_next','0')
        return plans.tick()

    def task(self, pid):
        with db.read() as c:
            return dict(c.execute('SELECT t.* FROM human_ai_tasks t JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE p.plan_id=? ORDER BY t.created_at,t.id LIMIT 1',(pid,)).fetchone())

    def view(self, pid):
        code, data = self.client.call('GET','/api/admin/human-ai/plans/'+pid)
        self.assertEqual(code,200,data)
        return data

    def test_crud_idempotency_revision_permissions_and_legacy_alias(self):
        a=self.create('A'); b=self.create('B')
        self.assertNotEqual(a['plan']['id'], b['plan']['id'])
        self.assertEqual(self.create('A')['plan']['id'],a['plan']['id'])
        code,_=self.client.call('POST','/api/admin/human-ai/plans',dict(name='changed',request_key='A'))
        self.assertEqual(code,409)
        code,a2=self.update(a,enabled=False);self.assertEqual(code,200,a2)
        self.assertEqual(self.update(a,name='stale')[0],409)
        self.assertTrue(self.view(b['plan']['id'])['plan']['enabled'])
        other=self.reader()
        self.assertFalse(other.call('GET','/api/admin/human-ai/plans')[1]['can_edit'])
        self.assertEqual(other.call('PUT','/api/admin/human-ai/plans/'+b['plan']['id'],{'revision':1,'enabled':False})[0],403)
        self.assertEqual(self.client.call('PUT','/api/admin/human-ai/plans/'+b['plan']['id'],{'revision':1,'enabled':False},{'X-CSRF-Token':''})[0],403)
        legacy='/api/admin/human-ai/inventory'
        self.assertEqual(self.client.call('PUT',legacy,{'enabled':False})[0],409)
        self.assertEqual(self.client.call('PUT',legacy,{'enabled':False,'revision':0})[0],200)
        self.assertEqual(self.client.call('PUT','/api/admin/human-ai/plans/default',{'enabled':True,'revision':0})[0],409)
        with db.connect() as c:c.execute("UPDATE users SET role='reader' WHERE participant_id=?",(other.pid,))
        self.assertEqual(other.call('GET','/api/admin/human-ai/plans')[0],403)

    def test_unknown_cancel_and_resaving_targets_never_mint_a_new_operation(self):
        a=self.create('A');b=self.create('B');self.tick()
        owner=a['plan']['id'] if self.view(a['plan']['id'])['tasks'] else b['plan']['id']
        waiter=b['plan']['id'] if owner==a['plan']['id'] else a['plan']['id']
        task=self.task(owner)
        with patch.object(llm,'chat',side_effect=TimeoutError('private')) as chat:
            tasks.process(task['id']);self.assertFalse(self.tick());self.assertEqual(chat.call_count,1)
        self.assertEqual(self.view(waiter)['public_inventory']['uncertain'],1)
        self.assertEqual(self.view(waiter)['conflicts'],[])
        path=f'/api/admin/human-ai/plans/{owner}/tasks/{task["id"]}'
        self.assertEqual(self.client.call('POST',path+'/retry',{})[0],409)
        self.assertEqual(self.client.call('POST',path+'/cancel',{})[0],200)
        self.assertEqual(self.task(owner)['status'],'uncertain');self.assertFalse(self.tick())
        with tasks._worker_lock:tasks._live.add(task['id'])
        try:self.assertEqual(self.client.call('POST',path+'/cancel',{'acknowledge_uncertain':True})[0],409)
        finally:
            with tasks._worker_lock:tasks._live.discard(task['id'])
        self.assertEqual(self.task(owner)['status'],'uncertain')
        self.assertEqual(self.client.call('POST',path+'/cancel',{'acknowledge_uncertain':True})[0],200)
        self.assertEqual(self.task(owner)['status'],'uncertain')
        self.assertEqual(self.task(owner)['stage'],'cancelled')
        db.init()
        self.assertFalse(tasks.tick())
        original=self.view(owner)['tasks'][0]
        self.assertEqual(original['status'],'uncertain');self.assertTrue(original['needs_ack'])
        self.assertEqual(original['stage'],'cancelled')
        waiting=self.view(waiter);self.assertEqual(self.update(waiting,owners=[self.client.pid])[0],200)
        waiting=self.view(waiter)
        with ThreadPoolExecutor(max_workers=2) as pool:
            updates=list(pool.map(lambda name:self.update(waiting,name=name,owners=[self.client.pid]),('renamed-one','renamed-two')))
        self.assertEqual(sorted(code for code,_ in updates),[200,409])
        self.assertFalse(self.tick());self.assertEqual(len(self.view(waiter)['tasks']),0)
        self.assertEqual(self.view(owner)['usage']['calls'],1)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0],'uncertain')

    def test_archive_retains_unknown_ledger_and_cannot_reassign_task(self):
        a=self.create('A');self.tick();tid=self.task(a['plan']['id'])['id']
        with patch.object(llm,'chat',side_effect=TimeoutError()):tasks.process(tid)
        path='/api/admin/human-ai/plans/'+a['plan']['id']
        code,view=self.client.call('DELETE',path,{'revision':1});self.assertEqual(code,200,view)
        self.assertTrue(view['plan']['archived']);self.assertEqual(view['usage']['calls'],1)
        self.assertEqual(view['tasks'][0]['status'],'uncertain')
        self.assertEqual(self.client.call('PUT',path,{'revision':2,'enabled':True})[0],409)
        b=self.create('B');self.assertFalse(self.tick())
        self.assertEqual(self.view(b['plan']['id'])['public_inventory']['uncertain'],1)
        self.assertEqual(self.client.call('POST',f'/api/admin/human-ai/plans/{b["plan"]["id"]}/tasks/{tid}/cancel',{'acknowledge_uncertain':True})[0],404)

    def test_plan_budgets_are_independent_and_global_budget_still_applies(self):
        second=self.reader()
        a=self.create('A',daily_calls=1)
        with db.connect() as c:
            b=plans.create(c,dict(name='B',request_key='B',enabled=True,owners=[second.pid],daily_calls=4,interval_seconds=1))
        self.tick();self.tick()
        with patch.object(llm,'chat',side_effect=lambda messages,**kw:fixture.PROMPT if kw['max_tokens']==1600 else fixture.DRAFT) as chat:
            tasks.process(self.task(a['plan']['id'])['id'])
            with patch.object(tasks,'DAILY_CALLS',2):tasks.process(self.task(b['plan']['id'])['id'])
        self.assertEqual(chat.call_count,2)
        self.assertEqual(self.view(a['plan']['id'])['usage']['calls'],1)
        self.assertEqual(self.view(b['plan']['id'])['usage']['calls'],1)
        self.assertEqual(self.task(a['plan']['id'])['status'],'budget_wait')
        self.assertNotEqual(self.task(b['plan']['id'])['status'],'ready')

    def test_two_models_frozen_before_source_selection_and_retry_keeps_operation_id(self):
        extraction=dict(fixture.ENDPOINT,model='analysis-original')
        with patch.object(models,'resolve',return_value=extraction):a=self.create('A')
        with patch.object(models,'resolve',return_value=extraction):self.tick()
        task=self.task(a['plan']['id']);seen=[]
        @contextmanager
        def scope(**identity):
            seen.append(identity['operation_id']);yield
        with patch.object(arena_governance,'request_scope',scope),patch.object(models,'resolve',return_value=extraction),patch.object(llm,'chat',side_effect=TimeoutError()):
            tasks.process(task['id'])
        frozen=self.task(a['plan']['id'])
        with patch.object(models,'resolve',return_value=dict(extraction,model='analysis-new')),patch.object(llm,'endpoint',return_value=dict(fixture.ENDPOINT,model='generation-new')):
            self.assertEqual(self.update(a,profile_id=None,extraction_profile_id=None)[0],200)
        path=f'/api/admin/human-ai/plans/{a["plan"]["id"]}/tasks/{task["id"]}/retry'
        self.assertEqual(self.client.call('POST',path,{'acknowledge_uncertain':True})[0],200)
        with patch.object(arena_governance,'request_scope',scope),patch.object(models,'resolve',return_value=extraction),patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]):
            tasks.process(task['id'])
        after=self.task(a['plan']['id'])
        self.assertEqual(after['case_id'],frozen['case_id']);self.assertEqual(after['target'],frozen['target'])
        self.assertEqual(seen[0],seen[1]);self.assertEqual(after['status'],'ready')
        self.assertEqual(self.view(a['plan']['id'])['tasks'][0]['extraction_model'],'analysis-original')

    def test_migration_is_atomic_repeatable_and_never_generates(self):
        with db.connect() as c:inventory.save(c,dict(enabled=True,owners=[self.client.pid]))
        self.tick();old=self.task('default')
        with patch.object(llm,'chat',side_effect=TimeoutError()):tasks.process(old['id'])
        with db.connect() as c:
            c.execute('DELETE FROM human_ai_plan_tasks');c.execute('DELETE FROM human_ai_plans')
            c.execute("CREATE TRIGGER fail_plan_migration BEFORE INSERT ON human_ai_plan_tasks BEGIN SELECT RAISE(ABORT,'injected interruption'); END")
        with db.connect() as c:
            with self.assertRaises(sqlite3.IntegrityError):plans.migrate(c)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_plans').fetchone()[0],0)
            c.execute('DROP TRIGGER fail_plan_migration')
        with patch.object(llm,'chat') as chat:
            with db.connect() as c:plans.migrate(c);plans.migrate(c)
            chat.assert_not_called()
        view=self.view('default');self.assertEqual(view['usage']['calls'],1)
        self.assertEqual(view['tasks'][0]['id'],old['id']);self.assertEqual(view['tasks'][0]['status'],'uncertain')
        with db.read() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_plans').fetchone()[0],1)

    def test_real_worker_prepares_two_plans_without_reader_warm(self):
        second=self.reader();a=self.create('A')
        with db.connect() as c:b=plans.create(c,dict(name='B',request_key='B',enabled=True,owners=[second.pid],interval_seconds=1))
        with patch.object(llm,'chat',side_effect=lambda messages,**kw:fixture.PROMPT if kw['max_tokens']==1600 else fixture.DRAFT) as chat:
            tasks.start()
            try:
                deadline=time.monotonic()+12
                while time.monotonic()<deadline:
                    if all(any(t['status']=='ready' for t in self.view(v['plan']['id'])['tasks']) for v in (a,b)):break
                    time.sleep(.05)
                else:self.fail('plans did not prepare without warm')
                self.assertEqual(chat.call_count,4)
                self.assertEqual(self.client.call('POST','/api/human-ai',{'request_key':'claim-A'})[0],200)
                self.assertEqual(second.call('POST','/api/human-ai',{'request_key':'claim-B'})[0],200)
            finally:
                tasks._stop.set();tasks._wake.set();tasks._thread.join(5)

    def test_parallel_plans_share_atomic_global_reservation(self):
        second=self.reader();a=self.create('A',daily_calls=4)
        with db.connect() as c:b=plans.create(c,dict(name='B',request_key='B',enabled=True,owners=[second.pid],daily_calls=4,interval_seconds=1))
        self.tick();self.tick();gate=threading.Barrier(3)
        def run(tid):
            gate.wait();tasks.process(tid)
        workers=[threading.Thread(target=run,args=(self.task(p['plan']['id'])['id'],)) for p in (a,b)]
        with patch.object(tasks,'DAILY_CALLS',1),patch.object(llm,'chat',return_value=fixture.PROMPT) as chat:
            for worker in workers:worker.start()
            gate.wait()
            for worker in workers:worker.join(5);self.assertFalse(worker.is_alive())
            self.assertEqual(chat.call_count,1)
        self.assertEqual(sum(self.view(p['plan']['id'])['usage']['calls'] for p in (a,b)),1)

    def test_one_plan_token_budget_cannot_block_another_plan(self):
        second=self.reader();a=self.create('A',daily_tokens=1000)
        with db.connect() as c:b=plans.create(c,dict(name='B',request_key='B',enabled=True,owners=[second.pid],interval_seconds=1))
        self.tick();self.tick()
        with patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]) as chat:
            tasks.process(self.task(a['plan']['id'])['id']);tasks.process(self.task(b['plan']['id'])['id'])
        self.assertEqual(chat.call_count,2);self.assertEqual(self.task(a['plan']['id'])['status'],'budget_wait')
        self.assertEqual(self.view(a['plan']['id'])['usage']['calls'],0)
        self.assertEqual(self.task(b['plan']['id'])['status'],'ready')

    def test_concurrent_edit_only_one_revision_wins(self):
        a=self.create('A')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda name:self.update(a,name=name),('first','second')))
        self.assertEqual(sorted(code for code,_ in results),[200,409])
        self.assertEqual(self.view(a['plan']['id'])['plan']['revision'],2)

    def test_pausing_one_plan_in_model_queue_blocks_send_and_preserves_other_plan(self):
        second=self.reader();a=self.create('A')
        with db.connect() as c:b=plans.create(c,dict(name='B',request_key='B',enabled=True,owners=[second.pid],interval_seconds=1))
        self.tick();self.tick();entered=threading.Event();sent=[]
        def model(messages,**kw):
            entered.set()
            with models.slot():
                sent.append(kw['max_tokens'])
                return fixture.PROMPT if kw['max_tokens']==1600 else fixture.DRAFT
        with patch.object(config,'LLM_CONCURRENCY',1),patch.object(llm,'chat',side_effect=model):
            with models.slot():
                worker=threading.Thread(target=tasks.process,args=(self.task(a['plan']['id'])['id'],));worker.start()
                try:
                    self.assertTrue(entered.wait(3));self.assertEqual(self.update(a,enabled=False)[0],200)
                    worker.join(3);self.assertFalse(worker.is_alive());self.assertEqual(sent,[])
                finally:worker.join(3)
            tasks.process(self.task(b['plan']['id'])['id'])
        self.assertEqual(len(sent),2);self.assertEqual(self.task(b['plan']['id'])['status'],'ready')
        self.assertEqual(self.task(a['plan']['id'])['status'],'cancelled')
