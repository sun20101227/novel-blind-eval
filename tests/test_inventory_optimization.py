"""Fragment/quota/preflight contracts with temporary SQLite and synthetic HTTP."""
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import test_human_ai as fixture
from novel_blind_eval import auth, blind_protocol as blind, db, llm, config, cloud_books
from novel_blind_eval import human_ai_plans as plans, human_ai_tasks as tasks, public_inventory as stock
from novel_blind_eval import public_fragments as fragments, inventory_quotas as quotas, inventory_preflight as preflight
from novel_blind_eval import workspace_inventory
from novel_blind_eval import models, model_governance, admin_keys


def prose(length, offset=0):
    return ''.join(chr(0x4e00 + (i + offset) % 19000) for i in range(length))


class Optimization(unittest.TestCase):
    setUp = fixture.HumanAITest.setUp
    storage = fixture.HumanAITest.storage
    reader = fixture.HumanAITest.reader

    def source(self, source, body, genre=''):
        with db.connect() as c:
            pid = c.execute("INSERT INTO premises(text,source,genre,active,mode) VALUES('合成',?,?,1,'standard')",(source,genre)).lastrowid
            vid = db.human_variant_id(c)
            return c.execute('INSERT INTO texts(premise_id,variant_id,content,full_content,chars) VALUES(?,?,?,?,?)',
                             (pid,vid,body,body,len(body))).lastrowid

    def clear_sources(self):
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')

    def select(self, key, owner='server'):
        return blind.select_case(owner,key,blind.snapshot(fixture.ENDPOINT),extraction_snapshot=blind.snapshot(fixture.ENDPOINT))

    def plan(self, key, model='A', **kw):
        with patch.object(llm,'endpoint',return_value=dict(fixture.ENDPOINT,model=model)), db.connect() as c:
            return plans.create(c,dict(dict(request_key=key,name=key,enabled=True,target_inventory=2,interval_seconds=1),**kw))['plan']

    def tick(self):
        with db.connect() as c:
            c.execute('UPDATE human_ai_plans SET next_due=0')
            db.set_meta(c,'human_ai_inventory_next','0')
        return plans.tick()

    def allow_models(self):
        self.enterContext(patch.object(blind,'resolve',side_effect=lambda snap,purpose='generation': dict(snap,key='fake')))

    def primary(self):
        with db.connect() as c:
            uid=c.execute('SELECT id FROM users WHERE participant_id=?',(self.client.pid,)).fetchone()[0]
            db.set_meta(c,'primary_admin_identity',json.dumps([uid,self.client.pid]))

    def test_same_book_distinct_chapters_and_nonoverlapping_cells(self):
        self.clear_sources()
        self.source('book#1',prose(4300),' 悬疑 ')
        self.source('book#2',prose(500,6000),'悬疑')
        cases=[self.select(str(i)) for i in range(4)]
        self.assertEqual(self.select('0')['id'],cases[0]['id'])
        with db.read() as c:
            rows=list(c.execute('SELECT * FROM human_ai_public_fragments ORDER BY chapter_key,start'))
            self.assertEqual(len(rows),4)
            self.assertEqual({r['book_key'] for r in rows},{'book'})
            self.assertEqual({r['genre'] for r in rows},{'悬疑'})
            for a,b in zip(rows,rows[1:]):
                if a['chapter_key']==b['chapter_key']:
                    self.assertLessEqual(a['end'],b['start'])
        with self.assertRaises(auth.AuthError): self.select('exhausted')

    def test_concurrent_reservation_duplicate_alias_overlap_and_content_version(self):
        self.clear_sources(); body=prose(4000)
        self.source('book#1',body)
        self.source('alias#99',body)
        def select(i):
            try: return self.select(str(i))['id']
            except auth.AuthError: return None
        with ThreadPoolExecutor(6) as pool:
            ids=[x for x in pool.map(select,range(6)) if x]
        self.assertEqual(len(ids),2); self.assertEqual(len(set(ids)),2)
        with db.read() as c:
            old=dict(c.execute('SELECT * FROM human_ai_public_fragments ORDER BY start LIMIT 1').fetchone())
            overlap=dict(old,start=100,end=2100,fragment_hash='not-the-same-full-hash')
            self.assertFalse(fragments.available(c,overlap,-1,'different'))
            changed=dict(old,unit_hash='new-chapter-content',start=6000,end=7000,fragment_hash='new')
            self.assertFalse(fragments.available(c,changed,-1,'different'))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0],0)

    def test_whole_book_holdout_blocks_other_chapters(self):
        self.clear_sources(); self.source('same#1',prose(600)); self.select('first')
        self.source('same#2',prose(600,1000))
        with db.connect() as c:
            c.execute("INSERT INTO book_usage VALUES('same','holdout',?)",(db.now(),))
        with patch.object(llm,'chat') as model, self.assertRaises(auth.AuthError): self.select('heldout')
        model.assert_not_called()

    def test_legacy_unknown_is_whole_book_lock_and_migration_preserves_originals(self):
        self.clear_sources(); self.source('legacy#1',prose(600)); case=self.select('legacy')
        with db.connect() as c:
            c.execute('DELETE FROM human_ai_public_fragments WHERE case_id=?',(case['id'],))
            c.execute("INSERT INTO blind_calls(id,case_id,stage,attempt,endpoint,messages,max_tokens,status,created_at) "
                      "VALUES('unknown',?,'extract',1,'{}','[]',1600,'uncertain',?)",(case['id'],db.now()))
            before=[tuple(r) for r in c.execute('SELECT * FROM blind_cases')]
            calls=[tuple(r) for r in c.execute('SELECT * FROM blind_calls')]
        self.source('legacy#2',prose(600,1000))
        db.init(); db.init()
        with self.assertRaises(auth.AuthError): self.select('cannot-slice-unknown')
        with db.read() as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM blind_cases')],before)
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM blind_calls')],calls)
            self.assertEqual(fragments.metadata(c)['legacy_book_lock'],1)
            self.assertEqual(fragments.metadata(c)['available'],0)

    def test_two_models_and_duplicate_plans_share_atomic_group_and_total_limits(self):
        self.allow_models(); self.clear_sources()
        self.source('suspense#1',fixture.SOURCE,'悬疑'); self.source('romance#1','另'+fixture.SOURCE,'言情')
        self.plan('A',quotas=[dict(genre='悬疑',target=1)])
        self.plan('A-copy',quotas=[dict(genre='悬疑',target=1)])
        self.plan('B',model='B',quotas=[dict(genre='言情',target=1)])
        with ThreadPoolExecutor(6) as pool: list(pool.map(lambda _:self.tick(),range(6)))
        self.tick()
        with db.read() as c:
            pending=list(c.execute('SELECT * FROM human_ai_tasks'))
            view=quotas.summary(c)
            self.assertEqual(len(pending),2)
            self.assertEqual(len(view['groups']),2)
            self.assertEqual([g['reserved'] for g in view['groups']],[1,1])
        with patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]*2) as model:
            for row in pending: tasks.process(row['id'])
            self.assertEqual(model.call_count,4)
        with db.read() as c:
            view=quotas.summary(c)
            self.assertEqual(view['summary']['prepared'],2)
            self.assertEqual([g['deficit'] for g in view['groups']],[0,0])
        self.assertFalse(self.tick())

    def test_unclassified_legacy_plan_cannot_take_reserved_group_capacity(self):
        self.allow_models()
        legacy=self.plan('legacy')
        self.plan('A',quotas=[dict(genre='悬疑',target=1)])
        self.plan('B',model='B',quotas=[dict(genre='言情',target=1)])
        for _ in range(4): self.tick()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],2)
            self.assertFalse(c.execute('SELECT 1 FROM human_ai_plan_tasks WHERE plan_id=?',(legacy['id'],)).fetchone())
            self.assertEqual(quotas.summary(c)['summary']['reserved'],2)

    def test_missing_genre_group_backs_off_without_starving_other_genre(self):
        self.allow_models(); self.clear_sources(); self.source('known#1',fixture.SOURCE,'可用')
        self.plan('mixed',quotas=[dict(genre='无源',target=1),dict(genre='可用',target=1)])
        self.assertTrue(self.tick())
        with db.read() as c: first=c.execute('SELECT id FROM human_ai_tasks').fetchone()[0]
        tasks.process(first)
        self.assertTrue(self.tick())
        with db.read() as c: second=c.execute('SELECT id FROM human_ai_tasks WHERE id!=?',(first,)).fetchone()[0]
        with patch.object(llm,'chat',side_effect=[fixture.PROMPT,fixture.DRAFT]): tasks.process(second)
        with db.read() as c:
            self.assertEqual(tasks.get(c,'',first,admin=True)['error_code'],'source_unavailable')
            self.assertEqual(tasks.get(c,'',second,admin=True)['status'],'ready')
        self.assertFalse(self.tick())

    def test_global_validation_and_emergency_disable_allow_overcommitted_policy(self):
        self.allow_models()
        cap=self.plan('cap',target_inventory=4)
        a=self.plan('A',quotas=[dict(genre='悬疑',target=2)])
        self.plan('B',model='B',quotas=[dict(genre='言情',target=2)])
        with db.connect() as c:
            with self.assertRaises(auth.AuthError):
                plans.save(c,dict(target_inventory=2,revision=cap['revision']),cap['id'],require_revision=True)
            self.assertEqual(plans.settings(c,cap['id'])['revision'],cap['revision'])
            plans.save(c,dict(enabled=False,revision=cap['revision']),cap['id'],require_revision=True)
            self.assertTrue(quotas.summary(c)['summary']['quota_conflict'])
            plans.save(c,dict(revision=a['revision']),a['id'],require_revision=True,archive=True)
            self.assertFalse(quotas.summary(c)['summary']['quota_conflict'])

    def test_two_valid_preflights_cannot_race_global_enable_validation(self):
        self.allow_models()
        a=self.plan('A',enabled=False,target_inventory=1,quotas=[dict(genre='悬疑',target=1)])
        b=self.plan('B',model='B',enabled=False,target_inventory=1,quotas=[dict(genre='悬疑',target=1)])
        for plan in (a,b):
            with db.read() as c:
                self.assertTrue(preflight.report(c,dict(plan_id=plan['id'],draft=dict(enabled=True,revision=plan['revision'])))['can_save'])
        def enable(plan):
            with db.connect() as c:
                try:
                    plans.save(c,dict(enabled=True,revision=plan['revision']),plan['id'],require_revision=True)
                    return 200
                except auth.AuthError as exc: return exc.status
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(enable,(a,b))),[200,409])
        with db.read() as c:
            self.assertEqual(sum(plans.settings(c,p['id'])['enabled'] for p in (a,b)),1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],0)

    def test_model_group_identity_excludes_credentials_and_distinguishes_providers(self):
        base=dict(group_id='provider-A',profile_id='profile',revision=2,endpoint_revision=1,model='same',protocol='openai',parameters={'temperature':.8},base_url='https://example.test/v1?token=secret',key='secret')
        self.assertEqual(quotas.model_key(base),quotas.model_key(dict(base,key='rotated',credential_revision=9,base_url='https://example.test/v1?token=rotated')))
        self.assertNotEqual(quotas.model_key(base),quotas.model_key(dict(base,group_id='provider-B')))
        self.assertNotEqual(quotas.model_key(base),quotas.model_key(dict(base,endpoint_revision=2)))
        self.assertEqual(quotas.model_key(dict(fixture.ENDPOINT,base_url='https://x/v1?token=private')),quotas.UNKNOWN_MODEL)
        self.assertEqual(quotas.validate([dict(genre=' ＳＦ ',target=1)],1),[dict(genre='sf',target=1)])
        with self.assertRaises(auth.AuthError): quotas.validate([dict(genre='SF',target=1),dict(genre='ｓｆ',target=1)],2)

    def test_preflight_http_is_read_only_preserves_revision_and_separates_save_run(self):
        self.primary(); plan=self.plan('draft')
        other=self.reader()
        with db.read() as c:
            before=[tuple(r) for r in c.execute('SELECT * FROM human_ai_plans')]
            database_before=list(c.iterdump())
        path='/api/admin/human-ai/plans/preflight'
        body=dict(plan_id=plan['id'],draft=dict(revision=plan['revision'],enabled=False))
        with patch.object(llm,'chat') as model, patch.object(cloud_books,'read',side_effect=AssertionError('remote read')):
            code,cap=self.client.call('GET','/api/admin/human-ai/plans/capabilities')
            self.assertEqual(code,200,cap); self.assertTrue(cap['quotas'])
            code,result=self.client.call('POST',path,body)
            self.assertEqual(code,200,result); self.assertTrue(result['can_save']); self.assertFalse(result['can_run'])
            self.assertIsNone(result['cost']); self.assertIsNone(result['sources']['available'])
            self.assertEqual(result['plan_revision'],plan['revision'])
            self.assertEqual(self.client.call('POST',path,body,{'X-CSRF-Token':''})[0],403)
            self.assertEqual(other.call('POST',path,body)[0],403)
            with patch.object(admin_keys,'authorized',side_effect=lambda key: key == 'synthetic-admin-key'):
                self.assertEqual(self.client.call('POST',path,body,{'Cookie':'','X-CSRF-Token':'','X-API-Key':'synthetic-admin-key'})[0],200)
                self.assertEqual(self.client.call('POST',path,body,{'X-API-Key':'invalid-explicit-key'})[0],401)
            stale=dict(body,draft=dict(revision=plan['revision']-1))
            self.assertFalse(self.client.call('POST',path,stale)[1]['can_save'])
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM human_ai_plans')],before)
            self.assertEqual(list(c.iterdump()),database_before)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_tasks').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM blind_calls').fetchone()[0],0)

    def test_old_plan_snapshot_and_spec_do_not_change_on_migration(self):
        plan=self.plan('old')
        with db.connect() as c:
            old=json.loads(c.execute('SELECT spec FROM human_ai_plans WHERE id=?',(plan['id'],)).fetchone()[0]); old.pop('quotas')
            raw=blind.encode(old); c.execute('UPDATE human_ai_plans SET spec=? WHERE id=?',(raw,plan['id']))
        db.init(); db.init()
        with patch.object(llm,'endpoint',return_value=dict(fixture.ENDPOINT,model='changed')), db.connect() as c:
            self.assertEqual(c.execute('SELECT spec FROM human_ai_plans WHERE id=?',(plan['id'],)).fetchone()[0],raw)
            saved=plans.save(c,dict(name='rename',revision=plan['revision']),plan['id'],require_revision=True)['plan']
            self.assertEqual(saved['model_snapshot'],plan['model_snapshot'])
            self.assertEqual(saved['extraction_snapshot'],plan['extraction_snapshot'])
            self.assertEqual(saved['quotas'],[])

    def test_disabling_plan_preserves_an_already_sent_final_response(self):
        self.allow_models()
        plan=self.plan('inflight',target_inventory=1,quotas=[dict(genre='__unknown__',target=1)])
        self.assertTrue(self.tick())
        with db.read() as c: tid=c.execute('SELECT id FROM human_ai_tasks').fetchone()[0]
        entered, release=threading.Event(),threading.Event()
        def reply(messages,**kw):
            if kw['max_tokens']==1600: return fixture.PROMPT
            entered.set()
            if not release.wait(5): raise TimeoutError('test release')
            return fixture.DRAFT
        with patch.object(llm,'chat',side_effect=reply) as model:
            worker=threading.Thread(target=tasks.process,args=(tid,)); worker.start()
            try:
                self.assertTrue(entered.wait(5))
                with db.connect() as c:
                    plans.save(c,dict(enabled=False,revision=plan['revision']),plan['id'],require_revision=True)
                    self.assertEqual(tasks.get(c,'',tid,admin=True)['status'],'running')
            finally:
                release.set(); worker.join(5)
            self.assertFalse(worker.is_alive()); self.assertEqual(model.call_count,2)
        with db.read() as c:
            self.assertEqual(tasks.get(c,'',tid,admin=True)['status'],'ready')
            self.assertEqual([r[0] for r in c.execute('SELECT status FROM blind_calls')],['succeeded','succeeded'])

    def test_quota_change_while_waiting_model_slot_blocks_send(self):
        self.allow_models()
        cap=self.plan('cap',target_inventory=4)
        self.plan('A',quotas=[dict(genre='__unknown__',target=2)])
        self.plan('B',model='B',quotas=[dict(genre='__unknown__',target=2)])
        self.assertTrue(self.tick())
        with db.read() as c: tid=c.execute('SELECT id FROM human_ai_tasks').fetchone()[0]
        with patch.object(config,'LLM_CONCURRENCY',1),patch.object(llm,'_legacy_chat') as wire:
            with models.slot():
                worker=threading.Thread(target=tasks.process,args=(tid,)); worker.start()
                try:
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline:
                        with db.read() as c:
                            if c.execute('SELECT 1 FROM blind_calls').fetchone(): break
                        time.sleep(.01)
                    else: self.fail('no pre-slot call reservation')
                    with db.connect() as c:
                        plans.save(c,dict(enabled=False,revision=cap['revision']),cap['id'],require_revision=True)
                finally:
                    # Slot polling must see the changed policy before any wire call.
                    worker.join(5)
            worker.join(5)
            self.assertFalse(worker.is_alive()); wire.assert_not_called()
        with db.read() as c:
            self.assertEqual(tasks.get(c,'',tid,admin=True)['status'],'budget_wait')
            self.assertEqual(c.execute('SELECT status FROM blind_calls').fetchone()[0],'failed')

    def test_preflight_budget_window_warnings_do_not_authorize_or_block_saving(self):
        self.allow_models()
        window=dict(utc_offset=330,weekdays=list(range(7)),start='22:00',end='06:00')
        plan=self.plan('scheduled',schedule=window,quotas=[dict(genre='missing',target=1)])
        with db.connect() as c:
            model_governance.configure(c,dict(paused=True))
            before=c.total_changes
            result=preflight.report(c,dict(plan_id=plan['id'],draft=dict(revision=plan['revision'])))
            self.assertTrue(result['can_save']); self.assertFalse(result['can_run'])
            self.assertEqual(c.total_changes,before)
            self.assertEqual(result['next_run']['utc_offset'],330)
            self.assertIsInstance(result['next_run']['epoch'],float)
            self.assertIn('budget_wait',{i['code'] for i in result['issues']})
            self.assertIn('group_source_unavailable',{i['code'] for i in result['issues']})
            self.assertEqual(result['calls'],dict(min=4,max=8,basis='new_items_only',conditional=True))
            plans.save(c,dict(name='still legal',revision=plan['revision']),plan['id'],require_revision=True)

    def test_reader_can_read_each_new_nonoverlapping_fragment_once(self):
        self.clear_sources(); self.source('one#1',prose(4000))
        for i in range(2):
            case=self.select('public'+str(i))
            with db.connect() as c:
                c.execute('INSERT INTO blind_outputs VALUES(?,?,?,?,?)',(str(i),case['id'],case['target'],prose(1800,10000),db.now()))
                tasks.adopt(c,case,blind.snapshot(fixture.ENDPOINT))
        with patch.object(llm,'chat') as model:
            first=self.client.call('POST','/api/human-ai',dict(request_key='one'))
            self.assertEqual(first[0],200,first)
            with db.read() as c:
                self.assertEqual(len(stock.candidates(c,self.client.pid)),1)
                view=workspace_inventory.response(workspace_inventory.snapshot(c,self.client.pid))
                self.assertEqual(view['human_ai']['personal']['prepared'],1)
            second=self.client.call('POST','/api/human-ai',dict(request_key='two'))
            self.assertEqual(second[0],200,second)
            self.assertNotEqual(first[1]['battle']['a']['id'],second[1]['battle']['a']['id'])
            self.assertEqual(self.client.call('POST','/api/human-ai',dict(request_key='one')),first)
            model.assert_not_called()
        with db.read() as c:
            self.assertEqual(stock.candidates(c,self.client.pid),[])
            self.assertEqual(stock.summary(c)['prepared'],2)


