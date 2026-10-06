"""网站本体：只用 Python 标准库，不需要安装任何依赖。"""
import hashlib
import threading
import hmac
import json
import logging
import mimetypes
import random
import re
import time
import uuid
from collections import defaultdict
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

from . import arena, auth, config, db, growth, integrations, llm, logs, stats, textutil

log = logging.getLogger("renwei")

GOOD = ["像真人写的", "想知道后面", "有画面感", "人物像活人", "对话自然", "细节真实", "读着顺", "有意思", "不做作"]
BAD = ["AI腔", "辞藻堆砌", "套话多", "情绪说太白", "讲道理", "对话不像人话", "节奏太整齐", "空心动作",
       "啰嗦", "平淡无味", "像流水账", "太赶", "不合逻辑", "看不懂", "结尾硬拗"]
PAGES = {"/": "arena.html", "/try": "try.html", "/read": "index.html", "/results": "results.html", "/submit": "submit.html", "/admin": "admin.html", "/about": "about.html",
         "/update": "update.html", "/login": "login.html", "/account": "account.html", "/settings": "settings.html"}

_rate = defaultdict(list)
_action_rate = defaultdict(list)
_trial_slots = threading.BoundedSemaphore(max(1, config.TRIAL_CONCURRENCY))


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def need(cond, msg, status=400):
    if not cond:
        raise ApiError(status, msg)


def clip(s, n):
    return str(s or "").strip()[:n]


def to_int(x):
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        raise ApiError(400, "格式不对") from None


def read_seconds(b, iss):
    """读了多久：客户端上报的秒数和服务端从发题算起的秒数取小的。只改请求里的秒数，绕不过“读得太快”的检查。"""
    try:
        claimed = int(b.get("seconds") or 0)
    except (TypeError, ValueError):
        claimed = 0
    return max(0, min(claimed, int(time.time() - iss["issued_at"]), 7200))


