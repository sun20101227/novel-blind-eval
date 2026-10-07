"""Bounded admission, cancellation and supervisor rescue without external traffic."""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import runtime, rescue, generation_control, llm, cloud, management


def call(port, path='/api/health', data=None, token=None):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        headers = {'Authorization': 'Bearer '+token} if token else {}
        connection.request('GET' if data is None else 'POST', path,
                           json.dumps(data) if data is not None else None, headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class AdmissionTest(unittest.TestCase):
    def test_cancelled_queued_future_releases_its_lease(self):
        pool = runtime.Pool(1, 1, 'cancelled-lease')
        self.addCleanup(pool.close)
        release, entered = threading.Event(), threading.Event()
        def running():
            entered.set()
            release.wait(3)
        first = pool.run(pool.reserve(), running)
        try:
            self.assertTrue(entered.wait(2))
            second = pool.run(pool.reserve(), lambda: self.fail('cancelled work ran'))
            self.assertTrue(second.cancel())
            self.assertEqual(pool.snapshot()['queued'], 0)
            healthy = pool.run(pool.reserve(), lambda: 'healthy')
        finally:
            release.set()
        first.result(2)
        self.assertEqual(healthy.result(2), 'healthy')
        self.assertEqual(pool.snapshot()['active'] + pool.snapshot()['queued'], 0)
    def test_overload_survives_validation_wrapper_for_http_503(self):
        with patch.object(management, '_handle', side_effect=runtime.Busy('full')):
            with self.assertRaises(runtime.Busy):
                management.handle(None, 'POST', ['jobs'], {})

    def test_pool_never_submits_past_capacity_and_releases_failure(self):
        pool = runtime.Pool(1, 1, 'test-bounded')
        self.addCleanup(pool.close)
        release = threading.Event()
        a = pool.run(pool.reserve(), release.wait, 2)
        b = pool.run(pool.reserve(), lambda: 1/0)
        with self.assertRaises(runtime.Busy):
            pool.reserve()
        self.assertEqual(pool.snapshot()['peak'], 2)
        release.set()
        a.result(2)
        with self.assertRaises(ZeroDivisionError):
            b.result(2)
        self.assertEqual(pool.snapshot()['active'] + pool.snapshot()['queued'], 0)

    def test_background_overload_precedes_durable_job_creation(self):
        pool = runtime.Pool(1, 0, 'test-job')
        self.addCleanup(pool.close)
        lease = pool.reserve()
        self.addCleanup(lease.close)
        with patch.object(runtime, '_background', pool), patch.object(generation_control, 'guard'), \
                patch.object(llm, '_start_job') as create, patch.object(cloud.store, 'begin_task') as task:
            with self.assertRaises(runtime.Busy):
                llm.start_job(1)
            create.assert_not_called()
            task.assert_not_called()

    def test_bounded_futures_preserve_errors_and_do_not_eagerly_consume(self):
        taken = []
        def items():
            for n in range(100):
                taken.append(n)
                yield n
        with ThreadPoolExecutor(2) as executor:
            values = runtime.limited_futures(executor, lambda n: 1/n, items(), 2)
            with self.assertRaises(ZeroDivisionError):
                next(values).result()
            self.assertEqual(len(taken), 2)
            self.assertEqual(next(values).result(), 1)
            self.assertEqual(len(taken), 3)
            values.close()

    def test_http_saturation_and_slow_headers_keep_health_capacity(self):
        entered, release = threading.Event(), threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                if self.path != '/api/health':
                    entered.set()
                    release.wait(3)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ok')
        httpd = runtime.BoundedHTTPServer(('127.0.0.1', 0), Handler,
                    limits={'write': (1, 0), 'health': (1, 1)}, pending_limit=4, header_timeout=.2)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            with ThreadPoolExecutor(1) as executor:
                running = executor.submit(call, httpd.server_port, '/slow')
                self.assertTrue(entered.wait(1))
                self.assertEqual(call(httpd.server_port, '/slow')[0], 503)
                self.assertEqual(call(httpd.server_port)[0], 200)
                release.set()
                self.assertEqual(running.result()[0], 200)
            sockets = [socket.create_connection(httpd.server_address) for _ in range(4)]
            try:
                for sock in sockets:
                    sock.sendall(b'GET / HTTP/1.0\r\nX: unfinished')
                time.sleep(.35)
                self.assertEqual(call(httpd.server_port)[0], 200)
                self.assertLessEqual(httpd.peak_pending, 4)
                self.assertTrue(httpd.ingress.is_alive())
            finally:
                for sock in sockets:
                    sock.close()
        finally:
            release.set()
            httpd.shutdown()
            httpd.server_close()

    def test_pause_guard_never_prevents_result_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, NOVEL_RUNTIME_CONTROL=directory):
            Path(directory, 'paused').touch()
            with self.assertRaises(generation_control.Paused):
                generation_control.guard()
            fn = runtime.periodic(lambda: self.fail('paused timer ran'))
            self.assertFalse(fn())
            # finish() persists an already returned result, without calling guard().
            with patch.object(generation_control, 'guard', side_effect=AssertionError):
                generation_control.finish(None, None)


class RescueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = dict(current=str(self.root), sha='current', previous=None)
        owner = self
        class Updater:
            @staticmethod
            def state():
                return dict(owner.state)
            @staticmethod
            def directory():
                return owner.root / 'updates'
            @staticmethod
            def save_state(value):
                owner.state = value
        self.service = rescue.Service(self.root / 'control', self.root, Updater, 0, drain_timeout=.1)
        self.addCleanup(self.service.close)
        self.port = self.service.http.server_port

    def child(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def stop():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
        self.addCleanup(stop)
        self.service.attach(process, 'test-boot')
        return process

    def action(self, **data):
        return call(self.port, '/action', data, self.service.token)

    def test_rescue_status_and_pause_do_not_wait_for_business_locks_or_workers(self):
        from novel_blind_eval import models
        with cloud.store.lock, models._slots, patch.object(runtime, 'background', side_effect=AssertionError('business pool consulted')):
            self.assertEqual(call(self.port, '/status', token=self.service.token)[0], 200)
            self.assertEqual(self.action(action='pause')[0], 202)
            self.assertTrue(self.service.status()['paused'])

    def test_authentication_fixed_actions_pause_and_dead_child_status(self):
        process = self.child()
        self.assertEqual(call(self.port, '/status')[0], 401)
        self.assertEqual(self.action(action='shell', command='anything')[0], 409)
        self.assertEqual(self.action(action='pause')[0], 202)
        self.assertTrue((self.service.directory / 'paused').exists())
        process.kill()
        process.wait(timeout=2)
        status, body = call(self.port, '/status', token=self.service.token)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['process_alive'])

    def test_hung_child_is_not_silently_killed_and_force_requires_ack(self):
        process = self.child()
        self.assertEqual(self.action(action='restart')[0], 202)
        self.assertEqual(self.action(action='restart')[0], 409)
        time.sleep(.12)
        self.service.poll()
        self.assertIsNone(process.poll())
        self.assertIn('blocked', self.service.status()['result'])
        self.assertEqual(self.action(action='force-restart')[0], 409)
        self.assertEqual(self.action(action='force-restart', acknowledge='inflight-may-be-uncertain')[0], 202)
        self.service.poll()
        self.assertIsNotNone(process.poll())
        self.assertEqual(call(self.port, '/status', token=self.service.token)[0], 200)

    def test_safe_restart_requires_fresh_matching_boot_and_keeps_pause(self):
        process = self.child()
        self.action(action='restart')
        heartbeat = self.service.directory / 'heartbeat.json'
        heartbeat.write_text(json.dumps(dict(boot='old', at=time.time(), drained=True)))
        self.service.poll()
        self.assertIsNone(process.poll())
        heartbeat.write_text(json.dumps(dict(boot='test-boot', at=time.time(), drained=True, drain_id='old-drain')))
        self.service.poll()
        self.assertIsNone(process.poll())
        heartbeat.write_text(json.dumps(dict(boot='test-boot', at=time.time(), drained=True,
                                             drain_id=self.service.command['drain_id'])))
        self.service.poll()
        self.assertIsNotNone(process.poll())
        self.assertTrue(self.service.status()['paused'])

    def test_rollback_only_recorded_compatible_release(self):
        self.state['previous'] = str(self.root.parent)
        self.assertEqual(self.action(action='rollback')[0], 409)
        previous = self.root / 'updates' / 'releases' / 'previous'
        previous.mkdir(parents=True)
        (previous / 'run.py').write_text('')
        manifest = '.novel-blind-eval-release.json'
        (self.root / manifest).write_text(json.dumps(dict(protocol=1, data_capabilities=2)))
        (previous / manifest).write_text(json.dumps(dict(protocol=1, data_capabilities=1)))
        self.state['previous'] = str(previous)
        self.assertEqual(self.action(action='rollback')[0], 409)
        (previous / manifest).write_text(json.dumps(dict(protocol=1, data_capabilities=2)))
        self.assertEqual(self.action(action='rollback')[0], 202)
        self.service.poll()
        self.assertEqual(self.state['current'], str(previous))


if __name__ == '__main__':
    unittest.main()
