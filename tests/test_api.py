"""运行：python -m unittest discover tests
只用标准库：启动一个假的大模型接口和网站本身，把主要流程完整走一遍。"""
import json
import re
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

def chapter(n, line="她推开门，屋里一股霉味。第{i}段。“你回来了？”他头也没抬。"):
    """造一段约 n 字的正文。"""
    paras, total, i = [], 0, 0
    while total < n:
        p = line.format(i=i) * 3
        paras.append(p)
        total += len(p)
        i += 1
    return "\n\n".join(paras)


CHAPTER = chapter(1000)
REQUESTS = []          # 假大模型收到的每次请求，测试里检查提示词拼得对不对
MODELS = []            # 每次请求用的模型名


class MockLLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append(body["messages"])
        MODELS.append(body["model"])
        last = body["messages"][-1]["content"]
        if "总结读者的选择" in last:
            out = {"choices": [{"message": {"content": json.dumps({
                "findings": ["读者靠“眼中闪过一丝”这类套话认出 AI"], "rules": ["多写动作和对话"],
                "name": "读者偏好版", "description": "照读者的选择改", "system_prompt": "你是新手作家。",
                "pre_steps": ["先写主角小传。"], "final_prefix": "", "post_steps": ["把套话改掉。"]}, ensure_ascii=False)}}]}
        elif "一张设定卡" in last or "整理这一段里交代的设定要点" in last:
            out = {"choices": [{"message": {"content": "主要人物：\n- 林舟：总在下雨天推门进屋。\n处境：\n- 刚回到家。"}}]}
        elif "禁词" in last:
            out = {"choices": []}
        elif "人物小传" in last:
            out = {"choices": [{"message": {"content": "二十六岁，嘴硬心软。"}}]}
        elif "简短要点" in last:
            out = {"choices": [{"message": {"content": "- 她回到家\n- 他没理她"}}]}
        elif "待修改的稿子" in last:
            out = {"choices": [{"message": {"content": chapter(len(last) * 0.8, "门一开，霉味扑出来。第{i}段。“回来了？”他没抬头。")}}]}
        elif "提示词工程师" in last:
            out = {"choices": [{"message": {"content": '```json\n{"name": "改进版", "description": "少写心理", '
                                                       '"system_prompt": "你是新手作家。不要用：{banned_words}", "final_prefix": ""}\n```'}}]}
        else:
            m = re.search(r"约(\d+)字", last)            # 按要求的字数写；情境里带【半】就只写一半
            n = int(m.group(1)) if m else 1000
            out = {"choices": [{"message": {"content": "好的，以下是正文：\n\n" + chapter(n // 2 if "【半】" in last else n)}}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp()
# 假大模型用系统分配的空闲端口：写死端口的话，Windows 允许两个进程同时监听同一个端口，
# 别的测试进程（比如另一个工作目录里同时在跑的测试）会把请求抢走
MOCK = ThreadingHTTPServer(("127.0.0.1", 0), MockLLM)
os.environ.update(DATA_DIR=TMP, ADMIN_TOKEN="test-token", REVEAL_AFTER="3", ACCESS_TOKEN="",
                  LLM_BASE_URL=f"http://127.0.0.1:{MOCK.server_address[1]}/v1", LLM_API_KEY="k", LLM_MODEL="mock-model",
                  EXCERPT_CHARS="300", CHAPTER_CHARS="600", CONTEXT_CHARS="500", RATE_LIMIT_PER_MIN="10000",
                  BACKUP_EVERY_HOURS="0")
os.environ.pop("DB_PATH", None)

from renwei import db, seed, server, config, novel, stats, trainset  # noqa: E402
from renwei import logs  # noqa: E402

logs.setup(console=None)          # 日志写到临时数据目录里，不打到终端


class Client:
    def __init__(self, base):
        try:
            from account_fixture import reader_session
        except ModuleNotFoundError:
            from tests.account_fixture import reader_session
        self.base = base
        self.cookie, self.csrf, self.pid = reader_session()

    def call(self, method, path, body=None, admin=False):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Cookie": self.cookie, "X-CSRF-Token": self.csrf,
                                              **({"X-Admin-Token": "test-token"} if admin else {})})
        try:
            with urllib.request.urlopen(req) as r:
                sc = r.headers.get("Set-Cookie")
                if sc:
                    self.cookie = sc.split(";")[0]
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())


def age_issues(seconds=120):
    """阅读时间从发题时算，不信客户端报的秒数。测试里不真等：把还没提交的发题记录往前拨，假装读了这么久。"""
    with db.write(), db.connect() as conn:
        conn.execute("UPDATE issues SET issued_at=issued_at-? WHERE used_at IS NULL", (seconds,))


class FlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MOCK
        threading.Thread(target=cls.mock.serve_forever, daemon=True).start()
        db.init()
        seed.seed(demo=True)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.mock.shutdown()

    def test_1_pages_and_config(self):
        c = Client(self.base)
        for p in ("/", "/try", "/results", "/submit", "/admin", "/about", "/static/app.css"):
            with urllib.request.urlopen(self.base + p) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        s, cfg = c.call("GET", "/api/config")
        self.assertEqual(s, 200)
        self.assertTrue(cfg["llm"])
        s, _ = c.call("GET", "/api/admin/overview")
        self.assertEqual(s, 403)

    def test_2_read_and_judge(self):
        c = Client(self.base)
        seen, reveals = set(), 0
        while True:
            s, r = c.call("GET", "/api/next")
            if r.get("done"):
                break
            t = r["text"]
            self.assertNotIn(t["id"], seen)
            seen.add(t["id"])
            quote = t["content"].split("\n\n")[0][:8]
            age_issues()
            s, j = c.call("POST", "/api/judge", {"text_id": t["id"], "human": -1, "read": 0, "seconds": 60, "tags": {"bad": ["AI腔", "乱写"]},
                                                 "highlights": [{"quote": quote, "kind": "ai", "tags": ["套话多"]},
                                                                {"quote": "原文里没有这句", "kind": "ai"}]})
            self.assertEqual(s, 200, j)
            reveals += "reveal" in j
        self.assertEqual(len(seen), 4)
        self.assertEqual(reveals, 1)                      # 每 3 篇揭晓一次，4 篇揭晓 1 次
        s, j = c.call("POST", "/api/judge", {"text_id": min(seen), "human": 1, "read": 1})
        self.assertEqual(s, 409)                          # 同一篇不能打两次分
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM highlights").fetchone()["n"], 4)  # 不在原文里的划线被丢掉

    def test_2b_repeated_next_returns_one_outstanding_issue(self):
        c = Client(self.base)
        s, first = c.call("GET", "/api/next")
        self.assertEqual(s, 200)
        s, again = c.call("GET", "/api/next")
        self.assertEqual(s, 200)
        self.assertEqual(again["text"]["id"], first["text"]["id"])
        s, _ = c.call("POST", "/api/judge", {"text_id": first["text"]["id"], "human": 0, "read": 0})
        self.assertEqual(s, 200)
        s, after = c.call("GET", "/api/next")
        self.assertEqual(s, 200)
        self.assertNotEqual(after.get("text", {}).get("id"), first["text"]["id"])

    def test_3_submit_approve_generate(self):
        c = Client(self.base)
        s, r = c.call("POST", "/api/variants", {"name": "论坛网友", "system_prompt": "你是在论坛发帖讲自己经历的网友。",
                                               "pre_steps": ["请先写一份主角的人物小传。"], "final_prefix": "现在你就是这个人。"})
        self.assertEqual(s, 200, r)
        vid = r["id"]
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        v = next(x for x in ov["variants"] if x["id"] == vid)
        self.assertEqual(v["status"], "pending")
        self.assertIn("{premise}", v["pre_steps"][0])   # 第一步自动补上情境
        c.call("POST", f"/api/admin/variants/{vid}/status", {"status": "approved"}, admin=True)
        pids = [p["id"] for p in ov["premises"]][:3]
        s, r = c.call("POST", f"/api/admin/variants/{vid}/generate", {"premise_ids": pids, "samples": 1}, admin=True)
        self.assertEqual(s, 200, r)
        for _ in range(100):
            s, ov = c.call("GET", "/api/admin/overview", admin=True)
            job = next(j for j in ov["jobs"] if j["id"] == r["job_id"])
            if job["status"] == "finished":
                break
            time.sleep(0.1)
        self.assertEqual(job["done"], 3)
        s, t = c.call("GET", f"/api/admin/texts?variant_id={vid}", admin=True)
        self.assertEqual(len(t["texts"]), 3)
        self.assertFalse(t["texts"][0]["content"].startswith("好的"))   # 客套话被清理掉

    def test_4_human_text_and_results(self):
        c = Client(self.base)
        s, r = c.call("POST", "/api/admin/texts", {"content": CHAPTER, "premise_text": "测试情境", "source_note": "作者授权"}, admin=True)
        self.assertEqual(s, 200, r)
        s, r = c.call("POST", "/api/admin/texts", {"content": "太短"}, admin=True)
        self.assertEqual(s, 400)
        # 几位读者各读一遍
        for _ in range(3):
            rc = Client(self.base)
            while True:
                s, n = rc.call("GET", "/api/next")
                if n.get("done"):
                    break
                with db.connect() as conn:
                    kind = conn.execute("SELECT v.kind FROM texts t JOIN variants v ON v.id=t.variant_id WHERE t.id=?",
                                        (n["text"]["id"],)).fetchone()["kind"]
                age_issues()
                rc.call("POST", "/api/judge", {"text_id": n["text"]["id"], "human": 2 if kind == "human" else -1, "read": 0, "seconds": 60})
        s, res = c.call("GET", "/api/results")
        names = [v["name"] for v in res["variants"]]
        self.assertEqual(names[0], "真人作者")
        self.assertGreater(res["totals"]["judgments"], 10)
        self.assertIn("crowd_accuracy", res["totals"])

    def test_5_export_hides_active(self):
        c = Client(self.base)
        s, pub = c.call("GET", "/api/export")
        self.assertEqual(len(pub["texts"]), 0)            # 还在测的文章不公开答案
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        vid = next(v["id"] for v in ov["variants"] if v["name"] == "基线")
        s, t = c.call("GET", f"/api/admin/texts?variant_id={vid}", admin=True)
        c.call("POST", f"/api/admin/texts/{t['texts'][0]['id']}/active", {"active": 0}, admin=True)
        s, pub = c.call("GET", "/api/export")
        self.assertEqual(len(pub["texts"]), 1)
        self.assertEqual({p["id"] for p in pub["premises"]}, {pub["texts"][0]["premise_id"]})
        self.assertTrue(all(len(j["participant_id"]) == 12 for j in pub["judgments"]))
        s, h = c.call("GET", f"/api/variants/{vid}/highlights")
        self.assertEqual(s, 200)
        s, _ = c.call("PUT", f"/api/admin/variants/{vid}", {"system_prompt": "不能覆盖旧结果"}, admin=True)
        self.assertEqual(s, 409)

    def test_6_blocked_generation(self):
        c = Client(self.base)
        s, r = c.call("POST", "/api/admin/premises", {"text": "包含禁词的情境", "genre": "测试"}, admin=True)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        vid = next(v["id"] for v in ov["variants"] if v["name"] == "新手作家")
        s, j = c.call("POST", f"/api/admin/variants/{vid}/generate", {"premise_ids": [r["id"]]}, admin=True)
        for _ in range(200):
            s, ov = c.call("GET", "/api/admin/overview", admin=True)
            job = next(x for x in ov["jobs"] if x["id"] == j["job_id"])
            if job["status"] == "finished":
                break
            time.sleep(0.1)
        self.assertEqual(job["failed"], 1)
        self.assertIn("审核", job["message"])

    def test_6b_logging(self):
        """第 6 项：出错时浏览器只拿到编号，日志里有同一个编号和完整的出错位置；模型调用失败、生成任务有记录；
        口令不进日志；访问日志只记方法、路径、状态码和耗时。"""
        from unittest.mock import patch
        c = Client(self.base)
        with patch.object(server.Handler, "api_me", side_effect=RuntimeError("内部细节 test-token")):
            s, r = c.call("GET", "/api/me")
        self.assertEqual(s, 500)
        m = re.search(r"编号 ([0-9a-f]{6})", r["error"])
        self.assertTrue(m, r)
        self.assertNotIn("内部细节", r["error"])                            # 内部细节不发给浏览器
        text = logs.path().read_text(encoding="utf-8")
        self.assertIn(f"[{m.group(1)}] GET /api/me", text)
        self.assertIn("Traceback", text)
        self.assertIn("内部细节 ***", text)                                 # 管理口令被换成 ***
        self.assertNotIn("test-token", text)
        self.assertIn("模型回了空内容", text)                               # test_6 里被内容审核拦下的那次
        self.assertRegex(text, r"生成任务 #\d+ 结束：成功 \d+ 篇")
        s, lg = c.call("GET", "/api/admin/logs?n=50", admin=True)
        self.assertTrue(any(m.group(1) in line for line in lg["lines"]))
        config.ACCESS_LOG = True
        try:
            c.call("GET", "/api/arena?genre=" + urllib.parse.quote("不该进日志"))
        finally:
            config.ACCESS_LOG = False
        for _ in range(50):                                                # 访问日志在回复发出之后才写
            tail = "\n".join(logs.tail(5))
            if "GET /api/arena 200" in tail:
                break
            time.sleep(.02)
        self.assertIn("GET /api/arena 200", tail)
        self.assertNotIn("不该进日志", tail)

    def test_7_continuation(self):
        """导入小说 → 续写情境 + 真人对照；续写提示词带前文；写完后的修改步骤生效；同情境配对统计。"""
        book = Path(TMP) / "测试书.txt"
        parts = []
        for i in range(1, 11):
            parts += [f"第{i}章 标题{i}", "求月票！"] + [f"第{i}章的第{k}段，林舟推开门走进雨里，回头看了一眼。" * 3 for k in range(30)]
        book.write_text("\n".join(parts), encoding="gb18030")
        self.assertEqual(novel.import_book(book, 5, "测试", seed=1, log=lambda *a: None), 5)
        self.assertEqual(novel.import_book(book, 5, "测试", seed=1, log=lambda *a: None), 3)  # 只剩 3 章没导入过
        with db.connect() as conn:
            prem = [dict(r) for r in conn.execute("SELECT * FROM premises WHERE source LIKE '测试书#%' ORDER BY id")]
            self.assertEqual(len(prem), 8)
            self.assertTrue(all(p["context"] and p["beats"].startswith("- ") for p in prem))
            self.assertNotIn("求月票", "".join(p["context"] for p in prem))
            hv = db.human_variant_id(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM texts WHERE variant_id=? AND premise_id IN (%s)"
                                          % ",".join(str(p["id"]) for p in prem), (hv,)).fetchone()["n"], 8)
        # 第 10 项：每个情境都有设定卡，整理设定卡时只给了这一章之前的章节
        self.assertTrue(all(p["bible"].startswith("主要人物") for p in prem))
        cards = [m[-1]["content"] for m in REQUESTS if "一张设定卡" in m[-1]["content"]]
        self.assertEqual(len(cards), 8)
        for q in cards:
            k = int(re.search(r"“第(\d+)章", q).group(1))                     # 要续写的是第 k 章
            body = q.split("【小说内容】")[1]
            self.assertIn(f"第{k - 1}章的第0段", body)
            self.assertFalse([j for j in range(k, 11) if f"第{j}章的第0段" in body])   # 这一章和后面的都没给
        c = Client(self.base)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        vid = next(v["id"] for v in ov["variants"] if v["name"] == "贴着前文写 + 去AI味")
        del REQUESTS[:]
        s, r = c.call("POST", f"/api/admin/variants/{vid}/generate", {"premise_ids": [p["id"] for p in prem]}, admin=True)
        for _ in range(200):
            s, ov = c.call("GET", "/api/admin/overview", admin=True)
            job = next(x for x in ov["jobs"] if x["id"] == r["job_id"])
            if job["status"] == "finished":
                break
            time.sleep(0.1)
        self.assertEqual(job["done"], 8, job)
        writes = [m for m in REQUESTS if "请接着上面的前文" in m[-1]["content"]]
        self.assertEqual(len(writes), 8)
        self.assertIn("【前文（节选）】", writes[0][-1]["content"])
        self.assertIn("【设定卡", writes[0][-1]["content"])                    # 所有写法都看得到设定卡
        self.assertIn("她回到家", writes[0][-1]["content"])
        self.assertIn("眼中闪过一丝", writes[0][0]["content"])           # {banned_words} 被替换成了禁用词表
        self.assertNotIn("{banned_words}", json.dumps(REQUESTS, ensure_ascii=False))
        s, t = c.call("GET", f"/api/admin/texts?variant_id={vid}", admin=True)
        self.assertTrue(all(x["content"].startswith("门一开") for x in t["texts"]))  # 用的是改过的稿子
        # 5 位读者把这些都读一遍：真人打高分、AI 打低分 → 同情境配对结论应是“和真人还有差距”
        pids = {p["id"] for p in prem}
        for _ in range(5):
            rc = Client(self.base)
            while True:
                s, n = rc.call("GET", "/api/next")
                if n.get("done"):
                    break
                with db.connect() as conn:
                    row = conn.execute("SELECT v.kind FROM texts t JOIN variants v ON v.id=t.variant_id WHERE t.id=?",
                                       (n["text"]["id"],)).fetchone()
                age_issues()
                rc.call("POST", "/api/judge", {"text_id": n["text"]["id"], "human": 2 if row["kind"] == "human" else -2, "read": 0, "seconds": 60})
        s, res = c.call("GET", "/api/results")
        item = next(v for v in res["variants"] if v["id"] == vid)
        self.assertTrue(item["vs_human"]["paired"])
        self.assertEqual(item["vs_human"]["n"], len(pids))
        self.assertEqual(item["vs_human"]["verdict"], "和真人还有差距")
        self.assertIsNotNone(item["banned_per_k"])

    def test_7b_length_and_stale(self):
        """第 1 项：续写按真人章节字数写；超长章节截到上限；写短会重写一次并标记；情境改了，旧文章算过期。"""
        from renwei import llm, textutil
        c = Client(self.base)
        with db.connect() as conn:
            prem = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM premises WHERE source LIKE '测试书#%'")}
            human = {r["premise_id"]: r["full_content"] for r in conn.execute(
                "SELECT t.premise_id, t.full_content FROM texts t JOIN variants v ON v.id=t.variant_id WHERE v.kind='human'")}
            ai = [dict(r) for r in conn.execute(
                "SELECT t.* FROM texts t JOIN variants v ON v.id=t.variant_id WHERE v.name='贴着前文写 + 去AI味' AND t.premise_id IN (%s)"
                % ",".join(map(str, prem)))]
        for p in prem.values():
            self.assertEqual(p["target_chars"], textutil.nchars(human[p["id"]]))
            self.assertIn(f"约{p['target_chars']}字", llm.task_message(p))
        self.assertEqual(len(ai), len(prem))
        for t in ai:
            self.assertFalse(t["short"])
            self.assertGreater(t["chars"] / prem[t["premise_id"]]["target_chars"], 0.7)
            self.assertEqual(t["spec"], llm.spec(prem[t["premise_id"]]))

        # 超长章节：截到 CONT_MAX_CHARS，要点只从截下来的部分提炼
        old_cap, config.CONT_MAX_CHARS = config.CONT_MAX_CHARS, 1500
        try:
            book = Path(TMP) / "长章节.txt"
            book.write_text("\n".join(sum(([f"第{i}章 长", *[f"第{i}章第{k}段，雨一直下，林舟没有回头，脚步声越来越远。" * 2 for k in range(60)]]
                                            for i in range(1, 7)), [])), encoding="utf-8")
            del REQUESTS[:]
            self.assertEqual(novel.import_book(book, 2, "测试", seed=3, log=lambda *a: None), 2)
        finally:
            config.CONT_MAX_CHARS = old_cap
        with db.connect() as conn:
            for r in conn.execute("SELECT p.target_chars, t.full_content FROM premises p JOIN texts t ON t.premise_id=p.id "
                                  "WHERE p.source LIKE '长章节#%'"):
                self.assertLessEqual(r["target_chars"], 1500)
                self.assertEqual(textutil.nchars(r["full_content"]), r["target_chars"])
        beats_reqs = [m[-1]["content"] for m in REQUESTS if "简短要点" in m[-1]["content"]]
        self.assertEqual(len(beats_reqs), 2)
        self.assertTrue(all("第59段" not in b for b in beats_reqs))         # 上限之后的段落没给模型看

        # 写短：模型只写一半 → 重写一次，还是短就标记
        with db.write(), db.connect() as conn:
            pid = conn.execute("INSERT INTO premises(text,genre,context,beats,target_chars,created_at) VALUES(?,?,?,?,?,?)",
                               ("短稿测试（续写）", "测试", "前文。" * 50, "- 【半】她回到家", 2000, db.now())).lastrowid
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        vid = next(v["id"] for v in ov["variants"] if v["name"] == "只代入")
        del REQUESTS[:]
        s, r = c.call("POST", f"/api/admin/variants/{vid}/generate", {"premise_ids": [pid]}, admin=True)
        self.wait_job(c, r["job_id"])
        self.assertEqual(len([m for m in REQUESTS if "请接着上面的前文" in m[-1]["content"]]), 2)
        with db.connect() as conn:
            t = conn.execute("SELECT * FROM texts WHERE premise_id=? AND variant_id=?", (pid, vid)).fetchone()
        self.assertEqual(t["short"], 1)
        self.assertLess(t["chars"], 2000 * 0.7)

        # 情境改了 → 这篇算过期
        with db.write(), db.connect() as conn:
            conn.execute("UPDATE premises SET beats=? WHERE id=?", ("- 【半】她回到家\n- 门没锁", pid))
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        v = next(x for x in ov["variants"] if x["id"] == vid)
        self.assertEqual(v["n_stale"], 1)
        self.assertEqual(v["n_short"], 1)
        self.assertEqual(next(p for p in ov["premises"] if p["id"] == pid)["n_stale"], 1)
        s, tl = c.call("GET", f"/api/admin/texts?variant_id={vid}", admin=True)
        self.assertTrue(next(x for x in tl["texts"] if x["premise_id"] == pid)["stale"])

    def wait_job(self, c, job_id):
        for _ in range(300):
            s, ov = c.call("GET", "/api/admin/overview", admin=True)
            job = next(j for j in ov["jobs"] if j["id"] == job_id)
            if job["status"] != "running":
                return job
            time.sleep(0.05)
        self.fail("生成任务没跑完")

    def test_7c_bible_backfill_and_edit(self):
        """第 10 项：run.py bible 给缺设定卡的情境补上，已有的不再调用模型；管理页改了设定卡，这个情境的 AI 文章算过期。"""
        book = Path(TMP) / "测试书.txt"
        with db.write(), db.connect() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM premises WHERE source LIKE '测试书#%' ORDER BY id LIMIT 2")]
            conn.executemany("UPDATE premises SET bible='' WHERE id=?", [(i,) for i in ids])
        self.assertEqual(novel.fill_bibles([book], log=lambda *a: None), 2)
        self.assertEqual(novel.fill_bibles([book], log=lambda *a: None), 0)
        with db.connect() as conn:
            self.assertTrue(all(r["bible"] for r in conn.execute("SELECT bible FROM premises WHERE source LIKE '测试书#%'")))
        c = Client(self.base)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        before = next(p for p in ov["premises"] if p["id"] == ids[0])["n_stale"]
        s, _ = c.call("PUT", f"/api/admin/premises/{ids[0]}", {"bible": "林舟：改过的设定。"}, admin=True)
        self.assertEqual(s, 200)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        p = next(p for p in ov["premises"] if p["id"] == ids[0])
        self.assertEqual(p["bible"], "林舟：改过的设定。")
        self.assertGreater(p["n_stale"], before)                             # 改了设定卡：旧文章过期，补齐时重写
        s, pub = c.call("GET", "/api/export")
        self.assertNotIn("bible", pub["premises"][0])                         # 设定卡和前文一样不公开

    def test_8_access_token(self):
        config.ACCESS_TOKEN, config.PRIVATE = "reader-pass", True
        try:
            c = Client(self.base)
            s, _ = c.call("GET", "/api/config")
            self.assertEqual(s, 200)                                   # 配置不用口令（前端要靠它知道是私有模式）
            s, _ = c.call("GET", "/api/next")
            self.assertEqual(s, 403)
            s, _ = c.call("GET", "/api/results")
            self.assertEqual(s, 403)
            req = urllib.request.Request(self.base + "/api/next", headers={"X-Access-Token": "reader-pass", "Cookie": c.cookie})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
            s, _ = c.call("GET", "/api/admin/overview", admin=True)
            self.assertEqual(s, 200)                                   # 管理员不受读者口令限制
        finally:
            config.ACCESS_TOKEN, config.PRIVATE = "", False

    def test_9_banned_draft_backup(self):
        c = Client(self.base)
        s, b = c.call("GET", "/api/admin/banned", admin=True)
        self.assertIn("深吸一口气", b["words"])
        s, r = c.call("PUT", "/api/admin/banned", {"text": "# 注释\n霉味\n霉味\n"}, admin=True)
        self.assertEqual(r["words"], 1)
        self.assertTrue(config.BANNED_WORDS_FILE.exists())
        s, res = c.call("GET", "/api/results")
        human = next(v for v in res["variants"] if v["kind"] == "human")
        self.assertGreater(human["banned_per_k"], 0)                   # 改了词表，统计立刻跟着变
        # AI 起草改进版：存成待审核的新写法，parent 指向原写法
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        base = next(v for v in ov["variants"] if v["name"] == "基线")
        s, r = c.call("POST", f"/api/admin/variants/{base['id']}/draft", admin=True)
        self.assertEqual(s, 200, r)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        v = next(x for x in ov["variants"] if x["id"] == r["id"])
        self.assertEqual((v["status"], v["parent_id"], v["name"]), ("pending", base["id"], "改进版"))
        self.assertIn("{banned_words}", v["system_prompt"])
        drafts = [m for m in REQUESTS if "提示词工程师" in m[-1]["content"]]
        self.assertIn("像人分", drafts[-1][-1]["content"])
        # 备份和导出都落在数据目录里
        s, r = c.call("POST", "/api/admin/backup", admin=True)
        self.assertTrue(Path(r["path"]).is_relative_to(config.DATA_DIR) and Path(r["path"]).exists())
        s, r = c.call("POST", "/api/admin/export_save", admin=True)
        self.assertTrue(Path(r["path"]).is_relative_to(config.DATA_DIR))
        self.assertIn("judgments", json.loads(Path(r["path"]).read_text(encoding="utf-8")))
        self.assertTrue(config.DB_PATH.is_relative_to(config.DATA_DIR))

    def test_9b_arena(self):
        """擂台：同情境配对、不重复、揭晓、太快不计分、真人锚定 1000 分。"""
        c = Client(self.base)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        kind = {v["id"]: v["kind"] for v in ov["variants"]}
        name = {v["id"]: v["name"] for v in ov["variants"]}

        def info(tid):
            with db.connect() as conn:
                return dict(conn.execute("SELECT premise_id, variant_id FROM texts WHERE id=?", (tid,)).fetchone())

        seen, n, fast_done = set(), 0, False
        while True:
            s, r = c.call("GET", "/api/battle")
            self.assertEqual(s, 200, r)
            if r.get("done"):
                break
            age_issues()
            bt = r["battle"]
            ia, ib = info(bt["a"]["id"]), info(bt["b"]["id"])
            self.assertEqual(ia["premise_id"], ib["premise_id"])                 # 同一个情境
            self.assertNotEqual(ia["variant_id"], ib["variant_id"])               # 不同写法
            self.assertFalse({bt["a"]["id"], bt["b"]["id"]} & seen)               # 揭晓过的文章不再出现
            seen |= {bt["a"]["id"], bt["b"]["id"]}
            ha, hb = kind[ia["variant_id"]] == "human", kind[ib["variant_id"]] == "human"
            winner = "a" if ha else "b" if hb else "tie"                           # 读者总是更爱真人
            secs = 3 if not fast_done else 40
            quote = bt["a"]["content"].split("\n\n")[0][:6]
            s, v = c.call("POST", "/api/battle", {"a": bt["a"]["id"], "b": bt["b"]["id"], "winner": winner,
                                                  "ai_guess": "b" if ha else "a", "seconds": secs,
                                                  "highlights": [{"side": "a", "quote": quote, "kind": "ai"},
                                                                 {"side": "b", "quote": "不存在的句子", "kind": "ai"}]})
            self.assertEqual(s, 200, v)
            self.assertEqual(v["counted"], fast_done)                               # 第一场 3 秒：不计分
            fast_done = True
            self.assertEqual(v["reveal"]["a"]["name"], "真人作者" if ha else "AI")   # 默认只揭晓真人还是 AI
            if ha or hb:
                self.assertTrue(v["reveal"]["ai_right"])
            s, _ = c.call("POST", "/api/battle", {"a": bt["b"]["id"], "b": bt["a"]["id"], "winner": "a", "seconds": 40})
            self.assertEqual(s, 409)                                                # 同一对不能投两次（换左右也不行）
            n += 1
        self.assertGreater(n, 5)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM highlights WHERE battle_id IS NOT NULL").fetchone()["n"], n)
            self.assertEqual(conn.execute("SELECT COUNT(*) n FROM battles WHERE fast=1").fetchone()["n"], 1)
        # 再来几位读者，排名才有意义
        for _ in range(4):
            rc = Client(self.base)
            while True:
                s, r = rc.call("GET", "/api/battle")
                if r.get("done"):
                    break
                age_issues()
                bt = r["battle"]
                ha = kind[info(bt["a"]["id"])["variant_id"]] == "human"
                hb = kind[info(bt["b"]["id"])["variant_id"]] == "human"
                rc.call("POST", "/api/battle", {"a": bt["a"]["id"], "b": bt["b"]["id"], "seconds": 60,
                                                "winner": "a" if ha else "b" if hb else "tie"})   # AI 之间算平局，排名才是确定的
        s, ar = c.call("GET", "/api/arena")
        self.assertEqual(s, 200, ar)
        human = next(v for v in ar["variants"] if v["kind"] == "human")
        self.assertAlmostEqual(human["rating"], 1000, delta=0.5)                     # 真人锚定在 1000
        rated = [v for v in ar["variants"] if v["kind"] != "human" and v.get("p_beat_human") is not None and v["battles"]]
        self.assertTrue(rated)
        self.assertTrue(all(v["rating"] < 1000 and v["p_beat_human"] < 0.5 for v in rated))
        self.assertEqual(ar["variants"][0]["kind"], "human")
        self.assertEqual(ar["totals"]["fast"], 1)
        self.assertIsNotNone(ar["totals"]["left_win_rate"])
        self.assertTrue(ar["matrix"])
        s, g = c.call("GET", "/api/arena?genre=" + urllib.parse.quote("测试"))     # 按题材筛选
        self.assertEqual(g["genre"], "测试")
        s, full = c.call("GET", "/api/admin/export", admin=True)
        self.assertGreater(len(full["battles"]), n)

    def test_9bb_no_leak_between_modes(self):
        """第 2 项：单篇打分揭晓过的文章不进擂台，擂台揭晓过的文章不进单篇打分；揭晓详细程度可配置；预筛中的写法不进文章池。"""
        def text_ids(rc, path):
            s, r = rc.call("GET", path)
            if r.get("done"):
                return None
            return {r["text"]["id"]} if "text" in r else {r["battle"]["a"]["id"], r["battle"]["b"]["id"]}

        # 先在单篇里读 3 篇（每 3 篇揭晓一次），再去擂台：擂台里不会出现这 3 篇
        rc = Client(self.base)
        judged = set()
        for _ in range(3):
            ids = text_ids(rc, "/api/next")
            judged |= ids
            rc.call("POST", "/api/judge", {"text_id": ids.pop(), "human": 0, "read": 0})
        while True:
            s, r = rc.call("GET", "/api/battle")
            if r.get("done"):
                break
            self.assertFalse({r["battle"]["a"]["id"], r["battle"]["b"]["id"]} & judged)
            rc.call("POST", "/api/battle", {"a": r["battle"]["a"]["id"], "b": r["battle"]["b"]["id"], "winner": "tie", "seconds": 30})
        # 反过来：擂台里揭晓过的，单篇打分里不出现
        rc2 = Client(self.base)
        battled = set()
        for _ in range(3):
            s, r = rc2.call("GET", "/api/battle")
            battled |= {r["battle"]["a"]["id"], r["battle"]["b"]["id"]}
            rc2.call("POST", "/api/battle", {"a": r["battle"]["a"]["id"], "b": r["battle"]["b"]["id"], "winner": "a", "seconds": 30})
        while True:
            ids = text_ids(rc2, "/api/next")
            if ids is None:
                break
            self.assertFalse(ids & battled)
            rc2.call("POST", "/api/judge", {"text_id": ids.pop(), "human": 0, "read": 0})

        # 揭晓写法名
        config.REVEAL_DETAIL = "name"
        try:
            rc3 = Client(self.base)
            s, r = rc3.call("GET", "/api/battle")
            with db.connect() as conn:
                names = {row["id"]: (row["kind"], row["name"]) for row in conn.execute(
                    "SELECT t.id, v.kind, v.name FROM texts t JOIN variants v ON v.id=t.variant_id")}
            s, v = rc3.call("POST", "/api/battle", {"a": r["battle"]["a"]["id"], "b": r["battle"]["b"]["id"], "winner": "a", "seconds": 30})
            kind_a, name_a = names[r["battle"]["a"]["id"]]
            self.assertEqual(v["reveal"]["a"]["name"], "真人作者" if kind_a == "human" else name_a)
        finally:
            config.REVEAL_DETAIL = "kind"

        # 预筛中的写法（screening≠0）不进单篇、不进擂台、不上排行榜
        with db.write(), db.connect() as conn:
            if "screening" not in {row["name"] for row in conn.execute("PRAGMA table_info(variants)")}:
                conn.execute("ALTER TABLE variants ADD COLUMN screening INTEGER DEFAULT 0")
            vid = conn.execute("SELECT id FROM variants WHERE name='新手作家'").fetchone()["id"]
            hidden = {row["id"] for row in conn.execute("SELECT id FROM texts WHERE variant_id=? AND active=1", (vid,))}
            conn.execute("UPDATE variants SET screening=1 WHERE id=?", (vid,))
        try:
            self.assertTrue(hidden)
            rc4 = Client(self.base)
            while True:
                ids = text_ids(rc4, "/api/next")
                if ids is None:
                    break
                self.assertFalse(ids & hidden)
                rc4.call("POST", "/api/judge", {"text_id": ids.pop(), "human": 0, "read": 0})
            rc5 = Client(self.base)
            while True:
                s, r = rc5.call("GET", "/api/battle")
                if r.get("done"):
                    break
                self.assertFalse({r["battle"]["a"]["id"], r["battle"]["b"]["id"]} & hidden)
                rc5.call("POST", "/api/battle", {"a": r["battle"]["a"]["id"], "b": r["battle"]["b"]["id"], "winner": "tie", "seconds": 30})
            s, ar = rc5.call("GET", "/api/arena")
            self.assertNotIn(vid, [x["id"] for x in ar["variants"]])
            s, res = rc5.call("GET", "/api/results")
            self.assertNotIn(vid, [x["id"] for x in res["variants"]])
        finally:
            with db.write(), db.connect() as conn:
                conn.execute("UPDATE variants SET screening=0 WHERE id=?", (vid,))

    def test_9bc_skip(self):
        """第 8 项：跳过的这一对不再出现，两篇没揭晓、还能和别的文章配对；“情境看不懂”整个情境不再发；
        跳过不算对战；撤下情境 = 停用 + 下线它的文章。"""
        c = Client(self.base)
        with db.write(), db.connect() as conn:          # 一个只有三篇的情境：跳过 (x, y) 以后，它能发的对战一定含 x 或 y
            pid = conn.execute("INSERT INTO premises(text,genre,created_at) VALUES('跳过测试','测试',?)", (db.now(),)).lastrowid
            vids = [db.human_variant_id(conn)] + [r["id"] for r in conn.execute(
                "SELECT id FROM variants WHERE kind='prompt' AND status='approved' ORDER BY id LIMIT 2")]
            x, y, z = [conn.execute("INSERT INTO texts(premise_id,variant_id,content,created_at) VALUES(?,?,?,?)",
                                    (pid, v, chapter(400), db.now())).lastrowid for v in vids]
            before = conn.execute("SELECT COUNT(*) FROM battles").fetchone()[0]
        c.call("GET", "/api/me")                                               # 先拿到读者 Cookie
        s, e = c.call("POST", "/api/battle/skip", {"a": x, "b": y, "reason": "乱写"})
        self.assertEqual(s, 400)
        s, e = c.call("POST", "/api/battle/skip", {"a": x, "b": y, "reason": "没读完"})
        self.assertEqual(s, 410)                                               # 和投票一样，只认发给这位读者的题
        with db.write(), db.connect() as conn:                                 # 假装 (x, y) 发给过这位读者
            db.issue(conn, c.pid, "battle", x, y)
        s, e = c.call("POST", "/api/battle/skip", {"a": x, "b": y, "reason": "没读完", "seconds": "abc"})
        self.assertEqual((s, e["whole_premise"]), (200, False))
        s, e = c.call("POST", "/api/battle/skip", {"a": x, "b": y, "reason": "没读完"})
        self.assertEqual(s, 409)                                               # 这道题用掉了
        s, e = c.call("POST", "/api/battle", {"a": x, "b": y, "winner": "a", "seconds": 60})
        self.assertEqual(s, 409)                                               # 跳过的一对不能再投票计分
        dropped, again, votes = None, False, 0
        while True:
            s, r = c.call("GET", "/api/battle")
            self.assertEqual(s, 200, r)
            if r.get("done"):
                break
            bt = r["battle"]
            ids = {bt["a"]["id"], bt["b"]["id"]}
            self.assertNotEqual(ids, {x, y})                                   # 跳过的这一对不再出现
            self.assertNotEqual(bt["premise_id"], dropped)                     # 看不懂的情境整个不再出现
            again |= bool(ids & {x, y})
            if dropped is None and bt["premise_id"] != pid:
                s, e = c.call("POST", "/api/battle/skip", {"a": bt["a"]["id"], "b": bt["b"]["id"], "reason": "情境看不懂"})
                self.assertTrue(e["whole_premise"])
                dropped = bt["premise_id"]
                continue
            s, v = c.call("POST", "/api/battle", {"a": bt["a"]["id"], "b": bt["b"]["id"], "winner": "tie", "seconds": 40})
            self.assertEqual(s, 200, v)
            votes += 1
        self.assertTrue(again)                                                 # 跳过的文章没揭晓，还能和别的文章比
        self.assertIsNotNone(dropped)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM battles").fetchone()[0], before + votes)   # 跳过不算对战
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM skips").fetchone()[0], 2)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        p = next(p for p in ov["premises"] if p["id"] == dropped)
        self.assertEqual(p["skips"], {"情境看不懂": 1})
        s, full = c.call("GET", "/api/admin/export", admin=True)
        self.assertEqual(len(full["skips"]), 2)
        # 撤下：停用，并把在测的文章下线
        s, w = c.call("POST", f"/api/admin/premises/{pid}/withdraw", admin=True)
        self.assertEqual((s, w["texts"]), (200, 3))
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT active FROM premises WHERE id=?", (pid,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT SUM(active) FROM texts WHERE premise_id=?", (pid,)).fetchone()[0], 0)

    def test_9c_bradley_terry(self):
        from renwei import arena
        games = [("A", "B", 1.0)] * 80 + [("A", "B", 0.0)] * 20 + [("B", "H", 0.5)] * 50
        r = arena.to_rating(arena.fit_bt(arena.tally(games), {"A", "B", "H"}), "H")
        self.assertAlmostEqual(r["H"], 1000, delta=0.01)
        self.assertGreater(r["A"], r["B"])
        self.assertAlmostEqual(arena.win_prob(r["A"], r["B"]), 0.8, delta=0.03)   # 和实际胜率一致
        self.assertAlmostEqual(r["B"], 1000, delta=15)                            # 和真人打平 → 接近 1000

    def test_9c2_ci_by_reader(self):
        """第 3 项：范围按读者抽样。口味相反的两个人投再多票也分不出高下；30 个口味一致的人能分出；1 万票 2 秒内。"""
        from renwei import arena
        players = {"A", "B", "H"}

        def tables(votes):                       # {读者: [(i, j, s)]} → {读者: 汇总表}
            return {k: arena.tally(v) for k, v in votes.items()}

        # 两个口味完全相反的读者，各投 100 票：按票抽样的范围很窄，按读者抽样的范围应该跨过对方的分数
        votes = {"p1": [("A", "B", 1.0)] * 100 + [("A", "H", 0.5)] * 20,
                 "p2": [("A", "B", 0.0)] * 100 + [("B", "H", 0.5)] * 20}
        boots, _ = arena.bootstrap_by_reader(tables(votes), players, "H")
        a, b = sorted(boots["A"]), sorted(boots["B"])
        self.assertLess(a[int(0.025 * len(a))], b[int(0.975 * len(b)) - 1])   # A 的下限低于 B 的上限：分不出高下
        # 30 个口味一致的读者：范围正常收窄，A 明显领先
        votes = {f"q{i}": [("A", "B", 1.0)] * 7 + [("A", "B", 0.0)] * 3 + [("B", "H", 0.5)] * 4 for i in range(30)}
        boots, ranks = arena.bootstrap_by_reader(tables(votes), players, "H")
        a, b = sorted(boots["A"]), sorted(boots["B"])
        self.assertGreater(a[int(0.025 * len(a))], b[int(0.975 * len(b)) - 1])
        self.assertLess(a[-1] - a[0], 200)
        self.assertEqual(set(ranks["A"]), {1})
        # 1 万票随机数据：50 位读者、6 种写法
        import random as _r
        rng = _r.Random(3)
        vs = ["H", "v1", "v2", "v3", "v4", "v5"]
        votes = {f"r{i}": [(x, y, rng.choice((1.0, 0.0, 0.5))) for x, y in (rng.sample(vs, 2) for _ in range(200))]
                 for i in range(50)}
        t0 = time.time()
        arena.bootstrap_by_reader(tables(votes), set(vs), "H")
        self.assertLess(time.time() - t0, 2.0)

    def test_9c3_few_readers_no_ci(self):
        """读者不到 ARENA_MIN_READERS 人时，排行榜和单篇打分都不给范围。"""
        from renwei import arena
        with db.connect() as conn:
            vids = [r["id"] for r in conn.execute("SELECT id FROM variants v WHERE " + db.pool(conn))]
            rows = [dict(participant_id=f"p{k % 3}", va=vids[0], vb=vids[1], winner="a" if k % 4 else "b",
                         fast=0, ai_guess="", ka="prompt", kb="prompt") for k in range(40)]
        orig = arena._battle_rows
        arena._battle_rows = lambda c, genre="": rows
        try:
            with db.connect() as conn:
                st = arena._standings(conn, "")
        finally:
            arena._battle_rows = orig
        self.assertEqual(st["totals"]["readers"], 3)
        rated = [v for v in st["variants"] if v["rating"] is not None]
        self.assertTrue(rated)
        self.assertFalse(any("ci" in v or "rank_range" in v for v in rated))

    def test_9d_summarize_and_models(self):
        """读者偏好 → 总结成新写法；管理员编辑 / 复制写法；写法用自己的模型。"""
        c = Client(self.base)
        s, r = c.call("GET", "/api/admin/preferences", admin=True)
        p = r["prefs"]
        self.assertGreaterEqual(p["n_ai_judgments"], server.MIN_SUMMARY)
        self.assertTrue(p["ranking"] and p["ai_tells"])
        self.assertIn("AI腔", [t["tag"] for t in p["tags"] if t["kind"] == "bad"])
        s, r = c.call("POST", "/api/admin/summarize", admin=True)
        self.assertEqual(s, 200, r)
        self.assertEqual(r["findings"], ["读者靠“眼中闪过一丝”这类套话认出 AI"])
        asked = next(m for m in reversed(REQUESTS) if "总结读者的选择" in m[-1]["content"])[-1]["content"]
        self.assertIn(p["ranking"][0]["name"], asked)                       # 得分最高的写法交给了模型
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        v = next(x for x in ov["variants"] if x["id"] == r["id"])
        self.assertEqual((v["status"], v["parent_id"], v["name"]), ("pending", p["ranking"][0]["id"], "读者偏好版"))
        self.assertIn("{premise}", v["pre_steps"][0])
        self.assertIn("{draft}", v["post_steps"][0])
        s, r2 = c.call("GET", "/api/admin/preferences", admin=True)
        self.assertEqual(r2["summaries"][0]["variant_id"], r["id"])
        self.assertEqual(r2["summaries"][0]["rules"], ["多写动作和对话"])
        # 编辑
        s, _ = c.call("PUT", f"/api/admin/variants/{v['id']}", {"name": "读者偏好版 2", "base_url": "ftp://x"}, admin=True)
        self.assertEqual(s, 400)
        s, _ = c.call("PUT", f"/api/admin/variants/{v['id']}", {"name": "读者偏好版 2"}, admin=True)
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        self.assertEqual(next(x for x in ov["variants"] if x["id"] == v["id"])["name"], "读者偏好版 2")
        # 复制成一种空写法，用“自己训练的模型”（这里还是假接口，换个模型名）生成
        s, r = c.call("POST", "/api/admin/variants", {"kind": "prompt", "name": "训练出的模型", "parent_id": v["id"],
                                                      "model": "trained-model", "base_url": config.LLM_BASE_URL}, admin=True)
        self.assertEqual(s, 200, r)
        s, j = c.call("POST", f"/api/admin/variants/{r['id']}/generate", {"premise_ids": [ov["premises"][0]["id"]]}, admin=True)
        self.assertEqual(self.wait_job(c, j["job_id"])["done"], 1)
        self.assertEqual(MODELS[-1], "trained-model")
        s, t = c.call("GET", f"/api/admin/texts?variant_id={r['id']}", admin=True)
        self.assertEqual(t["texts"][0]["model"], "trained-model")
        s, pub = c.call("GET", "/api/variants")
        self.assertNotIn("base_url", pub["variants"][0])                     # 接口地址不公开

    def test_9e_export_train(self):
        """导出训练数据：训练书 → SFT；评测书跳过；读者的选择 → DPO；高分 AI 文章 → 蒸馏。"""
        book = Path(TMP) / "训练书.txt"
        parts = []
        for i in range(1, 11):
            parts += [f"第{i}章 标题{i}"] + [f"第{i}章第{k}段，沈渡把伞收了，站在檐下等雨停。" * 3 for k in range(30)]
        book.write_text("\n".join(parts), encoding="utf-8")
        files = [book, Path(TMP) / "测试书.txt"]
        n_beats = lambda: sum("简短要点" in m[-1]["content"] for m in REQUESTS)  # noqa: E731
        before = n_beats()
        with db.write(), db.connect() as conn:
            active_ids = [r[0] for r in conn.execute("SELECT id FROM texts WHERE active=1")]
            conn.execute("UPDATE texts SET active=0 WHERE active=1")
        def restore_active():
            with db.write(), db.connect() as conn:
                conn.executemany("UPDATE texts SET active=1 WHERE id=?", [(i,) for i in active_ids])
        self.addCleanup(restore_active)
        out = trainset.run(files, min_human=-3, log=lambda *a: None)
        self.assertEqual(n_beats() - before, 8)                              # 第 3～10 章各概括一次
        read = lambda f: [json.loads(x) for x in (out / f).read_text(encoding="utf-8").splitlines()]  # noqa: E731
        sft, dpo = read("sft.jsonl"), read("dpo.jsonl")
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((man["books"], sorted(man["eval_books"])), (["训练书"], ["测试书", "长章节"]))   # 导入过擂台的书不拿来训练
        books = [r for r in sft if r["origin"] == "book"]
        self.assertEqual(len(books), 8)
        self.assertIn("【前文（节选）】", books[0]["prompt"][0]["content"])
        self.assertIn("她回到家", books[0]["prompt"][0]["content"])
        self.assertTrue(books[0]["completion"][0]["content"].startswith("第3章第0段"))
        self.assertTrue(all(set(r) == {"prompt", "completion", "origin", "source", "group"} for r in sft))
        self.assertEqual({r["group"] for r in books}, {"训练书"})              # 按书切验证集用
        self.assertTrue(all(r["group"] in ("测试书", "长章节") or r["group"].startswith("情境#") for r in sft if r["origin"] == "distill"))
        self.assertTrue(any(r["origin"] == "distill" for r in sft))
        self.assertTrue(dpo and all(r["margin"] >= 0.5 for r in dpo))
        human_first = [r for r in dpo if r["origin"].startswith("真人 > ")]
        self.assertTrue(human_first)                                         # 续写情境里读者给真人高分、AI 低分
        self.assertTrue(set(man["used_premises"]) >= {r["premise_id"] for r in dpo})
        # 剧情要点有缓存，再导一次不用重新概括；--no-beats 只给前文
        before = n_beats()
        out = trainset.run([book], beats=False, log=lambda *a: None)
        self.assertEqual(n_beats(), before)
        self.assertNotIn("下一章要发生的事", read("sft.jsonl")[0]["prompt"][0]["content"])
        trainset.run([book], log=lambda *a: None)
        self.assertEqual(n_beats(), before)

    def test_9z_upgrade_old_db(self):
        """用旧版本建的数据库直接启动：补列、回填字数和指纹，老文章、老票都还在。"""
        import sqlite3
        from renwei import llm
        old = Path(TMP) / "old.db"
        conn = sqlite3.connect(old)
        conn.executescript("""
        CREATE TABLE premises(id INTEGER PRIMARY KEY, text TEXT NOT NULL, genre TEXT DEFAULT '', context TEXT DEFAULT '',
          beats TEXT DEFAULT '', source TEXT DEFAULT '', active INTEGER DEFAULT 1, created_at TEXT);
        CREATE TABLE variants(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, description TEXT DEFAULT '',
          system_prompt TEXT DEFAULT '', pre_steps TEXT DEFAULT '[]', final_prefix TEXT DEFAULT '', post_steps TEXT DEFAULT '[]',
          author TEXT DEFAULT '', parent_id INTEGER, status TEXT DEFAULT 'pending', participant_id TEXT, created_at TEXT);
        CREATE TABLE texts(id INTEGER PRIMARY KEY, premise_id INTEGER, variant_id INTEGER NOT NULL, content TEXT NOT NULL,
          full_content TEXT DEFAULT '', source_note TEXT DEFAULT '', model TEXT DEFAULT '', active INTEGER DEFAULT 1, created_at TEXT);
        CREATE TABLE judgments(id INTEGER PRIMARY KEY, participant_id TEXT NOT NULL, text_id INTEGER NOT NULL, human INTEGER NOT NULL,
          read INTEGER NOT NULL, tags TEXT DEFAULT '{}', comment TEXT DEFAULT '', seconds INTEGER DEFAULT 0, seq INTEGER, created_at TEXT,
          UNIQUE(participant_id, text_id));
        CREATE TABLE highlights(id INTEGER PRIMARY KEY, judgment_id INTEGER NOT NULL, text_id INTEGER NOT NULL,
          participant_id TEXT NOT NULL, quote TEXT NOT NULL, kind TEXT NOT NULL, tags TEXT DEFAULT '[]', comment TEXT DEFAULT '');
        INSERT INTO variants(id,kind,name,status) VALUES(1,'human','真人作者','approved'),(2,'prompt','基线','approved');
        INSERT INTO premises(id,text) VALUES(1,'普通情境');
        INSERT INTO premises(id,text,context,beats) VALUES(2,'续写情境','前文……','- 发生了事');
        INSERT INTO texts(premise_id,variant_id,content,full_content) VALUES(1,2,'AI 写的普通','AI 写的普通情境全文'),
          (2,1,'真人片段','真人这一章的全文共十二个字'),(2,2,'AI 续写','AI 按旧规则写的续写');
        INSERT INTO judgments(participant_id,text_id,human,read) VALUES('p1',1,1,0);
        """)
        conn.commit()
        conn.close()
        saved = config.DB_PATH
        config.DB_PATH = old
        try:
            db.init()
            db.init()                                            # 再跑一次也不出错
            with db.connect() as conn:
                p2 = dict(conn.execute("SELECT * FROM premises WHERE id=2").fetchone())
                self.assertEqual(p2["target_chars"], len("真人这一章的全文共十二个字"))
                t = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM texts")}
                self.assertEqual(t[1]["chars"], len("AI写的普通情境全文"))
                self.assertEqual(t[1]["spec"], llm.spec(dict(conn.execute("SELECT * FROM premises WHERE id=1").fetchone())))
                self.assertEqual(t[3]["spec"], "")                   # 续写的旧文章没有指纹 → 算过期
                self.assertEqual(llm.health(conn)["variants"][2]["n_stale"], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM judgments").fetchone()[0], 1)
                self.assertTrue(conn.execute("SELECT name FROM sqlite_master WHERE name='battles'").fetchone())
                self.assertTrue(conn.execute("SELECT name FROM sqlite_master WHERE name='skips'").fetchone())
                self.assertTrue(conn.execute("SELECT name FROM sqlite_master WHERE name='trial_runs'").fetchone())
                self.assertTrue(conn.execute("SELECT name FROM sqlite_master WHERE name='contributions'").fetchone())
                self.assertEqual(p2["bible"], "")
                v0 = db.get_meta(conn, "data_version")
                conn.execute("INSERT INTO judgments(participant_id,text_id,human,read) VALUES('p2',1,0,0)")
                self.assertNotEqual(db.get_meta(conn, "data_version"), v0)   # 老库也装上了触发器：有新票，排行榜就重算
                self.assertEqual(stats.leaderboard(conn)["totals"]["judgments"], 2)
        finally:
            config.DB_PATH = saved

    def test_z_growth_loop_trial_rating_and_contribution(self):
        """试用只给预览；评价或授权上传后，服务端解锁完整结果并进入管理审核。"""
        c = Client(self.base)
        s, g = c.call("GET", "/api/growth")
        self.assertEqual(s, 200, g)
        self.assertFalse(g["reward"]["unlocked"])
        s, trial = c.call("POST", "/api/trial", {"source": CHAPTER, "genre": "测试", "save_input": False})
        self.assertEqual(s, 200, trial)
        self.assertTrue(trial["preview"])
        with db.connect() as conn:
            raw = conn.execute("SELECT source_text FROM trial_runs WHERE id=?", (trial["id"],)).fetchone()
            self.assertEqual(raw["source_text"], "")
        s, locked = c.call("GET", "/api/trials/" + trial["id"])
        self.assertEqual(s, 403, locked)
        for _ in range(config.TRIAL_RATINGS_REQUIRED):
            s, nxt = c.call("GET", "/api/next")
            self.assertFalse(nxt.get("done"))
            age_issues()
            s, judged = c.call("POST", "/api/judge", {"text_id": nxt["text"]["id"], "human": 1, "read": 0, "seconds": 60})
            self.assertEqual(s, 200, judged)
        s, full = c.call("GET", "/api/trials/" + trial["id"])
        self.assertEqual(s, 200, full)
        self.assertIn("steps", full["algorithm"])
        self.assertIn("prompt_template", full["algorithm"])
        self.assertGreater(len(full["content"]), len(trial["preview"]))

        u = Client(self.base)
        s, bad = u.call("POST", "/api/contributions", {"content": CHAPTER, "rights_confirmed": False})
        self.assertEqual(s, 400, bad)
        s, uploaded = u.call("POST", "/api/contributions", {"title": "我的片段", "genre": "测试",
                                                               "content": CHAPTER, "rights_confirmed": True})
        self.assertEqual(s, 200, uploaded)
        self.assertTrue(uploaded["reward"]["unlocked"])
        s, items = c.call("GET", "/api/admin/contributions", admin=True)
        self.assertEqual(s, 200, items)
        self.assertTrue(any(x["id"] == uploaded["id"] and x["status"] == "pending" for x in items["items"]))
        s, _ = c.call("POST", f"/api/admin/contributions/{uploaded['id']}", {"status": "accepted"}, admin=True)
        self.assertEqual(s, 200)
        s, limited = u.call("POST", "/api/contributions", {"content": CHAPTER, "rights_confirmed": True})
        self.assertEqual(s, 429, limited)
        s, public = c.call("GET", "/api/export")
        self.assertEqual(s, 200)
        self.assertEqual(public["contributions"], [])
        s, private = c.call("GET", "/api/admin/export", admin=True)
        self.assertEqual(s, 200)
        self.assertTrue(any(x["id"] == uploaded["id"] and x["content"] == CHAPTER for x in private["contributions"]))
        s, ov = c.call("GET", "/api/admin/overview", admin=True)
        self.assertGreaterEqual(ov["growth"]["trials"], 1)
        self.assertGreaterEqual(ov["growth"]["contributions"], 1)


if __name__ == "__main__":
    unittest.main()
