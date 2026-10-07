"""统计回归：按读者抽样、逐篇等权、样本稀疏与作废后的缓存。"""
import sqlite3
import unittest
from unittest.mock import patch

from novel_blind_eval import arena, config, db, stats


class StatisticsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "STORAGE_BACKEND", "local"))
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        self.c.executemany("INSERT INTO variants(id,kind,name,status) VALUES(?,?,?,'approved')",
                           [(1, "human", "真人"), (2, "prompt", "写法 A"), (3, "prompt", "写法 B")])
        self.addCleanup(self.c.close)
        self.threshold = patch.object(config, "ARENA_MIN_READERS", 5)
        self.threshold.start()
        self.addCleanup(self.threshold.stop)
        stats._cache.update(key=None, value=None)
        arena._cache.clear()

    def judgments(self, readers, premises=6):
        for p in range(premises):
            self.c.execute("INSERT INTO premises(id,text) VALUES(?,?)", (p + 1, f"情境{p}"))
            for v in (1, 2):
                tid = self.c.execute("INSERT INTO texts(variant_id,premise_id,content) VALUES(?,?,?)",
                                     (v, p + 1, "她推开了门。")).lastrowid
                for rd, preference in enumerate(readers):
                    self.c.execute("INSERT INTO judgments(participant_id,text_id,human,read) VALUES(?,?,?,0)",
                                   (str(rd), tid, 0 if v == 1 else preference))

    def test_each_article_keeps_equal_weight(self):
        board = stats._Board({"a": [(1, 2, 1), (2, -2, -1)], "b": [(1, 2, 1)]}, {1: (2, 1), 2: (2, 2)}, [])
        score, _, _ = board.summary(board.means([1, 1]))
        self.assertEqual(score[2], 0)          # 文章 1 被读两次（+2、+2），文章 2 一次（-2）：按文章平均是 0，不是 2/3
        repeated = stats._Board({"a": [(1, 2, 1)], "b": [(1, -2, -1)]}, {1: (2, 1)}, [])
        self.assertAlmostEqual(repeated.means([2, 1])[0], 2 / 3)    # 读者 a 这一轮被抽中两次

    def test_few_readers_never_produce_intervals(self):
        self.judgments([2, 2, -2])
        r = stats._leaderboard(self.c, [])
        a = next(v for v in r["variants"] if v["id"] == 2)
        self.assertEqual(a["readers"], 3)
        self.assertNotIn("ci", a)
        self.assertIsNone(a["vs_human"]["lo"])
        self.assertTrue(a["vs_human"]["paired"])

    def test_opposing_readers_keep_wide_intervals(self):
        self.judgments([2, 2, 2, -2, -2, -2], premises=20)
        a = next(v for v in stats._leaderboard(self.c, [])["variants"] if v["id"] == 2)
        self.assertLess(a["ci"][0], 0)
        self.assertGreater(a["ci"][1], 0)
        self.assertLess(a["vs_human"]["lo"], 0)
        self.assertGreater(a["vs_human"]["hi"], 0)

    def test_agreement_and_unpaired_fallback(self):
        self.judgments([1] * 30, premises=2)
        a = next(v for v in stats._leaderboard(self.c, [])["variants"] if v["id"] == 2)
        self.assertEqual(a["ci"], (1, 1))
        self.assertFalse(a["vs_human"]["paired"])
        self.assertEqual(a["vs_human"]["verdict"], "比真人还像人")

    def test_readers_of_other_variants_do_not_pass_threshold(self):
        self.judgments([1] * 8)
        self.c.execute("DELETE FROM judgments WHERE participant_id!='0' AND text_id IN (SELECT id FROM texts WHERE variant_id=2)")
        a = next(v for v in stats._leaderboard(self.c, [])["variants"] if v["id"] == 2)
        self.assertEqual(a["readers"], 1)
        self.assertNotIn("ci", a)
        self.assertIsNone(a["vs_human"]["lo"])

    def test_archive_and_screening_invalidate_cached_rankings(self):
        self.judgments([1] * 5)
        self.c.execute("INSERT INTO battles(participant_id,text_a,text_b,premise_id,winner,fast) VALUES('0',1,2,1,'a',0)")
        self.assertEqual(arena.standings(self.c)["totals"]["counted"], 1)
        self.assertTrue(arena.quick_ratings(self.c))
        self.assertEqual(stats.leaderboard(self.c)["totals"]["judgments"], 60)
        self.c.execute("UPDATE texts SET archived=1,active=0 WHERE variant_id=2")
        self.assertEqual(arena.standings(self.c)["totals"]["counted"], 0)
        self.assertEqual(arena.quick_ratings(self.c), {})
        self.assertEqual(stats.leaderboard(self.c)["totals"]["judgments"], 30)
        self.c.execute("ALTER TABLE variants ADD COLUMN screening INTEGER DEFAULT 0")
        self.c.execute("UPDATE variants SET screening=1 WHERE id=2")
        self.assertNotIn(2, [v["id"] for v in stats.leaderboard(self.c)["variants"]])

    def test_tally_orientation_and_missing_anchor(self):
        self.assertEqual(arena.tally([(1, 2, 1), (2, 1, 0), (1, 2, .5), (1, 1, 1)], {}), {(1, 2): [2.5, 3]})
        by_reader = {"a": arena.tally([(1, 2, 1)]), "b": arena.tally([(2, 3, 1)])}
        boots, _ = arena.bootstrap_by_reader(by_reader, {1, 2, 3}, 1, rounds=100)
        self.assertEqual(set(boots[1]), {1000})                # 真人永远是 1000
        self.assertEqual(len(boots[1]), len(boots[2]))         # 抽到真人参与的对战的轮次，2 都有分数
        self.assertLess(len(boots[3]), len(boots[1]))          # 3 只在两位读者都抽中时才和真人连通，没抽到不连累 1、2
        self.assertLess(len(boots[1]), 100)                    # 只抽中读者 b 的轮次没有真人，跳过
        empty, _ = arena.bootstrap_by_reader({}, {1, 2}, 1)
        self.assertFalse(empty)

    def test_variant_with_one_reader_gets_no_arena_interval(self):
        rows = [dict(participant_id=str(i), va=1, vb=2, winner="tie", fast=0, ai_guess="", ka="human", kb="prompt")
                for i in range(6) for _ in range(4)]
        rows += [dict(participant_id="0", va=2, vb=3, winner="a", fast=0, ai_guess="", ka="prompt", kb="prompt")]
        with patch.object(arena, "_battle_rows", return_value=rows):
            r = arena._standings(self.c, "")
        b = next(v for v in r["variants"] if v["id"] == 3)
        self.assertEqual(b["readers"], 1)
        self.assertNotIn("ci", b)
        self.assertNotIn("rank_range", b)
        # 读者少的新写法不连累别人：真人和写法 A 各有 6 位读者，照样有范围
        for vid in (1, 2):
            self.assertIn("ci", next(v for v in r["variants"] if v["id"] == vid))

    def test_isolated_variant_is_not_ranked(self):
        """和真人那组从没直接或间接交过手的写法，分数没有可比的基准：不排名，标出来。"""
        rows = [dict(participant_id=str(i), va=1, vb=2, winner="a", fast=0, ai_guess="", ka="human", kb="prompt")
                for i in range(6)]
        rows += [dict(participant_id="0", va=3, vb=4, winner="a", fast=0, ai_guess="", ka="prompt", kb="prompt")]
        self.c.execute("INSERT INTO variants(id,kind,name,status) VALUES(4,'prompt','写法 C','approved')")
        with patch.object(arena, "_battle_rows", return_value=rows):
            r = arena._standings(self.c, "")
        by = {v["id"]: v for v in r["variants"]}
        self.assertEqual(by[1]["rating"], 1000)
        self.assertIsNotNone(by[2]["rating"])
        for vid in (3, 4):
            self.assertIsNone(by[vid]["rating"])
            self.assertTrue(by[vid]["isolated"])
            self.assertEqual(by[vid]["battles"], 1)

    def test_compute_once_for_concurrent_requests(self):
        """同一时间来很多请求，排行榜只算一次，其他请求等着拿同一份结果。"""
        import tempfile
        import threading
        import time
        from pathlib import Path
        self.judgments([1] * 5)
        self.c.commit()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "board.db"
        dst = sqlite3.connect(path)
        self.c.backup(dst)
        dst.close()
        calls = []
        real = stats._leaderboard

        def slow(c, words):
            calls.append(1)
            time.sleep(.2)
            return real(c, words)
        results = []
        with patch.object(stats, "_leaderboard", side_effect=slow):
            def one():
                c = sqlite3.connect(path)
                c.row_factory = sqlite3.Row
                try:
                    results.append(stats.leaderboard(c))
                finally:
                    c.close()
            ts = [threading.Thread(target=one) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r is results[0] for r in results))


if __name__ == "__main__":
    unittest.main()
