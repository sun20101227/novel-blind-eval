import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_cloud
import test_auth
from account_fixture import reader_session
from novel_blind_eval import config, db, management, server, seed, logs


class JobSnapshots(unittest.TestCase):
    def setUp(self):
        self.f=test_cloud.CloudTest();self.f.setUp();self.addCleanup(self.f.tearDown);self.f.attach()
        with db.connect() as c:
            self.jid=c.execute("INSERT INTO jobs(variant_id,status,total) VALUES(1,'finished',1)").lastrowid
            for i, status in enumerate(('succeeded','uncertain','failed')):
                c.execute('INSERT INTO model_calls(id,run_id,request_hash,job_id,status,metadata) VALUES(?,?,?,?,?,?)',
                          (str(i),'r','h',self.jid,status,json.dumps({'usage':None,'category':'uncertain' if i==1 else 'failed' if i==2 else None})))

    def test_response_is_detached_and_migrations_are_idempotent(self):
        db.init();db.init()
        with db.connect() as c:
            snapshot=management.jobs_snapshot(c)
            plan=' '.join(str(tuple(r)) for r in c.execute('EXPLAIN QUERY PLAN SELECT status,metadata FROM model_calls WHERE job_id=?',(self.jid,)))
            self.assertIn('ix_call_job_status',plan)
            c.execute('DELETE FROM model_calls')
        with patch.object(db,'connect',side_effect=AssertionError('response must not read database')):
            response=management.jobs_response(snapshot)
            row=response['jobs'][0]
        self.assertTrue(row['uncertain']);self.assertTrue(row['usage_unknown'])
        self.assertEqual(row['failures'],{'uncertain':1,'failed':1})
        self.assertIn('model_version', row)
        self.assertIn('prompt_version', row)
        self.assertIn('limits', response)
        self.assertIn('background_max_jobs', response['limits'])
        self.assertIn('background_max_tokens', response['limits'])

    def test_slow_assembly_does_not_block_writes_or_health(self):
        http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        client=test_auth.Client(f'http://127.0.0.1:{http.server_port}')
        seed.seed(demo=True)
        invited=patch.multiple(config,PRIVATE=True,ACCESS_TOKEN='synthetic-invite')
        invited.start();self.addCleanup(invited.stop)
        headers={'X-Access-Token':'synthetic-invite'}
        votes=[]
        for _ in range(3):
            reader=test_auth.Client(client.base)
            reader.cookie,reader.csrf,_=reader_session()
            code,issued=reader.call('GET','/api/next',headers=headers)
            self.assertEqual(code,200,issued)
            votes.append((reader,dict(text_id=issued['text']['id'],human=1,read=1,seconds=60)))
        with db.connect() as c:c.execute('UPDATE issues SET issued_at=issued_at-60')
        entered,release=threading.Event(),threading.Event();actual=management.jobs_response;result=[]
        def slow(snapshot):entered.set();release.wait(3);return actual(snapshot)
        with patch.object(management,'jobs_response',side_effect=slow):
            worker=threading.Thread(target=lambda:result.append(client.call('GET','/api/admin/jobs',headers={'X-Admin-Token':'test-token'})))
            worker.start()
            try:
                self.assertTrue(entered.wait(2));start=time.monotonic()
                with db.connect() as c:db.set_meta(c,'concurrent-write','saved')
                self.assertEqual(client.call('GET','/api/health')[0],200)
                self.assertLess(time.monotonic()-start,1)
                def vote(item):
                    reader,body=item
                    return [reader.call('POST','/api/judge',body,headers) for _ in range(2)]
                with ThreadPoolExecutor(max_workers=3) as pool:
                    for responses in pool.map(vote,votes):
                        for code,body in responses:
                            self.assertEqual(code,200,body)
                            self.assertTrue(body['counted'])
                with db.connect() as c:
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM judgments').fetchone()[0],3)
            finally:release.set();worker.join(4)
        self.assertEqual(result[0][0],200)

    def test_checkpoint_audit_is_bounded_and_payload_free(self):
        secret = 'private-prompt-and-key'
        with db.connect() as c:
            c.execute("UPDATE jobs SET status='paused',message='本轮已达到 token 预算上限' WHERE id=?", (self.jid,))
            c.execute("INSERT INTO generation_runs(id,variant_id,premise_id,fingerprint,status,snapshot,last_job_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      ('audit-run', 1, 1, 'audit-fingerprint', 'paused', json.dumps({
                          'variant': {'_orchestration_versions': {'model_version': 'g:p:1:2', 'prompt_version': 'abc123'},
                                      'system_prompt': secret, 'model_snapshot': {'key': secret}},
                          'premise': {'bible': '设定'*100, 'context': '前文'*100, 'beats': '要点'*100}},
                          ensure_ascii=False), self.jid, db.now()))
        with db.connect() as c:
            response = management.jobs_response(management.jobs_snapshot(c))
        row = response['jobs'][0]
        self.assertIn('budget', [d['category'] for d in row['diagnostics']])
        self.assertEqual(row['checkpoints'][0]['model_version'], 'g:p:1:2')
        self.assertLessEqual(row['checkpoints'][0]['context']['context']['effective_chars'], config.CONTEXT_CHARS)
        self.assertNotIn(secret, json.dumps(response, ensure_ascii=False))

    def test_recent_events_are_attached_without_payloads(self):
        logs.event('generation.retry_started', level='info', job_id=self.jid)
        with db.connect() as c:
            response = management.jobs_response(management.jobs_snapshot(c))
        events = response['jobs'][0]['events']
        self.assertTrue(any(e['operation'] == 'generation.retry_started' for e in events))
        self.assertNotIn('key', json.dumps(events).lower())
