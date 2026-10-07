"""Synthetic Drive recovery, no production network, credentials or business files."""
import io
import json
import threading
import unittest
import urllib.error
from unittest.mock import patch

import test_cloud as fixture
from novel_blind_eval import cloud, db, drive, generation_control as control, llm, storage_recovery
from novel_blind_eval import model_governance as governance, model_transport as transport
from test_model_governance import EP, MESSAGES


def response(data=b'{}'):
    result = io.BytesIO(data)
    result.headers = {}
    return result


class DriveRetryTest(unittest.TestCase):
    def test_safe_read_obeys_retry_after_and_write_is_never_replayed(self):
        limited = urllib.error.HTTPError('https://example.invalid', 429, 'private',
                                        {'Retry-After': '1'}, io.BytesIO(b'{}'))
        cancel = threading.Event()
        with patch.object(drive.urllib.request, 'urlopen', side_effect=[limited, response(b'ok')]) as wire, \
                patch.object(cancel, 'wait', return_value=False) as wait:
            self.assertEqual(drive.request('https://example.invalid', attempts=3, cancel=cancel)[0], b'ok')
            wait.assert_called_once_with(1)
            self.assertEqual(wire.call_count, 2)
        for method in ('POST', 'PUT', 'PATCH'):
            with self.subTest(method=method), patch.object(drive.urllib.request, 'urlopen', side_effect=TimeoutError()) as wire:
                with self.assertRaises(drive.DriveError) as caught:
                    drive.request('https://example.invalid', method=method, data=b'x', attempts=3)
                self.assertTrue(caught.exception.uncertain)
                self.assertTrue(caught.exception.retryable)
                wire.assert_called_once()

    def test_long_wait_is_deferred_and_cancel_prevents_the_next_attempt(self):
        error = urllib.error.HTTPError('https://example.invalid', 503, 'private',
                                      {'Retry-After': '40'}, io.BytesIO(b'{}'))
        cancel = threading.Event()
        with patch.object(drive.urllib.request, 'urlopen', side_effect=error) as wire, patch.object(cancel, 'wait') as wait:
            with self.assertRaises(drive.DriveError) as caught:
                drive.request('https://example.invalid', attempts=3, cancel=cancel)
            self.assertEqual(caught.exception.retry_after, 40)
            wire.assert_called_once(); wait.assert_not_called()
        with patch.object(drive.urllib.request, 'urlopen', side_effect=TimeoutError()) as wire, \
                patch.object(cancel, 'wait', return_value=True):
            with self.assertRaises(drive.Cancelled):
                drive.request('https://example.invalid', attempts=3, cancel=cancel)
            wire.assert_called_once()

    def test_daily_quota_and_revoked_authorization_are_not_transient(self):
        for status, body, category in ((403, b'{"error":{"errors":[{"reason":"dailyLimitExceeded"}]}}', 'quota'),
                                      (400, b'{"error":"invalid_grant"}', 'authorization'),
                                      (403, b'{"error":{"errors":[{"reason":"accessNotConfigured"}]}}', 'configuration')):
            error = drive.http_error(status, body)
            self.assertEqual(error.category, category)
            self.assertFalse(error.retryable)

    def test_retry_after_date_and_concurrent_rejections_share_one_refresh(self):
        with patch.object(drive.time, 'time', return_value=1000):
            self.assertEqual(drive.retry_after({'Retry-After': 'Thu, 01 Jan 1970 00:17:00 GMT'}), 20)
            self.assertIsNone(drive.retry_after({'Retry-After': 'private invalid header'}))
        client = drive.Client(dict(google_client_id='id', google_client_secret='synthetic', google_refresh_token='synthetic'))
        client.access, client.expires = 'old', float('inf')
        barrier = threading.Barrier(2)
        results, errors = [], []
        def request(*args, **kwargs):
            if kwargs['headers']['Authorization'] == 'Bearer old':
                barrier.wait(3)
                raise drive.http_error(401, b'{}')
            return b'ok', {}
        def call():
            try:
                results.append(client.call('/files')[0])
            except Exception as exc:
                errors.append(exc)
        with patch.object(drive, 'request', side_effect=request), patch.object(drive, 'token_exchange', return_value={'access_token': 'new'}) as refresh:
            workers = [threading.Thread(target=call) for _ in range(2)]
            for worker in workers: worker.start()
            for worker in workers: worker.join(4)
            self.assertFalse(any(worker.is_alive() for worker in workers))
            self.assertEqual(errors, [])
            self.assertEqual(results, [b'ok', b'ok'])
            refresh.assert_called_once()

    def test_access_rejection_refreshes_once_but_revocation_does_not_loop(self):
        client = drive.Client(dict(google_client_id='id', google_client_secret='synthetic', google_refresh_token='synthetic'))
        client.access, client.expires = 'old', float('inf')
        denied = drive.http_error(401, b'{}')
        with patch.object(drive, 'request', side_effect=[denied, (b'ok', {})]) as wire, \
                patch.object(drive, 'token_exchange', return_value={'access_token': 'new'}) as refresh:
            self.assertEqual(client.call('/files')[0], b'ok')
            refresh.assert_called_once()
            self.assertEqual(wire.call_args_list[0].kwargs['headers']['Authorization'], 'Bearer old')
            self.assertEqual(wire.call_args_list[1].kwargs['headers']['Authorization'], 'Bearer new')
        with patch.object(drive, 'request', side_effect=denied) as wire, \
                patch.object(drive, 'token_exchange', side_effect=drive.http_error(400, b'{"error":"invalid_grant"}')) as refresh:
            with self.assertRaises(drive.DriveError) as caught:
                client.call('/files')
            self.assertEqual(caught.exception.category, 'authorization')
            wire.assert_called_once(); refresh.assert_called_once()


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.CloudTest()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        self.store, self.remote = self.fx.store, self.fx.remote
        self.recovery = self.store.recovery
        self.now = 1000
        self.recovery.clock = lambda: self.now
        self.recovery.client_factory = lambda cancel: fixture.FakeDrive(self.remote)
        control.context()

    def outage(self, *, applied=False):
        save = self.store.client.save_primary
        def lost(data):
            if applied:
                save(data)
            raise drive.DriveError('private provider payload', category='network', retryable=True, uncertain=True)
        with patch.object(self.store.client, 'save_primary', side_effect=lost) as wire:
            with self.assertRaises(cloud.Unavailable):
                with db.connect() as c:
                    db.set_meta(c, 'new-business-marker', 'confirmed only if applied')
            wire.assert_called_once()
        self.assertFalse(self.store.ready())

    def due(self):
        self.now = self.recovery.snapshot()['next_retry_at']
        self.assertIsNotNone(self.now)
        return self.recovery.tick()

    def test_write_not_applied_is_not_replayed_after_read_reconciliation(self):
        self.outage()
        self.assertTrue(self.due())
        self.assertEqual(self.recovery.snapshot()['reconciliation'], 'not_applied')
        with db.read() as c:
            self.assertIsNone(db.get_meta(c, 'new-business-marker'))
        self.fx.assert_no_business_files()

    def test_lost_write_reply_loads_confirmed_remote_result(self):
        self.outage(applied=True)
        self.assertTrue(self.due())
        self.assertEqual(self.recovery.snapshot()['reconciliation'], 'confirmed')
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'new-business-marker'), 'confirmed only if applied')
        self.fx.assert_no_business_files()

    def test_different_remote_version_requires_manual_review_and_is_not_overwritten(self):
        self.outage()
        changed = self.store.database(self.remote.data)
        changed.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('another-writer','newer version')")
        changed.commit(); self.remote.data = changed.serialize(); changed.close()
        self.remote.version += 1
        newer, version = self.remote.data, self.remote.version
        self.assertFalse(self.due())
        self.assertEqual(self.recovery.snapshot()['category'], 'conflict')
        self.assertEqual(self.recovery.snapshot()['state'], 'needs_action')
        self.assertEqual((self.remote.data, self.remote.version), (newer, version))
        self.assertFalse(self.store.ready())
        self.store.attach(fixture.FakeDrive(self.remote))
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'another-writer'), 'newer version')

    def test_probe_is_single_flight_status_is_fast_and_cancel_blocks_installation(self):
        self.outage()
        entered, release = threading.Event(), threading.Event()
        client = fixture.FakeDrive(self.remote)
        original = client.open
        def slow():
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return original()
        client.open = slow
        factory = unittest.mock.Mock(return_value=client)
        self.recovery.client_factory = factory
        self.now = self.recovery.snapshot()['next_retry_at']
        worker = threading.Thread(target=self.recovery.tick)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.store.status()['recovery']['state'], 'probing')
            self.assertFalse(self.recovery.tick())
            with self.assertRaises(cloud.Unavailable):
                self.store.attach(fixture.FakeDrive(self.remote))
            self.recovery.cancel()
        finally:
            release.set(); worker.join(3)
        self.assertFalse(worker.is_alive())
        factory.assert_called_once()
        self.assertFalse(self.store.ready())
        self.assertEqual(self.recovery.snapshot()['state'], 'paused')
        self.assertIsNone(self.recovery.snapshot()['next_retry_at'])

    def test_busy_writer_is_not_offline_and_consumes_no_probe_attempt(self):
        entered, release = threading.Event(), threading.Event()
        def writer():
            with self.store.lock:
                entered.set(); release.wait(3)
        worker = threading.Thread(target=writer); worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.recovery.notify(drive.DriveError('temporary', retryable=True, category='network'))
            self.assertFalse(self.due())
            self.assertTrue(self.store.ready())
            self.assertEqual(self.recovery.snapshot()['attempts'], 0)
            self.assertTrue(self.recovery.snapshot()['busy'])
        finally:
            release.set(); worker.join(2)

    def test_retry_after_and_finite_attempts_then_manual_restart(self):
        self.outage()
        error = drive.http_error(503, b'{}', {'Retry-After': '40'})
        self.recovery.notify(error)
        self.assertEqual(self.recovery.snapshot()['next_retry_at'], self.now + 40)
        self.recovery.maximum = 3
        client = fixture.FakeDrive(self.remote)
        client.open = unittest.mock.Mock(side_effect=error)
        self.recovery.client_factory = lambda cancel: client
        for attempt in range(1, 4):
            self.assertFalse(self.due())
            self.assertEqual(self.recovery.snapshot()['attempts'], attempt)
        self.assertEqual(self.recovery.snapshot()['state'], 'exhausted')
        self.assertFalse(self.recovery.tick())
        self.assertNotIn('private', json.dumps(self.recovery.snapshot()))
        self.store.attach(fixture.FakeDrive(self.remote))
        self.assertTrue(self.store.ready())

    def test_revoked_credentials_stop_automatic_retry(self):
        self.outage()
        self.recovery.notify(drive.http_error(400, b'{"error":"invalid_grant"}'))
        self.assertEqual(self.recovery.snapshot()['state'], 'needs_authorization')
        self.assertIsNone(self.recovery.snapshot()['next_retry_at'])
        self.assertFalse(self.recovery.tick())

    def test_server_worker_is_single_and_keeps_cancelled_jobs_cancelled(self):
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status,cancelled) VALUES('cancelled',1)")
        self.outage()
        self.now = self.recovery.snapshot()['next_retry_at']
        finished = threading.Event()
        original = self.recovery.succeeded
        def succeeded():
            original()
            finished.set()
        with patch.object(self.recovery, 'succeeded', side_effect=succeeded):
            storage_recovery.start()
            worker = storage_recovery._thread
            try:
                storage_recovery.start()
                self.assertIs(storage_recovery._thread, worker)
                self.assertTrue(finished.wait(5))
                with db.read() as c:
                    self.assertEqual(tuple(c.execute('SELECT status,cancelled FROM jobs').fetchone()), ('cancelled', 1))
            finally:
                storage_recovery.stop()
            self.assertFalse(worker.is_alive())

    def model_result_failure(self, applied):
        original = self.store.client.save_primary
        failed = False
        def save(data):
            nonlocal failed
            candidate = self.store.database(data)
            ready = candidate.execute("SELECT 1 FROM site_model_calls WHERE status='succeeded'").fetchone()
            candidate.close()
            if ready and not failed:
                failed = True
                if applied:
                    original(data)
                raise drive.DriveError('reply lost', category='network', retryable=True, uncertain=True)
            return original(data)
        def call():
            with control.request_scope(subsystem='analysis', task_id='durable-step', operation_id='one'):
                return llm.chat(MESSAGES, ep=EP, max_tokens=100)
        with patch.object(transport, 'complete', return_value=transport.Result('confirmed response', 'synthetic', {}, 'stop')) as wire:
            with patch.object(self.store.client, 'save_primary', side_effect=save), self.assertRaises(cloud.Unavailable):
                call()
            self.assertTrue(self.due())
            if applied:
                self.assertEqual(call(), 'confirmed response')
            else:
                with self.assertRaises(governance.Uncertain):
                    call()
            wire.assert_called_once()
        self.fx.assert_no_business_files()

    def test_automatic_reconciliation_reuses_applied_model_result_without_new_charge(self):
        self.model_result_failure(True)

    def test_automatic_reconciliation_keeps_unknown_model_result_blocked(self):
        self.model_result_failure(False)


