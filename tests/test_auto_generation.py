import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import test_cloud
from novel_blind_eval import cloud, config, db, generation_control as control, llm, models, model_transport as transport, runtime, schedules


class Windows(unittest.TestCase):
    def test_cross_midnight_belongs_to_start_weekday_and_fixed_offset(self):
        spec=dict(utc_offset=480,start='22:00',end='02:00',weekdays=[0])
        for stamp,active in [('2026-10-05T13:59:00+00:00',False),('2026-10-05T14:00:00+00:00',True),('2026-10-05T17:59:00+00:00',True),('2026-10-05T18:00:00+00:00',False),('2026-10-06T15:00:00+00:00',False)]:
            now=datetime.fromisoformat(stamp)
            self.assertEqual(bool(schedules.current_window(spec,now)),active)
        next_one=schedules.next_window(spec,datetime.fromisoformat('2026-10-06T15:00:00+00:00'))
        self.assertEqual(next_one['start'],'2026-10-12T14:00:00+00:00')

    def test_global_request_limit_across_many_workers(self):
        lock=threading.Lock(); active=0; peak=0
        def work(_):
            nonlocal active,peak
            with models.slot():
                with lock: active+=1; peak=max(peak,active)
                time.sleep(.01)
                with lock: active-=1
        with patch.object(config,'LLM_CONCURRENCY',3), ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(work,range(30)))
        self.assertEqual(peak,3)

    def test_recovery_defers_while_another_thread_is_admitting_a_job(self):
        entered, release = threading.Event(), threading.Event()
        def admit():
            with llm._jobs_lock:
                entered.set()
                release.wait(3)
        worker = threading.Thread(target=admit)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            started = time.monotonic()
            self.assertIs(control.recover(), False)
            self.assertLess(time.monotonic() - started, 1)
        finally:
            release.set()
            worker.join(3)


