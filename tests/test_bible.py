"""第 10 项：设定卡只用这一章之前的内容；太长就分段整理再合并；所有写法都看得到，{book_bible} 能用。模型调用全部换成假函数。"""
import json
import re
import unittest
from unittest.mock import patch

from novel_blind_eval import config, llm, novel

CARD = "好的，以下是设定卡：\n**主要人物：**\n- 林舟：雨夜推门的人。\n# 处境\n- 在旧屋里等人。"


def book(n):
    return [(f"第{i}章 标题", f"第{i}章正文。" * 50) for i in range(1, n + 1)]


class BibleTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "STORAGE_BACKEND", "local"))
        self.asked = []

        def fake_chat(messages, **kw):
            self.asked.append(messages[-1]["content"])
            return CARD
        p = patch.object(llm, "chat", side_effect=fake_chat)
        p.start()
        self.addCleanup(p.stop)

    def test_only_the_chapters_before(self):
        with patch.object(config, "BIBLE_CHAPTERS", 20), patch.object(config, "BIBLE_INPUT_CHARS", 10 ** 6):
            card = novel.bible_for(book(30), 25)                       # 要续写的是第 26 章
        self.assertEqual(len(self.asked), 1)
        self.assertIn("“第26章 标题”之前", self.asked[0])
        body = self.asked[0].split("【小说内容】")[1]
        self.assertEqual(sorted({int(x) for x in re.findall(r"第(\d+)章正文", body)}), list(range(6, 26)))  # 前 20 章，不含本章和后文
        self.assertEqual(card, "主要人物：\n- 林舟：雨夜推门的人。\n处境\n- 在旧屋里等人。")     # 去掉客套话和 Markdown，保留分行

    def test_no_card_without_earlier_chapters(self):
        self.assertEqual(novel.bible_for(book(3), 0), "")
        self.assertEqual(self.asked, [])

    def test_long_window_is_summarized_in_parts_then_merged(self):
        with patch.object(config, "BIBLE_INPUT_CHARS", 1000):          # 每章三百多字：一次给不下，分段
            novel.bible_for(book(12), 10)
        notes = [q for q in self.asked if "整理这一段里交代的设定要点" in q]
        merge = [q for q in self.asked if "合并成一张设定卡" in q]
        self.assertGreater(len(notes), 1)
        self.assertEqual(len(merge), 1)
        self.assertEqual(len(self.asked), len(notes) + 1)
        self.assertFalse(any("第11章正文" in q for q in self.asked))
        self.assertIn("【第 1 段】", merge[0])
        seen = sorted({int(x) for q in notes for x in re.findall(r"第(\d+)章正文", q)})
        self.assertEqual(seen, list(range(1, 11)))                     # 每一章都进了某一段，没有漏

    def test_card_is_cut_by_whole_lines(self):
        long = "\n".join(f"- 人物{i}：" + "很长的介绍" * 10 for i in range(50))
        with patch.object(llm, "chat", return_value=long), patch.object(config, "BIBLE_CHARS", 200):
            card = llm.extract_bible("正文", "第2章")
        self.assertLessEqual(len(card.replace("\n", "")), 250)
        self.assertTrue(all(line.endswith("很长的介绍") for line in card.splitlines()))   # 不截半行

    def test_every_variant_sees_the_card(self):
        p = dict(id=1, text="续写", context="前文。" * 20, beats="- 她回到家", target_chars=1000, bible="林舟：雨夜推门的人。")
        plain = dict(p, bible="")
        self.assertIn("【设定卡", llm.task_message(p))
        self.assertNotIn("【设定卡", llm.task_message(plain))
        self.assertNotEqual(llm.spec(p), llm.spec(plain))              # 加了设定卡，出题指纹就变了：旧文章算过期
        v = dict(system_prompt="参考：{book_bible}|", pre_steps=["先想想：{book_bible}|{premise}"], final_prefix="", post_steps=[])
        sent = []

        def fake(messages, **kw):
            sent.append([dict(m) for m in messages])
            return "正文。" * 400
        with patch.object(llm, "chat", side_effect=fake):
            llm.generate(v, p)
            llm.generate(v, plain)
        self.assertEqual(len(sent), 4)                                 # 每篇：前置步骤一次、正文一次
        self.assertEqual(sent[0][0]["content"], "参考：林舟：雨夜推门的人。|")
        self.assertTrue(sent[0][1]["content"].startswith("先想想：林舟：雨夜推门的人。|这是一部正在连载的小说。"))
        self.assertEqual(sent[2][0]["content"], "参考：|")             # 没有设定卡：替换成空，不留占位符
        self.assertNotIn("{book_bible}", json.dumps(sent, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