class RecoveryHttpTest(unittest.TestCase):
    def test_offline_cancel_keeps_admin_and_maintenance_access_with_csrf(self):
        import test_admin_account_security
        from novel_blind_eval import maintenance
        fx = test_admin_account_security.CloudAccountSecurity()
        fx.setUp(); self.addCleanup(fx.doCleanups)
        store = cloud.store
        store.error = 'synthetic outage'
        store.recovery.notify(drive.DriveError('private detail', category='network', retryable=True))
        path = '/api/admin/system/recovery/cancel'
        before = store.recovery.snapshot()
        self.assertEqual(fx.reader.call('POST', path, {})[0], 403)
        self.assertEqual(fx.primary.call('POST', path, {}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(store.recovery.snapshot(), before)
        self.assertEqual(fx.operator.call('POST', path, {})[0], 200)
        self.assertEqual(store.recovery.snapshot()['state'], 'paused')
        result, raw = maintenance.login({'username': 'admin', 'password': fx.primary_password}, 'recovery-test')
        rescue = fx.client()
        rescue.cookie = 'novel-blind-eval_session=' + raw
        rescue.csrf = result['csrf']
        with patch.object(db, 'connect', side_effect=AssertionError('control route waited on business storage')):
            self.assertEqual(rescue.call('GET', '/api/admin/system')[0], 200)
            self.assertEqual(rescue.call('POST', path, {}, {'X-CSRF-Token': ''})[0], 403)
            self.assertEqual(rescue.call('POST', path, {})[0], 200)
        self.assertFalse(store.ready())
