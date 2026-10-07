"""训练数据导出：剧情要点、字数要求和标准答案出自同一段正文；正文或规则变了要点重新概括；验证集按书整本留出；
“和真人很接近”要整个范围都在界内。
模型调用全部换成本地假函数。"""
import importlib
import json
import os
import random
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())       # 单独跑这个文件时，不碰真正的数据目录
os.environ.setdefault("ADMIN_TOKEN", "test-token")

from novel_blind_eval import config, textutil, trainset  # noqa: E402

TRAIN = Path(__file__).resolve().parent.parent / "train"


def chapter(i, n=20, extra=None):
    """第 i 章：n 段，每段 44～46 字（20 段约 900 字，不到截取上限；40 段约 1800 字，会被截）；extra 放在最后一段开头。"""
    paras = [f"第{i}章第{k}段，沈渡把伞收了，站在檐下等雨停。" * 2 for k in range(n)]
    if extra:
        paras[-1] = extra + paras[-1]
    return (f"第{i}章 标题{i}", paras)


def write_book(path, chapters):
    path.write_text("\n".join(f"{t}\n" + "\n".join(ps) for t, ps in chapters), encoding="utf-8")


class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        # CHAPTER_CHARS 是旧规则截答案用的（截到两倍），设小一点：旧代码在这里会“答案截了、要点没截”
        for name, value in dict(STORAGE_BACKEND="local", DB_PATH=self.dir / "t.db", TRAIN_DIR=self.dir / "train", CONT_MAX_CHARS=1000, CHAPTER_CHARS=500,
                                LLM_BASE_URL="http://127.0.0.1:1/v1", LLM_API_KEY="test-only", LLM_MODEL="mock").items():
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        card = patch("novel_blind_eval.llm.extract_bible", return_value="人物：沈渡；前情：在雨中等候。")
        card.start()
        self.addCleanup(card.stop)
        self.seen = []                                   # 每次概括要点时模型拿到的正文

        def fake_beats(text):
            self.seen.append(text)
            return f"- 开头：{text[:12]}\n- 结尾：{text.rstrip()[-8:]}"
        p = patch("novel_blind_eval.llm.extract_beats", side_effect=fake_beats)
        p.start()
        self.addCleanup(p.stop)
        self.book = self.dir / "训练书.txt"

    def export(self, **kw):
        out = trainset.run([self.book], log=lambda *a: None, **kw)
        return {r["source"]: r for r in map(json.loads, (out / "sft.jsonl").read_text(encoding="utf-8").splitlines())}

    def test_beats_length_and_answer_come_from_the_same_text(self):
        """报告第 10 项：截断位置之后的事件，不能出现在剧情要求里。"""
        write_book(self.book, [chapter(1), chapter(2), chapter(3, n=40, extra="最后他在井底找到了宝箱。"), chapter(4)])
        rows = self.export()
        r = rows["训练书#2"]
        prompt, answer = r["prompt"][0]["content"], r["completion"][0]["content"]
        self.assertFalse(any("宝箱" in s for s in self.seen))            # 概括要点时模型就没看到截掉的部分
        self.assertNotIn("宝箱", prompt)
        self.assertNotIn("宝箱", answer)
        self.assertIn(f"结尾：{answer.rstrip()[-8:]}", prompt)           # 要点概括的正是答案这一段
        self.assertIn(f"约{textutil.nchars(answer)}字", prompt)
        self.assertLessEqual(textutil.nchars(answer), 1000)
        self.assertEqual(r["group"], "训练书")

    def test_beats_cache_follows_text_and_rules(self):
        """报告第 11 项：同标题正文变了、截取上限变了、概括规则变了都重新概括；什么都没变就复用。"""
        chs = [chapter(1), chapter(2), chapter(3), chapter(4), chapter(5, n=40)]
        write_book(self.book, chs)
        self.export()
        self.assertEqual(len(self.seen), 3)                              # 第 3～5 章
        self.export()
        self.assertEqual(len(self.seen), 3)
        chs[3] = ("第4章 标题4", [p.replace("沈渡", "林舟") for p in chs[3][1]])   # 标题不变，正文换了
        write_book(self.book, chs)
        rows = self.export()
        self.assertEqual(len(self.seen), 4)
        self.assertIn("林舟", self.seen[-1])
        self.assertIn("林舟", rows["训练书#3"]["prompt"][0]["content"])
        with patch.object(config, "CONT_MAX_CHARS", 1200):              # 只有超长的第 5 章截出来的不一样
            self.export()
        self.assertEqual(len(self.seen), 5)
        with patch.object(trainset, "BEATS_RULE", trainset.BEATS_RULE + 1):
            self.export()
        self.assertEqual(len(self.seen), 8)
        f = config.TRAIN_DIR / "beats" / "训练书.json"                   # 老格式的缓存（只认标题）不能直接用
        old = {k: dict(title=v["title"], beats=v["beats"]) for k, v in json.loads(f.read_text(encoding="utf-8")).items()}
        f.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        self.export()
        self.assertEqual(len(self.seen), 11)


