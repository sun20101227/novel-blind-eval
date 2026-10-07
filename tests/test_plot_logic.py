import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import blind_protocol, config, db, plot_logic


class PlotLogicProtocolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = patch.multiple(config, STORAGE_BACKEND="local", DB_PATH=Path(self.tmp.name) / "arena.db")
        self.cfg.start()
        self.addCleanup(self.cfg.stop)
        db.init()
        self.body = "她推开门，发现桌上多了一把钥匙。" * 80
        with db.connect() as c:
            vid = c.execute("INSERT INTO variants(kind,name,status) VALUES('human','公共真人','approved')").lastrowid
            pid = c.execute("INSERT INTO premises(text,source,active,mode,uploaded_by,created_at) VALUES(?,?,?,?,?,?)",
                            ("公开情境", "book-a#1", 1, "standard", "{}", db.now())).lastrowid
            c.execute("INSERT INTO texts(premise_id,variant_id,content,full_content,chars,created_at) VALUES(?,?,?,?,?,?)",
                      (pid, vid, self.body, self.body, len(self.body), db.now()))

    def test_public_case_and_plot_run_redact_source(self):
        with db.connect() as c:
            snap = {"model": "mock", "base_url": "http://localhost/v1", "protocol": "openai"}
            case = blind_protocol.choose(c, "reader-1", "request-1", snap)
            self.assertEqual(case["protocol"], blind_protocol.VERSION)
            self.assertGreaterEqual(len(case["fragment"]), 200)
            run = plot_logic.create_public(c, {
                "name": "逻辑榜",
                "prompt_version": "plot-v1",
                "context_strategy": "random-fragment",
                "model_snapshot": snap,
                "candidates": [{"key": "a", "name": "候选 A", "text": "她拿起钥匙。"}],
            }, case)
        public = plot_logic.get(run["id"])
        self.assertNotIn("context", public["request"])
        self.assertNotIn("source_hash", public)
        self.assertNotIn("prompt", public["samples"][0])

    def test_scores_are_only_four_integer_dimensions(self):
        with db.connect() as c:
            rid = plot_logic.create(c, {
                "context": "主角发现钥匙后回屋。", "model_snapshot": {"model": "mock"},
                "candidates": [{"key": "a", "name": "A", "text": "他回屋。"}],
            })["id"]
            result = plot_logic.score(c, rid, 1, {
                "causality": 4, "motivation": 3, "foreshadowing": 2, "timeline": 5,
                "style": 0,
            })
            self.assertEqual(result["total"], 3.5)
            self.assertTrue(result["style_excluded"])
            with self.assertRaises(ValueError):
                plot_logic.score(c, rid, 1, {"causality": 6, "motivation": 0, "foreshadowing": 0, "timeline": 0})


if __name__ == "__main__":
    unittest.main()
