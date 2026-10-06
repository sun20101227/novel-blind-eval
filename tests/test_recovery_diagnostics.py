"""Recovery uses synthetic credentials/transport only; never contacts production."""
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import test_auth
import test_cloud
from account_fixture import reader_session
from novel_blind_eval import config, credentials, db, diagnostics, generation_control as control
from novel_blind_eval import llm, logs, management, models, model_transport, recovery_jobs as recovery, server


class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(self.tmp.name)/'test.db',
                                         ADMIN_TOKEN='synthetic-admin', RATE_LIMIT_PER_MIN=100000))
        self.enterContext(patch.object(credentials, 'model_secret', return_value='synthetic-key'))
        self.enterContext(patch.object(credentials, 'path', return_value=Path(self.tmp.name)/'credentials.json'))
        db.init()
        with recovery._lock:
            recovery._batches.clear()
            recovery._active = None
        self.addCleanup(control.context)
        with db.connect() as c:
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,catalog,revision,catalog_revision) VALUES('g','Test','https://example.invalid/v1','openai',?,'[\"old\",\"new\"]',1,1)", ('a'*32,))
            self.snap = models.bind(c, dict(group_id='g', model='old'))['snapshot']
            self.new = models.bind(c, dict(group_id='g', model='new'))['snapshot']
            self.pid = c.execute("INSERT INTO premises(text) VALUES('Synthetic prompt')").lastrowid
            self.vid = c.execute("INSERT INTO variants(kind,name,status,model_snapshot) VALUES('prompt','Synthetic','approved',?)", (models.encode(self.snap),)).lastrowid

    def job(self, *, code=503, uncertain=False, cancelled=False, extra=False, vid=None):
        vid = vid or self.vid
        with db.connect() as c:
            request = dict(variant_id=vid, premise_ids=[self.pid], samples=1, mode='extra' if extra else 'fill')
            jid = c.execute("INSERT INTO jobs(variant_id,status,total,failed,request,cancelled,created_at,updated_at) VALUES(?,'failed',1,1,?,?,?,?)", (vid, models.encode(request), int(cancelled), db.now(), db.now())).lastrowid
            c.execute('INSERT INTO model_calls(id,run_id,request_hash,job_id,status,metadata,stage,created_at) VALUES(?,?,?,?,?,?,?,?)',
                      (uuid.uuid4().hex, 'run'+str(jid), 'digest', jid, 'uncertain' if uncertain else 'failed', models.encode(dict(code=code,error='synthetic-secret private prose')), 'draft', db.now()))
        return jid

    def run_batch(self, ids=None, **body):
        out = recovery.start(dict(request_id=uuid.uuid4().hex, **({'job_ids': ids} if ids else {}), **body))
        end = time.monotonic()+8
        while time.monotonic() < end:
            out = recovery.get(out['id'])
            if out['status'] not in ('checking','monitoring') and recovery._active is None:
                return out
            time.sleep(.01)
        self.fail('recovery did not finish')

    def transport(self):
        return self.enterContext(patch.object(model_transport, 'complete', return_value=model_transport.Result('OK', 'synthetic', {'total_tokens': 2}, 'stop')))

    def generation(self):
        return self.enterContext(patch.object(llm, 'generate', return_value=('Synthetic output', 'Synthetic output', False)))

    def test_removed_binding_separate_from_old_401_and_no_key_assumption(self):
        a, b, c = self.job(code=401), self.job(code=401), self.job(code=401)
        with db.connect() as conn:
            conn.execute("UPDATE model_profiles SET deleted_at='removed',enabled=0 WHERE id=?", (self.snap['profile_id'],))
        network = self.transport()
        out = self.run_batch([a,b,c])
        self.assertEqual([i['diagnostics']['category'] for i in out['items']], ['profile_removed','duplicate','duplicate'])
        network.assert_not_called()
        with db.read() as conn:
            rows = management.jobs_response(management.jobs_snapshot(conn))['jobs']
        self.assertEqual([d['category'] for d in rows[0]['diagnostics']], ['profile_removed','auth'])
        self.assertEqual(rows[0]['diagnostics'][1]['http_status'],401)
        self.assertNotIn('synthetic-secret', json.dumps(rows))

    def test_current_503_prevents_launch_and_probes_once_per_model(self):
        with db.connect() as c:
            v2 = c.execute("INSERT INTO variants(kind,name,status,model_snapshot) VALUES('prompt','Two','approved',?)", (models.encode(self.snap),)).lastrowid
        ids = [self.job(), self.job(vid=v2)]
        with patch.object(model_transport,'complete',side_effect=model_transport.ModelError('private payload', code=503)) as probe, patch.object(llm,'start_job') as launch:
            out = self.run_batch(ids)
        self.assertEqual(probe.call_count,1);launch.assert_not_called()
        self.assertTrue(all(i['connection']['http_status']==503 and i['status']=='skipped' for i in out['items']))
        self.assertNotIn('private payload', json.dumps(out)+json.dumps(logs.query()))

    def test_migration_dedup_preserves_old_rows_and_does_not_reactivate_binding(self):
        ids = [self.job(code=401),self.job(code=401)]
        with db.connect() as c:
            c.execute("UPDATE model_profiles SET deleted_at='removed',enabled=0 WHERE id=?", (self.snap['profile_id'],))
            c.execute("INSERT INTO texts(variant_id,premise_id,content,spec) VALUES(?,?,?,?)", (self.vid,self.pid,'OLD ARTICLE','old'))
            before = [tuple(r) for r in c.execute('SELECT * FROM variants WHERE id=?',(self.vid,))]
            oldtext = [tuple(r) for r in c.execute('SELECT * FROM texts')]
        self.transport();self.generation()
        out=self.run_batch(ids,replacement_profiles={str(self.vid):self.new['profile_id']},confirm_migration=True)
        success=next(i for i in out['items'] if i['status']=='succeeded')
        self.assertNotEqual(success['new_variant_id'],self.vid)
        with db.read() as c:
            self.assertEqual(before,[tuple(r) for r in c.execute('SELECT * FROM variants WHERE id=?',(self.vid,))])
            self.assertEqual(oldtext,[tuple(r) for r in c.execute('SELECT * FROM texts WHERE variant_id=?',(self.vid,))])
            self.assertEqual(c.execute('SELECT enabled FROM model_profiles WHERE id=?',(self.snap['profile_id'],)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],3)
        again=self.run_batch(ids,replacement_profiles={str(self.vid):self.new['profile_id']},confirm_migration=True)
        self.assertFalse(any(i.get('retry_job_id') for i in again['items']))

    def test_cancelled_uncertain_extra_and_auth_are_not_automatically_retried(self):
        for options, category in ((dict(cancelled=True),'cancelled'),(dict(uncertain=True),'uncertain'),(dict(extra=True),'manual'),(dict(code=401),'auth'),(dict(code=403),'permission')):
            with self.subTest(category=category), patch.object(llm,'start_job') as launch:
                out=self.run_batch([self.job(**options)])
                self.assertEqual(out['items'][0]['diagnostics']['category'],category)
                launch.assert_not_called()

    def test_safe_retry_keeps_saved_steps_and_rechecks_configuration(self):
        jid=self.job();self.transport();self.generation()
        with db.connect() as c:
            c.execute("INSERT INTO generation_steps(run_id,stage,output) VALUES('old-run','outline','saved')")
        out=self.run_batch([jid]);self.assertEqual(out['items'][0]['status'],'succeeded')
        with db.read() as c:self.assertEqual(c.execute("SELECT output FROM generation_steps WHERE run_id='old-run'").fetchone()[0],'saved')
        # A configuration change during the connection test invalidates launch.
        other=self.job()
        def change(*args):
            with db.connect() as c:c.execute("UPDATE model_profiles SET enabled=0 WHERE id=?",(self.snap['profile_id'],))
        with patch.object(recovery,'probe',side_effect=change),patch.object(llm,'start_job') as launch:
            out=self.run_batch([other]);launch.assert_not_called()
        self.assertEqual(out['items'][0]['diagnostics']['category'],'profile_disabled')

    def test_single_flight_dedupe_and_read_status_without_writer_lock(self):
        jid=self.job();entered,release=threading.Event(),threading.Event()
        self.generation()
        def slow(_):entered.set();release.wait(4)
        with patch.object(recovery,'probe',side_effect=slow):
            first=recovery.start(dict(request_id='request-one',job_ids=[jid]))
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(recovery.start(dict(request_id='request-two',job_ids=[jid]))['id'],first['id'])
                with patch.object(db,'connect',side_effect=AssertionError('writer accessed')):
                    self.assertEqual(recovery.get(first['id'])['status'],'checking')
                    logs.query()
            finally:release.set()
            end=time.monotonic()+8
            while recovery._active and time.monotonic()<end:time.sleep(.01)
            self.assertIsNone(recovery._active)
        self.assertEqual(recovery.start(dict(request_id='request-one',job_ids=[jid]))['id'],first['id'])

    def test_explicit_confirmation_required_for_uncertain_and_changed_payload(self):
        jid=self.job(uncertain=True);self.transport();self.generation()
        with self.assertRaises(ValueError):recovery.start(dict(request_id='bad-confirm',confirm_retry=True))
        out=self.run_batch([jid],confirm_retry=True)
        self.assertEqual(out['items'][0]['status'],'succeeded')
        with db.read() as c:self.assertEqual(c.execute('SELECT status FROM model_calls WHERE job_id=?',(jid,)).fetchone()[0],'acknowledged')
        body=dict(request_id='dedupe-body',job_ids=[jid]);recovery.start(body)
        with self.assertRaises(ValueError):recovery.start({**body,'confirm_retry':True})
        end=time.monotonic()+3
        while recovery._active and time.monotonic()<end:time.sleep(.01)

    def test_missing_secret_is_distinct_and_probe_401_stops(self):
        jid=self.job()
        with patch.object(credentials,'model_secret',return_value=''):
            self.assertEqual(self.run_batch([jid])['items'][0]['diagnostics']['category'],'secret_missing')
        with patch.object(model_transport,'complete',side_effect=model_transport.ModelError('never echo',code=401)):
            item=self.run_batch([jid])['items'][0]
            self.assertEqual(item['connection']['category'],'auth');self.assertEqual(item['connection']['http_status'],401)

    def test_http_admin_only_csrf_and_logs_do_not_use_writer(self):
        http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        client=test_auth.Client(f'http://127.0.0.1:{http.server_port}')
        self.assertEqual(client.call('GET','/api/admin/runtime-logs')[0],401)
        client.cookie,client.csrf,pid=reader_session()
        self.assertEqual(client.call('GET','/api/admin/recovery')[0],403)
        with db.connect() as c:c.execute("UPDATE users SET role='admin',must_change_password=0 WHERE participant_id=?",(pid,))
        saved=client.csrf;client.csrf='wrong'
        self.assertEqual(client.call('POST','/api/admin/recovery',{'request_id':'http-one'})[0],403)
        client.csrf=saved
        with patch.object(db,'connect',side_effect=AssertionError('writer accessed')):
            self.assertEqual(client.call('GET','/api/admin/runtime-logs',headers={'X-Admin-Token':'synthetic-admin'})[0],200)
            self.assertEqual(client.call('GET','/api/admin/recovery',headers={'X-Admin-Token':'synthetic-admin'})[0],200)


