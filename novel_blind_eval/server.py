"""网站本体：只用 Python 标准库，不需要安装任何依赖。"""
import hashlib
import threading
import hmac
import json
import mimetypes
import random
import re
import time
import uuid
import html
import os
from collections import defaultdict
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from . import arena, config, db, llm, stats, textutil

GOOD = ["像真人写的", "想知道后面", "有画面感", "人物像活人", "对话自然", "细节真实", "读着顺", "有意思", "不做作"]
BAD = ["AI腔", "辞藻堆砌", "套话多", "情绪说太白", "讲道理", "对话不像人话", "节奏太整齐", "空心动作",
       "啰嗦", "平淡无味", "像流水账", "太赶", "不合逻辑", "看不懂", "结尾硬拗"]
PAGES = {"/": "arena.html", "/read": "index.html", "/results": "results.html", "/submit": "submit.html", "/admin": "admin.html", "/settings": "settings.html", "/about": "about.html"}

_rate = defaultdict(list)


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


class Deferred:
    """Run network work after the request's database connection has released its lock."""
    def __init__(self, action):
        self.action = action
        if config.STORAGE_BACKEND == "drive":
            from .cloud import store
            store.begin_task()

    def run(self):
        try:
            return self.action()
        finally:
            if config.STORAGE_BACKEND == "drive":
                from .cloud import store
                store.end_task()


def need(cond, msg, status=400):
    if not cond:
        raise ApiError(status, msg)


def clip(s, n):
    return str(s or "").strip()[:n]


