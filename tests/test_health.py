"""系统健康总览：容量分级、保存耗时统计、任务与预算汇总，以及业务库读不到时的降级。"""
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import cloud, config, db, health, logs


class CapacityTest(unittest.TestCase):
    def test_levels_follow_fraction_of_drive_limit(self):
        self.assertEqual(cloud.capacity(10, 100)["level"], "ok")
        self.assertEqual(cloud.capacity(50, 100)["level"], "warning")
        self.assertEqual(cloud.capacity(75, 100)["level"], "danger")
        self.assertEqual(cloud.capacity(1)["limit_bytes"], cloud.drive.MAX_FILE)

    def test_commit_summary_reports_percentiles_and_failures(self):
        self.assertEqual(cloud.commit_summary([], 2), dict(count=0, p50_ms=None, p95_ms=None, max_ms=None, last_ms=None, failures=2))
        out = cloud.commit_summary([i / 1000 for i in range(1, 101)], 0)
        self.assertEqual((out["count"], out["p50_ms"], out["p95_ms"], out["max_ms"], out["last_ms"]), (100, 51, 96, 100, 100))

    def test_store_status_exposes_capacity_and_commit_statistics(self):
        store = cloud.Store()
        store.durable = b"x" * 1024
        store.commit_elapsed.extend([0.2, 0.4])
        store.commit_failures = 1
        status = store.status()
        self.assertEqual(status["capacity"]["bytes"], 1024)
        self.assertEqual(status["commits"]["count"], 2)
        self.assertEqual(status["commits"]["failures"], 1)


class SummaryTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(config, STORAGE_BACKEND="local", DB_PATH=Path(tmp) / "test.db"))
        db.init()

    def test_counts_fresh_running_jobs_and_todays_budget(self):
        with db.write(), db.connect() as c:
            c.execute("INSERT INTO jobs(variant_id,status,created_at,updated_at) VALUES(1,'running',?,?)", (db.now(), db.now()))
            c.execute("INSERT INTO jobs(variant_id,status,created_at,updated_at) VALUES(1,'running','2000-01-01','2000-01-01')")
            c.execute("INSERT INTO jobs(variant_id,status,created_at,updated_at) VALUES(1,'done',?,?)", (db.now(), db.now()))
        out = health.summary(dict(ready=True, backend="local"), db.connect)
        self.assertEqual(out["business"]["running_jobs"], 1)      # 太久没更新的当作已中断
        self.assertEqual(out["business"]["budget"]["used"], dict(calls=0, tokens=0))
        self.assertEqual(out["business_error"], "")

    def test_unavailable_store_keeps_the_rest_of_the_summary(self):
        @contextmanager
        def busy():
            raise cloud.Unavailable("云盘快照正忙，请稍后重试")
            yield
        out = health.summary(dict(ready=True, backend="drive"), busy)
        self.assertIsNone(out["business"])
        self.assertIn("正忙", out["business_error"])
        self.assertIn("errors", out)

    def test_database_error_is_reported_by_number_only(self):
        @contextmanager
        def broken():
            raise sqlite3.OperationalError("no such table: private_detail")
            yield
        out = health.summary(dict(ready=True, backend="drive"), broken)
        self.assertNotIn("private_detail", out["business_error"])
        self.assertIn("错误编号", out["business_error"])

    def test_not_ready_storage_skips_business_read(self):
        def never():
            raise AssertionError("must not read while storage is paused")
        self.assertIsNone(health.summary(dict(ready=False, backend="drive"), never)["business"])

    def test_recent_errors_counts_only_the_window(self):
        number = logs.event("health.fixture", error=RuntimeError("private"))
        out = health.recent_errors()
        self.assertGreaterEqual(out["count"], 1)
        self.assertEqual(out["latest"][0]["error_id"], number)
        self.assertEqual(health.recent_errors(now=time.time() + 2 * health.ERROR_WINDOW)["count"], 0)


if __name__ == "__main__":
    unittest.main()
