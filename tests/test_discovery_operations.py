"""Discovery scheduling and recovery boundaries with synthetic HTTP/Drive."""
import io
import json
import threading
import unittest
import urllib.error
from unittest.mock import patch

import test_downloads
from novel_blind_eval import cloud, db, downloads, runtime, server


class DiscoveryOperations(unittest.TestCase):
    def setUp(self):
        self.fx = test_downloads.DownloadTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        downloads.configure_discovery(dict(sources=[dict(id='hot', name='fixture', enabled=True,
            rights_scope='synthetic', category='hot', interval_seconds=300, max_batch=1)]))
        self.items = dict(items=[dict(item_id='one', title='synthetic', url='https://books.example/book/1')])

    def test_pauses_and_runtime_drain_prevent_discovery(self):
        with patch.object(downloads, 'request_json') as request:
            downloads.set_scheduler_paused(True)
            self.assertEqual(downloads.discover_due()['state'], 'paused')
            downloads.set_scheduler_paused(False)
            downloads.set_schedule(dict(enabled=False, interval_seconds=0))
            self.assertEqual(downloads.discover_due()['state'], 'paused')
            downloads.set_schedule(dict(enabled=True, interval_seconds=0))
            with patch.object(runtime, 'paused', return_value=True):
                self.assertEqual(downloads.discover_due()['state'], 'paused')
            request.assert_not_called()
        self.assertEqual(cloud.store.active_tasks, 0)

    def test_failed_cancelled_uncertain_tasks_are_never_timer_replayed(self):
        jid = self.fx.submit()
        with patch.object(downloads, 'request_json', return_value=self.items):
            for state in ('failed', 'cancelled', 'interrupted', 'queued', 'running', 'saved'):
                with self.subTest(state=state):
                    with db.write(), db.connect() as c:
                        c.execute('UPDATE download_jobs SET status=?,checkpoint=? WHERE id=?', (state, 'validated', jid))
                        c.execute('UPDATE download_sources SET next_run_at=0')
                    result = downloads.discover_due()
                    self.assertEqual(result['queued'], int(state == 'saved'))
                    self.assertEqual(self.fx.item()['status'], 'queued' if state == 'saved' else state)

    def test_single_discovery_lease_and_pause_during_network(self):
        entered, release = threading.Event(), threading.Event()
        results = []
        def request(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return self.items
        with patch.object(downloads, 'request_json', side_effect=request) as upstream:
            thread = threading.Thread(target=lambda: results.append(downloads.discover_due()))
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(downloads.discover_due()['state'], 'busy')
                with self.assertRaises(cloud.Unavailable): self.fx.fx.attach()
                downloads.set_scheduler_paused(True)
            finally:
                release.set(); thread.join(5)
            self.assertEqual(upstream.call_count, 1)
        self.assertEqual(results[0]['state'], 'paused')
        self.assertFalse(downloads.listing()['items'])
        self.assertEqual(cloud.store.active_tasks, 0)

    def test_health_and_error_codes_expose_only_allowlisted_diagnostics(self):
        with patch.object(downloads, 'request', return_value=json.dumps(dict(engine='so-novel', protocol=1,
            ready=True, discovery=dict(state='configured', configured=True, ready=True,
                                      url='PRIVATE-ENDPOINT', token='PRIVATE-TOKEN', upstream_verified=True))).encode()):
            state = downloads.health()['discovery']
        self.assertEqual(state, dict(state='configured', configured=True, ready=True, upstream_verified=False))
        for code, expected in [('discovery_auth', 'discovery_auth'), ('PRIVATE-TOKEN', 'collector_failure')]:
            error = urllib.error.HTTPError('http://collector/discover', 502, 'ignored', {},
                       io.BytesIO(json.dumps(dict(code=code, error='PRIVATE-TOKEN')).encode()))
            with patch.object(downloads.urllib.request.OpenerDirector, 'open', side_effect=error), self.assertRaises(server.ApiError) as ctx:
                downloads.request_json('/discover', dict(category='hot', limit=1))
            self.assertEqual(ctx.exception.download_code, expected)
            self.assertNotIn('PRIVATE-TOKEN', str(ctx.exception))