class FakeDataset:
    """datasets.Dataset 里 train_sft.py 用到的那几样。"""
    def __init__(self, rows):
        self.rows = rows

    @property
    def column_names(self):
        return list(self.rows[0]) if self.rows else []

    def select_columns(self, cols):
        return FakeDataset([{c: r[c] for c in cols} for r in self.rows])

    def select(self, idx):
        return FakeDataset([self.rows[i] for i in idx])

    def shuffle(self, seed):
        rows = self.rows[:]
        random.Random(seed).shuffle(rows)
        return FakeDataset(rows)

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)


class HoldoutTest(unittest.TestCase):
    """报告第 12 项：验证集按书整本留出。"""
    def setUp(self):
        sys.path.insert(0, str(TRAIN))
        self.addCleanup(sys.path.remove, str(TRAIN))
        self.holdout = importlib.import_module("holdout")

    def test_eval_groups(self):
        eg = self.holdout.eval_groups
        self.assertEqual(eg({"甲": 300}), set())                         # 只有一本书：没有独立验证集
        for seed in range(20):
            got = eg({"甲": 40, "乙": 40}, seed=seed)
            self.assertEqual(len(got), 1)                                # 至少留一本给训练
        got = eg({"大书": 1000, "乙": 10, "丙": 12, "丁": 9})
        self.assertNotIn("大书", got)                                    # 整本留出太浪费的书留在训练里
        self.assertTrue(got)
        self.assertEqual(eg({"大书": 1000, "中书": 600}), {"中书"})        # 都太大时挑最小的
        self.assertEqual(self.holdout.group_of({"source": "老导出#12"}), "老导出")
        self.assertEqual(self.holdout.group_of({"group": "书甲", "source": "书乙#1"}), "书甲")

    def test_split_by_book_never_shares_a_book(self):
        stub = {"unsloth": types.SimpleNamespace(FastLanguageModel=None),
                "datasets": types.SimpleNamespace(load_dataset=None),
                "trl": types.SimpleNamespace(SFTConfig=None, SFTTrainer=None)}
        with patch.dict(sys.modules, stub):
            sys.modules.pop("train_sft", None)
            train_sft = importlib.import_module("train_sft")
            sys.modules.pop("train_sft", None)
        rows = [dict(prompt=f"p{i}", completion="c", origin="book", source=f"{b}#{i}", group=b)
                for b, n in (("甲", 30), ("乙", 30), ("丙", 30), ("丁", 300)) for i in range(n)]
        with patch("builtins.print"):
            tr, ev = train_sft.split_by_book(FakeDataset(rows), None, max_eval=20)
        books = lambda d: {r["group"] for r in d}                       # noqa: E731
        self.assertTrue(books(ev))
        self.assertFalse(books(tr) & books(ev))
        self.assertLessEqual(len(ev), 20)
        self.assertEqual(len(tr), sum(1 for r in rows if r["group"] not in books(ev)))   # 留出的书没抽进验证集的也不进训练
        # 另给验证数据：它里面的书从训练数据里拿掉
        given = FakeDataset([dict(prompt="x", completion="c", origin="book", source="乙#1", group="乙")])
        with patch("builtins.print"):
            tr, ev = train_sft.split_by_book(FakeDataset(rows), given, max_eval=20)
        self.assertNotIn("乙", books(tr))
        self.assertEqual(len(ev), 1)
        # 只有一本书：没有验证集，全部拿来训练
        with patch("builtins.print"):
            tr, ev = train_sft.split_by_book(FakeDataset(rows[:30]), None, max_eval=20)
        self.assertIsNone(ev)
        self.assertEqual(len(tr), 30)


class VerdictTest(unittest.TestCase):
    def test_close_to_human_needs_the_whole_range(self):
        """报告第 13 项：差值一样是 -0.4，只是范围变了，结论不能从“有差距”变成“很接近”。"""
        from novel_blind_eval import stats
        self.assertEqual(stats.verdict_vs_human(-0.4, -0.6, -0.2), "和真人还有差距")
        self.assertTrue(stats.verdict_vs_human(-0.4, -1.1, 0.3).startswith("还说不准"))
        self.assertTrue(stats.verdict_vs_human(-0.4, -0.85, 0.05).startswith("还说不准"))   # 下限还差 0.85，不能算接近
        self.assertEqual(stats.verdict_vs_human(-0.1, -0.4, 0.3), "已经和真人很接近")


if __name__ == "__main__":
    unittest.main()
