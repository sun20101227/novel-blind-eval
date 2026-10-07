import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, evolution


class PromptEvolutionSafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(config, "STORAGE_BACKEND", "local"),
            patch.object(config, "DB_PATH", Path(self.tmp.name) / "evolution.db"),
            patch.object(config, "BACKUP_DIR", Path(self.tmp.name) / "backups"),
        ]
        for item in self.patches:
            item.start()
        db.init()
        self.user = {"id": 1, "username": "admin", "role": "admin"}

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def _seed(self):
        with db.connect() as c:
            c.execute("INSERT INTO premises(text,created_at) VALUES(?,?)", ("雨夜车站", db.now()))
            premise = c.execute("SELECT max(id) FROM premises").fetchone()[0]
            c.execute("INSERT INTO variants(kind,name,status,created_at) VALUES('prompt','基线','approved',?)", (db.now(),))
            variant = c.execute("SELECT max(id) FROM variants").fetchone()[0]
            c.execute("INSERT INTO texts(premise_id,variant_id,content,source_note,created_at) VALUES(?,?,?,?,?)",
                      (premise, variant, "正文" * 200, "雨夜车站", db.now()))
            text = c.execute("SELECT max(id) FROM texts").fetchone()[0]
            c.execute("INSERT INTO judgments(participant_id,text_id,human,read,comment,tags,created_at) VALUES('p',?,?,?,?,?,?)",
                      (text, 1, 1, "反馈", "{}", db.now()))
            return variant

    def test_candidate_isolated_until_approved_publish_and_rollback(self):
        baseline = self._seed()
        with db.connect() as c:
            dataset = evolution.dataset_from_feedback(c, self.user, {"max_cases": 1})
            dataset_id = dataset["dataset"]["id"]
            evolution.approve_dataset(c, self.user, dataset_id)
            candidate = evolution.create_candidate(c, self.user, {
                "dataset_id": dataset_id, "parent_variant_id": baseline,
                "strategy": {"name": "候选", "system_prompt": "写正文"},
            })
            self.assertEqual(c.execute("SELECT COUNT(*) FROM variants").fetchone()[0], 2)
            run_id = evolution.start_evaluation(c, self.user, candidate["id"], {"max_cases": 1, "max_calls": 1})
            with patch("novel_blind_eval.evolution.llm.chat", return_value="测试正文" * 30):
                self.assertEqual(evolution.run(c, run_id)["run"]["status"], "succeeded")
            evolution.approve(c, self.user, candidate["id"])
            release = evolution.publish(c, self.user, candidate["id"])["release"]
            self.assertEqual(c.execute("SELECT COUNT(*) FROM variants").fetchone()[0], 3)
            self.assertEqual(evolution.rollback(c, self.user, release["id"], "回归")["release"]["status"], "rolled_back")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM evolution_audit").fetchone()[0], 7)

    def test_limits_and_holdout_cases_are_rejected(self):
        baseline = self._seed()
        with db.connect() as c:
            ds = evolution.dataset_from_feedback(c, self.user, {"max_cases": 1})
            evolution.approve_dataset(c, self.user, ds["dataset"]["id"])
            candidate = evolution.create_candidate(c, self.user, {"dataset_id": ds["dataset"]["id"], "parent_variant_id": baseline})
            with self.assertRaises(ValueError):
                evolution.start_evaluation(c, self.user, candidate["id"], {"max_calls": 101})


if __name__ == "__main__":
    unittest.main()
