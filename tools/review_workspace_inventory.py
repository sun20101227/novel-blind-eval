"""Real schema and HTTP inventory acceptance, using an isolated confirmed fake Drive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

parser=argparse.ArgumentParser()
parser.add_argument('--checkout',required=True)
args=parser.parse_args()
root=Path(args.checkout).resolve()
sys.dont_write_bytecode=True
sys.path[:0]=[str(root),str(root/'tests')]
import test_admin_account_security as fixture
from novel_blind_eval import cloud, db, llm, human_ai_plans as plans


class WorkspaceAcceptance(unittest.TestCase):
    def setUp(self):
        self.fx=fixture.CloudAccountSecurity()
        self.fx.setUp();self.addCleanup(self.fx.doCleanups)
        self.admin,self.operator,self.reader=self.fx.primary,self.fx.operator,self.fx.reader
        self.owner=self.fx.row(self.fx.primary_id)['participant_id']
        self.other=self.fx.row(self.fx.operator_id)['participant_id']
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
            self.premise=c.execute("INSERT INTO premises(text,source,active) VALUES('PRIVATE PREMISE','private-book#1',1)").lastrowid
            spec=llm.spec(dict(c.execute('SELECT * FROM premises WHERE id=?',(self.premise,)).fetchone()))
            variants=[c.execute('INSERT INTO variants(name,kind,status) VALUES(?,?,?)',(str(i),kind,'approved')).lastrowid for i,kind in enumerate(('prompt','prompt','external','human'))]
            for variant in (variants[0],variants[0],variants[1],variants[2],variants[3]):
                self.source=c.execute('INSERT INTO texts(premise_id,variant_id,content,spec) VALUES(?,?,?,?)',(self.premise,variant,'PRIVATE PROSE',spec)).lastrowid
            c.execute("INSERT INTO texts(premise_id,variant_id,content,spec,archived) VALUES(?,?,'OLD','old',1)",(self.premise,variants[0]))
            for status in ('finished','running','uncertain','future'):
                c.execute('INSERT INTO jobs(variant_id,status) VALUES(?,?)',(variants[0],status))
            with patch.object(llm,'endpoint',return_value=dict(model='private-model',base_url='http://localhost:1/v1',key='fake')):
                a=plans.create(c,dict(name='plan-A',request_key='A',owners=[self.owner,self.other]))
                b=plans.create(c,dict(name='archived-plan',request_key='B',owners=[self.owner,self.other]))
            self.plan=a['plan']['id'];self.archived=b['plan']['id']
            c.execute('UPDATE human_ai_plans SET archived=1 WHERE id=?',(self.archived,))
            # Overlapping audiences and legacy links must not multiply stock.
            self.human(c,'default-1',plan='default')
            self.human(c,'default-2',plan='default')
            for i in range(51):self.human(c,'planned-'+str(i),plan=self.plan)
            self.human(c,'archived-ready',plan=self.archived,owner=self.other)
            self.human(c,'warm')
            self.human(c,'legacy-case-reuse',case='default-1')
            self.human(c,'missing-output',output=False)
            self.human(c,'target-mismatch',matching=False)
            self.human(c,'already-issued')
            c.execute('INSERT INTO blind_battles VALUES(?,?,?,?,?)',('already-issued',self.owner,self.premise,self.source,self.source))
            for status in ('claimed','uncertain','future','running','queued','failed','budget_wait','cancelled'):
                self.human(c,'state-'+status,status=status,plan='default')
            self.add_run(c,1,'complete',2);self.add_run(c,2,'complete',2)
            self.add_run(c,3,'incomplete',2);self.add_run(c,4,'incomplete',1)
            self.add_run(c,5,None,1,status='running')
            c.execute("INSERT INTO long_context_publications VALUES('complete','[1,2]','now')")
            c.execute('INSERT INTO long_context_scores(run_id,turn,causality,motivation,foreshadowing,timeline,total) VALUES(1,0,4,4,4,4,4)')
        # Everything above was confirmed by the real Store.commit path.
        self.store=cloud.store

    def human(self,c,tid,*,plan=None,owner=None,status='ready',case=None,output=True,matching=True):
        owner=owner or self.owner;cid=case or tid
        target=json.dumps({'model':'private-model'})
        c.execute('INSERT INTO human_ai_tasks(id,owner,status,stage,target,case_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',(tid,owner,status,status,target,cid,'now','now'))
        if not case:
            c.execute('INSERT INTO blind_cases(id,owner,request_key,source_id,source_hash,source_ref,source_text,fragment_start,fragment,protocol,prompt_version,context_version,generator,target,hidden_prompt) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (cid,owner,tid,self.source,'hash','private-book#1','PRIVATE SOURCE',0,'PRIVATE FRAGMENT','p','p','c',target,target,'PRIVATE PROMPT'))
            if output:c.execute('INSERT INTO blind_outputs VALUES(?,?,?,?,?)',(cid,cid,target if matching else '{}','PRIVATE OUTPUT','now'))
        if plan:
            c.execute('INSERT INTO human_ai_inventory_tasks VALUES(?,1,?)',(tid,'now'))
            c.execute('INSERT INTO human_ai_plan_tasks VALUES(?,?,?)',(tid,plan,'{}'))

    def add_run(self,c,rid,cid,chapters,*,status='finished'):
        request=json.dumps(dict(comparison_id=cid,turns=2,split='training',review_scope='chapter_and_overall',source='PRIVATE SOURCE'))
        c.execute('INSERT INTO long_context_runs(id,name,status,request,source_digest,model_snapshot) VALUES(?,?,?,?,?,?)',(rid,'private-model',status,request,'hash','{}'))
        for turn in range(chapters):
            c.execute('INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,status) VALUES(?,?,?,?,?,?,?,?)',(rid,turn,'tail','PRIVATE CONTEXT','','PRIVATE PROMPT','PRIVATE CHAPTER','succeeded'))

    def inventory(self,client=None):
        code,data=(client or self.admin).call('GET','/api/admin/workspace/inventory')
        self.assertEqual(code,200,data)
        return data

    def test_three_units_default_subset_and_completed_do_not_duplicate_stock(self):
        version=self.fx.fx.remote.version
        with patch.object(llm,'chat',side_effect=AssertionError('statistics cannot generate')):
            data=self.inventory()
        self.assertEqual(self.fx.fx.remote.version,version)
        std,human,long=data['standard'],data['human_ai'],data['long_form']
        self.assertEqual((std['articles'],std['possible_pairs']),(4,5))
        self.assertEqual([std['tasks'][s] for s in ('completed','generating','uncertain','unknown')],[1,1,1,1])
        self.assertEqual(human['plan_mode'],'multiple')
        self.assertEqual((human['plan_count'],human['archived_plan_count']),(3,1))
        self.assertEqual((human['prepared'],human['plan_prepared'],human['default_plan_prepared'],human['other_prepared']),(56,54,2,2))
        self.assertEqual(human['plan_prepared']+human['other_prepared'],human['prepared'])
        self.assertEqual(human['personal']['prepared'],55)
        self.assertEqual(self.inventory(self.operator)['human_ai']['personal']['prepared'],1)
        self.assertEqual(human['tasks']['completed'],60)
        self.assertEqual(human['tasks']['uncertain'],1)
        self.assertEqual(human['tasks']['unknown'],1)
        self.assertEqual((long['groups'],long['versions'],long['standalone_versions'],long['generated_chapters']),(2,5,1,8))
        self.assertEqual((long['group_states']['completed'],long['group_states']['unknown']),(1,1))
        self.assertIsNone(long['personal']['available'])
        self.assertEqual(long['personal']['state'],'needs_validation')
        for secret in ('PRIVATE','private-book','private-model',self.owner,self.other):
            self.assertNotIn(secret,json.dumps(data))

    def test_actual_pages_and_readonly_api_permissions(self):
        version=self.fx.fx.remote.version
        with patch.object(db,'connect',side_effect=AssertionError('GET waited on writer or tried mutation')):
            self.inventory();self.inventory(self.operator)
        self.assertEqual(self.fx.fx.remote.version,version)
        self.assertEqual(self.reader.call('GET','/api/admin/workspace/inventory')[0],403)
        anonymous=self.fx.client()
        self.assertEqual(anonymous.call('GET','/api/admin/workspace/inventory')[0],401)
        code,token_view=anonymous.call('GET','/api/admin/workspace/inventory',headers={'X-Admin-Token':'test-token'})
        self.assertEqual(code,200)
        for category in ('standard','human_ai','long_form'):
            self.assertEqual(token_view[category]['personal']['state'],'no_reader')
            self.assertIsNone(token_view[category]['personal']['available'])
        for page in ('/workspace','/jobs'):
            for admin in (self.admin,self.operator):
                code,html=admin.call('GET',page)
                self.assertEqual(code,200)
                self.assertIn('/human-ai-inventory#inventoryForm',html)
                self.assertIn('data-workspace-inventory',html)
                self.assertIn('/static/workspace-inventory.js',html)
            self.assertEqual(self.reader.call('GET',page)[0],403)
        target='/human-ai-inventory?plan='+self.plan
        for admin,editable in ((self.admin,True),(self.operator,False)):
            code,html=admin.call('GET',target)
            self.assertEqual(code,200)
            self.assertIn('id="inventoryForm"',html)
            code,view=admin.call('GET','/api/admin/human-ai/plans/'+self.plan)
            self.assertEqual(code,200,view)
            self.assertEqual(view['plan']['id'],self.plan)
            self.assertIs(view['can_edit'],editable)
        self.assertEqual(self.operator.call('PUT','/api/admin/human-ai/plans/'+self.plan,{'revision':1,'enabled':False})[0],403)
        self.assertEqual(self.reader.call('GET',target)[0],403)

    def test_storage_contention_and_schema_failure_never_become_zero(self):
        before=self.inventory()['human_ai']
        entered,release=threading.Event(),threading.Event()
        original=self.store.client.save_primary
        errors=[]
        def save(data):
            entered.set()
            if not release.wait(6):raise TimeoutError('fake Drive release missing')
            return original(data)
        def write():
            try:
                with db.connect() as c:c.execute("UPDATE human_ai_tasks SET status='claimed' WHERE id='default-1'")
            except Exception as exc:errors.append(exc)
        with patch.object(self.store.client,'save_primary',side_effect=save):
            writer=threading.Thread(target=write);writer.start()
            try:
                self.assertTrue(entered.wait(2))
                with ThreadPoolExecutor(1) as pool:
                    future=pool.submit(self.inventory)
                    try:self.assertEqual(future.result(timeout=2)['human_ai'],before)
                    finally:release.set()
            finally:release.set();writer.join(4)
        self.assertEqual(errors,[])
        self.assertFalse(writer.is_alive())
        self.assertEqual(self.inventory()['human_ai']['prepared'],55)
        with db.connect() as c:c.execute('ALTER TABLE human_ai_plan_tasks RENAME TO audit_plan_links')
        version=self.fx.fx.remote.version
        partial=self.inventory()
        self.assertEqual(partial['human_ai'],{'state':'unavailable'})
        self.assertEqual(partial['standard']['articles'],4)
        self.assertEqual(partial['long_form']['groups'],2)
        self.assertEqual(self.fx.fx.remote.version,version)
        with db.connect() as c:c.execute('ALTER TABLE human_ai_plans RENAME TO audit_plans')
        old=self.inventory()['human_ai']
        self.assertEqual(old['plan_mode'],'singleton')
        self.assertEqual((old['prepared'],old['plan_prepared'],old['other_prepared']),(55,53,2))
        self.store.error='synthetic offline'
        code,failed=self.admin.call('GET','/api/admin/workspace/inventory')
        self.assertEqual(code,503,failed)
        self.assertNotIn('human_ai',failed)


suite=unittest.defaultTestLoader.loadTestsFromTestCase(WorkspaceAcceptance)
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
