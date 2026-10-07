import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_cloud
from novel_blind_eval import cloud, config, db, generation_control as control, llm, models, model_transport as transport, runtime


class BackgroundWritingLoad(unittest.TestCase):
    def setUp(self):
        self.store_fixture = test_cloud.CloudTest()
        self.store_fixture.setUp()
        self.addCleanup(self.store_fixture.tearDown)
        self.store_fixture.attach()
        self.discovery = patch.object(models, 'start_discovery')
        self.discovery.start()
        self.addCleanup(self.discovery.stop)
        self.group = models.save_group(dict(name='load-test', api_key='synthetic-load-key'))['id']
        with patch.object(transport, 'discover', return_value=['synthetic-load']):
            models.discover(self.group)
        with db.connect() as c:
            c.execute('UPDATE premises SET active=0')
            profile = models.bind(c, dict(group_id=self.group, model='synthetic-load', parameters=dict(stream=False)))
            self.snapshot = models.select_snapshot(c, profile['id'])
            self.variant_ids = []
            for i in range(8):
                self.variant_ids.append(c.execute(
                    "INSERT INTO variants(kind,name,status,pre_steps,post_steps,model_snapshot) VALUES('prompt',?,'approved','[]','[]',?)",
                    (f'load-{i}', models.encode(self.snapshot))).lastrowid)
            self.premise = c.execute("INSERT INTO premises(text) VALUES('bounded load story')").lastrowid
        self.length = patch.object(config, 'CHAPTER_CHARS', 100)
        self.length.start()
        self.concurrency = patch.object(config, 'LLM_CONCURRENCY', 2)
        self.concurrency.start()
        self.old_background = runtime._background
        self.pool = runtime.Pool(2, 2, 'observability-load')
        runtime._background = self.pool
        self.addCleanup(self._cleanup_pool)
        self.addCleanup(self.concurrency.stop)
        self.addCleanup(self.length.stop)
        self.addCleanup(control.context)

    def _cleanup_pool(self):
        runtime._background = self.old_background
        self.pool.close()

    def wait(self, job_id, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with db.connect() as c:
                job = dict(c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())
            state = self.pool.snapshot()
            if (job['status'] != 'running' and job_id not in llm._active_jobs
                    and not self.store_fixture.store.active_tasks
                    and not state['active'] and not state['queued']):
                return job
            time.sleep(.01)
        self.fail(f'job did not drain: status={job["status"]}, pool={state}')

    def test_high_concurrency_cancel_and_resume_keep_tail_bounded(self):
        entered = threading.Event()
        release = threading.Event()

        def slow_reply(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('load test timed out')
            return transport.Result('故事。' * 120, 'synthetic-load', {'total_tokens': 4}, 'stop')

        accepted, rejected, unexpected = [], 0, []
        started = time.monotonic()
        with patch.object(transport, 'complete', side_effect=slow_reply):
            with ThreadPoolExecutor(max_workers=8) as executor:
                futures = [executor.submit(llm.start_job, vid, [self.premise]) for vid in self.variant_ids]
                for future in futures:
                    try:
                        accepted.append(future.result(timeout=3))
                    except runtime.Busy:
                        rejected += 1
                    except BaseException as exc:
                        unexpected.append(exc)
            self.assertFalse(unexpected)
            self.assertTrue(entered.wait(3))
            state = self.pool.snapshot()
            self.assertEqual(state['active'], 2)
            self.assertEqual(state['queued'], 2)
            self.assertGreaterEqual(state['rejected'], 1)
            self.assertEqual(len(accepted) + rejected, len(self.variant_ids))
            self.assertLess(time.monotonic() - started, 3)

            cancelled = accepted[-1]
            control.cancel(cancelled)
            release.set()
            cancelled_job = self.wait(cancelled)
            self.assertEqual(cancelled_job['cancelled'], 1)
            for job_id in accepted[:-1]:
                self.wait(job_id)

        with patch.object(transport, 'complete', return_value=transport.Result(
                '恢复后的故事。' * 80, 'synthetic-load', {'total_tokens': 3}, 'stop')):
            resumed = control.retry(cancelled)
            result = self.wait(resumed)
        self.assertEqual(result['done'], 1)
        self.assertEqual(self.pool.snapshot()['active'] + self.pool.snapshot()['queued'], 0)
        self.assertEqual(self.store_fixture.store.active_tasks, 0)
