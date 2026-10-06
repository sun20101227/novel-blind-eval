"""补齐不会重复计费；预览、并发、旧规则和生成中变更。模型调用全部替换为本地假函数。"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, llm


class GenerationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in {"STORAGE_BACKEND": "local", "DB_PATH": Path(self.tmp.name) / "test.db", "LLM_BASE_URL": "http://127.0.0.1:1/v1",
                            "LLM_API_KEY": "test-only", "LLM_MODEL": "mock"}.items():
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        db.init()
        with db.connect() as c:
            self.vid = c.execute("INSERT INTO variants(kind,name,status,pre_steps,post_steps) "
                                 "VALUES('prompt','测试写法','approved','[\"准备\"]','[\"修改\"]')").lastrowid
            self.pids = [c.execute("INSERT INTO premises(text) VALUES(?)", (f"情境 {i}",)).lastrowid for i in range(3)]

    def finish(self, job):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with db.connect() as c:
                row = dict(c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())
            if row["status"] != "running":
                return row
            time.sleep(.01)
        self.fail("生成任务没有结束")

    def plan(self, **kwargs):
        with db.connect() as c:
            return llm.generation_plan(c, self.vid, **kwargs)

    def test_fill_extra_new_premises_and_preview(self):
        plan = self.plan()
        self.assertEqual((plan["total"], plan["calls"]), (3, 9))
        with patch.object(llm, "generate", return_value=("片段", "完整正文", False)) as generate:
            self.assertEqual(self.finish(llm.start_job(self.vid))["done"], 3)
            self.assertEqual(self.finish(llm.start_job(self.vid))["total"], 0)
            self.assertEqual(generate.call_count, 3)
            with db.connect() as c:
                for i in range(3):
                    c.execute("INSERT INTO premises(text) VALUES(?)", (f"新增 {i}",))
            self.assertEqual(self.finish(llm.start_job(self.vid))["done"], 3)
            self.assertEqual(self.finish(llm.start_job(self.vid, [self.pids[0]], mode="extra"))["done"], 1)
            self.assertEqual(generate.call_count, 7)
            self.assertEqual(self.finish(llm.start_job(self.vid, []))["total"], 0)
        self.assertEqual(self.plan()["total"], 0)

    def test_duplicate_request_is_rejected_while_running(self):
        entered, release = threading.Event(), threading.Event()
        def generate(v, p):
            entered.set()
            release.wait(5)
            return "片段", "正文", False
        with patch.object(llm, "generate", side_effect=generate) as gen:
            job = llm.start_job(self.vid, [self.pids[0]])
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(llm.JobRunning):
                    llm.start_job(self.vid, [self.pids[0]], mode="extra")
                self.assertEqual(self.plan()["running_job"], job)
            finally:
                release.set()
                self.finish(job)
            self.assertEqual(gen.call_count, 1)

    def test_changed_model_or_temperature_cannot_mix_with_existing_results(self):
        with patch.object(llm, "generate", return_value=("片段", "正文", False)) as generate:
            self.finish(llm.start_job(self.vid, [self.pids[0]]))
            for key, value in (("LLM_MODEL", "different-model"), ("LLM_TEMPERATURE", .123)):
                with self.subTest(setting=key), patch.object(config, key, value):
                    self.assertTrue(self.plan()["configuration_changed"])
                    with self.assertRaises(llm.ConfigurationChanged):
                        llm.start_job(self.vid)
            self.assertEqual(generate.call_count, 1)
            self.assertFalse(self.plan()["configuration_changed"])
            self.assertEqual(self.finish(llm.start_job(self.vid))["done"], 2)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM texts WHERE archived=0").fetchone()[0], 3)

    def test_stale_articles_are_archived_then_replaced(self):
        with patch.object(llm, "generate", return_value=("片段", "正文", False)):
            self.finish(llm.start_job(self.vid))
            with db.connect() as c:
                old_id = c.execute("SELECT id FROM texts WHERE premise_id=?", (self.pids[0],)).fetchone()["id"]
                c.execute("UPDATE premises SET text='新题目' WHERE id=?", (self.pids[0],))
            self.assertEqual((self.plan()["total"], self.plan()["stale"]), (1, 1))
            self.finish(llm.start_job(self.vid))
        with db.connect() as c:
            old = c.execute("SELECT archived,active FROM texts WHERE id=?", (old_id,)).fetchone()
            self.assertEqual(tuple(old), (1, 0))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM texts WHERE active=1 AND archived=0").fetchone()[0], 3)

    def test_change_during_generation_does_not_publish_stale_result(self):
        def generate(v, p):
            with db.connect() as c:
                c.execute("UPDATE premises SET text='中途改了题目' WHERE id=?", (p["id"],))
            return "片段", "正文", False
        with patch.object(llm, "generate", side_effect=generate):
            self.finish(llm.start_job(self.vid, [self.pids[0]]))
        with db.connect() as c:
            self.assertEqual(tuple(c.execute("SELECT active,archived FROM texts").fetchone()), (0, 1))
        self.assertEqual(self.plan()["total"], 3)

    def test_failed_job_releases_reservation_and_inactive_premises_are_ignored(self):
        with db.connect() as c:
            c.execute("UPDATE premises SET active=0 WHERE id=?", (self.pids[0],))
        with patch.object(llm, "generate", side_effect=llm.LLMError("假模型失败")):
            self.assertEqual(self.finish(llm.start_job(self.vid))["failed"], 2)
        with patch.object(llm, "generate", return_value=("片段", "正文", False)):
            self.assertEqual(self.finish(llm.start_job(self.vid))["done"], 2)
        with self.assertRaises(ValueError):
            llm.start_job(self.vid, mode="invalid")

    def test_dead_job_does_not_block_forever(self):
        """服务重启或命令行被关掉后，“进行中”的任务没了心跳：显示为已中断，不再挡着补齐。"""
        old = (datetime.now(timezone.utc) - timedelta(seconds=llm.JOB_STALE + 60)).isoformat(timespec="seconds")
        with db.connect() as c:
            dead = c.execute("INSERT INTO jobs(variant_id,status,total,created_at,updated_at) VALUES(?,?,?,?,?)",
                             (self.vid, "running", 3, old, old)).lastrowid
            self.assertEqual(llm.job_rows(c, "id=?", (dead,))[0]["status"], "interrupted")
        self.assertIsNone(self.plan()["running_job"])
        with patch.object(llm, "generate", return_value=("片段", "正文", False)):
            self.assertEqual(self.finish(llm.start_job(self.vid))["done"], 3)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT status FROM jobs WHERE id=?", (dead,)).fetchone()[0], "interrupted")

    def test_heartbeat_keeps_long_job_alive(self):
        entered, release = threading.Event(), threading.Event()

        def generate(v, p):
            entered.set()
            release.wait(5)
            return "片段", "正文", False
        with patch.object(llm, "HEARTBEAT", .05), patch.object(llm, "generate", side_effect=generate):
            job = llm.start_job(self.vid, [self.pids[0]])
            try:
                self.assertTrue(entered.wait(3))
                with db.connect() as c:                     # 把上次更新时间往前拨，心跳会再把它拨回来
                    c.execute("UPDATE jobs SET updated_at='2000-01-01T00:00:00+00:00' WHERE id=?", (job,))
                time.sleep(.3)
                self.assertEqual(self.plan()["running_job"], job)
            finally:
                release.set()
                self.finish(job)

    def test_brief_plan_for_admin_page(self):
        with patch.object(llm, "generate", return_value=("片段", "正文", False)):
            self.finish(llm.start_job(self.vid, [self.pids[0]], samples=2))
        brief = llm.plan_brief(self.plan())
        self.assertEqual(brief["have"], {"0": 2, "2": 1})     # 两个情境一篇没有，一个已有两篇
        self.assertEqual((brief["total"], brief["steps"], brief["calls"], brief["premises"]), (2, 3, 6, 3))
        self.assertNotIn("spec", str(brief))

    def test_cli_dry_run_neither_generates_nor_archives(self):
        with db.connect() as c:
            c.execute("INSERT INTO texts(variant_id,premise_id,content,spec) VALUES(?,?,?,'old')",
                      (self.vid, self.pids[0], "旧文"))
        env = dict(os.environ, STORAGE_BACKEND='local', DATA_DIR=self.tmp.name, DB_PATH=str(config.DB_PATH), ADMIN_TOKEN="test-only",
                   LLM_BASE_URL="http://127.0.0.1:1/v1", LLM_API_KEY="test-only", LLM_MODEL="mock")
        run = subprocess.run([sys.executable, "run.py", "generate", "--variant", str(self.vid), "--dry-run"],
                             cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("约 9 次", run.stdout)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT archived FROM texts").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
