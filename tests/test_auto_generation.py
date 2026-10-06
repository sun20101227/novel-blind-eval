import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import test_cloud
from novel_blind_eval import config, db, generation_control as control, llm, models, model_transport as transport, schedules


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


class Supply(unittest.TestCase):
    setUpCloud = test_cloud.CloudTest.setUp
    tearDownCloud = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def setUp(self):
        self.setUpCloud(); self.attach()
        self.discovery=patch.object(models,'start_discovery'); self.discovery.start()
        self.group=models.save_group(dict(name='synthetic',api_key='fake-test'))['id']
        with patch.object(transport,'discover',return_value=['synthetic']):models.discover(self.group)
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
            profile=models.bind(c,dict(group_id=self.group,model='synthetic',parameters=dict(stream=False)))
            self.snap=models.select_snapshot(c,profile['id'])
            self.vid=c.execute("INSERT INTO variants(kind,name,status,pre_steps,post_steps,model_snapshot) VALUES('prompt','test','approved','[\"prepare\"]','[\"revise {draft}\"]',?)",(models.encode(self.snap),)).lastrowid
            self.pid=c.execute("INSERT INTO premises(text) VALUES('new story')").lastrowid
        self.length=patch.object(config,'CHAPTER_CHARS',100);self.length.start()
        self.concurrency=patch.object(config,'LLM_CONCURRENCY',1);self.concurrency.start()

    def tearDown(self):
        control.context();self.concurrency.stop();self.length.stop();self.discovery.stop();self.tearDownCloud()

    def wait(self,jid):
        end=time.monotonic()+6
        while time.monotonic()<end:
            with db.connect() as c:job=dict(c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone())
            if job['status']!='running' and jid not in llm._active_jobs:return job
            time.sleep(.01)
        self.fail('job did not finish')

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

    def test_uncertain_result_requires_explicit_retry(self):
        wid=self.window()
        with patch.object(transport,'complete',side_effect=transport.ModelError('未确认',uncertain=True)):
            jid=schedules.run_window(wid)[0];self.wait(jid)
        with patch.object(transport,'complete',side_effect=self.reply) as calls:
            self.assertEqual(schedules.run_window(wid),[]);calls.assert_not_called()
            resumed=control.retry(jid);self.assertEqual(self.wait(resumed)['done'],1)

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


if __name__=='__main__':unittest.main()
