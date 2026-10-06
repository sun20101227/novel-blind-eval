import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, self_evolution


class SelfEvolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = patch.multiple(config, STORAGE_BACKEND="local", DB_PATH=Path(self.tmp.name) / "arena.db")
        self.cfg.start()
        self.addCleanup(self.cfg.stop)
        db.init()
        with db.connect() as c:
            self.base = c.execute("INSERT INTO variants(kind,name,status,system_prompt) VALUES('prompt','生产写法','approved','原提示')").lastrowid

    def payload(self, calls=4, tokens=1000):
        return {
            "base_variant_id": self.base,
            "prompt_version": "evo-v1",
            "context_strategy": "public-blind-v1",
            "model_snapshot": {"model": "offline-model", "revision": 1},
            "human_feedback": {"human_score": 3.5, "sample_count": 20},
            "plot_logic": {"causality": 4, "motivation": 3, "foreshadowing": 3, "timeline": 4},
            "cost_cap": {"calls": calls, "tokens": tokens},
            "candidates": [{
                "name": "候选一",
                "strategy": {"system_prompt": "保留因果链并减少套话"},
                "estimated_calls": 2,
                "estimated_tokens": 500,
            }],
        }

    def test_create_approve_rollback_is_audited_without_production_mutation(self):
        with db.connect() as c:
            result = self_evolution.create(c, self.payload())
            run_id = result["id"]
            candidate = result["candidates"][0]["id"]
            before = c.execute("SELECT system_prompt,status FROM variants WHERE id=?", (self.base,)).fetchone()
            approved = self_evolution.transition(c, run_id, candidate, "approve", actor="tester")
            self.assertEqual(approved["approved_candidate_id"], candidate)
            self.assertEqual(approved["candidates"][0]["status"], "approved")
            rolled = self_evolution.transition(c, run_id, candidate, "rollback", actor="tester")
            self.assertEqual(rolled["status"], "rolled_back")
            after = c.execute("SELECT system_prompt,status FROM variants WHERE id=?", (self.base,)).fetchone()
            self.assertEqual(tuple(before), tuple(after))
            self.assertFalse(c.execute("SELECT 1 FROM variants WHERE name='候选一'").fetchone())
            self.assertEqual(len(rolled["events"]), 3)

    def test_cost_cap_and_secret_snapshot_are_rejected(self):
        with db.connect() as c:
            with self.assertRaises(ValueError):
                self_evolution.create(c, self.payload(calls=1))
            bad = self.payload()
            bad["model_snapshot"]["key"] = "secret"
            with self.assertRaises(ValueError):
                self_evolution.create(c, bad)


if __name__ == "__main__":
    unittest.main()