class Supply(unittest.TestCase):
    setUpCloud = test_cloud.CloudTest.setUp
    tearDownCloud = test_cloud.CloudTest.tearDown
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def setUp(self):
        self.setUpCloud(); self.addCleanup(control.context); self.attach()
        self.discovery=patch.object(models,'start_discovery'); self.discovery.start(); self.addCleanup(self.discovery.stop)
        self.group=models.save_group(dict(name='synthetic',api_key='fake-test'))['id']
        with patch.object(transport,'discover',return_value=['synthetic']):models.discover(self.group)
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
            profile=models.bind(c,dict(group_id=self.group,model='synthetic',parameters=dict(stream=False)))
            self.snap=models.select_snapshot(c,profile['id'])
            self.vid=c.execute("INSERT INTO variants(kind,name,status,pre_steps,post_steps,model_snapshot) VALUES('prompt','test','approved','[\"prepare\"]','[\"revise {draft}\"]',?)",(models.encode(self.snap),)).lastrowid
            self.pid=c.execute("INSERT INTO premises(text) VALUES('new story')").lastrowid
        self.length=patch.object(config,'CHAPTER_CHARS',100);self.length.start();self.addCleanup(self.length.stop)
        self.concurrency=patch.object(config,'LLM_CONCURRENCY',1);self.concurrency.start();self.addCleanup(self.concurrency.stop)

    def wait(self,jid):
        end=time.monotonic()+6
        while time.monotonic()<end:
            with db.connect() as c:job=dict(c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone())
            # Terminal job state is durable before Drive and pool cleanup. These
            # isolated tests reconnect/tear down only after both reservations end.
            pool=runtime.background().snapshot()
            if (job['status']!='running' and jid not in llm._active_jobs
                    and not self.store.active_tasks and not (pool['active'] or pool['queued'])):
                return job
            time.sleep(.01)
        self.fail(f'job did not drain: status={job["status"]}, cloud_tasks={self.store.active_tasks}, pool={pool}')

    def window(self,cap=100):
        with db.connect() as c:return schedules.run_once(c,dict(variant_ids=[self.vid],call_limit=cap))['run_id']

    def reply(self,*args,**kwargs):
        return transport.Result('故事。'*120,'synthetic',{'total_tokens':4},'stop')

    def test_checkpoint_retry_reuses_finished_step_and_quota_survives_restart(self):
        wid=self.window(4)
        replies=[self.reply(),transport.ModelError('bad parameters'),self.reply(),self.reply()]
        with patch.object(transport,'complete',side_effect=replies) as calls:
            jid=schedules.run_window(wid)[0];self.assertEqual(self.wait(jid)['failed'],1)
            with db.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0],1)
                self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],2)
            self.attach()
            jid=control.retry(jid);self.assertEqual(self.wait(jid)['done'],1)
            self.assertEqual(calls.call_count,4)
            with db.connect() as c:
                self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],4)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE variant_id=?',(self.vid,)).fetchone()[0],1)
                self.assertEqual(llm.generation_plan(c,self.vid,[self.pid])['total'],0)

    def interrupted_after_checkpoint(self, *, before_step_save=False):
        step = control.step
        def interrupt(v, stage, *args):
            step(v, stage, *args)
            raise control.Paused('synthetic restart boundary')
        with patch.object(control, 'step', side_effect=interrupt), patch.object(transport, 'complete', side_effect=self.reply) as calls:
            jid = llm.start_job(self.vid, [self.pid])
            self.wait(jid)
            self.assertEqual(calls.call_count, 1)
        # Reconstruct the durable state at a process exit after the paid reply.
        with db.connect() as c:
            c.execute("UPDATE jobs SET status='running',failed=0 WHERE id=?", (jid,))
            c.execute("UPDATE generation_runs SET status='pending',error='' WHERE last_job_id=?", (jid,))
            if before_step_save:
                c.execute('DELETE FROM generation_steps WHERE run_id IN (SELECT id FROM generation_runs WHERE last_job_id=?)', (jid,))
        # A restarted process has no live memory; normal reconnect rightly
        # refuses to replace a database that still advertises a running job.
        self.store.memory.close()
        self.store.memory = None
        self.attach()
        return jid

    def assert_automatic_resume(self, *, before_step_save=False):
        jid = self.interrupted_after_checkpoint(before_step_save=before_step_save)
        with patch.object(transport, 'complete', side_effect=self.reply) as calls:
            schedules.tick()
            with db.connect() as c:
                old = dict(c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone())
                resumed = c.execute('SELECT MAX(id) FROM jobs').fetchone()[0]
            self.assertEqual(old['status'], 'resumed')
            self.assertNotEqual(resumed, jid)
            self.assertEqual(self.wait(resumed)['done'], 1)
            self.assertEqual(calls.call_count, 2)  # Only draft and revision; preparation was paid.
            schedules.tick()
            self.assertEqual(calls.call_count, 2)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE variant_id=?', (self.vid,)).fetchone()[0], 1)

    def test_scheduler_resumes_interrupted_job_without_manual_retry(self):
        self.assert_automatic_resume()

    def test_scheduler_reuses_paid_result_before_step_checkpoint(self):
        self.assert_automatic_resume(before_step_save=True)

    def test_auto_resume_respects_cancel_unknown_failure_and_changed_inputs(self):
        jid = self.interrupted_after_checkpoint()
        with db.connect() as c:
            rid = c.execute('SELECT id FROM generation_runs WHERE last_job_id=?', (jid,)).fetchone()[0]
        mutations = [
            ("UPDATE jobs SET cancelled=1 WHERE id=?", (jid,)),
            ("UPDATE model_calls SET status='uncertain' WHERE run_id=?", (rid,)),
            ("UPDATE model_calls SET status='failed' WHERE run_id=?", (rid,)),
            ("UPDATE generation_runs SET status='rejected' WHERE id=?", (rid,)),
            ("UPDATE variants SET system_prompt='changed' WHERE id=?", (self.vid,)),
            ("UPDATE variants SET status='pending' WHERE id=?", (self.vid,)),
            ("UPDATE premises SET text='changed' WHERE id=?", (self.pid,)),
            ("UPDATE generation_runs SET snapshot='{}' WHERE id=?", (rid,)),
        ]
        snapshot = self.remote.data
        for sql, params in mutations:
            with self.subTest(sql=sql):
                self.store.restore(snapshot)
                with db.connect() as c:
                    c.execute(sql, params)
                with patch.object(llm, 'start_job') as start:
                    schedules.tick()
                    start.assert_not_called()

    def test_saturated_background_pool_defers_automatic_resume(self):
        jid = self.interrupted_after_checkpoint()
        with patch.object(llm, 'start_job', side_effect=runtime.Busy('synthetic capacity')):
            self.assertEqual(control.resume_interrupted(), [])
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT status FROM jobs WHERE id=?', (jid,)).fetchone()[0], 'interrupted')

    def cleanup_boundary(self, *, failed):
        cloud_entered,cloud_release=threading.Event(),threading.Event()
        pool_entered,pool_release=threading.Event(),threading.Event()
        observed=threading.Event();pool=runtime.background()
        end_task,close,snapshot=self.store.end_task,runtime.Lease.close,pool.snapshot

        def delayed_cloud_release():
            cloud_entered.set()
            cloud_release.wait()  # The test's finally always releases both gates.
            end_task()

        def delayed_pool_release(lease):
            if lease.pool is pool:
                pool_entered.set()
                pool_release.wait()
            close(lease)

        def observe_waiter():
            state=snapshot()
            if threading.current_thread().name.startswith('cleanup-waiter'):
                observed.set()
            return state

        reply=transport.ModelError('synthetic failure') if failed else self.reply
        with patch.object(transport,'complete',side_effect=reply), \
                patch.object(self.store,'end_task',side_effect=delayed_cloud_release), \
                patch.object(runtime.Lease,'close',delayed_pool_release), \
                patch.object(pool,'snapshot',side_effect=observe_waiter), \
                ThreadPoolExecutor(max_workers=1,thread_name_prefix='cleanup-waiter') as waiter:
            jid=llm.start_job(self.vid,[self.pid])
            try:
                self.assertTrue(cloud_entered.wait(3))
                # Reproduce the former predicate while the real Drive guard is busy.
                with db.read() as c:
                    job=dict(c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone())
                self.assertEqual(job['status'],'failed' if failed else 'finished')
                self.assertNotIn(jid,llm._active_jobs)
                self.assertEqual(self.store.active_tasks,1)
                memory, version = self.store.memory, self.remote.version
                with self.assertRaisesRegex(cloud.Unavailable,'后台请求尚未结束|云盘正在完成已有任务'):
                    self.attach()
                self.assertIs(self.store.memory, memory)
                self.assertEqual(self.remote.version, version)
                self.assertTrue(self.store.ready())
                finished=waiter.submit(self.wait,jid)
                self.assertTrue(observed.wait(2))
                self.assertFalse(finished.done())
                observed.clear();cloud_release.set()
                self.assertTrue(pool_entered.wait(3))
                self.assertEqual(self.store.active_tasks,0)
                self.assertTrue(observed.wait(2))
                self.assertEqual(snapshot()['queued'],1)
                self.assertFalse(finished.done())
            finally:
                cloud_release.set();pool_release.set()
            self.assertEqual(finished.result(timeout=3)['status'],job['status'])
        self.assertEqual(snapshot()['active']+snapshot()['queued'],0)
        self.attach()

    def test_finished_waits_for_drive_and_pool_cleanup_before_reconnect(self):
        self.cleanup_boundary(failed=False)

    def test_failed_waits_for_drive_and_pool_cleanup_before_reconnect(self):
        self.cleanup_boundary(failed=True)

    def test_cap_prevents_retry_and_zero_calls_after_target(self):
        wid=self.window(1)
        with patch.object(transport,'complete',side_effect=transport.ModelError('rate limit',retryable=True)),patch.object(llm.time,'sleep'):
            jid=schedules.run_window(wid)[0];self.wait(jid)
        with self.assertRaisesRegex(ValueError,'上限'):control.retry(jid)
        with db.connect() as c:self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],1)
        wid2=self.window(10)
        with patch.object(transport,'complete',side_effect=self.reply) as calls:
            jid=schedules.run_window(wid2)[0];self.assertEqual(self.wait(jid)['done'],1)
            before=calls.call_count;schedules.run_window(wid2);self.assertEqual(calls.call_count,before)

    def test_successful_retry_unblocks_remaining_premises_in_same_window(self):
        for historical in (False, True):
            with self.subTest(historical=historical):
                with db.connect() as c:
                    c.executemany("INSERT INTO premises(text) VALUES(?)", [('next story '+str(historical),), ('another story '+str(historical),)])
                wid=self.window(100)
                with patch.object(transport,'complete',side_effect=transport.ModelError('bad parameters')):
                    jid=schedules.run_window(wid)[0];self.wait(jid)
                with db.connect() as c:
                    self.assertEqual(c.execute('SELECT status FROM generation_runs WHERE last_job_id=?',(jid,)).fetchone()[0],'failed')
                    if historical:c.execute("UPDATE generation_runs SET status='pending' WHERE last_job_id=?",(jid,))
                with patch.object(transport,'complete',side_effect=self.reply):
                    self.assertEqual(self.wait(control.retry(jid))['done'],1)
                    next_jobs=schedules.run_window(wid)
                    self.assertTrue(next_jobs)
                    for next_id in next_jobs:self.wait(next_id)
                with db.connect() as c:
                    self.assertFalse(c.execute("SELECT 1 FROM generation_runs WHERE status='finished' AND blocked_window!=''").fetchone())

    def test_startup_only_clears_finished_blocks_and_preserves_uncertain_calls(self):
        with db.connect() as c:
            for status in ('finished','pending','uncertain'):
                c.execute('INSERT INTO generation_runs(id,variant_id,premise_id,fingerprint,status,blocked_window,error) VALUES(?,?,?,?,?,?,?)',
                          (status,self.vid,self.pid,'synthetic',status,'window','previous error'))
        db.init();db.init()
        with db.connect() as c:
            rows={r['id']:dict(r) for r in c.execute('SELECT * FROM generation_runs')}
        self.assertEqual(rows['finished']['blocked_window'],'');self.assertEqual(rows['finished']['error'],'')
        for status in ('pending','uncertain'):
            self.assertEqual(rows[status]['status'],status);self.assertEqual(rows[status]['blocked_window'],'window')

    def test_uncertain_result_requires_explicit_retry(self):
        wid=self.window()
        with patch.object(transport,'complete',side_effect=transport.ModelError('未确认',uncertain=True)):
            jid=schedules.run_window(wid)[0];self.wait(jid)
        with patch.object(transport,'complete',side_effect=self.reply) as calls:
            self.assertEqual(schedules.run_window(wid),[]);calls.assert_not_called()
            if hasattr(control, 'request_scope'):
                from novel_blind_eval import model_governance as governance, server
                from test_auth import Client
                with db.read() as c:
                    before = [tuple(r) for r in c.execute('SELECT * FROM site_model_calls')]
                    used = governance.totals(c, db.now()[:10])
                    unknown = c.execute("SELECT id FROM site_model_calls WHERE status='uncertain'").fetchone()[0]
                # 2.6.12 起：明确确认重试会一并确认全站账本里属于这个任务的未知结果，任务能继续
                resumed = control.retry(jid)
                self.assertEqual(self.wait(resumed)['done'], 1)
                with db.read() as c:
                    row = c.execute('SELECT status,acknowledged_by FROM site_model_calls WHERE id=?', (unknown,)).fetchone()
                    self.assertEqual(tuple(row), ('acknowledged', 'job-retry'))
                return
                calls.assert_not_called()
                self.attach()
                with db.read() as c:
                    self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM site_model_calls')], before)
                    self.assertEqual(governance.totals(c, db.now()[:10]), used)
                    self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?', (wid,)).fetchone()[0], 1)
                http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
                thread = threading.Thread(target=http.serve_forever, daemon=True)
                thread.start()
                try:
                    client = Client(f'http://127.0.0.1:{http.server_port}')
                    code, data = client.login('admin', config.ADMIN_TOKEN)
                    self.assertEqual(code, 200, data)
                    path = '/api/admin/model-governance/' + unknown + '/acknowledge'
                    self.assertEqual(client.call('POST', path, {})[0], 400)
                    self.assertEqual(client.call('POST', path, {'acknowledge_uncertain': True}, {'X-CSRF-Token': ''})[0], 403)
                    code, data = client.call('POST', path, {'acknowledge_uncertain': True})
                    self.assertEqual(code, 200, data)
                    calls.assert_not_called()
                    with db.read() as c:
                        row = c.execute('SELECT status,acknowledged_by FROM site_model_calls WHERE id=?', (unknown,)).fetchone()
                        self.assertEqual(row['status'], 'acknowledged')
                        self.assertTrue(row['acknowledged_by'])
                        self.assertEqual(governance.totals(c, db.now()[:10]), used)
                finally:
                    http.shutdown(); thread.join(3); http.server_close()
                jid = resumed
            resumed=control.retry(jid);self.assertEqual(self.wait(resumed)['done'],1)
            self.assertEqual(calls.call_count, 3)
            if hasattr(control, 'request_scope'):
                with db.read() as c:
                    self.assertEqual(governance.totals(c, db.now()[:10])['calls'], 4)
                    self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?', (wid,)).fetchone()[0], 4)
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0], 3)
                    self.assertEqual(c.execute('SELECT status FROM site_model_calls WHERE id=?', (unknown,)).fetchone()[0], 'acknowledged')

    def test_boundary_completes_current_checkpoint_then_pauses(self):
        wid=self.window()
        with db.connect() as c:
            spec=json.loads(c.execute('SELECT spec FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0]);spec.update(start='00:00',end='23:59')
            c.execute("INSERT INTO generation_schedules(id,name,enabled,spec) VALUES('schedule','test',1,?)",(models.encode(spec),))
            c.execute("UPDATE schedule_runs SET schedule_id='schedule',manual=0,window_end=? WHERE id=?",(time.time()+100,wid))
        def end_after_request(*args):
            with db.connect() as c:c.execute('UPDATE schedule_runs SET window_end=1 WHERE id=?',(wid,))
            return self.reply()
        with patch.object(transport,'complete',side_effect=end_after_request) as call:
            jid=schedules.run_window(wid)[0];self.wait(jid);self.assertEqual(call.call_count,1)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM generation_steps').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM texts WHERE variant_id=?',(self.vid,)).fetchone()[0],0)

    def test_duplicate_manual_and_automatic_reservations(self):
        entered,release=threading.Event(),threading.Event();wid=self.window()
        def slow(*args):entered.set();release.wait(3);return self.reply()
        with patch.object(transport,'complete',side_effect=slow):
            jid=schedules.run_window(wid)[0]
            try:
                self.assertTrue(entered.wait(1))
                control.recover()
                with db.connect() as c:
                    self.assertEqual(c.execute('SELECT status FROM jobs WHERE id=?', (jid,)).fetchone()[0], 'running')
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM model_calls WHERE job_id=? AND status='uncertain'", (jid,)).fetchone()[0], 0)
                self.assertEqual(schedules.run_window(wid),[])
                with self.assertRaises(llm.JobRunning):llm.start_job(self.vid,[self.pid])
            finally:release.set();self.wait(jid)

    def test_short_and_archived_fail_target_but_evaluated_counts(self):
        with patch.object(transport,'complete',side_effect=self.reply):self.wait(llm.start_job(self.vid,[self.pid]))
        with db.connect() as c:
            tid=c.execute('SELECT id FROM texts WHERE variant_id=?',(self.vid,)).fetchone()[0]
            c.execute("INSERT INTO judgments(participant_id,text_id,human,read) VALUES('fake-reader',?,1,1)",(tid,))
            self.assertEqual(llm.generation_plan(c,self.vid,[self.pid])['total'],0)
            c.execute('UPDATE texts SET short=1 WHERE id=?',(tid,))
            self.assertEqual(llm.generation_plan(c,self.vid,[self.pid])['total'],1)
            c.execute('UPDATE texts SET short=0,archived=1 WHERE id=?',(tid,))
            self.assertEqual(llm.generation_plan(c,self.vid,[self.pid])['total'],1)

    def test_restart_inside_window_and_no_missed_window_catchup(self):
        spec=dict(variant_ids=[self.vid], start='22:00', end='02:00', weekdays=[0], utc_offset=480)
        with db.connect() as c:
            schedules.save(c,dict(spec=spec,enabled=True))
        inside=datetime.fromisoformat('2026-10-05T15:00:00+00:00')
        with patch.object(schedules.time,'time',return_value=inside.timestamp()),patch.object(llm,'start_job',return_value=999) as start:
            schedules.tick(inside);schedules.tick(inside)
            with db.connect() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM schedule_runs').fetchone()[0],1)
            self.assertTrue(start.called)
        outside=datetime.fromisoformat('2026-10-06T12:00:00+00:00')
        with patch.object(schedules.time,'time',return_value=outside.timestamp()),patch.object(llm,'start_job') as start:
            schedules.tick(outside);start.assert_not_called()
            with db.connect() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM schedule_runs').fetchone()[0],1)

    def test_window_counts_each_retry_and_cancel_prevents_new_steps(self):
        wid=self.window(10)
        with patch.object(transport,'complete',side_effect=[transport.ModelError('429',retryable=True),transport.ModelError('503',retryable=True),self.reply(),self.reply(),self.reply()]) as requests,patch.object(llm.time,'sleep'):
            jid=schedules.run_window(wid)[0];self.assertEqual(self.wait(jid)['done'],1)
            self.assertEqual(requests.call_count,5)
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT calls FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],5)
            c.execute("UPDATE schedule_runs SET status='cancelled' WHERE id=?",(wid,))
        with self.assertRaisesRegex(ValueError,'取消'):schedules.run_window(wid)

    def test_update_draining_pauses_new_requests(self):
        from novel_blind_eval import updater
        updater.draining.set()
        try:
            with patch.object(transport,'complete') as request:
                with self.assertRaisesRegex(ValueError,'更新'):llm.start_job(self.vid,[self.pid])
                schedules.tick();request.assert_not_called()
        finally:updater.draining.clear()

    def test_drain_after_step_resumes_in_same_window(self):
        from novel_blind_eval import updater
        wid=self.window()
        def drain_after_reply(*args):
            updater.draining.set()
            return self.reply()
        try:
            with patch.object(transport,'complete',side_effect=drain_after_reply) as calls:
                jid=schedules.run_window(wid)[0];self.wait(jid)
                self.assertEqual(calls.call_count,1)
        finally:updater.draining.clear()
        with patch.object(transport,'complete',side_effect=self.reply) as calls:
            jid=schedules.run_window(wid)[0]
            self.assertEqual(self.wait(jid)['done'],1)
            self.assertEqual(calls.call_count,2)

    def test_fast_job_cannot_mark_partial_window_satisfied(self):
        with db.connect() as c:c.execute("INSERT INTO premises(text) VALUES('another story')")
        wid=self.window();start=llm.start_job
        def finish_before_return(*args,**kwargs):
            jid=start(*args,**kwargs);self.wait(jid);return jid
        with patch.object(transport,'complete',side_effect=self.reply),patch.object(llm,'start_job',side_effect=finish_before_return):
            schedules.run_window(wid)
            with db.connect() as c:self.assertEqual(c.execute('SELECT status FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],'waiting')
            schedules.run_window(wid)
            with db.connect() as c:self.assertEqual(c.execute('SELECT status FROM schedule_runs WHERE id=?',(wid,)).fetchone()[0],'satisfied')

    def test_invalid_stage_is_not_replayed_and_identical_review_steps_are_separate(self):
        with db.connect() as c:c.execute("UPDATE variants SET workflow='reviewed',pre_steps='[]',post_steps='[]' WHERE id=?",(self.vid,))
        def reply(text):return transport.Result(text,'synthetic',None,'stop')
        with patch.object(config,'EXCERPT_CHARS',100):
            with patch.object(transport,'complete',return_value=reply('not JSON')):
                jid=llm.start_job(self.vid,[self.pid]);self.assertEqual(self.wait(jid)['failed'],1)
            with db.connect() as c:self.assertEqual(c.execute('SELECT status FROM model_calls').fetchone()[0],'rejected')
            answers=['{"scenes":["out","home"]}','她沿着街道慢慢走。'*40,'她终于慢慢走回家。'*40,'{"passed":true,"issues":[]}','{"passed":true,"issues":[]}']
            with patch.object(transport,'complete',side_effect=[reply(x) for x in answers]) as calls:
                self.assertEqual(self.wait(control.retry(jid))['done'],1)
                self.assertEqual(calls.call_count,5)


if __name__=='__main__':unittest.main()
