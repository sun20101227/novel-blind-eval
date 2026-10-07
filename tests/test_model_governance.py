"""Cross-subsystem budgets using real durable admission and simulated transport."""
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, generation_control as control, llm, models, model_governance as g, model_transport as transport

EP = dict(base_url='https://synthetic.invalid/v1', model='fixture', key='private-fixture', protocol='openai')
MESSAGES = [dict(role='user', content='private fixture story')]


class GovernanceTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(tmp)/'test.db', LLM_CONCURRENCY=3))
        previous = dict(control.local.__dict__)
        control.local.__dict__.clear()
        self.addCleanup(lambda: (control.local.__dict__.clear(), control.local.__dict__.update(previous)))
        db.init()
        self.wire = self.enterContext(patch.object(transport, 'complete', return_value=transport.Result('confirmed text', 'fixture', {'total_tokens': 20}, 'stop')))

    def scope(self, system='generation', task='one', step='draft', owner='', **kw):
        return control.request_scope(subsystem=system, task_id=task, operation_id=step, owner_id=owner, **kw)

    def call(self, system='generation', task='one', **kw):
        with self.scope(system, task):
            return llm.chat(MESSAGES, ep=EP, max_tokens=100, attempts=kw.pop('attempts', 1), **kw)

    def configure(self, **values):
        with db.write(), db.connect() as c:
            g.configure(c, values)

    def status(self):
        with db.read() as c:
            return g.status(c)

    def test_different_subsystems_compete_for_one_atomic_cap_and_normal_work_runs(self):
        self.configure(daily_calls=2)
        gate = threading.Barrier(4)
        def work(system):
            gate.wait(3)
            try:
                return self.call(system)
            except g.Budget:
                return 'budget'
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(work, ['generation', 'evolution', 'long_context', 'human_ai']))
        self.assertEqual(results.count('confirmed text'), 2)
        self.assertEqual(results.count('budget'), 2)
        self.assertEqual(self.wire.call_count, 2)
        self.assertEqual(self.status()['used']['calls'], 2)
        db.init()
        with self.assertRaises(g.Budget):
            self.call('automation')
        self.configure(daily_calls=3)
        self.assertEqual(self.call('automation'), 'confirmed text')

    def test_shared_tokens_not_subsystem_allowances_and_unknown_usage_is_reserved(self):
        reserved = g.reservation(EP, MESSAGES, 100)
        self.configure(daily_tokens=reserved)
        self.wire.return_value = transport.Result('confirmed text', 'fixture', {}, 'stop')
        self.call('analysis')
        with self.assertRaises(g.Budget):
            self.call('long_context')
        self.assertEqual(self.status()['used']['tokens'], reserved)
        self.assertEqual(self.wire.call_count, 1)

    def test_retry_consumes_same_ledger_and_unknown_never_retries(self):
        self.configure(daily_calls=2)
        self.wire.side_effect = transport.ModelError('temporary', code=429, retryable=True)
        with patch.object(llm.time, 'sleep'), self.assertRaises(g.Budget):
            self.call('evolution', attempts=3)
        self.assertEqual(self.wire.call_count, 2)
        self.assertEqual(self.status()['used']['calls'], 2)
        self.configure(daily_calls=4)
        self.wire.side_effect = transport.ModelError('private error', uncertain=True, retryable=True)
        with self.assertRaises(llm.LLMError):
            self.call('human_ai', attempts=3)
        self.assertEqual(self.wire.call_count, 3)

    def test_restart_reuses_success_and_blocks_unknown_until_explicit_ack(self):
        self.call()
        db.init()
        self.assertEqual(self.call(), 'confirmed text')
        self.assertEqual(self.wire.call_count, 1)
        self.wire.side_effect = transport.ModelError('unknown', uncertain=True)
        with self.assertRaises(llm.LLMError):
            self.call('long_context')
        db.init()
        with self.assertRaises(g.Uncertain):
            self.call('long_context')
        self.assertEqual(self.wire.call_count, 2)
        cid = self.status()['calls'][0]['id']
        with db.write(), db.connect() as c:
            with self.assertRaises(ValueError):
                g.acknowledge(c, cid, 'admin', False)
            g.acknowledge(c, cid, 'admin', True)
        self.wire.side_effect = None
        self.assertEqual(self.call('long_context'), 'confirmed text')
        self.assertEqual(self.status()['used']['calls'], 3)

    def test_identity_and_request_versions_cannot_reuse_other_account_output(self):
        for owner in ('reader-one', 'reader-two'):
            with self.scope('human_ai', owner=owner):
                llm.chat(MESSAGES, ep=EP, max_tokens=100)
        self.assertEqual(self.wire.call_count, 2)
        with self.scope('human_ai', owner='reader-one'), self.assertRaises(g.Budget):
            llm.chat([dict(role='user', content='changed')], ep=EP, max_tokens=100)
        public = json.dumps(self.status())
        for secret in ('private fixture story', 'confirmed text', 'reader-one', 'private-fixture'):
            self.assertNotIn(secret, public)

    def test_nested_memory_scope_keeps_outer_owner_and_revocation(self):
        def check():
            raise control.Paused('outer source revoked')
        with self.scope('long_context', owner='reader', check=check):
            with self.scope('analysis', step='memory') as child:
                self.assertEqual(child['owner_id'], 'reader')
                with self.assertRaises(control.Paused):
                    llm.chat(MESSAGES, ep=EP, max_tokens=100)
            with self.assertRaises(ValueError):
                with self.scope('analysis', step='memory', owner='other'):
                    self.fail('owner scope changed')
        self.wire.assert_not_called()

    def test_daily_rollover_keeps_old_unknown_protection(self):
        self.configure(daily_calls=1)
        self.wire.side_effect = transport.ModelError('unknown', uncertain=True)
        with patch.object(db, 'now', return_value='2026-10-07T23:59:59+00:00'), self.assertRaises(llm.LLMError):
            self.call()
        with patch.object(db, 'now', return_value='2026-10-08T00:00:01+00:00'):
            with self.assertRaises(g.Uncertain):
                self.call()
            self.wire.side_effect = None
            self.assertEqual(self.call('analysis'), 'confirmed text')
            self.assertEqual(self.status()['used']['calls'], 1)

    def test_pause_after_durable_reservation_sends_nothing_and_does_not_block_healthy(self):
        def check():
            if self.status()['calls']:
                raise control.Paused('revoked or holdout')
        with self.scope(check=check), self.assertRaises(control.Paused):
            llm.chat(MESSAGES, ep=EP, max_tokens=100)
        self.wire.assert_not_called()
        self.assertEqual(self.status()['used']['calls'], 0)
        self.assertEqual(self.call('analysis'), 'confirmed text')

    def test_global_pause_blocks_legacy_and_native_but_retains_completed_reply(self):
        self.configure(paused=True)
        for ep in (EP, {k:v for k,v in EP.items() if k != 'protocol'}):
            with self.assertRaises(g.Budget):
                llm.chat(MESSAGES, ep=ep, max_tokens=100)
        self.wire.assert_not_called()
        self.configure(paused=False)
        def reply(*a, **kw):
            self.configure(paused=True)
            return transport.Result('saved despite pause', 'fixture', {}, 'stop')
        self.wire.side_effect = reply
        self.assertEqual(self.call(), 'saved despite pause')
        self.assertEqual(self.status()['calls'][0]['status'], 'succeeded')

    def test_legacy_attempts_use_shared_budget(self):
        self.configure(daily_calls=1)
        self.call('analysis')
        with patch.object(llm, '_legacy_chat') as legacy, self.assertRaises(g.Budget):
            llm.chat(MESSAGES, ep={k:v for k,v in EP.items() if k != 'protocol'}, max_tokens=100)
        legacy.assert_not_called()

    def test_fair_queue_has_background_turn_and_fifo_within_lane(self):
        entered, order = [], []
        def work(name, priority):
            entered.append(name)
            with models.slot(priority=priority):
                order.append(name)
        pool = ThreadPoolExecutor(5)
        self.addCleanup(pool.shutdown)
        with patch.object(config, 'LLM_CONCURRENCY', 1):
            with models.slot():
                jobs = []
                for name, priority in [('b1','background'), ('i1','interactive'), ('i2','interactive'), ('i3','interactive'), ('i4','interactive')]:
                    jobs.append(pool.submit(work, name, priority))
                    deadline = time.monotonic()+2
                    while len(models._waiting) < len(jobs) and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertEqual(len(models._waiting), len(jobs))
            for job in jobs:
                job.result(3)
        self.assertLessEqual(order.index('b1'), 3)
        self.assertEqual([n for n in order if n.startswith('i')], ['i1','i2','i3','i4'])
        self.assertEqual(models._inflight, 0)
        self.assertEqual(len(models._waiting), 0)

    def test_cancel_during_slot_wait_runs_qualification_check_and_healthy_survives(self):
        revoked, queued = threading.Event(), threading.Event()
        def check():
            queued.set()
            if revoked.is_set():
                raise control.Paused('source became holdout')
        def work():
            with self.scope('evolution', check=check):
                return llm.chat(MESSAGES, ep=EP, max_tokens=100)
        pool = ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        with patch.object(config, 'LLM_CONCURRENCY', 1):
            with models.slot():
                future = pool.submit(work)
                self.assertTrue(queued.wait(2))
                revoked.set()
                with self.assertRaises(control.Paused):
                    future.result(2)
            self.wire.assert_not_called()
            self.assertEqual(self.call('analysis'), 'confirmed text')
        self.assertEqual(len(models._waiting), 0)

    def test_live_request_cannot_be_acknowledged_or_duplicate_sent(self):
        entered, release = threading.Event(), threading.Event()
        def reply(*a, **kw):
            entered.set()
            release.wait(3)
            return transport.Result('confirmed text', 'fixture', {}, 'stop')
        self.wire.side_effect = reply
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.call)
            try:
                self.assertTrue(entered.wait(2))
                cid = self.status()['calls'][0]['id']
                with db.write(), db.connect() as c, self.assertRaisesRegex(ValueError, '仍在'):
                    g.acknowledge(c, cid, 'admin', True)
                with self.assertRaises(g.Uncertain):
                    self.call()
            finally:
                release.set()
            self.assertEqual(future.result(3), 'confirmed text')
        self.assertEqual(self.wire.call_count, 1)