class CloudFragments(unittest.TestCase):
    setUp = fixture.HumanAITest.setUp
    storage = fixture.HumanAICloudTest.storage
    reader = fixture.HumanAITest.reader

    def test_remote_segments_are_distinct_and_preflight_never_downloads(self):
        raw=('第1章 初始\n'+prose(4300)+'\n第2章 后续\n'+prose(500,6000)).encode()
        self.fixture.remote.files[self.source_file['id']]['appProperties']['visibility']='private'
        self.fixture.store.client.create('segments.txt',raw,'raw',properties={'genre':'悬疑'})
        cases=[blind.select_case('server',str(i),blind.snapshot(fixture.ENDPOINT)) for i in range(4)]
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM human_ai_public_fragments').fetchone()[0],4)
            with patch.object(cloud_books,'read',side_effect=AssertionError('no source read')):
                result=preflight.report(c,dict(plan_id=None,draft=dict(enabled=False)))
            self.assertIsNone(result['sources']['available'])
            self.assertEqual(result['sources']['reason'],'remote_not_scanned')
        self.assertEqual(len({r['id'] for r in cases}),4)
        self.assertEqual(self.fixture.store.active_tasks,0)
        self.assertFalse(config.DB_PATH.exists())


if __name__ == '__main__': unittest.main()
