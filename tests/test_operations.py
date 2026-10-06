import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import auth, config, db, integrations, llm, operations, update
try:
    from tests import test_auth as auth_fixture
except ImportError:
    import test_auth as auth_fixture

Client = auth_fixture.Client


class CloudAdminTest(unittest.TestCase):
    def setUp(self):
        auth_fixture.AccountTest.setUp(self)
        base = config.DB_PATH.parent
        for key, value in dict(DATA_DIR=base, RAW_DIR=base/'raw', TRAIN_DIR=base/'train',
                               EXPORT_DIR=base/'exports', BACKUP_DIR=base/'backups').items():
            p = patch.object(config, key, value); p.start(); self.addCleanup(p.stop)
        for key in [*integrations.CONFIG_TYPES, 'PRIVATE']:
            p = patch.object(config, key, getattr(config, key)); p.start(); self.addCleanup(p.stop)
        self.client.login()

    def upload(self, kind, name, content, client=None, csrf=True):
        client = client or self.client
        req = urllib.request.Request(self.base+'/api/admin/ops/upload?'+urllib.parse.urlencode(dict(kind=kind,name=name)),
                                     data=content, headers={'Content-Type':'application/octet-stream', 'Cookie':client.cookie,
                                                           'X-CSRF-Token':client.csrf if csrf else ''})
        try:
            r = urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            return r.status, json.load(r)

    def test_runtime_settings_persist_and_secrets_clear_explicitly(self):
        code, out = self.client.call('PUT','/api/admin/settings', dict(LLM_MODEL='test-model', LLM_API_KEY='private-test-key',
                                      LLM_BASE_URL='https://api.example.test/v1', ACCESS_TOKEN='reader-secret', BACKUP_KEEP='3'))
        self.assertEqual(code,200,out)
        self.assertNotIn('private-test-key', json.dumps(out))
        self.assertTrue(config.PRIVATE)
        self.assertEqual(config.LLM_MODEL,'test-model')
        config.LLM_MODEL='before-restart'
        with db.connect() as c:
            integrations.apply_config(c)
        self.assertEqual(config.LLM_MODEL,'test-model')
        self.client.call('PUT','/api/admin/settings',{'LLM_API_KEY':''})
        self.assertEqual(config.LLM_API_KEY,'private-test-key')
        self.client.call('PUT','/api/admin/settings',{'_clear':['LLM_API_KEY','ACCESS_TOKEN']})
        self.assertEqual(config.LLM_API_KEY,'')
        self.assertFalse(config.PRIVATE)
        for change in [{'LLM_TEMPERATURE':'nan'}, {'LLM_CONCURRENCY':'0'}, {'BACKUP_KEEP':'0'},
                       {'PUBLIC_URL':'https://user:secret@evil.test'}, {'UPDATE_CHANNEL':'anything'}, {'HOST':'0.0.0.0'}]:
            self.assertEqual(self.client.call('PUT','/api/admin/settings',change)[0],400)

    def test_local_model_test_accepts_settings_and_legacy_urls(self):
        with patch.object(llm, 'enabled', return_value=True), patch.object(llm, 'chat', return_value='OK') as request:
            for route in ('settings', 'ops'):
                status, out = self.client.call('POST', '/api/admin/' + route + '/model-test', {})
                self.assertEqual(status, 200, out)
                self.assertEqual(out, {'ok': True})
            self.assertEqual(request.call_count, 2)

    def test_upload_download_authorization_and_path_validation(self):
        self.assertEqual(self.upload('books','test.txt',b'book')[0],200)
        self.assertEqual(self.upload('books','test.txt',b'changed')[0],409)
        self.assertEqual(self.upload('books','../secret.txt',b'x')[0],400)
        self.assertEqual(self.upload('books','hidden.txt',b'x',csrf=False)[0],403)
        self.assertEqual(self.upload('backups','broken.db',b'not-sqlite')[0],400)
        self.assertFalse((config.BACKUP_DIR/'broken.db').exists())
        visitor = Client(self.base)
        self.assertEqual(self.upload('books','reader.txt',b'x',client=visitor)[0],401)
        with db.connect() as c:
            auth.create_user(c,'reader-ops','reader-ops@example.test','reader-password',verified=True)
        visitor.login('reader-ops','reader-password')
        for endpoint in ('status','files?kind=books','download?kind=books&name=test.txt'):
            self.assertEqual(visitor.call('GET','/api/admin/ops/'+endpoint)[0],403)
        self.assertEqual(visitor.call('GET','/operations')[0],403)
        req=urllib.request.Request(self.base+'/api/admin/ops/download?kind=books&name=test.txt',headers={'Cookie':self.client.cookie})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.read(),b'book')
            self.assertIn('attachment',r.headers['Content-Disposition'])
        self.assertEqual((config.RAW_DIR/'test.txt').read_bytes(),b'book')

    def test_chunked_upload_works_and_rejects_changed_offset(self):
        jid='a'*32
        operations.receive_chunk(io.BytesIO(b'abc'),3,'books','chunk.txt',jid,0,6)
        self.assertFalse((config.RAW_DIR/'chunk.txt').exists())
        with self.assertRaises(auth.AuthError):
            operations.receive_chunk(io.BytesIO(b'wrong'),3,'books','chunk.txt',jid,0,6)
        operations.receive_chunk(io.BytesIO(b'def'),3,'books','chunk.txt',jid,3,6)
        self.assertEqual((config.RAW_DIR/'chunk.txt').read_bytes(),b'abcdef')

    def test_restore_validated_staged_then_applied_at_startup(self):
        self.client.call('PUT','/api/admin/settings',{'SITE_NAME':'Before'})
        backup=db.backup('manual')
        self.client.call('PUT','/api/admin/settings',{'SITE_NAME':'After'})
        self.assertEqual(self.client.call('POST','/api/admin/ops/restore',{'name':backup.name,'password':'bad'})[0],400)
        with patch.object(update,'supervised',return_value=True), patch.object(update,'_restart_soon') as restart:
            status,out=self.client.call('POST','/api/admin/ops/restore',{'name':backup.name,'password':'admin'})
            self.assertEqual(status,200,out)
            restart.assert_called_once()
            with db.connect() as c:
                self.assertEqual(integrations.settings(c)['SITE_NAME'],'After')
            self.assertEqual(self.client.call('PUT','/api/admin/settings',{})[0],503)
        # Simulate process startup, with no active requests/writers.
        operations.apply_pending_restore()
        with db.connect() as c:
            self.assertEqual(integrations.settings(c)['SITE_NAME'],'Before')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM sessions').fetchone()[0],0)
        self.assertTrue(list(config.BACKUP_DIR.glob('*-before-restore.db')))
        self.assertEqual(self.client.login()[0],200)

    def test_failed_restore_preserves_database_and_no_shell_tasks(self):
        (operations.root()/'restore.db').write_bytes(b'bad')
        (operations.root()/'restore.json').write_text('{"sha256":"wrong","name":"bad"}')
        operations.apply_pending_restore()
        self.assertEqual(self.client.call('GET','/api/admin/overview')[0],200)
        self.assertFalse(json.loads((operations.root()/'restore-result.json').read_text(encoding='utf-8'))['ok'])
        for body in ({'kind':'shell','command':'echo bad'}, {'kind':'upload','output':'../'}, {'kind':'import','books':['../x.txt']}):
            self.assertNotEqual(self.client.call('POST','/api/admin/ops/jobs',body)[0],200)

    def test_update_boot_probe_uses_database_copy(self):
        snapshot=db.backup('probe')
        before=snapshot.read_bytes()
        update._smoke(config.ROOT,snapshot)
        self.assertEqual(snapshot.read_bytes(),before)
        self.assertEqual(self.client.call('GET','/api/admin/overview')[0],200)

    def test_restart_clears_stale_generation_that_would_block_web_admin(self):
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status) VALUES('running')")
        self.assertTrue(operations.busy())
        with db.connect() as c:
            operations.initialize(c)
        self.assertFalse(operations.busy())
        self.assertEqual(self.client.call('PUT','/api/admin/settings',{'SITE_NAME':'Recovered'})[0],200)

    def test_export_runs_in_subprocess_and_survives_page_reload(self):
        status, job=self.client.call('POST','/api/admin/ops/jobs',{'kind':'export-train','beats':False})
        self.assertEqual(status,200,job)
        jid=job['id']
        for _ in range(100):
            record=json.loads(operations.job_path(jid).read_text(encoding='utf-8'))
            if record['state']!='running':
                break
            time.sleep(.1)
        self.assertEqual(record['state'],'failed')  # empty database has no training data
        self.assertTrue(record['lines'])
        status, state=self.client.call('GET','/api/admin/ops/status')
        self.assertEqual(status,200,state)
        self.assertEqual(state['jobs'][0]['id'],jid)


if __name__ == '__main__':
    unittest.main()
