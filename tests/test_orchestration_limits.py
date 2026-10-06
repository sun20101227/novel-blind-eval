import json
import unittest
from unittest.mock import patch

from novel_blind_eval import llm, textutil


class OrchestrationLimits(unittest.TestCase):
    def test_continuation_prompt_bounds_each_context_section(self):
        premise = {
            "context": "前文。" * 200,
            "bible": "人物设定。" * 200,
            "beats": "下一章要点。" * 200,
        }
        with patch("novel_blind_eval.config.CONTEXT_CHARS", 80):
            block = llm.premise_block(premise)
        sections = block.split("\n\n")
        self.assertLessEqual(textutil.nchars(next(s for s in sections if "设定卡" in s).split("\n", 1)[1]), 80)
        self.assertLessEqual(textutil.nchars(next(s for s in sections if "前文" in s).split("\n", 1)[1]), 80)
        self.assertLessEqual(textutil.nchars(next(s for s in sections if "下一章" in s).split("\n", 1)[1]), 80)

    def test_generation_record_keeps_prompt_and_model_versions(self):
        variant = {
            "id": 7, "system_prompt": "稳定提示", "pre_steps": [], "post_steps": [],
            "final_prefix": "", "model_snapshot": json.dumps({
                "group_id": "g1", "profile_id": "p1", "revision": 3,
                "endpoint_revision": 2, "model": "model-a",
                "base_url": "https://model.example.test", "parameters": {"temperature": 0.4},
            }),
        }
        record = llm.generation_record(variant, {"text": "情境"})
        self.assertRegex(record["prompt_version"], r"^[0-9a-f]{16}$")
        self.assertEqual(record["model_version"], "g1:p1:3:2")


if __name__ == "__main__":
    unittest.main()
