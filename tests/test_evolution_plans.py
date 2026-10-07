import json
import re
import unittest
import importlib.util
from contextlib import contextmanager
from unittest.mock import patch

import test_continuous_evolution as fixture
from account_fixture import reader_session
from novel_blind_eval import db, evolution, evolution_plans as plans, evolution_reader as reader
from novel_blind_eval import evolution_runtime as evaluation, evolution_worker as worker, llm, models
from novel_blind_eval import long_context_tasks as tasks, long_context_review as review, long_context_supply as supply
from novel_blind_eval import generation_control as control, runtime


@unittest.skipUnless(callable(getattr(supply, 'evolution_adapter', None)),
                     'requires arena production evolution_adapter integration; no test callback injection')
class HumanEvolution(unittest.TestCase):
    feedback = fixture.ContinuousEvolution.feedback

    def setUp(self):
        fixture.ContinuousEvolution.setUp(self)
        with db.connect() as c:
            worker.configure(c,self.user,{'enabled':False})
            pid=c.execute("INSERT INTO premises(text,source,genre) VALUES('READER_HOLDOUT_SECRET','reader-unseen-book','fiction')").lastrowid
            ds=evolution.create_holdout(c,self.user,{'premise_ids':[pid]})
            self.reader_did=ds['dataset']['id']
            evolution.approve_dataset(c,self.user,self.reader_did)
        self.proposals=0
        self.prompts=[]

    def waiting_slot(self, before_acquire):
        """Simulate a wait, then delegate acquisition and all guards to the real slot."""
        real_slot = models.slot
        @contextmanager
        def slot(*, priority='background', check=None):
            self.assertEqual(priority, 'background')
            if hasattr(control, 'request_scope'):
                self.assertTrue(callable(check), 'governed llm.chat must supply its pause check')
            control.guard(confirmed=True)
            if check is not None:
                check()
            before_acquire()
            if hasattr(control, 'request_scope'):
                with real_slot(priority=priority, check=check):
                    yield
            else:
                with real_slot():
                    yield
        return slot

    def pause_plan(self, pid):
        with db.connect() as c:
            plans.save(c, self.user, {'enabled': False}, pid)

    def wire_reply(self, messages, *args, **kwargs):
        return self.reply(messages)

    def create(self,key='first',**spec):
        with db.connect() as c:
            return plans.save(c,self.user,dict(request_key=key,name=key,enabled=True,spec={**dict(base_variant_id=self.base,
                holdout_dataset_id=self.hid,reader_dataset_id=self.reader_did,output_tokens=100,interval_seconds=1),**spec}))

    def get(self,pid):
        with db.read() as c:return plans.get(c,pid)

    def reply(self,messages,**kwargs):
        self.prompts.append(messages)
        if '提出可复用小说写作策略' in messages[0]['content']:
            encoded=json.dumps(messages,ensure_ascii=False)
            self.assertNotIn('HOLDOUT_SECRET',encoded)
            self.assertNotIn('READER_HOLDOUT_SECRET',encoded)
            self.proposals+=1
            return json.dumps(dict(name='候选'+str(self.proposals),system_prompt='CANDIDATE'+str(self.proposals),workflow='classic'))
        if '对两篇匿名小说' in messages[0]['content']:
            pair=json.loads(messages[1]['content'])
            def value(text):
                m=re.search(r'LEVEL(\d+)',text)
                return 1+int(m[1]) if m else 1
            return json.dumps({side:{d:min(5,value(pair[side])) for d in evaluation.DIMENSIONS} for side in ('A','B')})
        m=re.findall(r'CANDIDATE(\d+)',json.dumps(messages))
        level=max(map(int,m)) if m else 0
        return ('LEVEL'+str(level)+'，人物循着线索作出决定，推动故事继续发展。')*5

    def pump(self,pid,status,limit=30):
        for _ in range(limit):
            state=self.get(pid)
            if state['status']==status:return state
            if state['status'] in ('needs_review','circuit_open'):
                self.fail(str(state))
            with db.connect() as c:c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?',(pid,))
            plans.tick(); tasks.tick()
        self.fail(str(self.get(pid)))

    def rate(self,comparison_id,turns=2,positive=True,readers=3):
        for _ in range(readers):
            _,_,pid=reader_session()
            for _ in range(turns):
                with db.connect() as c:
                    pair=review.next_pair(c,pid)
                    self.assertNotIn('candidate',json.dumps(pair))
                    issue=c.execute('SELECT * FROM long_context_review_issues WHERE id=?',(pair['id'],)).fetchone()
                    self.assertEqual(issue['comparison_id'],comparison_id)
                    link=c.execute('SELECT * FROM evolution_reader_links WHERE comparison_id=?',(comparison_id,)).fetchone()
                    ballot={'id':pair['id']}
                    for side in ('a','b'):
                        candidate=issue['run_'+side]==link['candidate_run']
                        score=5 if candidate==positive else 1
                        ballot[side]={d:score for d in ('causality','motivation','foreshadowing','timeline')}
                    review.vote(c,pid,ballot)

    def test_two_round_complete_loop_uses_new_votes_and_research_incumbent_only(self):
        plan=self.create(max_cycles=2)
        with patch.object(llm,'chat',side_effect=self.reply) as model:
            first=self.pump(plan['id'],'awaiting_readers')
            # Reader generation runs independently of the plan's read-only poll.
            for _ in range(5):tasks.tick()
            cycle1=first['cycles'][0]
            with db.connect() as c:
                with self.assertRaisesRegex(ValueError,'真人'):
                    evolution.approve(c,self.user,cycle1['candidate_id'])
            before=model.call_count
            for _ in range(4):
                with db.connect() as c:c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?',(plan['id'],))
                plans.tick(); tasks.tick()
            self.assertEqual(model.call_count,before)
            self.rate(cycle1['reviews'][0]['comparison_id'])
            with db.connect() as c:c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?',(plan['id'],))
            plans.tick()
            selected=self.get(plan['id'])
            self.assertEqual(selected['cycles'][0]['status'],'selected',selected)
            self.assertEqual(selected['incumbent']['system_prompt'],'CANDIDATE1')
            second=self.pump(plan['id'],'awaiting_readers')
            for _ in range(5):tasks.tick()
            cycle2=second['cycles'][1]
            self.assertNotEqual(cycle1['candidate_id'],cycle2['candidate_id'])
            self.assertNotEqual(cycle1['reviews'][0]['comparison_id'],cycle2['reviews'][0]['comparison_id'])
            with db.read() as c:
                _,snapshot=evaluation.load(c,cycle2['evaluation_run_id'])
                self.assertEqual(snapshot['baseline']['system_prompt'],'CANDIDATE1')
                self.assertEqual(reader.assess(c,plans.cycle(c,cycle2['id']))['groups'][0]['independent_readers'],0)
            self.rate(cycle2['reviews'][0]['comparison_id'])
            with db.connect() as c:c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?',(plan['id'],))
            plans.tick()
            done=self.pump(plan['id'],'completed')
        self.assertEqual(done['incumbent']['system_prompt'],'CANDIDATE2')
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT system_prompt FROM variants WHERE id=?',(self.base,)).fetchone()[0],'BASELINE')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evolution_releases').fetchone()[0],0)
            evolution.approve(c,self.user,cycle2['candidate_id'])
            release=evolution.publish(c,self.user,cycle2['candidate_id'])
            self.assertTrue(release['release']['variant_id'])

    def test_multiple_plans_idempotency_and_shared_budget(self):
        a=self.create('a'); b=self.create('b')
        self.assertEqual(self.create('a')['id'],a['id'])
        with self.assertRaises(RuntimeError):self.create('a',max_cycles=2)
        with db.connect() as c:plans.limits(c,{'daily_calls':1})
        with patch.object(llm,'chat',side_effect=self.reply) as model:
            plans.tick(); plans.tick()
        self.assertEqual(model.call_count,1)
        self.assertEqual(len(self.get(a['id'])['cycles']),1)
        self.assertEqual(len(self.get(b['id'])['cycles']),1)
        self.assertIn('budget_wait',[self.get(x['id'])['status'] for x in (a,b)])

    def test_dsl_and_duplicate_holdout_rejected(self):
        from novel_blind_eval import evolution_strategy as dsl
        for value in (dict(system_prompt='x',workflow='reviewed'),dict(system_prompt='x',pre_steps=['reason']),dict(system_prompt='x',code='print(1)'),dict(system_prompt='x',model='other')):
            with self.assertRaises(ValueError):dsl.validate(value)
        with self.assertRaises(ValueError):self.create(reader_dataset_id=self.hid)

    def due(self, pid):
        with db.connect() as c:
            c.execute('UPDATE evolution_plans SET next_due=0 WHERE id=?', (pid,))

    def test_model_pause_automatically_resumes_and_preserves_proposal_and_ledger(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=self.reply):
            plans.tick()
        with patch.object(llm, 'chat', side_effect=control.Paused('temporary pause')):
            plans.tick()
        self.assertEqual(self.get(plan['id'])['status'], 'waiting')
        before = self.get(plan['id'])['usage']
        self.assertEqual(before['calls'], 2)
        db.init(); db.init()
        self.due(plan['id'])
        with patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick()
        self.assertEqual(model.call_count, 3)
        self.assertEqual(self.proposals, 1)
        self.assertEqual(self.get(plan['id'])['usage']['calls'], 5)
        self.assertGreater(self.get(plan['id'])['usage']['reserved_tokens'], before['reserved_tokens'])

    def test_unknown_proposal_requires_confirmation_and_keeps_consumed_budget(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=TimeoutError('unknown response')) as model:
            plans.tick(); self.due(plan['id']); plans.tick()
        self.assertEqual(model.call_count, 1)
        self.assertEqual(self.get(plan['id'])['status'], 'needs_review')
        with db.connect() as c:
            with self.assertRaisesRegex(ValueError, '未确认'):
                plans.handle(c, 'POST', ['plans', plan['id'], 'retry'], self.user, {})
            plans.handle(c, 'POST', ['plans', plan['id'], 'retry'], self.user, {'confirm_retry': True})
        with patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick()
        self.assertEqual(model.call_count, 1)
        self.assertEqual(self.get(plan['id'])['usage']['calls'], 2)
        with db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM model_calls WHERE status='acknowledged'").fetchone()[0], 1)

    def test_daily_budget_waits_until_utc_rollover_without_repeating_proposal(self):
        plan = self.create(daily_calls=1)
        with patch.object(db, 'now', return_value='2030-01-01T12:00:00Z'), patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick(); plans.tick(); self.due(plan['id']); plans.tick()
        self.assertEqual(model.call_count, 1)
        self.assertEqual(self.get(plan['id'])['status'], 'budget_wait')
        self.due(plan['id'])
        with patch.object(db, 'now', return_value='2030-01-02T00:00:01Z'), patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick()
        self.assertEqual(model.call_count, 1)
        self.assertEqual(self.proposals, 1)
        self.assertEqual(self.get(plan['id'])['usage']['calls'], 2)

    def test_pause_during_model_slot_wait_sends_nothing_then_resumes(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=self.reply):
            plans.tick()
        slot = self.waiting_slot(lambda: self.pause_plan(plan['id']))
        with patch.object(models, 'slot', slot), patch.object(llm, '_legacy_chat') as transport:
            plans.tick()
        transport.assert_not_called()
        self.assertIsNone(getattr(control.local, 'evolution_request', None))
        self.assertEqual(self.get(plan['id'])['status'], 'paused')
        with db.read() as c:
            run_id = self.get(plan['id'])['cycles'][0]['evaluation_run_id']
            _, checkpoint = evaluation.load(c, run_id)
            self.assertEqual(checkpoint['failure'], 'paused')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM model_calls WHERE status IN ('sending','uncertain')").fetchone()[0], 0)
        with db.connect() as c:
            plans.save(c, self.user, {'enabled': True}, plan['id'])
        with patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick()
        self.assertEqual(model.call_count, 3)
        self.assertEqual(self.proposals, 1)

    def test_known_transient_failures_back_off_and_open_circuit(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=runtime.Busy('capacity')) as model:
            plans.tick()
            self.assertEqual(self.get(plan['id'])['status'], 'retry_wait')
            plans.tick()
            self.assertEqual(model.call_count, 1)
            self.due(plan['id']); plans.tick()
            self.due(plan['id']); plans.tick()
            self.due(plan['id']); plans.tick()
        self.assertEqual(model.call_count, 3)
        self.assertEqual(self.get(plan['id'])['status'], 'circuit_open')

    def test_missing_arena_guards_prevents_any_paid_work(self):
        plan = self.create()
        with patch.object(supply, 'evolution_adapter', None), patch.object(llm, 'chat') as model:
            plans.tick()
        model.assert_not_called()
        self.assertEqual(self.get(plan['id'])['status'], 'waiting_dependency')
        self.assertEqual(self.get(plan['id'])['cycles'], [])

    def test_independent_plan_daily_limits_do_not_replace_the_shared_limit(self):
        a = self.create('daily-a', daily_calls=1)
        b = self.create('daily-b', daily_calls=1)
        with patch.object(llm, 'chat', side_effect=self.reply) as model:
            plans.tick(); plans.tick(); plans.tick(); plans.tick()
        self.assertEqual(model.call_count, 2)
        for plan in (a, b):
            self.assertEqual(self.get(plan['id'])['usage']['calls'], 1)
            self.assertEqual(self.get(plan['id'])['status'], 'budget_wait')

    def test_arena_slot_rechecks_plan_pause_before_transport(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=self.reply):
            plans.tick(); plans.tick()
        state = self.get(plan['id'])
        self.assertEqual(state['status'], 'generating_reviews')
        slot = self.waiting_slot(lambda: self.pause_plan(plan['id']))
        with patch.object(models, 'slot', slot), patch.object(llm, '_legacy_chat') as transport:
            tasks.tick()
        transport.assert_not_called()
        with db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM long_context_calls').fetchone()[0], 'not_sent')
            self.assertEqual(plans.usage(c, plan_id=plan['id'])['calls'], 5)

    def test_production_budget_hook_rejects_then_healthy_plan_reaches_transport(self):
        plan = self.create()
        with patch.object(llm, '_legacy_chat', side_effect=self.wire_reply) as transport:
            plans.tick(); plans.tick()
            self.assertEqual(transport.call_count, 4)
            self.assertEqual(self.get(plan['id'])['status'], 'generating_reviews')
            with db.connect() as c:
                plans.limits(c, {'daily_calls': 4})
            tasks.tick()
            self.assertEqual(transport.call_count, 4, 'plan budget must reject before arena sends')
            with db.read() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0], 0)
                if importlib.util.find_spec('novel_blind_eval.model_governance'):
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM site_model_calls').fetchone()[0], 4)
            with db.connect() as c:
                plans.limits(c, {'daily_calls': 100})
                plans.save(c, self.user, {'enabled': False}, plan['id'])
            healthy = self.create('healthy-control')
            plans.tick(); plans.tick()
            tasks.tick()
            self.assertEqual(transport.call_count, 9)
            with db.read() as c:
                self.assertEqual(plans.usage(c, plan_id=healthy['id'])['calls'], 5)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM long_context_calls WHERE status='succeeded'").fetchone()[0], 1)
                if importlib.util.find_spec('novel_blind_eval.model_governance'):
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status='succeeded'").fetchone()[0], 9)

    def test_real_transport_timeout_remains_unknown_without_auto_replay(self):
        plan = self.create()
        with patch.object(llm, '_legacy_chat', side_effect=TimeoutError('synthetic unknown response')) as transport:
            plans.tick(); self.due(plan['id']); plans.tick()
        self.assertEqual(transport.call_count, 1)
        state = self.get(plan['id'])
        self.assertEqual(state['status'], 'needs_review')
        with db.read() as c:
            _, checkpoint = evaluation.load(c, state['cycles'][0]['evaluation_run_id'])
            self.assertEqual(checkpoint['failure'], 'uncertain')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM model_calls WHERE status='uncertain'").fetchone()[0], 1)
            if importlib.util.find_spec('novel_blind_eval.model_governance'):
                self.assertEqual(c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status='uncertain'").fetchone()[0], 1)

    def test_review_guards_are_read_only_and_aggregate_existing_ledgers_once(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=self.reply):
            state = self.pump(plan['id'], 'awaiting_readers')
        cycle = state['cycles'][0]
        link = cycle['reviews'][0]
        with db.write(), db.connect() as c:
            before = c.total_changes
            checked = reader.check_request(c, link['review_id'])
            self.assertEqual(checked['id'], cycle['id'])
            reader.reserve_check(c, link['review_id'], 100)
            self.assertEqual(c.total_changes, before)
            used = plans.usage(c, cycle_id=cycle['id'])
            model_calls = c.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0]
            arena_calls = c.execute('SELECT COUNT(*) FROM long_context_calls').fetchone()[0]
            self.assertEqual(used['calls'], model_calls + arena_calls)
            for tokens in (-1, True, 1.5):
                with self.assertRaises(ValueError):
                    reader.reserve_check(c, link['review_id'], tokens)
            plans.limits(c, {'daily_calls': used['calls']})
            with self.assertRaises(evaluation.Budget) as error:
                reader.reserve_check(c, link['review_id'], 100)
            self.assertTrue(error.exception.daily)
            plans.save(c, self.user, {'enabled': False}, plan['id'])
            with self.assertRaises(control.Paused):
                reader.check_request(c, link['review_id'])
            self.assertEqual(reader.check_request(c, link['review_id'], sending=False)['id'], cycle['id'])
            c.execute("UPDATE evolution_candidates SET status='rolled_back' WHERE id=?", (cycle['candidate_id'],))
            with self.assertRaises(evolution.Revoked):
                reader.check_request(c, link['review_id'], sending=False)

    def test_orphan_evolution_review_fails_closed_but_unrelated_review_is_noop(self):
        plan = self.create()
        with patch.object(llm, 'chat', side_effect=self.reply):
            state = self.pump(plan['id'], 'awaiting_readers')
        review_id = state['cycles'][0]['reviews'][0]['review_id']
        with db.connect() as c:
            c.execute('DELETE FROM evolution_reader_links WHERE review_id=?', (review_id,))
            with self.assertRaises(control.Paused):
                reader.check_request(c, review_id)
            c.execute("UPDATE long_context_reviews SET request_key='ordinary-review' WHERE id=?", (review_id,))
            self.assertIsNone(reader.check_request(c, review_id))
            self.assertIsNone(reader.reserve_check(c, review_id, 100))