class Handler(BaseHTTPRequestHandler):
    server_version = "novel-blind-eval"

    # ------------------------------------------------------------ 基础
    def log_message(self, fmt, *args):
        pass

    def client_ip(self):
        if config.TRUST_PROXY and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[-1].strip()
        return self.client_address[0]

    def rate_ok(self):
        ip, t = self.client_ip(), time.time()
        q = [x for x in _rate[ip] if t - x < 60]
        q.append(t)
        _rate[ip] = q
        if len(_rate) > 5000:                      # 清掉一分钟没来过的 IP，免得越积越多
            for k in [k for k, v in _rate.items() if not v or t - v[-1] >= 60]:
                _rate.pop(k, None)
        return len(q) <= config.RATE_LIMIT_PER_MIN

    def send_json(self, obj, status=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        limit = 180 * 1024 * 1024 if self.path in ("/api/admin/system/import", "/api/admin/system/restore") and self.is_admin() else config.MAX_BODY
        need(0 <= n <= limit, "内容太大", 413)
        if not n:
            return {}
        try:
            value = json.loads(self.rfile.read(n).decode("utf-8"))
            need(isinstance(value, dict), "请求内容必须是对象")
            return value
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "格式不对")

    def participant(self, c):
        jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        # Preserve readers' voting history when upgrading from the original cookie name.
        cookie = jar.get("novel-blind-eval_pid") or jar.get("rw_pid")
        pid = cookie.value if cookie else ""
        set_cookie = "novel-blind-eval_pid" not in jar
        if not re.fullmatch(r"[0-9a-f]{32}", pid or "") or not c.execute("SELECT 1 FROM participants WHERE id=?", (pid,)).fetchone():
            pid = uuid.uuid4().hex
            with db.tx(c):
                c.execute("INSERT INTO participants(id,created_at,last_seen) VALUES(?,?,?)", (pid, db.now(), db.now()))
            set_cookie = True
        if set_cookie:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self._set_cookie = f"novel-blind-eval_pid={pid}; Path=/; Max-Age=63072000; HttpOnly; SameSite=Lax{secure}"
        return pid

    def is_admin(self):
        tok = self.headers.get("X-Admin-Token", "")
        return bool(tok) and hmac.compare_digest(tok.encode(), config.ADMIN_TOKEN.encode())

    def has_access(self):
        """私有部署（设了 ACCESS_TOKEN）时，读者要带上读者口令；管理员口令也算。"""
        if not config.PRIVATE or self.is_admin():
            return True
        tok = self.headers.get("X-Access-Token", "")
        return bool(tok) and hmac.compare_digest(tok.encode(), config.ACCESS_TOKEN.encode())

    # ------------------------------------------------------------ 分发
    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def dispatch(self, method):
        from . import cloud, drive, system
        self._set_cookie = None
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            if path == "/api/health" and method == "GET":
                ready = config.STORAGE_BACKEND != "drive" or cloud.store.status()["ready"]
                return self.send_json({"ok": ready, "instance": os.environ.get("NOVEL_BLIND_EVAL_BOOT_ID", "")}, 200 if ready else 503)
            if path == "/api/oauth/callback" and method == "GET":
                return self.oauth_callback(parse_qs(url.query))
            if method == "GET" and (path in PAGES or path.startswith("/static/")):
                return self.static(PAGES.get(path) or path[len("/static/"):])
            need(path.startswith("/api/"), "找不到这个页面", 404)
            need(self.rate_ok(), "请求太频繁了，稍等一会儿再试", 429)
            if path.startswith("/api/admin/"):
                need(self.is_admin(), "管理口令不对", 401)
                if method != "GET" and self.headers.get("Origin"):
                    need(self.headers["Origin"] == config.PUBLIC_URL, "请求来源不匹配", 403)
            elif path != "/api/config":
                need(self.has_access(), "需要读者口令", 403)
            if path == "/api/admin/system" or path.startswith("/api/admin/system/"):
                out = system.handle(self, method, path)
            elif path == "/api/config":
                out = self.api_config(None, [], {})
            else:
                with db.connect() as c:
                    out = self.route(c, method, path, parse_qs(url.query))
            if isinstance(out, Deferred):
                out = out.run()
            headers = [("Set-Cookie", self._set_cookie)] if self._set_cookie else []
            self.send_json(out, extra_headers=headers)
        except ApiError as e:
            self.send_json({"error": e.msg}, e.status)
        except (cloud.Unavailable, drive.DriveError) as e:
            self.send_json({"error": str(e)}, 503)
        except (ValueError, TypeError):
            self.send_json({"error": "输入格式不正确，请检查填写内容"}, 400)
        except Exception as e:  # noqa: BLE001
            self.send_json({"error": "服务器操作失败，请检查云盘连接或稍后重试"}, 500)

    def oauth_callback(self, query):
        from . import cloud, credentials, drive
        jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        browser = jar["novel-blind-eval_oauth"].value if "novel-blind-eval_oauth" in jar else ""
        try:
            auth = drive.oauth.finish((query.get("state") or [""])[0], (query.get("code") or [""])[0], browser)
            with cloud.store.lock:
                if cloud.store.active_tasks or (cloud.store.memory is not None and not cloud.store.error and
                        cloud.store.memory.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone()):
                    raise cloud.Unavailable("请等后台任务结束后再授权")
                credentials.save(auth)
                cloud.store.attach(drive.Client(auth))
            message = "Google Drive 已连接。数据已从云盘载入，可以返回系统设置。"
            status = 200
        except (drive.DriveError, cloud.Unavailable, ValueError):
            message = "授权或连接未完成，请返回系统设置重新授权或重试连接。"
            status = 400
        body = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='referrer' content='no-referrer'>"
                "<title>Google Drive 授权</title><p>" + html.escape(message) + "</p><a href='/settings'>返回系统设置</a></html>").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Set-Cookie", "novel-blind-eval_oauth=; Path=/api/oauth/callback; Max-Age=0; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def static(self, name):
        f = (config.STATIC_DIR / name).resolve()
        need(f.is_relative_to(config.STATIC_DIR.resolve()) and f.is_file(), "找不到这个页面", 404)
        data = f.read_bytes()
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def route(self, c, method, path, q):
        parts = path.split("/")[2:]             # /api/a/b/c -> [a, b, c]
        key = (method, parts[0] if parts else "")
        pub = {
            ("GET", "config"): self.api_config,
            ("GET", "me"): self.api_me,
            ("POST", "me"): self.api_set_me,
            ("GET", "next"): self.api_next,
            ("POST", "judge"): self.api_judge,
            ("GET", "results"): self.api_results,
            ("GET", "variants"): self.api_variants,
            ("POST", "variants"): self.api_submit,
            ("GET", "export"): self.api_export_public,
            ("GET", "battle"): self.api_battle_next,
            ("POST", "battle"): self.api_battle_vote,
            ("GET", "arena"): self.api_arena,
        }
        if parts and parts[0] == "admin":
            return self.admin(c, method, parts[1:], q)
        if key == ("GET", "variants") and len(parts) == 3 and parts[2] == "highlights":
            return self.api_variant_highlights(c, int(parts[1]))
        need(key in pub, "没有这个接口", 404)
        return pub[key](c, parts, q)

    # ------------------------------------------------------------ 公开接口
    def api_config(self, c, parts, q):
        return dict(site_name=config.SITE_NAME, reveal_after=config.REVEAL_AFTER, good=GOOD, bad=BAD,
                    llm=llm.enabled(), private=config.PRIVATE,
                    preview=getattr(config, "PREVIEW_MODE", False),
                    arena_reveal=config.ARENA_REVEAL, arena_min_seconds=config.ARENA_MIN_SECONDS)

    def api_me(self, c, parts, q):
        pid = self.participant(c)
        p = db.row(c.execute("SELECT nickname FROM participants WHERE id=?", (pid,)).fetchone())
        n = c.execute("SELECT COUNT(*) n FROM judgments WHERE participant_id=?", (pid,)).fetchone()["n"]
        return dict(nickname=p["nickname"] if p else "", judged=n)

    def api_set_me(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        with db.tx(c):
            c.execute("UPDATE participants SET nickname=? WHERE id=?", (clip(b.get("nickname"), 20), pid))
        return {"ok": True}

    def api_next(self, c, parts, q):
        pid = self.participant(c)
        last = c.execute("SELECT t.premise_id FROM judgments j JOIN texts t ON t.id=j.text_id WHERE j.participant_id=? "
                         "ORDER BY j.id DESC LIMIT 1", (pid,)).fetchone()
        # 打过分的不再发；擂台里揭晓过的也不发（否则读者已经知道答案）
        unseen = "t.id NOT IN (SELECT text_id FROM judgments WHERE participant_id=:pid)"
        if config.ARENA_REVEAL:
            unseen += (" AND t.id NOT IN (SELECT text_a FROM battles WHERE participant_id=:pid)"
                       " AND t.id NOT IN (SELECT text_b FROM battles WHERE participant_id=:pid)")
        where = "WHERE t.active=1 AND " + db.pool(c) + " AND " + unseen
        cands = c.execute(
            "SELECT t.id, t.content, t.premise_id, (SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n "
            "FROM texts t JOIN variants v ON v.id=t.variant_id " + where +
            " ORDER BY n ASC, RANDOM() LIMIT 12", {"pid": pid}).fetchall()
        if not cands:
            return {"done": True}
        pick = next((r for r in cands if not last or r["premise_id"] != last["premise_id"]), cands[0])
        remaining = c.execute("SELECT COUNT(*) n FROM texts t JOIN variants v ON v.id=t.variant_id " + where,
                              {"pid": pid}).fetchone()["n"]
        return {"text": {"id": pick["id"], "content": pick["content"]}, "remaining": remaining}

    def api_judge(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        tid = int(b.get("text_id") or 0)
        t = c.execute("SELECT t.content FROM texts t WHERE t.id=? AND t.active=1", (tid,)).fetchone()
        need(t, "这篇文章不存在或已经下线")
        human, read = b.get("human"), b.get("read")
        need(human in (-2, -1, 0, 1, 2) and read in (-1, 0, 1), "打分不完整")
        tags = b.get("tags") or {}
        tags = {"good": [x for x in tags.get("good", []) if x in GOOD], "bad": [x for x in tags.get("bad", []) if x in BAD]}
        hls = []
        for h in (b.get("highlights") or [])[:30]:
            quote = clip(h.get("quote"), 300)
            if textutil.find_quote(t["content"], quote) and h.get("kind") in ("ai", "human", "note"):
                hls.append((quote, h["kind"], json.dumps([x for x in h.get("tags", []) if x in GOOD + BAD][:3], ensure_ascii=False),
                            clip(h.get("comment"), 500)))
        with db.tx(c):
            need(not c.execute("SELECT 1 FROM judgments WHERE participant_id=? AND text_id=?", (pid, tid)).fetchone(), "这篇已经打过分了", 409)
            seq = c.execute("SELECT COUNT(*) n FROM judgments WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
            jid = c.execute("INSERT INTO judgments(participant_id,text_id,human,read,tags,comment,seconds,seq,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (pid, tid, human, read, json.dumps(tags, ensure_ascii=False), clip(b.get("comment"), 1000),
                             max(0, min(int(b.get("seconds") or 0), 7200)), seq, db.now())).lastrowid
            for quote, kind, tg, cm in hls:
                c.execute("INSERT INTO highlights(judgment_id,text_id,participant_id,quote,kind,tags,comment) VALUES(?,?,?,?,?,?,?)",
                          (jid, tid, pid, quote, kind, tg, cm))
            c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
        out = {"ok": True, "judged": seq}
        n = config.REVEAL_AFTER
        if n > 0 and seq % n == 0:
            rs = c.execute("SELECT j.human, t.content, v.kind, v.name FROM judgments j JOIN texts t ON t.id=j.text_id "
                           "JOIN variants v ON v.id=t.variant_id WHERE j.participant_id=? ORDER BY j.id DESC LIMIT ?",
                           (pid, n)).fetchall()
            items = [dict(start=r["content"][:40], truth="真人写的" if r["kind"] == "human" else
                          f"AI 写的（{r['name']}）" if config.REVEAL_DETAIL == "name" else "AI 写的",
                          guess=r["human"], right=(None if r["human"] == 0 else (r["human"] > 0) == (r["kind"] == "human")))
                     for r in reversed(rs)]
            out["reveal"] = items
        return out

    def api_results(self, c, parts, q):
        return stats.leaderboard(c)

    def api_variants(self, c, parts, q):
        vs = db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,author,parent_id,created_at "
                               "FROM variants WHERE status='approved' AND kind='prompt' ORDER BY id").fetchall())
        pending = c.execute("SELECT COUNT(*) n FROM variants WHERE status='pending'").fetchone()["n"]
        return dict(variants=vs, pending=pending)

    def api_variant_highlights(self, c, vid):
        return dict(items=stats.highlights(c, vid, only_retired=True))

    def api_submit(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        name = clip(b.get("name"), 40)
        need(name, "请给这种写法起个名字")
        sysp, fin = clip(b.get("system_prompt"), 3000), clip(b.get("final_prefix"), 1500)
        steps = [clip(s, 3000) for s in (b.get("pre_steps") or []) if str(s).strip()][:4]
        posts = post_steps(b.get("post_steps"))
        need(sysp or steps or fin or posts, "至少要写一点设定（身份、前置步骤、正文前的话或写完后的修改）")
        if steps and "{premise}" not in steps[0]:
            steps[0] = "情境：{premise}\n\n" + steps[0]      # 第一步要知道故事是什么
        day = c.execute("SELECT COUNT(*) n FROM variants WHERE participant_id=? AND created_at>=?",
                        (pid, db.now()[:10])).fetchone()["n"]
        need(day < config.SUBMIT_LIMIT_PER_DAY, "今天提交得够多了，明天再来吧", 429)
        parent = b.get("parent_id")
        parent = int(parent) if str(parent or "").isdigit() else None
        with db.tx(c):
            vid = c.execute("INSERT INTO variants(kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,author,parent_id,status,participant_id,created_at)"
                            " VALUES('prompt',?,?,?,?,?,?,?,?,'pending',?,?)",
                            (name, clip(b.get("description"), 300), sysp, json.dumps(steps, ensure_ascii=False), fin,
                             json.dumps(posts, ensure_ascii=False), clip(b.get("author"), 40), parent, pid, db.now())).lastrowid
        return {"ok": True, "id": vid}

    def _dataset(self, c, only_retired):
        if not only_retired:
            return {table: db.rows(c.execute(f"SELECT * FROM {table}")) for table in
                    ("premises", "variants", "texts", "participants", "judgments", "highlights", "battles", "jobs", "meta")}
        # 公开数据只放已下线、没作废的文章；完整数据带上作废标记，自己分析时再筛
        cond = " AND t.active=0 AND t.archived=0" if only_retired else ""
        texts = db.rows(c.execute(
            "SELECT t.id, t.premise_id, t.variant_id, v.name AS variant, v.kind, t.content, t.model, t.active, t.archived, "
            "t.chars, t.short, t.created_at FROM texts t JOIN variants v ON v.id=t.variant_id WHERE 1=1" + cond).fetchall())
        ids = {t["id"] for t in texts}
        salt = config.ADMIN_TOKEN.encode()
        anon = lambda p: hashlib.sha256(salt + p.encode()).hexdigest()[:12]  # noqa: E731
        js = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, text_id, human, read, tags, comment, seconds, seq, created_at FROM judgments").fetchall())
            if r["text_id"] in ids]
        hs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT judgment_id, battle_id, text_id, participant_id, quote, kind, tags, comment FROM highlights").fetchall()) if r["text_id"] in ids]
        bs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, premise_id, text_a, text_b, winner, ai_guess, seconds, fast, seq, comment, created_at "
            "FROM battles").fetchall()) if r["text_a"] in ids and r["text_b"] in ids]
        premises = {t["premise_id"] for t in texts}
        return dict(premises=[p for p in db.rows(c.execute("SELECT id,text,genre,target_chars FROM premises")) if p["id"] in premises],
                    variants=db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,author,parent_id "
                                               "FROM variants WHERE status='approved'").fetchall()),
                    texts=texts, judgments=js, highlights=hs, battles=bs)

    # ------------------------------------------------------------ 擂台
    def api_battle_next(self, c, parts, q):
        pid = self.participant(c)
        last = c.execute("SELECT premise_id FROM battles WHERE participant_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        played = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"]
        got = arena.pick(c, pid, last["premise_id"] if last else None)
        if not got:
            return {"done": True, "played": played}
        prem_id, x, y = got
        if random.random() < 0.5:                       # 左右随机，位置偏差在排行榜里单独统计
            x, y = y, x
        t = {r["id"]: r["content"] for r in c.execute("SELECT id, content FROM texts WHERE id IN (?,?)", (x, y))}
        p = c.execute("SELECT text, context FROM premises WHERE id=?", (prem_id,)).fetchone()
        # 给读者看的情境：续写情境给前文末尾，普通情境给一句话设定。两篇共享，不泄露谁是谁
        intro = textutil.tail_chars(p["context"], 400) if p["context"] else p["text"]
        return {"battle": {"premise_id": prem_id, "intro": intro, "continuation": bool(p["context"]),
                           "a": {"id": x, "content": t[x]}, "b": {"id": y, "content": t[y]}}, "played": played}

    def api_battle_vote(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        try:
            ta, tb = int(b.get("a") or 0), int(b.get("b") or 0)
        except (TypeError, ValueError):
            raise ApiError(400, "格式不对")
        winner, guess = b.get("winner"), b.get("ai_guess") or ""
        need(winner in ("a", "b", "tie", "bad"), "还没选哪篇更好")
        need(guess in ("", "a", "b", "both", "neither"), "“哪篇像 AI”的选项不对")
        rows = {r["id"]: r for r in c.execute(
            "SELECT t.id, t.content, t.premise_id, t.variant_id, v.name, v.kind FROM texts t JOIN variants v ON v.id=t.variant_id "
            "WHERE t.id IN (?,?) AND t.active=1", (ta, tb))}
        need(len(rows) == 2 and ta != tb, "文章不存在或已经下线")
        A, B = rows[ta], rows[tb]
        need(A["premise_id"] == B["premise_id"] and A["variant_id"] != B["variant_id"], "这两篇不能放在一起比")
        hls = []
        for h in (b.get("highlights") or [])[:40]:
            side, quote = h.get("side"), clip(h.get("quote"), 300)
            src = A if side == "a" else B if side == "b" else None
            if src and textutil.find_quote(src["content"], quote) and h.get("kind") in ("ai", "human", "note"):
                hls.append((src["id"], quote, h["kind"], json.dumps([x for x in h.get("tags", []) if x in GOOD + BAD][:3], ensure_ascii=False),
                            clip(h.get("comment"), 500)))
        seconds = max(0, min(int(b.get("seconds") or 0), 7200))
        fast = int(seconds < config.ARENA_MIN_SECONDS)
        with db.tx(c):
            dup = c.execute("SELECT 1 FROM battles WHERE participant_id=? AND ((text_a=? AND text_b=?) OR (text_a=? AND text_b=?))",
                            (pid, ta, tb, tb, ta)).fetchone()
            need(not dup, "这一场已经投过票了", 409)
            seq = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
            bid = c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,ai_guess,seconds,fast,seq,comment,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, A["premise_id"], ta, tb, winner, guess, seconds, fast, seq, clip(b.get("comment"), 1000), db.now())).lastrowid
            for tid, quote, kind, tg, cm in hls:
                c.execute("INSERT INTO highlights(judgment_id,battle_id,text_id,participant_id,quote,kind,tags,comment) VALUES(0,?,?,?,?,?,?,?)",
                          (bid, tid, pid, quote, kind, tg, cm))
            c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
        out = {"ok": True, "played": seq, "counted": not fast}
        if config.ARENA_REVEAL:
            who = lambda r: "真人作者" if r["kind"] == "human" else r["name"] if config.REVEAL_DETAIL == "name" else "AI"  # noqa: E731
            out["reveal"] = {"a": {"name": who(A), "human": A["kind"] == "human"},
                             "b": {"name": who(B), "human": B["kind"] == "human"}}
            if guess in ("a", "b", "both", "neither"):
                truth = {"a": A["kind"] != "human", "b": B["kind"] != "human"}
                want = {"a": (True, False), "b": (False, True), "both": (True, True), "neither": (False, False)}[guess]
                out["reveal"]["ai_right"] = want == (truth["a"], truth["b"])
        return out

    def api_arena(self, c, parts, q):
        return arena.standings(c, clip((q.get("genre") or [""])[0], 20))

    def api_export_public(self, c, parts, q):
        """公开数据：只包含已经下线的文章（还在测的文章不公开答案）。读者 ID 已经匿名化。"""
        return self._dataset(c, only_retired=True)

    # ------------------------------------------------------------ 管理接口
    def admin(self, c, method, parts, q):
        b = self.body() if method in ("POST", "PUT") else {}
        if method == "GET" and parts == ["overview"]:
            vs = db.rows(c.execute(
                "SELECT v.*, (SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.archived=0) AS n_texts, "
                "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.active=1) AS n_active FROM variants v ORDER BY v.id").fetchall())
            # 前文只带最后 600 字给页面看，免得情境一多，概览数据大得拖慢页面
            prem = db.rows(c.execute("SELECT p.id, p.text, p.genre, substr(p.context, -600) AS context, p.beats, p.source, "
                                     "p.target_chars, p.active, p.created_at, "
                                     "(SELECT COUNT(*) FROM texts t WHERE t.premise_id=p.id AND t.archived=0) AS n_texts "
                                     "FROM premises p ORDER BY p.id").fetchall())
            h = llm.health(c)
            for v in vs:
                v.update(h["variants"].get(v["id"], {}))
            for p in prem:
                p["n_stale"] = h["premises"].get(p["id"], 0)
            jobs = db.rows(c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 20").fetchall())
            return dict(variants=vs, premises=prem, jobs=jobs, llm=llm.enabled(), model=config.LLM_MODEL)
        if method == "GET" and parts == ["texts"]:
            vid = int((q.get("variant_id") or ["0"])[0])
            rs = db.rows(c.execute(
                "SELECT t.id, t.premise_id, t.content, t.source_note, t.model, t.active, t.archived, t.chars, t.short, t.spec, "
                "t.created_at, p.target_chars, p.context != '' AS cont, "
                "(SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n, "
                "(SELECT COUNT(*) FROM battles b WHERE b.text_a=t.id OR b.text_b=t.id) AS n_battles, "
                "(SELECT AVG(human) FROM judgments j WHERE j.text_id=t.id) AS human "
                "FROM texts t LEFT JOIN premises p ON p.id=t.premise_id WHERE t.variant_id=? ORDER BY t.archived, t.id DESC",
                (vid,)).fetchall())
            kind = (c.execute("SELECT kind FROM variants WHERE id=?", (vid,)).fetchone() or {"kind": ""})["kind"]
            specs = llm.health(c)["specs"] if kind == "prompt" else {}
            for t in rs:
                t["stale"] = bool(specs) and not t["archived"] and t["spec"] != specs.get(t["premise_id"])
                t.pop("spec")
            return dict(texts=rs, highlights=stats.highlights(c, vid, only_retired=False))
        if method == "POST" and len(parts) == 3 and parts[0] == "variants" and parts[2] == "status":
            need(b.get("status") in ("approved", "rejected", "pending"), "状态不对")
            with db.tx(c):
                c.execute("UPDATE variants SET status=? WHERE id=? AND kind!='human'", (b["status"], int(parts[1])))
            return {"ok": True}
        if method == "PUT" and len(parts) == 2 and parts[0] == "variants":
            fields = {k: b[k] for k in ("name", "description", "system_prompt", "final_prefix", "author") if k in b}
            if "pre_steps" in b:
                fields["pre_steps"] = json.dumps([s for s in b["pre_steps"] if str(s).strip()], ensure_ascii=False)
            if "post_steps" in b:
                fields["post_steps"] = json.dumps(post_steps(b["post_steps"]), ensure_ascii=False)
            if fields:
                with db.tx(c):
                    c.execute(f"UPDATE variants SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), int(parts[1])))
            return {"ok": True}
        if method == "POST" and parts == ["variants"]:
            need(b.get("kind") in ("external", "prompt"), "类型不对")
            with db.tx(c):
                vid = c.execute("INSERT INTO variants(kind,name,description,system_prompt,pre_steps,final_prefix,author,status,created_at)"
                                " VALUES(?,?,?,?,?,?,?,'approved',?)",
                                (b["kind"], clip(b.get("name"), 40) or "未命名", clip(b.get("description"), 300), clip(b.get("system_prompt"), 3000),
                                 json.dumps(b.get("pre_steps") or [], ensure_ascii=False), clip(b.get("final_prefix"), 1500),
                                 clip(b.get("author"), 40), db.now())).lastrowid
            return {"ok": True, "id": vid}
        if method == "POST" and len(parts) == 3 and parts[0] == "variants" and parts[2] == "generate":
            need(llm.enabled(), "还没有配置大模型（LLM_BASE_URL / LLM_API_KEY / LLM_MODEL），没法生成")
            v = c.execute("SELECT kind,status FROM variants WHERE id=?", (int(parts[1]),)).fetchone()
            need(v and v["kind"] == "prompt" and v["status"] == "approved", "只有已通过的提示词写法才能生成")
            ids = b.get("premise_ids") or [r["id"] for r in c.execute("SELECT id FROM premises WHERE active=1")]
            samples = max(1, min(int(b.get("samples") or 1), 5))
            return {"ok": True, "job_id": llm.start_job(int(parts[1]), [int(x) for x in ids], samples)}
        if method == "POST" and parts == ["premises"]:
            text = clip(b.get("text"), 1000)
            need(text, "情境不能为空")
            with db.tx(c):
                pid = c.execute("INSERT INTO premises(text,genre,created_at) VALUES(?,?,?)", (text, clip(b.get("genre"), 20), db.now())).lastrowid
            return {"ok": True, "id": pid}
        if method == "POST" and len(parts) == 3 and parts[0] in ("premises", "texts") and parts[2] == "active":
            with db.tx(c):
                c.execute(f"UPDATE {parts[0]} SET active=? WHERE id=?", (1 if b.get("active") else 0, int(parts[1])))
            return {"ok": True}
        if method == "POST" and parts == ["texts"]:
            content = textutil.normalize(textutil.clean(b.get("content") or ""))
            need(textutil.nchars(content) >= 200, "文章太短了（至少 200 字）")
            vid = int(b.get("variant_id") or db.human_variant_id(c))
            v = c.execute("SELECT kind FROM variants WHERE id=?", (vid,)).fetchone()
            need(v and v["kind"] in ("human", "external"), "只能往「真人作者」或「外部 AI 作品」这类组里添加文章")
            if b.get("excerpt", True):
                content = textutil.excerpt(content, config.EXCERPT_CHARS)
            prem = int(b["premise_id"]) if str(b.get("premise_id") or "").isdigit() else None
            if not prem and clip(b.get("premise_text"), 1000):
                with db.tx(c):
                    prem = c.execute("INSERT INTO premises(text,genre,active,created_at) VALUES(?,?,?,?)",
                                     (clip(b["premise_text"], 1000), clip(b.get("genre"), 20), 1 if b.get("premise_active") else 0, db.now())).lastrowid
            with db.tx(c):
                tid = c.execute("INSERT INTO texts(premise_id,variant_id,content,source_note,chars,created_at) VALUES(?,?,?,?,?,?)",
                                (prem, vid, content, clip(b.get("source_note"), 300), textutil.nchars(content), db.now())).lastrowid
            return {"ok": True, "id": tid, "chars": textutil.nchars(content)}
        if method == "POST" and parts == ["premise_from_text"]:
            need(llm.enabled(), "还没有配置大模型，没法自动提炼，请手动填写情境")
            text = textutil.excerpt(textutil.clean(b.get("content") or ""), config.EXCERPT_CHARS)
            def extract():
                try:
                    return {"premise": llm.extract_premise(text)}
                except llm.Blocked:
                    raise ApiError(422, "这段文字被模型的内容审核拦下了，请手动填写情境")
            return Deferred(extract)
        if method == "GET" and parts == ["export"]:
            return self._dataset(c, only_retired=False)
        if method == "POST" and parts == ["export_save"]:
            return {"ok": True, "path": str(save_export(c))}
        if method == "POST" and parts == ["backup"]:
            return {"ok": True, "path": str(db.backup("manual"))}
        if method == "GET" and parts == ["banned"]:
            words = textutil.load_banned(config.BANNED_WORDS_FILE)
            if config.STORAGE_BACKEND == "drive":
                text = db.get_meta(c, "banned_words")
                return dict(text=textutil.DEFAULT_BANNED if text is None else text, words=words, candidates=stats.banned_candidates(c, words))
            try:
                text = config.BANNED_WORDS_FILE.read_text(encoding="utf-8")
            except FileNotFoundError:
                text = textutil.DEFAULT_BANNED
            return dict(text=text, words=words, candidates=stats.banned_candidates(c, words))
        if method == "PUT" and parts == ["banned"]:
            if config.STORAGE_BACKEND == "drive":
                with db.tx(c):
                    db.set_meta(c, "banned_words", str(b.get("text") or "")[:20000])
                return {"ok": True, "words": len(textutil.load_banned(config.BANNED_WORDS_FILE))}
            config.BANNED_WORDS_FILE.parent.mkdir(parents=True, exist_ok=True)
            config.BANNED_WORDS_FILE.write_text(str(b.get("text") or "")[:20000], encoding="utf-8")
            return {"ok": True, "words": len(textutil.load_banned(config.BANNED_WORDS_FILE))}
        if method == "POST" and len(parts) == 3 and parts[0] == "variants" and parts[2] == "draft":
            # 根据读者反馈让模型起草改进版，存成一条待审核的新写法（parent 指向原写法）
            need(llm.enabled(), "还没有配置大模型，没法起草")
            v = db.row(c.execute("SELECT * FROM variants WHERE id=? AND kind='prompt'", (int(parts[1]),)).fetchone())
            need(v, "只有提示词写法才能起草改进版")
            fb = stats.feedback(c, v["id"])
            need(fb["n"] >= 3, "这种写法的文章还没被读几次（至少 3 次），反馈太少，起草不出东西")
            def draft():
                try:
                    d = llm.draft_improvement(v, fb)
                except llm.Blocked:
                    raise ApiError(422, "被模型的内容审核拦下了，请重试或手动修改")
                except llm.LLMError as e:
                    raise ApiError(502, str(e))
                with db.write(), db.connect() as target:
                    vid = target.execute("INSERT INTO variants(kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,author,parent_id,status,created_at)"
                                         " VALUES('prompt',?,?,?,?,?,?,?,?,'pending',?)",
                                         (clip(d["name"], 40) or v["name"] + "（AI改）", clip(d["description"], 300), clip(d["system_prompt"], 3000),
                                          json.dumps(v.get("pre_steps") or [], ensure_ascii=False), clip(d["final_prefix"], 1500),
                                          json.dumps(v.get("post_steps") or [], ensure_ascii=False), "AI 根据读者反馈起草", v["id"], db.now())).lastrowid
                return {"ok": True, "id": vid}
            return Deferred(draft)
        raise ApiError(404, "没有这个管理接口")


def post_steps(raw):
    """写完后的修改步骤：最多 2 步；没写 {draft} 的，自动把初稿接在后面。"""
    out = []
    for st in (raw or [])[:2]:
        st = clip(st, 3000)
        if st:
            out.append(st if "{draft}" in st else st + "\n\n【稿子】\n{draft}")
    return out


def save_export(c):
    """把完整数据存一份到 <数据目录>/exports/。"""
    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        payload = json.dumps(Handler._dataset(None, c, only_retired=False), ensure_ascii=False).encode()
        item = store.client.create(f"novel-blind-eval-full-{time.strftime('%Y%m%d-%H%M%S')}.json", payload, "export")
        return item.get("webViewLink") or "https://drive.google.com/file/d/" + item["id"] + "/view"
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    f = config.EXPORT_DIR / f"novel-blind-eval-full-{time.strftime('%Y%m%d-%H%M%S')}.json"
    f.write_text(json.dumps(Handler._dataset(None, c, only_retired=False), ensure_ascii=False, indent=1), encoding="utf-8")
    return f


def _auto_backup():
    previous = time.monotonic()
    while True:
        time.sleep(30)
        if config.STORAGE_BACKEND == "drive" or config.BACKUP_EVERY_HOURS <= 0 or time.monotonic() - previous < config.BACKUP_EVERY_HOURS * 3600:
            continue
        try:
            db.backup("auto")
            previous = time.monotonic()
        except Exception as e:  # noqa: BLE001
            pass  # 云盘状态通过系统页面显示，不向日志写入业务内容。


def serve():
    if config.STORAGE_BACKEND == "local":
        db.init()
    httpd = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    print(f"{config.SITE_NAME} 已启动：http://{'localhost' if config.HOST in ('0.0.0.0', '') else config.HOST}:{config.PORT}")
    if config.ADMIN_TOKEN_GENERATED:
        print(f"首次管理口令：{config.ADMIN_TOKEN}（请保管，并在系统设置中更换）")
    print("大模型：" + (f"已配置（{config.LLM_MODEL}）" if llm.enabled() else "未配置（不能自动生成文章，但可以手动添加文章）"))
    print("业务数据：Google Drive（运行时仅在内存）" if config.STORAGE_BACKEND == "drive" else f"数据目录：{config.DATA_DIR}")
    print("读者口令：" + ("已设置（私有模式）" if config.PRIVATE else "未设置（任何能打开网站的人都能读）"))
    threading.Thread(target=_auto_backup, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
