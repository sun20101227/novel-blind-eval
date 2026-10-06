import json
import threading
import unittest
from unittest.mock import patch

import test_auth
import test_cloud
import test_experiments
from novel_blind_eval import auth, config, db, experiments, llm, models, model_transport, server


class StudioAPI(unittest.TestCase):
    def setUp(self):
        legacy = patch.multiple(config, LLM_BASE_URL='', LLM_API_KEY='', LLM_MODEL='')
        legacy.start(); self.addCleanup(legacy.stop)
        self.fixture=test_cloud.CloudTest();self.fixture.setUp();self.addCleanup(self.fixture.tearDown);self.fixture.attach()
        self.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        self.addCleanup(self.http.server_close);self.addCleanup(self.http.shutdown)
        self.client=test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')
        self.assertEqual(self.client.login(password='test-token')[0],200)

    def test_pages_links_safe_validation_and_catalog_binding(self):
        for page in ('/workspace','/jobs','/library','/settings','/experiments','/results'):
            status,html=self.client.call('GET',page);self.assertEqual(status,200,html)
        status,result=self.client.call('POST','/api/admin/model-groups',{'name':''})
        self.assertEqual(status,400);self.assertIn('分组名称',result['error'])
        with patch.object(models,'start_discovery'):
            status,group=self.client.call('POST','/api/admin/model-groups',{'name':'stub','api_key':'synthetic-key'})
        self.assertEqual(status,200,group)
        status,error=self.client.call('POST','/api/admin/model-profiles',{'group_id':group['id'],'model':'not-fetched'})
        self.assertEqual(status,400);self.assertIn('目录',error['error'])
        with patch.object(model_transport,'discover',return_value=['mock']):
            self.assertEqual(self.client.call('POST',f"/api/admin/model-groups/{group['id']}/discover",{})[0],200)
        status,profile=self.client.call('POST','/api/admin/model-profiles',{'group_id':group['id'],'model':'mock'})
        self.assertEqual(status,200,profile)
        self.assertEqual(profile['request_url'],'https://api.yachiyo8000.cn/v1/chat/completions')
        self.assertEqual(self.client.call('PUT','/api/admin/settings',{'LLM_MODEL':'manual'})[0],400)
        self.assertEqual(self.client.call('POST','/api/admin/variants',{'kind':'prompt','model':'manual'})[0],400)
        self.assertNotIn('synthetic-key',json.dumps(self.client.call('GET','/api/admin/model-groups')))
        self.assertEqual(self.client.call('GET','/api/results/catalog')[0],200)

    def test_reader_and_csrf_cannot_manage(self):
        self.assertEqual(self.client.call('POST','/api/admin/generation-schedules/run',{}, {'X-CSRF-Token':''})[0],403)
        with db.connect() as c:auth.create_user(c,'reader','reader@example.invalid','reader-password',verified=True)
        self.client.login('reader','reader-password')
        for page in ('/workspace','/jobs','/library'):
            self.assertEqual(self.client.call('GET',page)[0],403)
        for root in ('model-groups','model-profiles','model-routing','jobs','generation-schedules','strategies'):
            self.assertEqual(self.client.call('GET','/api/admin/'+root)[0],403)

    def test_deletion_requires_admin_csrf_and_current_confirmation(self):
        with patch.object(models,'start_discovery'):
            _,group=self.client.call('POST','/api/admin/model-groups',{'name':'remove test','api_key':'synthetic-key'})
        root=f"/api/admin/model-groups/{group['id']}"
        _,impact=self.client.call('GET',root+'/deletion')
        body={'confirmation':impact['confirmation']}
        self.assertEqual(self.client.call('DELETE',root,body,{'X-CSRF-Token':''})[0],403)
        self.assertEqual(self.client.call('DELETE',root,{})[0],400)
        self.assertEqual(self.client.call('DELETE',root,body)[0],200)
        self.assertEqual(self.client.call('DELETE',root,body)[0],200)
        self.assertEqual(self.client.call('PUT',root,{'enabled':True})[0],400)
        self.assertEqual(self.client.call('GET','/api/admin/model-groups')[1]['groups'],[])
        with db.connect() as c:auth.create_user(c,'reader','reader@example.invalid','reader-password',verified=True)
        self.client.login('reader','reader-password')
        self.assertEqual(self.client.call('DELETE',root,body)[0],403)
        self.assertEqual(self.client.call('GET',root+'/deletion')[0],403)


class ExperimentModes(unittest.TestCase):
    setUp=test_experiments.ExperimentTest.setUp

    def manage(self,different=False):
        for i,vid in enumerate(self.variants):
            snap=dict(profile_id=str(i) if different else 'one',revision=1,group_id=str(i) if different else 'one',base_url='https://mock.invalid/v1',model='model-'+str(i) if different else 'mock',protocol='openai',parameters=models.parameters({}))
            self.c.execute('UPDATE variants SET model_snapshot=? WHERE id=?',(models.encode(snap),vid))
        self.c.commit()

    def create(self,kind):
        with patch.object(models,'validate_snapshot',return_value={'secret_ref':'1'*32}),patch('novel_blind_eval.credentials.model_secret',return_value='fake'):
            return experiments.create(self.c,{**self.data,'experiment_type':kind})

    def test_prompt_fixed_model_and_model_fixed_strategy(self):
        self.manage()
        self.c.execute('UPDATE variants SET system_prompt=? WHERE id=?',('different style',self.variants[1]));self.c.commit()
        b=self.create('prompt');self.assertEqual(b['experiment_type'],'prompt')
        self.assertEqual(len(json.loads(b['scheme_snapshots'])),3)

    def test_model_comparison_and_invalid_strategy(self):
        self.manage(True)
        self.c.execute("UPDATE variants SET final_prefix='changed' WHERE id=?",(self.variants[1],));self.c.commit()
        with self.assertRaisesRegex(ValueError,'相同的写法'):self.create('model')
        self.c.execute("UPDATE variants SET final_prefix='' WHERE id=?",(self.variants[1],));self.c.commit()
        b=self.create('model');self.assertEqual(b['experiment_type'],'model')
        with self.assertRaisesRegex(ValueError,'固定候选'):experiments.add_candidate(self.c,b['id'],self.variants[1])

    def test_prompt_rejects_different_models(self):
        self.manage(True)
        with self.assertRaisesRegex(ValueError,'固定同一模型'):self.create('prompt')


if __name__=='__main__':unittest.main()