class Handler(BaseHTTPRequestHandler):
    server_version = "renwei-arena"

    def setup(self):
        super().setup()
        # 不让慢速或断开的请求永久占住 ThreadingHTTPServer 的一个线程；
        # 模型调用有自己的 LLM_TIMEOUT，不依赖这个连接超时。
        self.connection.settimeout(60)

    # ------------------------------------------------------------ 基础
    def log_message(self, fmt, *args):
        pass                                    # 自带的访问日志不要；要记请求就开 ACCESS_LOG，见 dispatch

    def send_response(self, code, message=None):
        self._status = code
        super().send_response(code, message)

    def client_ip(self):
        if config.TRUST_PROXY and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[0].strip()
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

    def action_rate_ok(self, action, limit):
        """给会消耗模型额度或磁盘空间的动作单独限速；普通页面请求仍使用 rate_ok。"""
        key, now = (action, self.client_ip()), time.time()
        q = [x for x in _action_rate[key] if now - x < 60]
        q.append(now)
        _action_rate[key] = q
        if len(_action_rate) > 5000:
            for k, values in list(_action_rate.items()):
                if not values or now - values[-1] >= 60:
                    _action_rate.pop(k, None)
        return len(q) <= limit

    def security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if config.TRUST_PROXY and self.headers.get("X-Forwarded-Proto") == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def send_json(self, obj, status=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            raise ApiError(400, "格式不对") from None
        need(0 <= n <= config.MAX_BODY, "内容太大", 413)
        if not n:
            return {}
        try:
            out = json.loads(self.rfile.read(n).decode("utf-8"))
            need(isinstance(out, dict), "需要 JSON 对象")
            return out
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "格式不对")

    def participant(self, c):
        need(self._user, "请先登录并验证邮箱", 401)
        return self._user["participant_id"]

    def token_admin(self):
        tok = self.headers.get("X-Admin-Token", "")
        return bool(tok) and hmac.compare_digest(tok.encode(), config.ADMIN_TOKEN.encode())

    def is_admin(self):
        return self.token_admin() or bool(self._user and self._user["role"] == "admin")

    def session_cookie(self, value):
        secure = "; Secure" if config.TRUST_PROXY and self.headers.get("X-Forwarded-Proto") == "https" else ""
        self._set_cookie = f"rw_session={value}; Path=/; Max-Age={2592000 if value else 0}; HttpOnly; SameSite=Lax{secure}"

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
        self._set_cookie, self._status, self._user, t0 = None, 0, None, time.monotonic()
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            with db.connect() as c:
                jar = cookies.SimpleCookie()
                try:
                    jar.load(self.headers.get("Cookie", ""))
                except cookies.CookieError:
                    pass
                token = jar["rw_session"].value if "rw_session" in jar else ""
                self._user = auth.session(c, token)
                if method == "GET" and (path in PAGES or path.startswith("/static/")):
                    name = PAGES.get(path) or path[len("/static/"):]
                    if name.endswith(".html") and name not in ("login.html", "about.html") and not self._user:
                        self.send_response(302)
                        self.send_header("Location", "/login?next=" + quote(path, safe=""))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if name in ("admin.html", "update.html", "settings.html"):
                        need(self.is_admin(), "只有管理员能打开此页面", 403)
                    return self.static(name)
                if method == "GET" and path == "/api/admin/settings/drive/callback":
                    need(self.is_admin(), "需要管理员账号", 403 if self._user else 401)
                    try:
                        self.admin(c, method, ["settings", "drive", "callback"], parse_qs(url.query))
                        target = "/settings?drive=connected"
                    except ApiError as e:
                        target = "/settings?drive=error&message=" + quote(e.msg[:200], safe="")
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Content-Length", "0")
                    self.security_headers()
                    self.end_headers()
                    return
                need(path.startswith("/api/"), "找不到这个页面", 404)
                need(self.rate_ok(), "请求太频繁了，请稍等一会儿再试", 429)
                if method != "GET":
                    need(self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() == "application/json", "请使用 JSON 提交", 415)
                    origin = self.headers.get("Origin")
                    need(not origin or urlparse(origin).netloc == self.headers.get("Host"), "请求来源不正确", 403)
                    if self._user and not self.token_admin():
                        need(hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), self._user["csrf"].encode()), "页面已过期，请刷新后重试", 403)
                if path.startswith("/api/auth/"):
                    action = path[len("/api/auth/"):]
                    if method == "GET" and action == "me":
                        out = {"user": auth.user_info(self._user) if self._user else None,
                               "csrf": self._user["csrf"] if self._user else ""}
                    else:
                        need(method == "POST", "没有这个接口", 404)
                        out, cookie = auth.route(c, action, self.body(), self.client_ip(), self._user, token)
                        if cookie is not None:
                            self.session_cookie(cookie)
                else:
                    if path.startswith("/api/admin/"):
                        need(self.is_admin(), "需要管理员账号", 403 if self._user else 401)
                    elif path != "/api/config":
                        need(self._user, "请先登录并验证邮箱", 401)
                        need(self.has_access(), "需要读者口令", 403)
                    out = self.route(c, method, path, parse_qs(url.query))
            headers = [("Set-Cookie", self._set_cookie)] if self._set_cookie else []
            self.send_json(out, extra_headers=headers)
        except auth.AuthError as e:
            self.send_json({"error": str(e)}, e.status)
        except ApiError as e:
            self.send_json({"error": e.msg}, e.status)
        except Exception:
            eid = uuid.uuid4().hex[:6]
            log.exception("服务器出错 [%s] %s %s", eid, method, path)
            self.send_json({"error": f"服务器出错了（编号 {eid}），请把编号告诉管理员"}, 500)
        finally:
            if config.ACCESS_LOG:
                log.info("%s %s %s %.0fms", method, path, self._status, (time.monotonic() - t0) * 1000)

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
        self.security_headers()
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
            ("GET", "growth"): self.api_growth,
            ("POST", "trial"): self.api_trial,
            ("POST", "contributions"): self.api_contribution,
        }
        if parts and parts[0] == "admin":
            return self.admin(c, method, parts[1:], q)
        if key == ("GET", "variants") and len(parts) == 3 and parts[2] == "highlights":
            return self.api_variant_highlights(c, int(parts[1]))
        if key == ("POST", "battle") and parts[1:] == ["skip"]:
            return self.api_battle_skip(c, parts, q)
        if key == ("GET", "trials") and len(parts) == 2:
            return self.api_trial_result(c, parts[1])
        need(key in pub, "没有这个接口", 404)
        return pub[key](c, parts, q)

    # ------------------------------------------------------------ 公开接口
    def api_config(self, c, parts, q):
        return dict(site_name=config.SITE_NAME, reveal_after=config.REVEAL_AFTER, good=GOOD, bad=BAD,
                    llm=llm.enabled(), private=config.PRIVATE,
                    arena_reveal=config.ARENA_REVEAL, arena_min_seconds=config.ARENA_MIN_SECONDS,
                    judge_min_seconds=config.JUDGE_MIN_SECONDS,
                    skip_reasons=list(arena.SKIP_REASONS), skip_whole_premise=list(arena.SKIP_WHOLE_PREMISE))

    def api_growth(self, c, parts, q):
        pid = self.participant(c)
        reward = growth.reward(c, pid)
        latest = c.execute("SELECT id,output_text FROM trial_runs WHERE participant_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                           (pid,)).fetchone()
        return dict(
            trial=dict(min_chars=config.TRIAL_MIN_CHARS, max_chars=config.TRIAL_MAX_CHARS,
                       preview_chars=config.TRIAL_PREVIEW_CHARS,
                       limit_per_day=config.TRIAL_LIMIT_PER_DAY),
            reward=reward,
            algorithm=growth.algorithm_card() if reward["unlocked"] else None,
            latest_trial=({"id": latest["id"], "preview": textutil.excerpt(latest["output_text"], config.TRIAL_PREVIEW_CHARS)}
                          if latest else None),
            configured=llm.enabled(),
        )

    def api_trial(self, c, parts, q):
        need(llm.enabled(), "试用调教暂时还没配置模型，请稍后再试", 503)
        need(self.action_rate_ok("trial", max(1, config.TRIAL_RATE_PER_MIN)),
             "试用请求太频繁了，请稍后再试", 429)
        pid = self.participant(c)
        b = self.body()
        source = textutil.normalize(textutil.clean(b.get("source") or ""))
        need(textutil.nchars(source) >= config.TRIAL_MIN_CHARS,
             f"原文至少需要 {config.TRIAL_MIN_CHARS} 字")
        need(textutil.nchars(source) <= config.TRIAL_MAX_CHARS,
             f"试用原文最多 {config.TRIAL_MAX_CHARS} 字，请先截取一段")
        reward = growth.reward(c, pid)
        need(reward["trial_count_today"] < config.TRIAL_LIMIT_PER_DAY,
             "今天的试用次数已用完，参与人工评价或上传授权内容后可以继续体验", 429)
        if not _trial_slots.acquire(blocking=False):
            raise ApiError(429, "当前试用人数较多，请稍后再试")
        try:
            output = growth.transform(source, clip(b.get("genre"), 40))
        except llm.Blocked:
            raise ApiError(422, "这段内容被模型的内容审核拦下了，请换一段再试") from None
        except llm.LLMError as e:
            raise ApiError(502, str(e)) from e
        finally:
            _trial_slots.release()
        trial_id = uuid.uuid4().hex
        # 未勾选时不保存原文，只保留结果，方便解锁后查看；保存输入必须是明确选择。
        saved_source = source if b.get("save_input") is True else ""
        with db.tx(c):
            c.execute("INSERT INTO trial_runs(id,participant_id,input_hash,source_text,genre,output_text,algorithm_version,model,created_at) "
                      "VALUES(?,?,?,?,?,?,?,?,?)",
                      (trial_id, pid, growth.input_hash(source), saved_source, clip(b.get("genre"), 40), output,
                       growth.VERSION, config.LLM_MODEL, db.now()))
        return {"id": trial_id, "preview": textutil.excerpt(output, config.TRIAL_PREVIEW_CHARS),
                "chars": textutil.nchars(output), "reward": growth.reward(c, pid), "saved_input": bool(saved_source)}

    def api_trial_result(self, c, trial_id):
        pid = self.participant(c)
        reward = growth.reward(c, pid)
        r = c.execute("SELECT id,output_text,genre,algorithm_version,created_at FROM trial_runs WHERE id=? AND participant_id=?",
                      (clip(trial_id, 64), pid)).fetchone()
        need(r, "找不到这次试用记录", 404)
        need(reward["unlocked"], "完成人工评价或上传一段你有权使用的小说内容后，即可解锁完整调教算法和全文", 403)
        return {"id": r["id"], "content": r["output_text"], "genre": r["genre"],
                "algorithm": growth.algorithm_card(), "reward": reward, "created_at": r["created_at"]}

    def api_contribution(self, c, parts, q):
        need(self.action_rate_ok("contribution", 6), "上传请求太频繁了，请稍后再试", 429)
        pid = self.participant(c)
        b = self.body()
        title, genre = clip(b.get("title"), 80), clip(b.get("genre"), 40)
        content = textutil.normalize(textutil.clean(b.get("content") or ""))
        need(textutil.nchars(content) >= config.TRIAL_UPLOAD_MIN_CHARS,
             f"上传内容至少需要 {config.TRIAL_UPLOAD_MIN_CHARS} 字")
        need(textutil.nchars(content) <= config.TRIAL_UPLOAD_MAX_CHARS,
             f"上传内容最多 {config.TRIAL_UPLOAD_MAX_CHARS} 字")
        need(b.get("rights_confirmed") is True,
             "请确认这是你创作的内容，或你已经获得了使用和评测授权")
        today = c.execute("SELECT COUNT(*) n FROM contributions WHERE participant_id=? AND status!='rejected' AND created_at>=?",
                          (pid, db.now()[:10])).fetchone()["n"]
        need(today < config.TRIAL_CONTRIBUTION_LIMIT_PER_DAY,
             "今天已经提交过贡献了，请等待审核后再来", 429)
        with db.tx(c):
            cid = c.execute("INSERT INTO contributions(participant_id,title,genre,content,rights_confirmed,status,created_at) "
                            "VALUES(?,?,?,?,1,'pending',?)",
                            (pid, title, genre, content, db.now())).lastrowid
        return {"ok": True, "id": cid, "chars": textutil.nchars(content), "reward": growth.reward(c, pid)}

    def api_me(self, c, parts, q):
        pid = self.participant(c)
        p = db.row(c.execute("SELECT nickname FROM participants WHERE id=?", (pid,)).fetchone())
        n = c.execute("SELECT COUNT(*) n, SUM(fast=0) counted FROM judgments WHERE participant_id=?", (pid,)).fetchone()
        return dict(nickname=p["nickname"] if p else "", judged=n["n"], counted=n["counted"] or 0)

    def api_set_me(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        with db.tx(c):
            c.execute("UPDATE participants SET nickname=? WHERE id=?", (clip(b.get("nickname"), 20), pid))
        return {"ok": True}

    def api_next(self, c, parts, q):
        pid = self.participant(c)
        with db.tx(c):
            c.execute("BEGIN IMMEDIATE")
            return self._next(c, pid)

    def _next(self, c, pid):
        outstanding = c.execute(
            "SELECT i.id, i.text_a, t.content, t.premise_id FROM issues i JOIN texts t ON t.id=i.text_a "
            "JOIN variants v ON v.id=t.variant_id WHERE i.participant_id=? AND i.mode='judge' AND i.used_at IS NULL "
            "AND t.active=1 AND t.archived=0 AND " + db.pool(c) + " ORDER BY i.id DESC LIMIT 1", (pid,)).fetchone()
        if outstanding and outstanding["text_a"] not in db.revealed_texts(c, pid):
            where = "WHERE t.active=1 AND t.archived=0 AND " + db.pool(c) + " AND " + \
                    "t.id NOT IN (SELECT text_id FROM judgments WHERE participant_id=:pid)"
            remaining = c.execute("SELECT COUNT(*) n FROM texts t JOIN variants v ON v.id=t.variant_id " + where,
                                  {"pid": pid}).fetchone()["n"]
            return {"text": {"id": outstanding["text_a"], "content": outstanding["content"],
                              "premise_id": outstanding["premise_id"]}, "remaining": remaining}
        if outstanding:
            c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), outstanding["id"]))
            outstanding = None
        last = c.execute("SELECT t.premise_id FROM judgments j JOIN texts t ON t.id=j.text_id WHERE j.participant_id=? "
                         "ORDER BY j.id DESC LIMIT 1", (pid,)).fetchone()
        # 打过分的不再发；擂台里揭晓过的也不发（否则读者已经知道答案）
        unseen = "t.id NOT IN (SELECT text_id FROM judgments WHERE participant_id=:pid)"
        if config.ARENA_REVEAL:
            unseen += (" AND t.id NOT IN (SELECT text_a FROM battles WHERE participant_id=:pid)"
                       " AND t.id NOT IN (SELECT text_b FROM battles WHERE participant_id=:pid)")
        where = "WHERE t.active=1 AND t.archived=0 AND " + db.pool(c) + " AND " + unseen
        cands = c.execute(
            "SELECT t.id, t.content, t.premise_id, (SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n "
            "FROM texts t JOIN variants v ON v.id=t.variant_id " + where +
            " ORDER BY n ASC, RANDOM() LIMIT 12", {"pid": pid}).fetchall()
        if not cands:
            return {"done": True}
        pick = next((r for r in cands if not last or r["premise_id"] != last["premise_id"]), cands[0])
        remaining = c.execute("SELECT COUNT(*) n FROM texts t JOIN variants v ON v.id=t.variant_id " + where,
                              {"pid": pid}).fetchone()["n"]
        db.issue(c, pid, "judge", pick["id"])
        return {"text": {"id": pick["id"], "content": pick["content"]}, "remaining": remaining}

    def api_judge(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        tid = to_int(b.get("text_id"))
        human, read = b.get("human"), b.get("read")
        need(human in (-2, -1, 0, 1, 2) and read in (-1, 0, 1), "打分不完整")
        tags = b.get("tags") or {}
        tags = {"good": [x for x in tags.get("good", []) if x in GOOD], "bad": [x for x in tags.get("bad", []) if x in BAD]}
        with db.tx(c):
            old = c.execute("SELECT human, read, seq, fast FROM judgments WHERE participant_id=? AND text_id=?", (pid, tid)).fetchone()
            if old:
                # 同样的提交又来一次（比如网络断了重试）：返回原来的结果，不重复计；内容不一样就是想改分
                need((old["human"], old["read"]) == (human, read), "这篇已经打过分了", 409)
                seq = old["seq"]
                fast = old["fast"]
            else:
                iss = db.issued(c, pid, "judge", tid)
                need(iss, "这篇不是发给你的，换一篇吧（一直出现的话，请允许本站保存 Cookie）", 410)
                t = c.execute("SELECT t.content FROM texts t JOIN variants v ON v.id=t.variant_id "
                              "WHERE t.id=? AND t.active=1 AND t.archived=0 AND " + db.pool(c), (tid,)).fetchone()
                need(t, "这篇文章已经下线了，换一篇吧", 410)
                need(tid not in db.revealed_texts(c, pid), "这篇在擂台上已经揭晓过了，换一篇吧", 410)
                hls = []
                for h in (b.get("highlights") or [])[:30]:
                    quote = clip(h.get("quote"), 300)
                    if textutil.find_quote(t["content"], quote) and h.get("kind") in ("ai", "human", "note"):
                        hls.append((quote, h["kind"], json.dumps([x for x in h.get("tags", []) if x in GOOD + BAD][:3], ensure_ascii=False),
                                    clip(h.get("comment"), 500)))
                seconds = read_seconds(b, iss)
                fast = int(seconds < config.JUDGE_MIN_SECONDS)
                seq = c.execute("SELECT COUNT(*) n FROM judgments WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
                jid = c.execute("INSERT INTO judgments(participant_id,text_id,human,read,tags,comment,seconds,fast,seq,created_at) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (pid, tid, human, read, json.dumps(tags, ensure_ascii=False), clip(b.get("comment"), 1000),
                                 seconds, fast, seq, db.now())).lastrowid
                for quote, kind, tg, cm in hls:
                    c.execute("INSERT INTO highlights(judgment_id,text_id,participant_id,quote,kind,tags,comment) VALUES(?,?,?,?,?,?,?)",
                              (jid, tid, pid, quote, kind, tg, cm))
                c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), iss["id"]))
                c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
        out = {"ok": True, "judged": seq, "counted": not fast}
        n = config.REVEAL_AFTER
        if n > 0 and seq and seq % n == 0:
            rs = c.execute("SELECT j.human, t.content, v.kind, v.name FROM judgments j JOIN texts t ON t.id=j.text_id "
                           "JOIN variants v ON v.id=t.variant_id WHERE j.participant_id=? AND j.seq<=? ORDER BY j.seq DESC LIMIT ?",
                           (pid, seq, n)).fetchall()
            items = [dict(start=r["content"][:40], truth="真人写的" if r["kind"] == "human" else
                          f"AI 写的（{r['name']}）" if config.REVEAL_DETAIL == "name" else "AI 写的",
                          guess=r["human"], right=(None if r["human"] == 0 else (r["human"] > 0) == (r["kind"] == "human")))
                     for r in reversed(rs)]
            out["reveal"] = items
        return out

    def api_results(self, c, parts, q):
        return stats.leaderboard(c)

    def api_variants(self, c, parts, q):
        vs = db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,model,author,parent_id,created_at "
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
        steps, posts = pre_steps(b.get("pre_steps")), post_steps(b.get("post_steps"))
        need(sysp or steps or fin or posts, "至少要写一点设定（身份、前置步骤、正文前的话或写完后的修改）")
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
        # 公开数据只放已下线、没作废的文章；完整数据带上作废标记，自己分析时再筛
        cond = " AND t.active=0 AND t.archived=0" if only_retired else ""
        texts = db.rows(c.execute(
            "SELECT t.id, t.premise_id, t.variant_id, v.name AS variant, v.kind, t.content, t.model, t.active, t.archived, "
            "t.chars, t.short, t.created_at FROM texts t JOIN variants v ON v.id=t.variant_id WHERE 1=1" + cond).fetchall())
        ids = {t["id"] for t in texts}
        salt = config.ADMIN_TOKEN.encode()
        anon = lambda p: hashlib.sha256(salt + p.encode()).hexdigest()[:12]  # noqa: E731
        js = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, text_id, human, read, tags, comment, seconds, fast, seq, created_at FROM judgments").fetchall())
            if r["text_id"] in ids]
        hs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT judgment_id, battle_id, text_id, participant_id, quote, kind, tags, comment FROM highlights").fetchall()) if r["text_id"] in ids]
        bs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, premise_id, text_a, text_b, winner, ai_guess, seconds, fast, seq, comment, created_at "
            "FROM battles").fetchall()) if r["text_a"] in ids and r["text_b"] in ids]
        sk = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, premise_id, text_a, text_b, reason, seconds, created_at FROM skips").fetchall())
            if r["text_a"] in ids and r["text_b"] in ids]
        contributions = [] if only_retired else [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, title, genre, content, rights_confirmed, status, created_at "
            "FROM contributions ORDER BY id").fetchall())]
        # 公开导出只带已经公开文章所属的情境；否则 active 情境的剧情要点会被提前泄露。
        premise_ids = sorted({t["premise_id"] for t in texts if t.get("premise_id") is not None})
        premise_sql = "SELECT id,text,genre,beats,source,target_chars" + ("" if only_retired else ",bible") + " FROM premises"
        premise_args = ()
        if only_retired:
            if premise_ids:
                premise_sql += " WHERE id IN (" + ",".join("?" for _ in premise_ids) + ")"
                premise_args = tuple(premise_ids)
            else:
                premise_sql += " WHERE 0"
        return dict(premises=db.rows(c.execute(premise_sql, premise_args).fetchall()),
                    variants=db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,model,author,parent_id "
                                               "FROM variants WHERE status='approved'").fetchall()),
                    texts=texts, judgments=js, highlights=hs, battles=bs, skips=sk,
                    contributions=contributions)

    # ------------------------------------------------------------ 擂台
    def api_battle_next(self, c, parts, q):
        pid = self.participant(c)
        with db.tx(c):
            c.execute("BEGIN IMMEDIATE")
            return self._battle_next(c, pid)

    def _battle_next(self, c, pid):
        # 上一场（投过票的或跳过的）用的情境，下一场尽量换一个
        last = c.execute("SELECT premise_id FROM (SELECT premise_id, created_at FROM battles WHERE participant_id=:p "
                         "UNION ALL SELECT premise_id, created_at FROM skips WHERE participant_id=:p) "
                         "ORDER BY created_at DESC LIMIT 1", {"p": pid}).fetchone()
        played = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"]
        outstanding = c.execute(
            "SELECT i.text_a, i.text_b, ta.premise_id, ta.content AS a_content, tb.content AS b_content "
            "FROM issues i JOIN texts ta ON ta.id=i.text_a JOIN texts tb ON tb.id=i.text_b "
            "JOIN variants va ON va.id=ta.variant_id JOIN variants vb ON vb.id=tb.variant_id "
            "WHERE i.participant_id=? AND i.mode='battle' AND i.used_at IS NULL "
            "AND ta.active=1 AND tb.active=1 AND ta.archived=0 AND tb.archived=0 "
            "AND " + db.pool(c, "va") + " AND " + db.pool(c, "vb") + " ORDER BY i.id DESC LIMIT 1", (pid,)).fetchone()
        if outstanding and ({outstanding["text_a"], outstanding["text_b"]} & db.revealed_texts(c, pid)):
            c.execute("UPDATE issues SET used_at=? WHERE participant_id=? AND mode='battle' AND text_a=? AND text_b=? AND used_at IS NULL",
                      (db.now(), pid, outstanding["text_a"], outstanding["text_b"]))
            outstanding = None
        got = (outstanding["premise_id"], outstanding["text_a"], outstanding["text_b"]) if outstanding else \
              arena.pick(c, pid, last["premise_id"] if last else None)
        if not got:
            return {"done": True, "played": played}
        prem_id, x, y = got
        if not outstanding and random.random() < 0.5:   # 新题左右随机，位置偏差在排行榜里单独统计
            x, y = y, x
        if outstanding:
            t = {x: outstanding["a_content"], y: outstanding["b_content"]}
        else:
            db.issue(c, pid, "battle", x, y)
            t = {r["id"]: r["content"] for r in c.execute("SELECT id, content FROM texts WHERE id IN (?,?)", (x, y))}
        p = c.execute("SELECT text, context FROM premises WHERE id=?", (prem_id,)).fetchone()
        # 给读者看的情境：续写情境给前文末尾，普通情境给一句话设定。两篇共享，不泄露谁是谁
        intro = textutil.tail_chars(p["context"], 400) if p["context"] else p["text"]
        return {"battle": {"premise_id": prem_id, "intro": intro, "continuation": bool(p["context"]),
                           "a": {"id": x, "content": t[x]}, "b": {"id": y, "content": t[y]}}, "played": played}

    def api_battle_vote(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        ta, tb = to_int(b.get("a")), to_int(b.get("b"))
        winner, guess = b.get("winner"), b.get("ai_guess") or ""
        need(winner in ("a", "b", "tie", "bad"), "还没选哪篇更好")
        need(guess in ("", "a", "b", "both", "neither"), "“哪篇像 AI”的选项不对")
        with db.tx(c):
            old = c.execute("SELECT * FROM battles WHERE participant_id=? AND ((text_a=? AND text_b=?) OR (text_a=? AND text_b=?))",
                            (pid, ta, tb, tb, ta)).fetchone()
            if old:
                # 同样的票又来一次（比如网络断了重试）：返回原来的结果，不重复计；换了左右或改了选择就是重复投票
                need((old["text_a"], old["text_b"], old["winner"], old["ai_guess"]) == (ta, tb, winner, guess), "这一场已经投过票了", 409)
                return self._battle_result(c, old)
            # 只认发给这位读者的这一对（左右也要一致），并且提交时文章还在池里、没在别处揭晓过
            iss = db.issued(c, pid, "battle", ta, tb)
            need(iss, "这一场不是发给你的，换一场吧（一直出现的话，请允许本站保存 Cookie）", 410)
            need(not iss["used_at"], "这一场已经跳过了，换一场吧", 409)            # 题用掉了却没有票：是跳过的
            rows = {r["id"]: r for r in c.execute(
                "SELECT t.id, t.content, t.premise_id, t.variant_id FROM texts t JOIN variants v ON v.id=t.variant_id "
                "WHERE t.id IN (?,?) AND t.active=1 AND t.archived=0 AND " + db.pool(c), (ta, tb))}
            need(len(rows) == 2, "这一场的文章已经下线了，换一场吧", 410)
            A, B = rows[ta], rows[tb]
            need(A["premise_id"] == B["premise_id"] and A["variant_id"] != B["variant_id"], "这两篇不能放在一起比")
            need(not {ta, tb} & db.revealed_texts(c, pid), "这一场里有文章已经揭晓过了，换一场吧", 410)
            hls = []
            for h in (b.get("highlights") or [])[:40]:
                side, quote = h.get("side"), clip(h.get("quote"), 300)
                src = A if side == "a" else B if side == "b" else None
                if src and textutil.find_quote(src["content"], quote) and h.get("kind") in ("ai", "human", "note"):
                    hls.append((src["id"], quote, h["kind"], json.dumps([x for x in h.get("tags", []) if x in GOOD + BAD][:3], ensure_ascii=False),
                                clip(h.get("comment"), 500)))
            seconds = read_seconds(b, iss)
            fast = int(seconds < config.ARENA_MIN_SECONDS)
            seq = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
            bid = c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,ai_guess,seconds,fast,seq,comment,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, A["premise_id"], ta, tb, winner, guess, seconds, fast, seq, clip(b.get("comment"), 1000), db.now())).lastrowid
            for tid, quote, kind, tg, cm in hls:
                c.execute("INSERT INTO highlights(judgment_id,battle_id,text_id,participant_id,quote,kind,tags,comment) VALUES(0,?,?,?,?,?,?,?)",
                          (bid, tid, pid, quote, kind, tg, cm))
            c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), iss["id"]))
            c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
            bt = c.execute("SELECT * FROM battles WHERE id=?", (bid,)).fetchone()
        return self._battle_result(c, bt)

    def _battle_result(self, c, bt):
        """记下的一票 → 给读者的结果。第一次提交和重发都用它，重发拿到的和第一次一样。"""
        out = {"ok": True, "played": bt["seq"], "counted": not bt["fast"], "winner": bt["winner"]}
        if config.ARENA_REVEAL:
            kv = {r["id"]: r for r in c.execute("SELECT t.id, v.kind, v.name FROM texts t JOIN variants v ON v.id=t.variant_id "
                                                 "WHERE t.id IN (?,?)", (bt["text_a"], bt["text_b"]))}
            A, B = kv[bt["text_a"]], kv[bt["text_b"]]
            who = lambda r: "真人作者" if r["kind"] == "human" else r["name"] if config.REVEAL_DETAIL == "name" else "AI"  # noqa: E731
            out["reveal"] = {"a": {"name": who(A), "human": A["kind"] == "human"},
                             "b": {"name": who(B), "human": B["kind"] == "human"}}
            guess = bt["ai_guess"]
            if guess in ("a", "b", "both", "neither"):
                truth = {"a": A["kind"] != "human", "b": B["kind"] != "human"}
                want = {"a": (True, False), "b": (False, True), "both": (True, True), "neither": (False, False)}[guess]
                out["reveal"]["ai_right"] = want == (truth["a"], truth["b"])
        return out

    def api_battle_skip(self, c, parts, q):
        """跳过这一场：不计分、不揭晓，这一对不再发给这位读者；原因是“不喜欢这个题材 / 情境看不懂”时，整个情境都不再发。"""
        pid = self.participant(c)
        b = self.body()
        ta, tb = to_int(b.get("a")), to_int(b.get("b"))
        reason = b.get("reason")
        need(reason in arena.SKIP_REASONS, "请选一个跳过的原因")
        with db.tx(c):
            # 和投票一样只认发给这位读者的这一对；跳过也用掉这道题，之后这一对就不能再投票计分
            iss = db.issued(c, pid, "battle", ta, tb)
            need(iss, "这一场不是发给你的，换一场吧（一直出现的话，请允许本站保存 Cookie）", 410)
            need(not iss["used_at"], "这一场已经投过票或跳过了", 409)
            prem = c.execute("SELECT premise_id FROM texts WHERE id=?", (ta,)).fetchone()
            c.execute("INSERT INTO skips(participant_id,premise_id,text_a,text_b,reason,seconds,created_at) VALUES(?,?,?,?,?,?,?)",
                      (pid, prem["premise_id"] if prem else None, ta, tb, reason, read_seconds(b, iss), db.now()))
            c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), iss["id"]))
            c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
        return {"ok": True, "whole_premise": reason in arena.SKIP_WHOLE_PREMISE}

    def api_arena(self, c, parts, q):
        return arena.standings(c, clip((q.get("genre") or [""])[0], 20))

    def api_export_public(self, c, parts, q):
        """公开数据：只包含已经下线的文章（还在测的文章不公开答案）。读者 ID 已经匿名化。"""
        return self._dataset(c, only_retired=True)

    # ------------------------------------------------------------ 管理接口
    def drive_redirect_uri(self):
        scheme = self.headers.get("X-Forwarded-Proto", "http").split(",", 1)[0].strip() if config.TRUST_PROXY else "http"
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",", 1)[0].strip()
        need(scheme in ("http", "https") and host and re.fullmatch(r"[A-Za-z0-9.:[\]-]+", host),
             "无法确定网站地址，请通过域名访问后再连接 Google Drive")
        return f"{scheme}://{host}/api/admin/settings/drive/callback"

    def admin(self, c, method, parts, q):
        b = self.body() if method in ("POST", "PUT") else {}
        if parts == ["settings"]:
            if method == "GET":
                out = integrations.public(c)
                out["drive_redirect_uri"] = self.drive_redirect_uri()
                return out
            if method == "PUT":
                return integrations.save(c, b)
        if parts == ["settings", "mail-test"] and method == "POST":
            email = str(b.get("email", "")).strip()
            need(len(email) <= 254 and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email), "请输入有效邮箱")
            auth.send_mail(c, email, config.SITE_NAME + " · 邮件测试", "邮件配置成功，读者现在可以注册并验证邮箱。")
            return {"ok": True}
        if parts == ["settings", "drive", "start"] and method == "POST":
            from . import drive_oauth
            try:
                return drive_oauth.begin(c, integrations.settings(c), self.drive_redirect_uri())
            except drive_oauth.OAuthError as e:
                raise ApiError(400, str(e)) from e
        if parts == ["settings", "drive", "callback"] and method == "GET":
            from . import drive_oauth
            try:
                return drive_oauth.finish(c, integrations.settings(c), q, self.drive_redirect_uri())
            except drive_oauth.OAuthError as e:
                raise ApiError(400, str(e)) from e
        if parts == ["settings", "drive", "disconnect"] and method == "POST":
            from . import drive_oauth
            return drive_oauth.disconnect(c)
        if parts == ["settings", "drive-test"] and method == "POST":
            from .drive import DriveClient, DriveError
            try:
                return DriveClient(integrations.settings(c)).check_folder()
            except DriveError as e:
                raise ApiError(400, str(e)) from e
        if parts == ["users"] and method == "GET":
            return {"users": db.rows(c.execute("SELECT id,username,email,role,verified,disabled,created_at FROM users ORDER BY id DESC LIMIT 500").fetchall())}
        if len(parts) == 2 and parts[0] == "users" and method == "PUT":
            uid = to_int(parts[1])
            need(isinstance(b.get("disabled"), bool), "状态不正确")
            with db.tx(c):
                target = c.execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()
                need(target and target["role"] != "admin", "不能停用管理员")
                c.execute("UPDATE users SET disabled=? WHERE id=?", (int(b["disabled"]), uid))
                c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return {"ok": True}
        if parts and parts[0] == "update":
            from . import update
            try:
                return update.admin(method, parts[1:], b)
            except update.UpdateError as e:
                raise ApiError(e.status, str(e)) from e
        if method == "GET" and parts == ["overview"]:
            vs = db.rows(c.execute(
                "SELECT v.*, (SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.archived=0) AS n_texts, "
                "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.active=1) AS n_active FROM variants v ORDER BY v.id").fetchall())
            # 前文只带最后 600 字给页面看，免得情境一多，概览数据大得拖慢页面
            prem = db.rows(c.execute("SELECT p.id, p.text, p.genre, substr(p.context, -600) AS context, p.beats, p.source, "
                                     "p.target_chars, p.bible, p.active, p.created_at, "
                                     "(SELECT COUNT(*) FROM texts t WHERE t.premise_id=p.id AND t.archived=0) AS n_texts "
                                     "FROM premises p ORDER BY p.id").fetchall())
            h = llm.health(c)
            for v in vs:
                v.update(h["variants"].get(v["id"], {}))
                if v["kind"] == "prompt" and v["status"] == "approved":
                    v["generation"] = llm.plan_brief(llm.generation_plan(c, v["id"], specs=h["specs"]))
            skips, n_battles = defaultdict(dict), dict(c.execute("SELECT premise_id, COUNT(*) FROM battles GROUP BY premise_id").fetchall())
            for r in c.execute("SELECT premise_id, reason, COUNT(*) n FROM skips GROUP BY premise_id, reason"):
                skips[r["premise_id"]][r["reason"]] = r["n"]
            for p in prem:
                p["n_stale"] = h["premises"].get(p["id"], 0)
                p.update(n_battles=n_battles.get(p["id"], 0), skips=skips.get(p["id"], {}))
            funnel = {
                "trials": c.execute("SELECT COUNT(*) n FROM trial_runs").fetchone()["n"],
                "trial_participants": c.execute("SELECT COUNT(DISTINCT participant_id) n FROM trial_runs").fetchone()["n"],
                "contributors": c.execute("SELECT COUNT(DISTINCT participant_id) n FROM contributions WHERE status!='rejected'").fetchone()["n"],
                "contributions": c.execute("SELECT COUNT(*) n FROM contributions").fetchone()["n"],
                "pending_contributions": c.execute("SELECT COUNT(*) n FROM contributions WHERE status='pending'").fetchone()["n"],
                "rating_unlocks": c.execute(
                    "SELECT COUNT(*) n FROM (SELECT j.participant_id FROM judgments j JOIN texts t ON t.id=j.text_id "
                    "JOIN variants v ON v.id=t.variant_id WHERE j.fast=0 AND t.archived=0 AND " + db.pool(c) +
                    " GROUP BY j.participant_id HAVING COUNT(*)>=?)",
                    (config.TRIAL_RATINGS_REQUIRED,)).fetchone()["n"],
            }
            return dict(variants=vs, premises=prem, jobs=llm.job_rows(c), llm=llm.enabled(), model=config.LLM_MODEL,
                        growth=funnel)
        if method == "GET" and parts == ["jobs"]:
            return dict(jobs=llm.job_rows(c))
        if method == "GET" and parts == ["logs"]:
            try:
                n = max(1, min(int((q.get("n") or ["200"])[0]), 2000))
            except ValueError:
                n = 200
            return dict(lines=logs.tail(n), file=str(logs.path()))
        if method == "GET" and parts == ["contributions"]:
            rs = db.rows(c.execute(
                "SELECT id, participant_id, title, genre, content, rights_confirmed, status, created_at "
                "FROM contributions ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC").fetchall())
            return {"items": rs}
        if method == "POST" and len(parts) == 2 and parts[0] == "contributions":
            status = b.get("status")
            need(status in ("accepted", "rejected", "pending"), "状态不对")
            with db.tx(c):
                c.execute("UPDATE contributions SET status=? WHERE id=?", (status, int(parts[1])))
            return {"ok": True}
        if method == "GET" and parts == ["texts"]:
            vid = int((q.get("variant_id") or ["0"])[0])
            rs = db.rows(c.execute(
                "SELECT t.id, t.premise_id, t.content, t.source_note, t.model, t.active, t.archived, t.chars, t.short, t.spec, "
                "t.created_at, p.target_chars, p.context != '' AS cont, "
                "(SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n, "
                "(SELECT COUNT(*) FROM battles b WHERE b.text_a=t.id OR b.text_b=t.id) AS n_battles, "
                "(SELECT AVG(human) FROM judgments j WHERE j.text_id=t.id AND j.fast=0) AS human "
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
            fields = variant_fields(b)
            if "name" in fields:
                fields["name"] = fields["name"] or "未命名"
            behavior = {"system_prompt", "pre_steps", "final_prefix", "post_steps", "model", "base_url"}
            current = c.execute("SELECT status, kind, system_prompt, pre_steps, final_prefix, post_steps, model, base_url "
                                "FROM variants WHERE id=?", (int(parts[1]),)).fetchone()
            need(current, "写法不存在", 404)
            changed_behavior = any(str(fields[k]) != str(current[k] or "") for k in behavior.intersection(fields))
            if current["status"] == "approved" and changed_behavior:
                n_texts = c.execute("SELECT COUNT(*) n FROM texts WHERE variant_id=? AND archived=0", (int(parts[1]),)).fetchone()["n"]
                need(not n_texts,
                     "这种写法已经有文章或历史结果，不能直接改提示词或模型；请复制为新写法再修改", 409)
            if fields:
                with db.tx(c):
                    c.execute(f"UPDATE variants SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), int(parts[1])))
            return {"ok": True}
        if method == "POST" and parts == ["variants"]:
            # 管理员直接新建（或复制出）一种写法，不用审核
            need(b.get("kind") in ("external", "prompt"), "类型不对")
            fields = variant_fields(b)
            fields["name"] = fields.get("name") or "未命名"
            parent = b.get("parent_id")
            return {"ok": True, "id": insert_variant(c, fields, kind=b["kind"], status="approved",
                                                     parent_id=int(parent) if str(parent or "").isdigit() else None)}
        if method == "GET" and parts == ["generation"]:
            try:
                vid = int((q.get("variant_id") or ["0"])[0])
                samples = int((q.get("samples") or ["1"])[0])
                mode = (q.get("mode") or ["fill"])[0]
                vids = [vid] if vid else [r["id"] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved'")]
                return {"plans": [llm.generation_plan(c, i, samples=samples, mode=mode) for i in vids]}
            except (ValueError, TypeError) as e:
                raise ApiError(400, str(e)) from e
        if method == "POST" and (parts == ["generate-all"] or
                                 (len(parts) == 3 and parts[0] == "variants" and parts[2] == "generate")):
            try:
                samples = int(b.get("samples", 1))
                mode = b.get("mode", "fill")
                ids = b.get("premise_ids")
                need(ids is None or isinstance(ids, list), "情境编号须为列表")
                ids = [int(x) for x in ids] if ids is not None else None
                need(1 <= samples <= 5 and mode in ("fill", "extra"), "生成模式或篇数不对")
                if parts != ["generate-all"]:
                    job_id = llm.start_job(int(parts[1]), ids, samples, mode)
                    return {"ok": True, "job_id": job_id, "total": llm.job_rows(c, "id=?", (job_id,))[0]["total"]}
                need(mode == "fill", "批量生成只支持补齐")
                jobs, skipped = [], []
                vids = [r["id"] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved'")]
                for vid in vids:
                    plan = llm.generation_plan(c, vid, ids, samples, mode)
                    if plan["running_job"] or not plan["configured"] or not (plan["total"] or plan["stale"]):
                        skipped.append(dict(variant_id=vid, reason="进行中" if plan["running_job"] else
                                            "模型未配置" if not plan["configured"] else "已齐全"))
                        continue
                    try:
                        jobs.append(llm.start_job(vid, ids, samples, mode))
                    except llm.JobRunning:
                        skipped.append(dict(variant_id=vid, reason="进行中"))
                return {"ok": True, "job_ids": jobs, "skipped": skipped}
            except llm.JobRunning as e:
                raise ApiError(409, str(e)) from e
            except (ValueError, TypeError) as e:
                raise ApiError(400, str(e)) from e
        if method == "POST" and parts == ["premises"]:
            text = clip(b.get("text"), 1000)
            need(text, "情境不能为空")
            with db.tx(c):
                pid = c.execute("INSERT INTO premises(text,genre,created_at) VALUES(?,?,?)", (text, clip(b.get("genre"), 20), db.now())).lastrowid
            return {"ok": True, "id": pid}
        if method == "PUT" and len(parts) == 2 and parts[0] == "premises":
            # 改设定卡：出题指纹跟着变，这个情境已有的 AI 文章算过期，补齐时按新题目重写
            need("bible" in b, "没有要改的内容")
            with db.tx(c):
                c.execute("UPDATE premises SET bible=? WHERE id=?", (clip(b.get("bible"), 3000), int(parts[1])))
            return {"ok": True}
        if method == "POST" and len(parts) == 3 and parts[0] == "premises" and parts[2] == "withdraw":
            # 撤下情境：停用（不再生成），并把它在测的文章下线（不再发给读者，结果公开）。“停用”本身只管生成
            with db.tx(c):
                c.execute("UPDATE premises SET active=0 WHERE id=?", (int(parts[1]),))
                n = c.execute("UPDATE texts SET active=0 WHERE premise_id=? AND active=1 AND archived=0", (int(parts[1]),)).rowcount
            return {"ok": True, "texts": n}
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
            try:
                return {"premise": llm.extract_premise(text)}
            except llm.Blocked:
                raise ApiError(422, "这段文字被模型的内容审核拦下了，请手动填写情境")
        if method == "GET" and parts == ["export"]:
            return self._dataset(c, only_retired=False)
        if method == "POST" and parts == ["export_save"]:
            return {"ok": True, "path": str(save_export(c))}
        if method == "POST" and parts == ["backup"]:
            return {"ok": True, "path": str(db.backup("manual"))}
        if method == "GET" and parts == ["banned"]:
            words = textutil.load_banned(config.BANNED_WORDS_FILE)
            try:
                text = config.BANNED_WORDS_FILE.read_text(encoding="utf-8")
            except FileNotFoundError:
                text = textutil.DEFAULT_BANNED
            return dict(text=text, words=words, candidates=stats.banned_candidates(c, words))
        if method == "PUT" and parts == ["banned"]:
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
            # 目前得分最高的另一种写法，给模型参考
            board = [x for x in stats.leaderboard(c)["variants"] if x["kind"] == "prompt" and x["human"] is not None]
            mine = next((x["human"] for x in board if x["id"] == v["id"]), None)
            best = max((x for x in board if x["id"] != v["id"]), key=lambda x: x["human"], default=None)
            rival = None
            if best and (mine is None or best["human"] > mine):
                rival = dict(db.row(c.execute("SELECT * FROM variants WHERE id=?", (best["id"],)).fetchone()), human=best["human"])
            d = self._ask(llm.draft_improvement, v, fb, rival)
            d = {"pre_steps": v.get("pre_steps") or [], "post_steps": v.get("post_steps") or [], **d}   # 没给就沿用原来的
            d.update(name=d["name"] or v["name"] + "（AI改）", author="AI 根据读者反馈起草", model=v["model"], base_url=v["base_url"])
            return {"ok": True, "id": insert_variant(c, variant_fields(d), kind="prompt", status="pending", parent_id=v["id"])}
        if method == "GET" and parts == ["preferences"]:
            sums = db.rows(c.execute("SELECT s.*, v.name AS variant_name, v.status AS variant_status FROM summaries s "
                                     "LEFT JOIN variants v ON v.id=s.variant_id ORDER BY s.id DESC LIMIT 20").fetchall())
            return dict(prefs=stats.preferences(c), summaries=sums, min_judgments=MIN_SUMMARY)
        if method == "POST" and parts == ["summarize"]:
            # 根据全体读者的选择总结出读者偏好，再据此起草一种新写法（待审核，parent 指向目前得分最高的写法）
            need(llm.enabled(), "还没有配置大模型，没法总结")
            prefs = stats.preferences(c)
            need(prefs["n_ai_judgments"] >= MIN_SUMMARY,
                 f"AI 写的文章一共才被读了 {prefs['n_ai_judgments']} 次，至少要 {MIN_SUMMARY} 次才总结得出东西")
            score = {x["id"]: x["human"] for x in prefs["ranking"]}
            full = {r["id"]: db.row(r) for r in c.execute(
                f"SELECT * FROM variants WHERE id IN ({','.join('?' * len(score))})", tuple(score))} if score else {}
            ranked = [dict(full[i], human=score[i]) for i in score if i in full]
            top, bottom = ranked[:3], ranked[3:][-2:]
            d = self._ask(llm.summarize, prefs, top, bottom)
            d.update(name=d["name"] or "读者偏好总结版", author="AI 根据全体读者的选择总结")
            vid = insert_variant(c, variant_fields(d), kind="prompt", status="pending", parent_id=top[0]["id"] if top else None)
            with db.tx(c):
                sid = c.execute("INSERT INTO summaries(findings,rules,n_judgments,variant_id,created_at) VALUES(?,?,?,?,?)",
                                (json.dumps(d["findings"], ensure_ascii=False), json.dumps(d["rules"], ensure_ascii=False),
                                 prefs["n_judgments"], vid, db.now())).lastrowid
            return {"ok": True, "id": vid, "summary_id": sid, "findings": d["findings"], "rules": d["rules"]}
        raise ApiError(404, "没有这个管理接口")

    @staticmethod
    def _ask(fn, *args):
        """调用大模型起草 / 总结，把出错变成管理页面能看懂的提示。"""
        try:
            return fn(*args)
        except llm.Blocked:
            raise ApiError(422, "被模型的内容审核拦下了，请重试或手动修改")
        except llm.LLMError as e:
            raise ApiError(502, str(e))


MIN_SUMMARY = 10        # AI 文章至少被读这么多次，才能“总结成新写法”


def pre_steps(raw):
    """写正文前的步骤：最多 4 步；第一步要知道故事是什么，没写 {premise} 的自动把情境接在前面。"""
    steps = [clip(s, 3000) for s in (raw or []) if str(s).strip()][:4]
    if steps and "{premise}" not in steps[0]:
        steps[0] = "情境：{premise}\n\n" + steps[0]
    return steps


def post_steps(raw):
    """写完后的修改步骤：最多 2 步；没写 {draft} 的，自动把初稿接在后面。"""
    out = []
    for st in (raw or [])[:2]:
        st = clip(st, 3000)
        if st:
            out.append(st if "{draft}" in st else st + "\n\n【稿子】\n{draft}")
    return out


def variant_fields(b):
    """从管理员的请求或模型的回复里取出写法的各个字段（只取给了的），截到合理长度，可以直接写进 variants 表。"""
    out = {k: clip(b[k], n) for k, n in (("name", 40), ("description", 300), ("system_prompt", 3000), ("final_prefix", 1500),
                                          ("author", 40), ("model", 100), ("base_url", 300)) if k in b}
    need(not out.get("base_url") or re.match(r"https?://", out["base_url"]), "模型接口地址要以 http:// 或 https:// 开头")
    if "pre_steps" in b:
        out["pre_steps"] = json.dumps(pre_steps(b["pre_steps"]), ensure_ascii=False)
    if "post_steps" in b:
        out["post_steps"] = json.dumps(post_steps(b["post_steps"]), ensure_ascii=False)
    return out


def insert_variant(c, fields, **extra):
    f = {**fields, **extra, "created_at": db.now()}
    with db.tx(c):
        return c.execute(f"INSERT INTO variants({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values())).lastrowid


def save_export(c):
    """把完整数据存一份到 <数据目录>/exports/。"""
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    f = config.EXPORT_DIR / f"renwei-full-{time.strftime('%Y%m%d-%H%M%S')}.json"
    f.write_text(json.dumps(Handler._dataset(None, c, only_retired=False), ensure_ascii=False, indent=1), encoding="utf-8")
    return f


def _auto_backup():
    while True:
        time.sleep(config.BACKUP_EVERY_HOURS * 3600)
        try:
            log.info("自动备份：%s", db.backup("auto"))
        except Exception:  # noqa: BLE001
            log.exception("自动备份失败")


def serve():
    logs.setup()
    db.init()
    httpd = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    # 日志里的启动摘要：不含任何口令和 key（终端里的提示另外打印，自动生成的管理口令只打印在终端）
    log.info("启动：%s:%s，数据目录 %s，大模型 %s，读者口令%s，自动备份%s，访问日志%s", config.HOST, config.PORT, config.DATA_DIR,
             config.LLM_MODEL if llm.enabled() else "未配置", "已设置" if config.PRIVATE else "未设置",
             f"每 {config.BACKUP_EVERY_HOURS:g} 小时" if config.BACKUP_EVERY_HOURS > 0 else "关闭", "开" if config.ACCESS_LOG else "关")
    print(f"{config.SITE_NAME} 已启动：http://{'localhost' if config.HOST in ('0.0.0.0', '') else config.HOST}:{config.PORT}")
    if config.ADMIN_TOKEN_GENERATED:
        print(f"管理 API 令牌保存在 {config.DATA_DIR / '.admin_token'}；网页使用管理员账号登录。")
    print("首次安装的管理员账号：admin / admin；请在账户页修改密码。已有账号不会重置。")
    print("大模型：" + (f"已配置（{config.LLM_MODEL}）" if llm.enabled() else "未配置（不能自动生成文章，但可以手动添加文章）"))
    print(f"数据目录：{config.DATA_DIR}（日志在 {logs.path()}）")
    print("读者需要注册并验证邮箱。额外读者口令：" + ("已设置（私有模式）" if config.PRIVATE else "未设置"))
    if config.BACKUP_EVERY_HOURS > 0:
        threading.Thread(target=_auto_backup, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
