"""发题凭证：票要对得上发给这位读者的题；阅读时间按服务端算；原样重发返回原结果；揭晓过、下线的文章不能再计票。
另外：擂台配对只剩上一个情境能比时照样发出来，不误报“比完了”。"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())       # 单独跑这个文件时，不碰真正的数据目录
os.environ.setdefault("ADMIN_TOKEN", "test-token")

from renwei import arena, config, db, server  # noqa: E402


class Client:
    def __init__(self, base):
        try:
            from account_fixture import reader_session
        except ModuleNotFoundError:
            from tests.account_fixture import reader_session
        self.base = base
        self.cookie, self.csrf, self._pid = reader_session()

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Cookie": self.cookie, "X-CSRF-Token": self.csrf})
        try:
            with urllib.request.urlopen(req) as r:
                sc = r.headers.get("Set-Cookie")
                if sc:
                    self.cookie = sc.split(";")[0]
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    @property
    def pid(self):
        return self._pid


def age(seconds=120):
    """把还没提交的发题记录往前拨，假装读者读了这么久。"""
    with db.write(), db.connect() as c:
        c.execute("UPDATE issues SET issued_at=issued_at-? WHERE used_at IS NULL", (seconds,))


class VoteBindingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in dict(DB_PATH=Path(tmp.name) / "votes.db", PRIVATE=False, ACCESS_TOKEN="", ARENA_REVEAL=True,
                                REVEAL_AFTER=3, REVEAL_DETAIL="kind", ARENA_MIN_SECONDS=20, JUDGE_MIN_SECONDS=10, RATE_LIMIT_PER_MIN=100000).items():
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        arena._cache.clear()
        db.init()
        # 3 个情境 × （真人、写法 A、写法 B）各一篇
        with db.write(), db.connect() as c:
            self.h = db.human_variant_id(c)
            self.va = c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt','写法 A','approved')").lastrowid
            self.vb = c.execute("INSERT INTO variants(kind,name,status) VALUES('prompt','写法 B','approved')").lastrowid
            self.prem = [c.execute("INSERT INTO premises(text) VALUES(?)", (f"情境{i}",)).lastrowid for i in range(3)]
            self.t = {(p, v): c.execute("INSERT INTO texts(premise_id,variant_id,content) VALUES(?,?,?)",
                                        (p, v, f"情境{p}写法{v}。她推开门，屋里一股霉味。")).lastrowid
                      for p in self.prem for v in (self.h, self.va, self.vb)}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def count(self, table):
        with db.connect() as c:
            return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def issue(self, pid, mode, a, b=0):
        """模拟另一个标签页先领到了这道题。"""
        with db.write(), db.connect() as c:
            db.issue(c, pid, mode, a, b)

    def battle(self, c):
        s, r = c.call("GET", "/api/battle")
        self.assertEqual(s, 200, r)
        return r["battle"]["a"]["id"], r["battle"]["b"]["id"]

    def test_vote_needs_issue(self):
        c = Client(self.base)
        c.call("GET", "/api/me")                                   # 有读者 Cookie，但没领过题
        a, b = self.t[(self.prem[0], self.h)], self.t[(self.prem[0], self.va)]
        s, r = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 410, r)
        s, r = c.call("POST", "/api/judge", {"text_id": a, "human": 1, "read": 0, "seconds": 60})
        self.assertEqual(s, 410, r)
        self.assertEqual((self.count("battles"), self.count("judgments")), (0, 0))
        # 领过 (a, b)，交的是 (b, a)：左右对不上也不行
        a, b = self.battle(c)
        age()
        s, r = c.call("POST", "/api/battle", {"a": b, "b": a, "winner": "a", "seconds": 60})
        self.assertEqual(s, 410, r)
        s, r = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 200, r)

    def test_reading_time_is_measured_by_server(self):
        c = Client(self.base)
        a, b = self.battle(c)
        s, v = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 200, v)
        self.assertFalse(v["counted"])                             # 刚领题就交，报 60 秒也不算
        a, b = self.battle(c)
        age(120)
        s, v = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertTrue(v["counted"])
        a, b = self.battle(c)
        age(30)
        s, v = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 3600})
        self.assertTrue(v["counted"])
        with db.connect() as conn:
            secs = [r["seconds"] for r in conn.execute("SELECT seconds FROM battles ORDER BY id")]
        self.assertEqual(secs[:2], [0, 60])
        self.assertTrue(30 <= secs[2] <= 35, secs)                 # 报 3600 秒，只记服务端量到的 30 秒左右
        s, r = c.call("GET", "/api/next")
        s, j = c.call("POST", "/api/judge", {"text_id": r["text"]["id"], "human": 0, "read": 0, "seconds": 999})
        self.assertEqual(s, 200, j)
        with db.connect() as conn:
            self.assertLess(conn.execute("SELECT seconds FROM judgments").fetchone()[0], 5)

    def test_concurrent_tabs_receive_the_same_outstanding_question(self):
        from concurrent.futures import ThreadPoolExecutor
        reader = Client(self.base)
        for path, mode in (("/api/next", "judge"), ("/api/battle", "battle")):
            gate = threading.Barrier(4)
            def request():
                gate.wait(timeout=5)
                return reader.call("GET", path)
            with ThreadPoolExecutor(4) as pool:
                responses = list(pool.map(lambda _: request(), range(4)))
            self.assertTrue(all(status == 200 for status, _ in responses), responses)
            if mode == "judge":
                ids = {r["text"]["id"] for _, r in responses}
            else:
                ids = {(r["battle"]["a"]["id"], r["battle"]["b"]["id"]) for _, r in responses}
            self.assertEqual(len(ids), 1)
            with db.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM issues WHERE participant_id=? AND mode=? AND used_at IS NULL",
                                              (reader.pid, mode)).fetchone()[0], 1)

    def test_same_request_twice_returns_original_result(self):
        c = Client(self.base)
        a, b = self.battle(c)
        age()
        with db.connect() as conn:
            quote = conn.execute("SELECT content FROM texts WHERE id=?", (a,)).fetchone()[0][:6]
        body = {"a": a, "b": b, "winner": "b", "ai_guess": "a", "seconds": 60,
                "highlights": [{"side": "a", "quote": quote, "kind": "ai"}]}
        s1, v1 = c.call("POST", "/api/battle", body)
        s2, v2 = c.call("POST", "/api/battle", body)               # 网络断了，原样重发
        self.assertEqual((s1, s2), (200, 200), (v1, v2))
        self.assertEqual(v1, v2)
        self.assertEqual(v1["winner"], "b")
        self.assertEqual((self.count("battles"), self.count("highlights")), (1, 1))
        s, _ = c.call("POST", "/api/battle", dict(body, winner="a"))           # 想改票
        self.assertEqual(s, 409)
        s, _ = c.call("POST", "/api/battle", dict(body, a=b, b=a))             # 换左右再投一次
        self.assertEqual(s, 409)
        self.assertEqual(self.count("battles"), 1)
        # 单篇打分同样
        s, r = c.call("GET", "/api/next")
        jb = {"text_id": r["text"]["id"], "human": -1, "read": 0}
        s1, j1 = c.call("POST", "/api/judge", jb)
        s2, j2 = c.call("POST", "/api/judge", jb)
        self.assertEqual((s1, s2, j1), (200, 200, j2))
        s, _ = c.call("POST", "/api/judge", dict(jb, human=2))
        self.assertEqual(s, 409)
        self.assertEqual(self.count("judgments"), 1)

    def test_fast_judgment_excluded_from_every_consumer(self):
        from renwei import growth, stats, trainset
        c = Client(self.base)
        _, issued = c.call("GET", "/api/next")
        tid = issued["text"]["id"]
        quote = issued["text"]["content"][:6]
        payload = {"text_id": tid, "human": 2, "read": 1, "seconds": 999,
                   "tags": {"bad": ["套话多"]}, "comment": "fast-only-marker",
                   "highlights": [{"quote": quote, "kind": "ai", "tags": ["套话多"]}]}
        status, result = c.call("POST", "/api/judge", payload)
        self.assertEqual(status, 200, result)
        self.assertFalse(result["counted"])
        self.assertEqual(c.call("POST", "/api/judge", payload)[1], result)
        with db.write(), db.connect() as conn:
            conn.execute("UPDATE texts SET active=0 WHERE id=?", (tid,))
        with db.connect() as conn:
            vid = conn.execute("SELECT variant_id FROM texts WHERE id=?", (tid,)).fetchone()[0]
            self.assertEqual(stats.leaderboard(conn)["totals"]["judgments"], 0)
            self.assertEqual(stats.preferences(conn)["n_judgments"], 0)
            self.assertEqual(stats.feedback(conn, vid)["n"], 0)
            self.assertEqual(stats.highlights(conn, vid), [])
            self.assertEqual(growth.reward(conn, c.pid)["ratings"], 0)
            self.assertEqual(trainset.text_scores(conn, 1), [])
        _, issued = c.call("GET", "/api/next")
        age()
        status, result = c.call("POST", "/api/judge", {"text_id": issued["text"]["id"],
                                                      "human": 1, "read": 1, "seconds": 60})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["counted"])
        with db.connect() as conn:
            self.assertEqual(stats.leaderboard(conn)["totals"]["judgments"], 1)
            self.assertEqual(growth.reward(conn, c.pid)["ratings"], 1)
            self.assertEqual(trainset.text_scores(conn, 1), [])  # 在测文章仍不导出训练
        with db.write(), db.connect() as conn:
            conn.execute("UPDATE texts SET active=0 WHERE id=?", (issued["text"]["id"],))
        with db.connect() as conn:
            self.assertEqual([t["id"] for t in trainset.text_scores(conn, 1)], [issued["text"]["id"]])

    def test_revealed_text_cannot_be_counted_again(self):
        c = Client(self.base)
        a, b = self.battle(c)
        p = next(k[0] for k, v in self.t.items() if v == a)
        z = next(v for k, v in self.t.items() if k[0] == p and v not in (a, b))
        self.issue(c.pid, "battle", a, z)                          # 另一个标签页在投票前领到了 (a, z)
        self.issue(c.pid, "judge", a)                              # 单篇打分页也领到了 a
        q = next(x for x in self.prem if x != p)
        other, other2 = self.t[(q, self.h)], self.t[(q, self.va)]
        self.issue(c.pid, "battle", other, other2)                 # 第三个标签页领到的是别的情境
        age()
        s, v = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 200, v)
        s, r = c.call("POST", "/api/battle", {"a": a, "b": z, "winner": "a", "seconds": 60})
        self.assertEqual(s, 410, r)                                # a 已经揭晓过了
        s, r = c.call("POST", "/api/judge", {"text_id": a, "human": 2, "read": 1, "seconds": 60})
        self.assertEqual(s, 410, r)
        s, r = c.call("POST", "/api/battle", {"a": other, "b": other2, "winner": "b", "seconds": 60})
        self.assertEqual(s, 200, r)                                # 互不相干的两场都算
        self.assertTrue(r["counted"])
        self.assertEqual((self.count("battles"), self.count("judgments")), (2, 0))
        # 换个 Cookie 也不能直接投：新读者没领过这道题
        s, r = Client(self.base).call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 410, r)

    def test_text_taken_offline_after_issue(self):
        c = Client(self.base)
        a, b = self.battle(c)
        age()
        with db.write(), db.connect() as conn:
            conn.execute("UPDATE texts SET archived=1, active=0 WHERE id=?", (a,))
        s, r = c.call("POST", "/api/battle", {"a": a, "b": b, "winner": "a", "seconds": 60})
        self.assertEqual(s, 410, r)
        s, r = c.call("GET", "/api/next")
        tid = r["text"]["id"]
        with db.write(), db.connect() as conn:
            conn.execute("UPDATE texts SET active=0 WHERE id=?", (tid,))
        s, r = c.call("POST", "/api/judge", {"text_id": tid, "human": 0, "read": 0})
        self.assertEqual(s, 410, r)
        self.assertEqual((self.count("battles"), self.count("judgments")), (0, 0))

    def test_pick_falls_back_to_last_premise(self):
        """报告第 4 项：只有上一个情境还剩能比的一对时，照样发它；有别的情境能比时，仍然避开上一个情境。"""
        p1, p2, p3 = self.prem
        with db.write(), db.connect() as c:
            c.execute("UPDATE texts SET active=0 WHERE premise_id IN (?,?) AND variant_id!=?", (p2, p3, self.h))
        with db.connect() as c:
            for _ in range(20):
                got = arena.pick(c, "reader-x", last_premise=p1)
                self.assertIsNotNone(got)                          # p2、p3 只剩孤零零一篇，不能配对
                self.assertEqual(got[0], p1)
        with db.write(), db.connect() as c:
            c.execute("UPDATE texts SET active=1 WHERE premise_id=?", (p2,))
        with db.connect() as c:
            self.assertTrue(all(arena.pick(c, "reader-x", last_premise=p1)[0] == p2 for _ in range(20)))


if __name__ == "__main__":
    unittest.main()