class DriveGovernanceTest(unittest.TestCase):
    def setUp(self):
        import test_cloud
        self.fx = test_cloud.CloudTest()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        self.wire = self.enterContext(patch.object(transport, 'complete', return_value=transport.Result('confirmed text', 'fixture', {}, 'stop')))

    def call(self):
        with control.request_scope(subsystem='analysis', task_id='cloud-task', operation_id='summary'):
            return llm.chat(MESSAGES, ep=EP, max_tokens=100, attempts=1)

    def test_failed_reservation_never_sends_and_no_local_business_copy(self):
        self.fx.remote.fail = True
        with self.assertRaises(Exception):
            self.call()
        self.wire.assert_not_called()
        self.fx.assert_no_business_files()

    def test_unconfirmed_reply_save_reconnect_cannot_rebill(self):
        def reply(*a, **kw):
            self.fx.remote.fail = True
            return transport.Result('paid reply', 'fixture', {}, 'stop')
        self.wire.side_effect = reply
        with self.assertRaises(Exception):
            self.call()
        self.fx.remote.fail = False
        self.fx.attach()
        with self.assertRaises(g.Uncertain):
            self.call()
        self.assertEqual(self.wire.call_count, 1)
        self.fx.assert_no_business_files()


class GovernanceHTTPTest(unittest.TestCase):
    def setUp(self):
        import test_auth
        self.fx = test_auth.AccountTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.client = self.fx.client
        self.assertEqual(self.client.login()[0], 200)

    def test_primary_session_csrf_and_private_status(self):
        root = '/api/admin/model-governance'
        self.assertEqual(self.client.call('GET', root)[0], 200)
        self.assertEqual(self.client.call('PUT', root, {'daily_calls': 5}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.client.call('PUT', root, {'daily_calls': 5}, {'X-Admin-Token': config.ADMIN_TOKEN})[0], 403)
        self.assertEqual(self.client.call('PUT', root, {'daily_calls': 5})[0], 200)
        self.assertEqual(self.client.call('PUT', root, {'daily_calls': True})[0], 400)
        from novel_blind_eval import auth
        with db.write(), db.connect() as c:
            auth.create_user(c, 'ordinary', 'ordinary@example.invalid', 'reader-password', verified=True)
        self.assertEqual(self.client.login('ordinary', 'reader-password')[0], 200)
        self.assertEqual(self.client.call('GET', root)[0], 403)
        self.assertEqual(self.client.call('PUT', root, {'paused': False})[0], 403)

    def test_unknown_confirmation_requires_explicit_ack_and_preserves_quota(self):
        scope = dict(subsystem='generation', task_id='unknown', operation_id='draft', owner_id='')
        cid, _ = g.begin(scope, 'fingerprint', 100)
        root = '/api/admin/model-governance/' + cid + '/acknowledge'
        self.assertEqual(self.client.call('POST', root, {})[0], 400)
        self.assertEqual(self.client.call('POST', root, {'acknowledge_uncertain': True})[0], 200)
        with db.read() as c:
            self.assertEqual(g.status(c)['used']['calls'], 1)
            self.assertTrue(c.execute('SELECT acknowledged_by FROM site_model_calls WHERE id=?', (cid,)).fetchone()[0])


if __name__ == '__main__':
    unittest.main()
