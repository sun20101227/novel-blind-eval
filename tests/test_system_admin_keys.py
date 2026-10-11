import base64
import importlib
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_cloud
import test_auth
from novel_blind_eval import admin_keys, auth, automation, config, credentials, db, logs, models, server

ROOT='/api/admin/system/admin-api-key'


class AdminKeys(unittest.TestCase):
    def setUp(self):
        self.f=test_cloud.CloudTest();self.f.setUp();self.addCleanup(self.f.tearDown);self.f.attach()
        self.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        self.addCleanup(self.http.server_close);self.addCleanup(self.http.shutdown)
        self.client=test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')
        self.primary=test_auth.Client(f'http://127.0.0.1:{self.http.server_port}')
        self.assertEqual(self.primary.login(password='test-token')[0],200)
        self.legacy={'X-Admin-Token':'test-token'}
        self.rate=patch.dict(server._rate,{},clear=True);self.rate.start();self.addCleanup(self.rate.stop)

    def create(self):
        code,result=self.primary.call('POST',ROOT+'/regenerate',{})
        self.assertEqual(code,200)
        return result['key']

    def test_lifecycle_restart_backup_restore_and_no_plaintext(self):
        self.assertFalse(self.client.call('GET',ROOT,headers=self.legacy)[1]['exists'])
        key=self.create();header={'X-API-Key':key}
        self.assertEqual(self.client.call('GET','/api/admin/jobs',headers=header)[0],200)
        status=self.client.call('GET',ROOT,headers=header)[1]
        self.assertTrue(status['exists']);self.assertNotIn(key,json.dumps(status))
        self.assertNotIn(key,admin_keys._path().read_text(encoding='utf-8'))
        self.assertNotIn(key.encode(),self.f.store.durable)
        self.assertNotIn(key,'\n'.join(logs.tail()))
        snapshot=self.f.store.durable
        importlib.reload(admin_keys)
        self.assertTrue(admin_keys.authorized(key))
        replacement=self.create()
        self.assertFalse(admin_keys.authorized(key));self.assertTrue(admin_keys.authorized(replacement))
        self.f.store.restore(snapshot)
        self.assertFalse(admin_keys.authorized(key));self.assertTrue(admin_keys.authorized(replacement))
        self.assertEqual(self.client.call('DELETE',ROOT,headers={'X-API-Key':replacement,'Content-Type':''})[0],200)
        self.assertEqual(self.client.call('GET',ROOT,headers={'X-API-Key':replacement})[0],401)
        self.assertEqual(self.primary.call('DELETE',ROOT)[0],200)
        self.assertFalse(admin_keys.status()['exists'])

    def test_session_csrf_wrong_explicit_key_and_scope_isolation(self):
        key=self.create()
        self.assertEqual(self.client.login(password='test-token')[0],200)
        self.assertEqual(self.client.call('POST',ROOT+'/regenerate',{}, {'X-CSRF-Token':''})[0],403)
        for value in ('','nbe_admin_invalid','nbe_'+('x'*43)):
            self.assertEqual(self.client.call('GET',ROOT,headers={'X-API-Key':value,**self.legacy})[0],401)
        self.client.cookie='';self.client.csrf=''
        for path in ('/api/auth/me','/api/config','/api/automation/v1/status'):
            self.assertEqual(self.client.call('GET',path,headers={'X-API-Key':key})[0],401)
        upload_token=automation.rotate_token()
        self.assertEqual(self.client.call('GET',ROOT,headers={'Authorization':'Bearer '+upload_token})[0],401)
        with db.connect() as c:auth.create_user(c,'key-reader','key-reader@example.invalid','reader-password',verified=True)
        self.client.login('key-reader','reader-password')
        self.assertEqual(self.client.call('GET',ROOT)[0],403)
        self.assertEqual(self.client.call('GET',ROOT,headers={'X-API-Key':key})[0],200)
        self.assertEqual(self.client.call('POST',ROOT+'/regenerate',{}, {'X-API-Key':key,'Origin':'https://other.invalid'})[0],403)

    def test_offline_and_local_management_and_save_failure_keep_old_key(self):
        key=self.create()
        self.f.store.memory.close();self.f.store.memory=None;self.f.store.error='offline'
        self.assertEqual(self.client.call('GET',ROOT,headers={'X-API-Key':key})[0],200)
        with patch.object(os,'replace',side_effect=OSError('synthetic disk failure')):
            self.assertEqual(self.client.call('POST',ROOT+'/regenerate',{}, {'X-API-Key':key})[0],500)
            self.assertEqual(self.client.call('DELETE',ROOT,headers={'X-API-Key':key})[0],500)
        self.assertTrue(admin_keys.authorized(key))
        with patch.object(config,'STORAGE_BACKEND','local'):
            self.assertEqual(self.client.call('GET',ROOT,headers={'X-API-Key':key})[0],200)
            self.assertEqual(self.client.call('DELETE',ROOT,headers={'X-API-Key':key})[0],200)

    def test_concurrent_rotations_leave_exactly_one_valid_key(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            values=list(pool.map(lambda _:admin_keys.regenerate()['key'],range(8)))
        self.assertEqual(sum(admin_keys.authorized(k) for k in values),1)
        self.assertEqual(len(set(values)),8)
        self.assertFalse(admin_keys._path().with_suffix('.new').exists())

    def test_upload_checks_key_again_after_reading_body(self):
        key=self.create();original=server.Handler.read_body
        def revoke_after_read(handler,path):
            original(handler,path)
            if path=='/api/admin/system/books':admin_keys.revoke()
        payload=dict(name='synthetic.txt',data=base64.b64encode(('第一章 开始\n'+'这是测试小说。'*100).encode()).decode())
        with patch.object(server.Handler,'read_body',revoke_after_read):
            code,_=self.client.call('POST','/api/admin/system/books',payload,{'X-API-Key':key})
        self.assertEqual(code,401)
        self.assertFalse(self.f.remote.files)

    def test_key_supports_management_routes_and_cloud_upload(self):
        header={'X-API-Key':self.create()}
        for path in ('/api/admin/jobs','/api/admin/model-groups','/api/admin/generation-schedules','/api/admin/automation/settings'):
            self.assertEqual(self.client.call('GET',path,headers=header)[0],200,path)
        with patch.object(models,'start_discovery'):
            self.assertEqual(self.client.call('POST','/api/admin/model-groups',{'name':'test','api_key':'synthetic-provider-key'},header)[0],200)
        payload=dict(name='synthetic.txt',data=base64.b64encode(('第一章 开始\n'+'这是测试小说。'*100).encode()).decode())
        self.assertEqual(self.client.call('POST','/api/admin/system/books',payload,header)[0],200)
        self.assertEqual(len(self.f.remote.files),1)
        self.assertFalse(config.DATA_DIR.exists())

    def test_key_has_primary_administrator_authority(self):
        header={'X-API-Key':self.create()}
        code,status=self.client.call('GET','/api/admin/model-governance',headers=header)
        self.assertEqual(code,200,status);self.assertTrue(status['can_manage'])
        code,saved=self.client.call('PUT','/api/admin/model-governance',{'daily_calls':12},header)
        self.assertEqual(code,200,saved);self.assertEqual(saved['daily_calls'],12)
        code,inventory=self.client.call('GET','/api/admin/human-ai/inventory',headers=header)
        self.assertEqual(code,200,inventory);self.assertTrue(inventory['can_edit'])
        code,ready=self.client.call('GET','/api/admin/setup/readiness',headers=header)
        self.assertEqual(code,200,ready);self.assertTrue(ready['features'])
        # The legacy site token keeps its narrower authority.
        self.assertEqual(self.client.call('PUT','/api/admin/model-governance',{'daily_calls':13},self.legacy)[0],403)

    def test_invalid_keys_are_rate_limited(self):
        with patch.object(config,'RATE_LIMIT_PER_MIN',2):
            codes=[self.client.call('GET',ROOT,headers={'X-API-Key':'wrong'})[0] for _ in range(3)]
        self.assertEqual(codes,[401,401,429])
