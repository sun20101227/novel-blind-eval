"""Slow-network regressions; all Drive and model traffic is simulated."""
import http.client
import json
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

import test_cloud as fixture
from novel_blind_eval import cloud, config, db, drive, generation_control as control, management, models, server


class CloudConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()
        self.store = self.fixture.store

    def test_snapshot_is_read_only_cached_and_nested_reads_are_consistent(self):
        with db.connect() as c:
            db.set_meta(c, 'network-test', 'before')
        with db.read() as c:
            memory = self.store.read_memory
            with self.assertRaises(sqlite3.OperationalError):
                db.set_meta(c, 'network-test', 'must not save')
        with db.read():
            self.assertIs(self.store.read_memory, memory)
        errors = []
        def write():
            try:
                with db.connect() as c:
                    db.set_meta(c, 'network-test', 'after')
            except BaseException as exc:
                errors.append(exc)
        with db.read() as c:
            worker = threading.Thread(target=write)
            worker.start()
            worker.join(2)
            self.assertFalse(worker.is_alive(), 'reader must not block a checkpoint')
            with db.connect() as nested:
                self.assertEqual(db.get_meta(nested, 'network-test'), 'before')
            self.assertEqual(db.get_meta(c, 'network-test'), 'before')
        self.assertFalse(errors)
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'network-test'), 'after')

    def test_slow_upload_does_not_block_authenticated_pages_or_publish_early(self):
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status,message) VALUES('running','before')")
            models.migrate(c)
        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        cookie = ''
        def call(path, body=None):
            nonlocal cookie
            conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=2)
            try:
                conn.request('GET' if body is None else 'POST', path,
                             None if body is None else json.dumps(body),
                             {'Cookie': cookie, 'Content-Type': 'application/json'})
                response = conn.getresponse()
                data = response.read()
                if response.getheader('Set-Cookie'):
                    cookie = response.getheader('Set-Cookie').split(';')[0]
                return response.status, data
            finally:
                conn.close()
        self.assertEqual(call('/api/auth/login', {'username': 'admin', 'password': 'test-token'})[0], 200)
        entered, release = threading.Event(), threading.Event()
        original = self.store.client.save_primary
        errors = []
        def slow_save(data):
            entered.set()
            if not release.wait(10):
                raise TimeoutError('test checkpoint timed out')
            original(data)
        def write():
            try:
                with db.connect() as c:
                    c.execute("UPDATE jobs SET message='after'")
            except BaseException as exc:
                errors.append(exc)
        with patch.object(self.store.client, 'save_primary', side_effect=slow_save):
            worker = threading.Thread(target=write)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                for path in ('/api/admin/jobs', '/api/admin/generation-schedules',
                             '/api/admin/workspace', '/api/admin/overview', '/api/admin/settings',
                             '/api/admin/model-groups', '/api/admin/model-profiles', '/api/admin/model-routing',
                             '/api/results', '/api/results/catalog', '/api/arena', '/jobs', '/workspace'):
                    try:
                        status, data = call(path)
                    except TimeoutError:
                        self.fail('read-only route waited for Drive: ' + path)
                    self.assertEqual(status, 200, (path, data))
                    if path == '/api/admin/jobs':
                        self.assertEqual(json.loads(data)['jobs'][0]['message'], 'before')
                self.assertLess(time.monotonic() - start, 2)
                self.assertTrue(worker.is_alive(), 'write cannot succeed before Drive confirms')
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors)
        self.assertEqual(json.loads(call('/api/admin/jobs')[1])['jobs'][0]['message'], 'after')

    def test_job_assembly_releases_read_lock_and_does_not_reserve_cloud_task(self):
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status) VALUES('finished')")
        entered, release = threading.Event(), threading.Event()
        errors, responses = [], []
        original = management.jobs_response
        def slow(snapshot):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('response assembly timed out')
            return original(snapshot)
        def request():
            try:
                with db.read() as c:
                    action = management.handle(c, 'GET', ['jobs'], {})
                responses.append(action.run())
            except BaseException as exc:
                errors.append(exc)
        with patch.object(management, 'jobs_response', side_effect=slow):
            worker = threading.Thread(target=request)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.store.active_tasks, 0)
                self.assertTrue(self.store.read_lock.acquire(timeout=1), 'CPU assembly held read lock')
                try:
                    with db.read() as c:
                        self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)
                finally:
                    self.store.read_lock.release()
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors)
        self.assertEqual(len(responses[0]['jobs']), 1)

    def test_catalogue_first_read_migrates_outside_read_scope(self):
        with db.read() as c:
            self.assertIsNone(db.get_meta(c, 'models_migrated_v1'))
            action = management.handle(c, 'GET', ['model-groups'], {})
        result = action.run()
        self.assertIn('groups', result)
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'models_migrated_v1'), '1')
            self.assertEqual(management.handle(c, 'GET', ['model-groups'], {}), result)
        self.assertEqual(self.store.active_tasks, 0)

    def test_detached_analysis_does_not_wait_for_upload_or_reserve_task(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        errors, result = [], []
        original = self.store.client.save_primary
        def slow_save(data):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('checkpoint timed out')
            original(data)
        def write():
            try:
                with db.connect() as c:
                    db.set_meta(c, 'unconfirmed', 'pending')
            except BaseException as exc:
                errors.append(exc)
        def analyze():
            try:
                with db.read() as c:
                    action = server.Handler.analysis(None, c, lambda snap: db.get_meta(snap, 'unconfirmed'))
                result.append(action.run())
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()
        with patch.object(self.store.client, 'save_primary', side_effect=slow_save):
            writer = threading.Thread(target=write)
            reader = threading.Thread(target=analyze)
            writer.start()
            try:
                self.assertTrue(entered.wait(2))
                reader.start()
                self.assertTrue(finished.wait(2), 'analysis waited for checkpoint')
                self.assertEqual(self.store.active_tasks, 0)
                self.assertEqual(result, [None])
                self.assertFalse(release.is_set())
            finally:
                release.set()
                writer.join(3)
                if reader.ident:
                    reader.join(3)
        self.assertFalse(errors)

    def test_reconnect_invalidates_already_open_snapshot_even_after_success(self):
        errors = []
        def reconnect():
            try:
                self.fixture.attach()
            except BaseException as exc:
                errors.append(exc)
        with self.assertRaises(cloud.Unavailable):
            with db.read():
                worker = threading.Thread(target=reconnect)
                worker.start()
                worker.join(3)
                self.assertFalse(worker.is_alive())
                self.assertTrue(self.store.read_available)
                with self.assertRaises(cloud.Unavailable):
                    db.read()
        self.assertFalse(errors)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT 1').fetchone()[0], 1)

    def test_rejected_restore_does_not_disable_reading(self):
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status) VALUES('running')")
        with self.assertRaises(cloud.Unavailable):
            self.store.restore(self.store.durable)
        with db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)

    def test_restore_backup_failure_reopens_unchanged_confirmed_snapshot(self):
        backup = self.store.durable
        with db.connect() as c:
            db.set_meta(c, 'restore-marker', 'current')
        confirmed, version = self.store.durable, self.fixture.remote.version
        old_reader = db.read()
        old_epoch = self.store.read_epoch
        create = self.store.client.create
        def lost_backup_reply(*args, **kwargs):
            create(*args, **kwargs)
            raise drive.DriveError('backup reply lost')
        try:
            with patch.object(self.store.client, 'create', side_effect=lost_backup_reply), \
                    patch.object(self.store.client, 'save_primary', wraps=self.store.client.save_primary) as save:
                with self.assertRaises(drive.DriveError):
                    self.store.restore(backup)
                save.assert_not_called()
            self.assertEqual(self.fixture.remote.version, version)
            self.assertEqual(self.fixture.remote.data, confirmed)
            self.assertIs(self.store.durable, confirmed)
            self.assertFalse(self.store.error)
            self.assertTrue(self.store.backup_error)
            self.assertGreater(self.store.read_epoch, old_epoch)
            # An already-open response must still be retried after a restore attempt.
            with self.assertRaises(cloud.Unavailable):
                old_reader.__exit__(None, None, None)
        finally:
            old_reader.close()
        self.assertTrue(self.store.read_available)
        with db.read() as c:
            self.assertEqual(db.get_meta(c, 'restore-marker'), 'current')

    def test_restore_backup_checkpoint_uncertainty_keeps_reads_paused(self):
        confirmed = self.store.durable
        db.set_meta(self.store.memory, 'restore-marker', 'pending')
        self.fixture.remote.ambiguous = True
        with self.assertRaises(cloud.Unavailable):
            self.store.restore(confirmed)
        self.assertIs(self.store.durable, confirmed)
        self.assertNotEqual(self.fixture.remote.data, confirmed)
        self.assertTrue(self.store.error)
        self.assertFalse(self.store.read_available)
        with self.assertRaises(cloud.Unavailable):
            db.read()

    def test_restore_backup_failure_after_checkpoint_keeps_reads_paused(self):
        confirmed = self.store.durable
        db.set_meta(self.store.memory, 'restore-marker', 'pending')
        with patch.object(self.store.client, 'create', side_effect=drive.DriveError('backup failed')):
            with self.assertRaises(drive.DriveError):
                self.store.restore(confirmed)
        self.assertNotEqual(self.store.durable, confirmed)
        self.assertEqual(self.fixture.remote.data, self.store.durable)
        self.assertTrue(self.store.error)
        self.assertFalse(self.store.read_available)
        with self.assertRaises(cloud.Unavailable):
            db.read()
        with self.assertRaises(cloud.Unavailable):
            db.connect()

    def test_restore_failure_after_primary_replacement_keeps_reads_paused(self):
        backup = self.store.durable
        with db.connect() as c:
            db.set_meta(c, 'restore-marker', 'current')
        confirmed = self.store.durable
        with patch.object(cloud.settings, 'apply', side_effect=ValueError('post-restore settings failed')):
            with self.assertRaises(ValueError):
                self.store.restore(backup)
        self.assertNotEqual(self.fixture.remote.data, confirmed)
        self.assertEqual(self.fixture.remote.data, self.store.durable)
        self.assertFalse(self.store.read_available)
        with self.assertRaises(cloud.Unavailable):
            db.read()

        with self.assertRaises(cloud.Unavailable):
            db.connect()

    def test_failure_invalidates_open_and_cached_readers(self):
        self.fixture.remote.fail = True
        failed = threading.Event()
        def write():
            try:
                with db.connect() as c:
                    db.set_meta(c, 'network-test', 'unconfirmed')
            except cloud.Unavailable:
                failed.set()
        with self.assertRaises(cloud.Unavailable):
            with db.read() as c:
                worker = threading.Thread(target=write)
                worker.start()
                worker.join(2)
                self.assertTrue(failed.is_set())
                self.assertIsNone(db.get_meta(c, 'network-test'))
        with self.assertRaises(cloud.Unavailable):
            db.read()
        self.fixture.remote.fail = False
        self.fixture.attach()
        with db.read() as c:
            self.assertIsNone(db.get_meta(c, 'network-test'))

    def test_waiting_cancelled_job_leaves_queue_before_active_call_finishes(self):
        with db.connect() as c:
            job_id = c.execute("INSERT INTO jobs(status) VALUES('running')").lastrowid
        finished, errors = threading.Event(), []
        def waiting():
            control.context(job_id=job_id)
            try:
                with models.slot():
                    errors.append('cancelled task acquired a model slot')
            except control.Paused:
                pass
            except BaseException as exc:
                errors.append(exc)
            finally:
                control.context()
                finished.set()
        with patch.object(config, 'LLM_CONCURRENCY', 1), models.slot():
            worker = threading.Thread(target=waiting)
            worker.start()
            try:
                control.cancel(job_id)
                self.assertTrue(finished.wait(2))
                with models._slots:
                    self.assertEqual(models._inflight, 1)
                    self.assertFalse(models._waiting)
            finally:
                worker.join(3)
        self.assertFalse(errors)