class RuntimeLogs(unittest.TestCase):
    def test_host_admin_reads_diagnostics_during_drive_outage_without_business_db(self):
        fixture=test_cloud.CloudTest();fixture.setUp();self.addCleanup(fixture.tearDown);fixture.attach()
        http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        client=test_auth.Client(f'http://127.0.0.1:{http.server_port}')
        self.assertEqual(client.login('admin','test-token')[0],200)
        fixture.store.error='Synthetic Drive outage'
        with patch.object(db,'read',side_effect=AssertionError('business DB accessed')), patch.object(db,'connect',side_effect=AssertionError('writer accessed')):
            self.assertEqual(client.call('GET','/api/admin/runtime-logs')[0],200)
            self.assertEqual(client.call('GET','/api/admin/recovery')[0],200)

    def test_bounded_incremental_filter_export_and_sanitization(self):
        with logs._lock:logs._entries.clear();logs._sequence=0
        with patch.object(logs.logger,'log'):
            for i in range(logs.CAPACITY+3):logs.event('test.event',job_id=i%2,elapsed=.012)
            number=logs.event('test.failed',error=ValueError('Authorization Bearer synthetic-secret private prose'),job_id=42,status=503)
        out=logs.query({'after':'0','limit':'2'})
        self.assertTrue(out['dropped']);self.assertTrue(out['has_more']);self.assertEqual(len(out['entries']),2)
        self.assertLess(out['next_cursor'],logs._sequence)
        errors=logs.query({'after':str(logs._sequence-1),'level':'error','job_id':'42','error_id':number,'export':'1'})
        self.assertEqual(len(errors['entries']),1);self.assertEqual(errors['entries'][0]['http_status'],503)
        self.assertNotIn('synthetic-secret',json.dumps(errors)+'\n'.join(logs.tail()))
        with logs._lock:self.assertEqual(len(logs._entries),logs.CAPACITY)
        self.assertTrue(logs.query({'after':str(logs._sequence+100)})['reset'])

    def test_finish_only_persists_sanitized_diagnostic(self):
        fixture=test_cloud.CloudTest();fixture.setUp();self.addCleanup(fixture.tearDown);fixture.attach()
        with db.connect() as c:c.execute("INSERT INTO model_calls(id,run_id,request_hash,status) VALUES('call','run','hash','sending')")
        control.finish('call',error=model_transport.ModelError('synthetic-secret private prose',code=403))
        with db.read() as c:meta=json.loads(c.execute("SELECT metadata FROM model_calls WHERE id='call'").fetchone()[0])
        self.assertEqual(meta['category'],'permission');self.assertEqual(meta['code'],403)
        self.assertNotIn('synthetic-secret',json.dumps(meta))
