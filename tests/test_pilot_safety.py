"""Server pilot invariants; no external credentials or paid model requests."""
import json
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

import test_cloud as cloud_fixture
import test_votes as vote_fixture
from novel_blind_eval import config, db, llm, server, stats, trainset


class PilotVotingTest(unittest.TestCase):
    def setUp(self):
        self.fixture = vote_fixture.VoteBindingTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = vote_fixture.Client(self.fixture.base)

    def test_fast_judgment_and_highlight_excluded(self):
        _, issued = self.client.call("GET", "/api/next")
        article = issued["text"]
        _, result = self.client.call("POST", "/api/judge", dict(
            text_id=article["id"], human=2, read=1, seconds=999,
            comment="fast-only-sentinel", highlights=[dict(quote=article["content"][:8], kind="human", comment="fast-only-sentinel")]))
        self.assertFalse(result["counted"])
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT quality_source FROM judgments").fetchone()[0], "issued-v1")
            self.assertEqual(stats.leaderboard(c)["totals"]["judgments"], 0)
            self.assertNotIn("fast-only-sentinel", json.dumps(stats.preferences(c)))
            self.assertEqual(trainset.text_scores(c, 1), [])

    def test_skip_cannot_vote_or_repeat_pair(self):
        a, b = self.fixture.battle(self.client)
        status, result = self.client.call("POST", "/api/battle/skip", dict(a=a, b=b, reason="没读完"))
        self.assertEqual(status, 200, result)
        self.assertNotIn("reveal", result)
        status, _ = self.client.call("POST", "/api/battle", dict(a=a, b=b, winner="a", seconds=60))
        self.assertEqual(status, 410)
        x, y = self.fixture.battle(self.client)
        self.assertNotEqual({a, b}, {x, y})
        self.assertEqual(self.fixture.count("battles"), 0)

    def test_stale_snapshot_preserves_raw_vote(self):
        with db.connect() as c:
            tid = self.fixture.t[(self.fixture.prem[0], self.fixture.va)]
            c.execute("INSERT INTO judgments(participant_id,text_id,human,read) VALUES('x',?,2,1)", (tid,))
            c.execute("UPDATE premises SET text='changed' WHERE id=?", (self.fixture.prem[0],))
            snap = db.snapshot(c)
        try:
            db.prepare_snapshot(snap)
            self.assertEqual(stats.leaderboard(snap)["totals"]["judgments"], 0)
            with self.assertRaises(Exception):
                snap.execute("DELETE FROM judgments")
        finally:
            snap.close()
        self.assertEqual(self.fixture.count("judgments"), 1)


class CloudTaskTest(unittest.TestCase):
    def setUp(self):
        self.fixture = cloud_fixture.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.attach()

    def test_no_cloud_heartbeat_upload_and_restart_guard(self):
        entered, release = threading.Event(), threading.Event()
        def fake(v, p):
            entered.set()
            release.wait(5)
            return "excerpt", "body", False
        with db.connect() as c:
            vid = c.execute("SELECT id FROM variants WHERE kind='prompt' LIMIT 1").fetchone()[0]
            pid = c.execute("SELECT id FROM premises LIMIT 1").fetchone()[0]
        from novel_blind_eval.cloud import store
        with patch.object(llm, "enabled", return_value=True), patch.object(llm, "HEARTBEAT", .01), patch.object(llm, "generate", side_effect=fake):
            job = llm.start_job(vid, [pid])
            try:
                self.assertTrue(entered.wait(3))
                durable = store.durable
                time.sleep(.1)
                self.assertEqual(store.durable, durable)
                with self.assertRaises(llm.JobRunning):
                    llm.start_job(vid, [pid])
                self.assertEqual(store.active_tasks, 1)
            finally:
                release.set()
                deadline = time.monotonic() + 5
                while store.active_tasks and time.monotonic() < deadline:
                    time.sleep(.01)
            self.assertEqual(store.active_tasks, 0)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT done FROM jobs WHERE id=?", (job,)).fetchone()[0], 1)
            generation = json.loads(c.execute("SELECT generation FROM texts WHERE variant_id=?", (vid,)).fetchone()[0])
            self.assertIn("temperature", generation)
            self.assertNotIn("key", generation)

    def test_statistics_run_outside_store_lock(self):
        from novel_blind_eval.cloud import store
        acquired = threading.Event()
        with db.connect() as c:
            handler = object.__new__(server.Handler)
            def calculate(snap):
                def probe():
                    with store.lock:
                        acquired.set()
                t = threading.Thread(target=probe)
                t.start()
                self.assertTrue(acquired.wait(1))
                t.join()
                return stats.leaderboard(snap)
            deferred = handler.analysis(c, calculate)
        deferred.run()


class ModelRetryTest(unittest.TestCase):
    def setUp(self):
        from model_budget_fixture import isolate_model_budget
        isolate_model_budget(self)

    def test_only_transient_errors_retry_without_payload_leak(self):
        from novel_blind_eval import logs
        for code, attempts in ((400, 1), (401, 1), (422, 1), (429, 3), (503, 3)):
            error = urllib.error.HTTPError("https://example.invalid?key=sentinel", code, "secret-sentinel", {}, None)
            with patch("novel_blind_eval.model_transport.open_request", side_effect=error) as call, patch.object(llm.time, "sleep"):
                with self.assertRaises(llm.LLMError) as caught:
                    llm.chat([], ep=dict(base_url="https://example.invalid", model="test", key="secret-sentinel"))
            self.assertEqual(call.call_count, attempts)
            self.assertNotIn("sentinel", str(caught.exception))
        self.assertNotIn("sentinel", " ".join(logs.tail()))