class RequestConcurrencyTest(unittest.TestCase):
    def test_large_drive_transfer_does_not_hold_token_lock(self):
        client = drive.Client({'google_client_id': 'id', 'google_client_secret': 'secret', 'google_refresh_token': 'refresh'})
        client.file_id, client.etag = 'database', 'old'
        entered, release = threading.Event(), threading.Event()
        errors, seen = [], []
        def request(path, **kwargs):
            seen.append((path, kwargs))
            if path.endswith('/slow-book'):
                entered.set()
                if not release.wait(3):
                    raise TimeoutError('book transfer timed out')
            return b'{"etag":"new"}', {}
        def download():
            try:
                client.call('/slow-book')
            except BaseException as exc:
                errors.append(exc)
        with patch.object(drive, 'token_exchange', return_value={'access_token': 'access'}) as exchange, \
                patch.object(drive, 'request', side_effect=request):
            worker = threading.Thread(target=download)
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                client.save_primary(b'database')
                self.assertFalse(release.is_set())
                self.assertTrue(worker.is_alive())
            finally:
                release.set()
                worker.join(2)
            exchange.assert_called_once()
        self.assertFalse(errors)
        self.assertEqual(client.etag, 'new')
        self.assertEqual(seen[1][1]['headers']['If-Match'], 'old')

    def test_primary_writes_keep_etags_serialized(self):
        client = drive.Client({})
        client.file_id, client.etag = 'database', '0'
        entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
        seen, errors = [], []
        def call(path, **kwargs):
            seen.append(kwargs['headers']['If-Match'])
            if len(seen) == 1:
                entered.set()
                release.wait(3)
            return json.dumps({'etag': str(len(seen))}).encode(), {}
        def write(second=False):
            if second:
                second_started.set()
            try:
                client.save_primary(b'database')
            except BaseException as exc:
                errors.append(exc)
        with patch.object(client, 'call', side_effect=call):
            first, second = threading.Thread(target=write), threading.Thread(target=write, args=(True,))
            first.start()
            try:
                self.assertTrue(entered.wait(1))
                second.start()
                self.assertTrue(second_started.wait(1))
                self.assertEqual(seen, ['0'])
            finally:
                release.set()
                first.join(2)
                if second.ident:
                    second.join(2)
        self.assertFalse(errors)
        self.assertEqual(seen, ['0', '1'])

    def test_slots_keep_configured_parallelism_and_release_after_failure(self):
        entered = [threading.Event() for _ in range(3)]
        release = threading.Event()
        errors = []
        def work(index):
            try:
                with models.slot():
                    entered[index].set()
                    if not release.wait(5):
                        raise TimeoutError('slot test timed out')
                    if index == 0:
                        raise ValueError('simulated model failure')
            except ValueError as exc:
                if index != 0 or str(exc) != 'simulated model failure':
                    errors.append(exc)
            except BaseException as exc:
                errors.append(exc)
        workers = [threading.Thread(target=work, args=(i,)) for i in range(3)]
        with patch.object(config, 'LLM_CONCURRENCY', 2):
            try:
                for worker in workers[:2]:
                    worker.start()
                self.assertTrue(entered[0].wait(2))
                self.assertTrue(entered[1].wait(2), 'model calls were serialized')
                workers[2].start()
                deadline = time.monotonic() + 2
                with models._slots:
                    while not models._waiting and time.monotonic() < deadline:
                        models._slots.wait(.01)
                    self.assertEqual(len(models._waiting), 1)
                    self.assertEqual(models._inflight, 2)
                    self.assertFalse(entered[2].is_set())
            finally:
                release.set()
                for worker in workers:
                    if worker.ident:
                        worker.join(3)
        self.assertTrue(entered[2].is_set())
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertFalse(errors)
        self.assertFalse(models._waiting)
        self.assertEqual(models._inflight, 0)

    def test_model_slots_serve_waiters_in_arrival_order(self):
        order, errors, workers = [], [], []
        def work(i):
            try:
                with models.slot():
                    order.append(i)
            except BaseException as exc:
                errors.append(exc)
        with patch.object(config, 'LLM_CONCURRENCY', 1):
            with models.slot():
                for i in range(4):
                    worker = threading.Thread(target=work, args=(i,))
                    workers.append(worker)
                    worker.start()
                    deadline = time.monotonic() + 2
                    with models._slots:
                        while len(models._waiting) < i + 1 and time.monotonic() < deadline:
                            models._slots.wait(.01)
                        self.assertEqual(len(models._waiting), i + 1)
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())
        self.assertFalse(errors)
        self.assertEqual(order, list(range(4)))
        self.assertEqual(models._inflight, 0)


if __name__ == '__main__':
    unittest.main()
