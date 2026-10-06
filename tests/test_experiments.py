import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, experiments, llm, stats, trainset


class ExperimentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, value in dict(STORAGE_BACKEND="local", DB_PATH=Path(tmp.name) / "batch.db", LLM_BASE_URL="https://invalid.test/v1",
                               LLM_API_KEY="fake", LLM_MODEL="fake", LLM_TEMPERATURE=.8).items():
            p = patch.object(config, key, value)
            p.start()
            self.addCleanup(p.stop)
        db.init()
        self.c = db.connect()
        self.addCleanup(self.c.close)
        c = self.c
        self.variants = [c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt',?,'approved')", (f"V{i}",)).lastrowid for i in range(3)]
        self.pids = []
        self.texts = {}
        for i in range(20):
            pid = c.execute("INSERT INTO premises(text,genre,source) VALUES(?,'玄幻',?)", (f"情境{i}", f"{'开发书' if i < 10 else '留出书'}#{i}")).lastrowid
            self.pids.append(pid)
            premise = dict(c.execute("SELECT * FROM premises WHERE id=?", (pid,)).fetchone())
            for vid in [db.human_variant_id(c), *self.variants]:
                v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
                self.texts[(pid, vid)] = c.execute("INSERT INTO texts(premise_id,variant_id,content,spec,generation) VALUES(?,?,?,?,?)",
                                                  (pid, vid, "小说片段", llm.spec(premise), json.dumps(llm.generation_record(v, premise)))).lastrowid
        self.data = dict(name="验证批次", baseline_id=self.variants[0], candidate_ids=self.variants[1:], development=self.pids[:10], holdout=self.pids[10:])
        c.commit()

    def create(self):
        b = experiments.create(self.c, self.data)
        self.c.commit()
        return b

    def vote(self, b, pid, reader="dev", fast=0, quality="issued-v1"):
        self.c.execute("INSERT INTO judgments(participant_id,text_id,human,read,batch_id,split,quality_source,fast) VALUES(?,?,2,1,?,?,?,?)",
                       (reader, self.texts[(pid, self.variants[1])], b["id"], "development" if pid in self.pids[:10] else "holdout", quality, fast))

    def freeze(self, b):
        self.vote(b, self.pids[0])
        return experiments.freeze(self.c, b["id"], self.variants[1])

    def snapshot(self, b=None, purpose="ranking", split=None):
        s = db.snapshot(self.c)
        self.addCleanup(s.close)
        return db.prepare_snapshot(s, purpose, b["id"] if b else None, split)

    def test_books_disjoint_and_heldout_cannot_be_reused(self):
        self.c.execute("UPDATE premises SET source='开发书#90' WHERE id=?", (self.pids[-1],))
        with self.assertRaisesRegex(ValueError, "跨"):
            self.create()
        self.c.execute("UPDATE premises SET source='留出书#90' WHERE id=?", (self.pids[-1],))
        b = self.create()
        with self.assertRaisesRegex(ValueError, "曾被使用"):
            self.create()
        self.assertEqual(len(experiments.excluded_premises(self.c)), 10)
        self.assertEqual(len(experiments.excluded_premises(self.c, "issue")), 20)
        self.assertEqual(experiments.book_key(" ＡＢＣ#2"), "abc")

    def test_freeze_quality_cohort_and_no_early_holdout(self):
        b = self.create()
        with self.assertRaisesRegex(ValueError, "先完成"):
            experiments.freeze(self.c, b["id"], self.variants[1])
        self.vote(b, self.pids[0], quality="legacy")
        with self.assertRaises(ValueError):
            experiments.freeze(self.c, b["id"], self.variants[1])
        mode = experiments.assign(self.c, b["id"], "reader1")
        self.assertEqual(mode, "judge")
        self.assertEqual(experiments.assign(self.c, b["id"], "reader2"), "battle")
        ids, split = experiments.issuance(self.c, b["id"], "reader1", "judge")
        self.assertEqual(split, "development")
        self.assertTrue(all(t not in ids for (p, _), t in self.texts.items() if p in self.pids[10:]))
        already_issued = self.texts[(self.pids[0], self.variants[1])]
        db.issue(self.c, "reader1", "judge", already_issued)  # Older non-batch issue.
        ids, _ = experiments.issuance(self.c, b["id"], "reader1", "judge")
        self.assertNotIn(already_issued, ids)
        with self.assertRaises(ValueError):
            experiments.issuance(self.c, b["id"], "reader1", "battle")
        with self.assertRaisesRegex(ValueError, "揭晓"):
            self.snapshot(b, split="holdout")
        self.vote(b, self.pids[1], reader="fresh")
        experiments.freeze(self.c, b["id"], self.variants[1])
        _, split = experiments.issuance(self.c, b["id"], "reader1", "judge")
        self.assertEqual(split, "holdout")
        with self.assertRaises(ValueError):
            experiments.freeze(self.c, b["id"], self.variants[2])

    def test_holdout_never_enters_feedback_or_training_even_after_reveal(self):
        b = self.create()
        self.freeze(b)
        self.vote(b, self.pids[-1], "holdout")
        tid = self.texts[(self.pids[-1], self.variants[1])]
        self.c.execute("UPDATE judgments SET comment='secret-holdout' WHERE text_id=?", (tid,))
        self.c.execute("UPDATE batches SET status='revealed' WHERE id=?", (b["id"],))
        self.c.commit()
        prefs = stats.preferences(self.c)
        self.assertNotIn("secret-holdout", json.dumps(prefs))
        self.assertEqual(prefs["n_judgments"], 1)
        rows = trainset.text_scores(self.c, 1)
        self.assertNotIn(tid, [r["id"] for r in rows])
        with self.assertRaises(ValueError):
            self.snapshot(b, "training", "holdout")
        # A prepared ranking snapshot must not bypass the feedback/training policy.
        revealed = self.snapshot(b, split="holdout")
        self.assertNotIn("secret-holdout", json.dumps(stats.preferences(revealed)))
        self.assertEqual(trainset.text_scores(revealed, 1), [])

    def test_legacy_and_other_batches_do_not_count(self):
        b = self.create()
        self.vote(b, self.pids[0], "legacy", quality="legacy")
        self.vote(b, self.pids[1], "fresh")
        self.vote(dict(id=999), self.pids[2], "other")
        self.vote(b, self.pids[3], "fast", fast=1)
        s = self.snapshot(b)
        self.assertEqual(stats.leaderboard(s)["totals"]["judgments"], 1)
        self.assertEqual(stats.leaderboard(s)["totals"]["quality_sources"], {"issued-v1": 1})

    def test_generation_and_premise_changes_are_rejected(self):
        b = self.create()
        vids, ids = experiments.generation_request(self.c, b["id"], self.variants, None)
        self.assertEqual(set(ids), set(self.pids[:10]))
        with self.assertRaises(ValueError):
            experiments.generation_request(self.c, None, self.variants, self.pids)
        with patch.object(config, "LLM_TEMPERATURE", 1):
            with self.assertRaises(ValueError):
                experiments.generation_request(self.c, b["id"], vids, ids)
        self.c.execute("UPDATE premises SET bible='change',context='prior' WHERE id=?", (self.pids[0],))
        with self.assertRaisesRegex(ValueError, "情境发生变更"):
            experiments.text_ids(self.c, b, "development")

    def fill_report(self, b, readers=6, winner="a", delta=2):
        self.freeze(b)
        for rd in range(readers):
            for mode in ("judge", "battle"):
                self.c.execute("INSERT INTO batch_readers VALUES(?,?,?)", (b["id"], f"{mode}{rd}", mode))
            for p in self.pids[10:]:
                a, z = self.texts[(p, self.variants[1])], self.texts[(p, self.variants[0])]
                self.c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,batch_id,split,quality_source) VALUES(?,?,?,?,?,?,'holdout','issued-v1')", (f"battle{rd}", p, a, z, winner, b["id"]))
                for tid, h in ((a, delta), (z, 0)):
                    self.c.execute("INSERT INTO judgments(participant_id,text_id,human,read,batch_id,split,quality_source) VALUES(?,?,?,0,?,'holdout','issued-v1')", (f"judge{rd}", tid, h, b["id"]))
        self.c.execute("UPDATE batches SET status='revealed' WHERE id=?", (b["id"],))

    def test_two_metrics_and_reader_intervals(self):
        b = self.create()
        self.fill_report(b)
        result = experiments.dual_report(self.snapshot(b, split="holdout"), b["id"], rounds=200)
        self.assertEqual(result["status"], "双指标改善")
        self.assertEqual(result["preference"]["ci95"], [1, 1])
        self.assertEqual(result["human_likeness"]["ci95"], [2, 2])
        self.c.execute("UPDATE battles SET winner='bad' WHERE batch_id=?", (b["id"],))
        result = experiments.dual_report(self.snapshot(b, split="holdout"), b["id"], rounds=200)
        self.assertEqual(result["status"], "证据不足")
        self.assertEqual(result["preference"]["score"], .5)
        self.assertEqual(result["preference"]["bad_rate"], 1)

    def test_too_few_readers_no_intervals(self):
        b = self.create()
        self.fill_report(b, readers=4)
        result = experiments.dual_report(self.snapshot(b, split="holdout"), b["id"])
        self.assertEqual(result["status"], "证据不足")
        self.assertIsNone(result["preference"]["ci95"])
        self.assertIsNone(result["human_likeness"]["ci95"])

    def test_http_batch_lifecycle_preserves_blinding(self):
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from novel_blind_eval import server
        from test_votes import Client
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        def admin(method, path, payload=None):
            req = urllib.request.Request(base + path, method=method,
                                         headers={"Content-Type": "application/json", "X-Admin-Token": config.ADMIN_TOKEN},
                                         data=json.dumps(payload or {}).encode() if method == "POST" else None)
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.load(r)
        b = admin("POST", "/api/admin/batches", self.data)
        reader = Client(base)
        status, assignment = reader.call("POST", "/api/batch/join", {"batch_id": b["id"]})
        self.assertEqual((status, assignment["mode"]), (200, "judge"))
        status, issued = reader.call("GET", f"/api/next?batch_id={b['id']}")
        self.assertEqual(status, 200, issued)
        self.c.execute("UPDATE issues SET issued_at=issued_at-60")
        self.c.commit()
        status, vote = reader.call("POST", "/api/judge", dict(text_id=issued["text"]["id"], human=1, read=1, seconds=30))
        self.assertEqual(status, 200, vote)
        self.assertTrue(vote["counted"])
        self.assertNotIn("reveal", vote)
        raw = self.c.execute("SELECT * FROM judgments").fetchone()
        self.assertEqual((raw["batch_id"], raw["split"]), (b["id"], "development"))
        admin("POST", f"/api/admin/batches/{b['id']}/freeze", {"candidate_id": self.variants[1]})
        self.assertNotIn("preference", admin("GET", f"/api/admin/batches/{b['id']}/report"))
        _, hold = reader.call("GET", f"/api/next?batch_id={b['id']}")
        self.assertIn("text", hold)
        self.assertEqual(admin("POST", f"/api/admin/batches/{b['id']}/report")["status"], "证据不足")
        status, _ = reader.call("POST", "/api/judge", dict(text_id=hold["text"]["id"], human=1, read=1, seconds=30))
        self.assertEqual(status, 400)  # Closed batches cannot accept late holdout votes.
