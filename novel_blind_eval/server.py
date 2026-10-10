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
import io
from pathlib import Path
from collections import defaultdict
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

from . import arena, auth, config, db, integrations, llm, stats, textutil, logs, static_assets
from .runtime import BoundedHTTPServer, Busy

GOOD = ["像真人写的", "想知道后面", "有画面感", "人物像活人", "对话自然", "细节真实", "读着顺", "有意思", "不做作"]
BAD = ["AI腔", "辞藻堆砌", "套话多", "情绪说太白", "讲道理", "对话不像人话", "节奏太整齐", "空心动作",
       "啰嗦", "平淡无味", "像流水账", "太赶", "不合逻辑", "看不懂", "结尾硬拗"]
PAGES = {"/human-ai-inventory": "human-ai-inventory.html", "/long-arena": "long-arena.html", "/": "arena.html", "/read": "index.html", "/results": "results.html", "/submit": "submit.html", "/admin": "admin.html", "/about": "about.html",
         "/workspace": "workspace.html", "/jobs": "jobs.html", "/library": "library.html",
         "/update": "update.html", "/login": "login.html", "/account": "account.html", "/settings": "settings.html",
         "/integrations": "integrations.html", "/operations": "operations.html", "/experiments": "experiments.html", "/participate": "participate.html", "/automation": "automation.html", "/uploads": "uploads.html", "/model-evolution": "model-evolution.html", "/long-context": "long-context.html"}

_rate = defaultdict(list)
INSTANCE_ID = uuid.uuid4().hex
CODE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
ASSET_REVISION = hashlib.sha256(b''.join(p.read_bytes() for p in sorted(config.STATIC_DIR.rglob('*')) if p.suffix in ('.js', '.css', '.html'))).hexdigest()[:16]


def version_static_assets(data):
    """Keep each page paired with its CSS/JS after a web update, including cached proxies."""
    def replace(match):
        asset = (config.STATIC_DIR / match[2]).resolve()
        if not asset.is_relative_to(config.STATIC_DIR.resolve()) or not asset.is_file():
            return match[0]
        digest = static_assets.read(asset)[1][:12]
        return f'{match[1]}/static/{match[2]}?v={digest}{match[3]}'
    return re.sub(r'((?:src|href)=["\'])/static/([^"\'?<>]+\.(?:js|css))(["\'])',
                  replace, data.decode("utf-8")).encode("utf-8")


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


class Deferred:
    """Run network work after the request's database connection has released its lock."""
    def __init__(self, action, *, track=True):
        self.action = action
        self.track = track and config.STORAGE_BACKEND == "drive"
        if self.track:
            from .cloud import store
            store.begin_task()

    def run(self):
        try:
            return self.action()
        finally:
            if self.track:
                from .cloud import store
                store.end_task()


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
    server_version = "novel-blind-eval"

    def setup(self):
        super().setup()
        self.connection.settimeout(config.HTTP_REQUEST_TIMEOUT)

    # ------------------------------------------------------------ 基础
    def log_message(self, fmt, *args):
        pass

    def log_request(self, code='-', size='-'):
        # Never log URLs, queries, headers, IPs or request/response bodies.
        status = code if isinstance(code, int) else None
        logs.event('http.response', status=status,
                   level='error' if status and status >= 500 else 'warning' if status and status >= 400 else 'info',
                   elapsed=time.monotonic()-getattr(self, '_request_started', time.monotonic()))

    def client_ip(self):
        if config.TRUST_PROXY and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[-1].strip()
        return self.client_address[0]

    def rate_ok(self):
        if getattr(self, '_rate_result', None) is not None:
            return self._rate_result
        ip, t = self.client_ip(), time.time()
        q = [x for x in _rate[ip] if t - x < 60]
        q.append(t)
        _rate[ip] = q
        if len(_rate) > 5000:                      # 清掉一分钟没来过的 IP，免得越积越多
            for k in [k for k, v in _rate.items() if not v or t - v[-1] >= 60]:
                _rate.pop(k, None)
        self._rate_result = len(q) <= config.RATE_LIMIT_PER_MIN
        return self._rate_result

    def send_json(self, obj, status=200, extra_headers=None):
        if getattr(self, "_collect_response", False):
            self._pending_response = lambda: self.send_json(obj, status, extra_headers)
            return
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._response_status = status
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header('X-App-Revision', ASSET_REVISION)
        if status >= 400:
            self.close_connection = True
            self.send_header('Connection', 'close')
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        return self._body

    def read_body(self, path):
        need(not self.headers.get("Transfer-Encoding"), "不支持分块请求", 400)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "格式不对") from None
        automation_upload = path in ('/api/automation/v1/texts', '/api/admin/automation/texts')
        from . import user_uploads
        user_upload = path in user_uploads.UPLOAD_PATHS and self.command == 'POST'
        large = user_upload or automation_upload or path in ("/api/admin/system/import", "/api/admin/system/books", "/api/admin/system/restore", "/api/admin/ops/upload")
        if large:
            if user_upload:
                need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
                with db.connect() as c:
                    user = user_uploads.authenticate(self, c)
                    self.validate_write(self.command, path)
                    auth.limit(c, 'upload:'+user['participant_id'], user_uploads.UPLOADS_PER_HOUR, 3600)
            elif path.startswith('/api/automation/v1/'):
                from . import automation
                need(automation.authorized(self.headers.get('Authorization', '')), '自动化令牌无效', 401)
            elif not self.token_admin():
                from . import cloud, maintenance, accounts
                token = self.read_session_token()
                if config.STORAGE_BACKEND == 'drive' and accounts.ready():
                    self._user = accounts.session(token)
                elif config.STORAGE_BACKEND != 'drive' or cloud.store.ready():
                    with db.connect() as c:
                        self._user = auth.session(c, token)
                if not self._user and config.STORAGE_BACKEND == 'drive':
                    self._user = maintenance.session(token)
                    if self._user:
                        need((self.command, path) in maintenance.SYSTEM_ACTIONS,
                             '维护会话只能用于恢复操作，请重新登录后使用业务功能', 403)
                need(self.is_admin(), "需要管理员账号或管理口令", 403 if self._user else 401)
                self.require_password_change(path)
            self.validate_write(self.command, path)
        limit = 180 * 1024 * 1024 if large else config.MAX_BODY
        if user_upload:
            limit = user_uploads.MAX_BODY
        if automation_upload:
            from . import automation
            limit = automation.MAX_BODY
        need(0 <= n <= limit, "内容太大", 413)
        deadline = time.monotonic() + (120 if large else 15)
        raw = bytearray()
        try:
            while len(raw) < n:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.connection.settimeout(remaining)
                block = self.rfile.read1(min(65536, n - len(raw)))
                need(block, "请求内容不完整", 400)
                raw.extend(block)
                self._body_bytes_read += len(block)
        except TimeoutError:
            self.close_connection = True
            raise ApiError(408, "请求读取超时，请重试") from None
        finally:
            self.connection.settimeout(15)
        if path == '/api/admin/ops/upload':
            self._upload = io.BytesIO(raw)
            return
        try:
            self._body = json.loads(raw.decode("utf-8")) if raw else {}
            need(isinstance(self._body, dict), "请求内容必须是对象")
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "格式不对") from None

    def require_password_change(self, path):
        if self._user and self._user["must_change_password"] and not self.token_admin():
            need(path in ("/account", "/static/account.html", "/api/auth/me", "/api/auth/password", "/api/auth/logout"),
                 "请先在账户页修改初始密码", 403)

    def redirect(self, target):
        if self._collect_response:
            self._pending_response = lambda: self.redirect(target)
            return
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def page(self, name, path, query):
        """Serve a static shell after authentication, without business reads."""
        self.require_password_change(path)
        if name.endswith('.html') and name not in ('login.html', 'about.html'):
            if not self._user:
                return self.redirect('/login?next=' + quote(path + ('?' + query if query else ''), safe=''))
            if name in ('human-ai-inventory.html', 'admin.html', 'workspace.html', 'jobs.html', 'library.html',
                        'update.html', 'settings.html', 'integrations.html', 'operations.html', 'experiments.html',
                        'automation.html', 'model-evolution.html', 'long-context.html'):
                need(self.is_admin(), '只有管理员能打开此页面', 403)
        target = None
        if config.STORAGE_BACKEND == 'drive' and name in ('update.html', 'operations.html'):
            target = '/settings#' + ('updates' if name == 'update.html' else 'files')
        elif name == 'integrations.html':
            target = '/settings#mail'
        if target:
            if self.headers.get('X-Page-Navigation') == '1':
                self._page_target = target
                return self.static('settings.html')
            return self.redirect(target)
        return self.static(name)

    def account_unavailable_page(self, message):
        """Keep a repair entry without granting access to a protected shell."""
        if self._collect_response:
            self._pending_response = lambda: self.account_unavailable_page(message)
            return
        url = urlparse(self.path)
        retry_path = '/' + url.path.lstrip('/') + ('?' + url.query if url.query else '')
        data = version_static_assets((
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>账户服务暂不可用 · novel-blind-eval</title><link rel="stylesheet" href="/static/app.css">'
            '</head><body><main><section class="card"><h1>暂时无法验证账户</h1>'
            '<p role="alert">' + html.escape(message) + '</p><p>登录 Cookie 已保留。请稍后重试；'
            '管理员也可打开系统设置，使用安装管理口令进行救援。</p>'
            '<p><a href="' + html.escape(retry_path, quote=True) + '">重新验证</a> · '
            '<a href="/login">打开登录页</a> · <a href="/settings">打开系统设置</a></p>'
            '</section></main></body></html>').encode())
        self.send_response(503)
        for name, value in [('Content-Type', 'text/html; charset=utf-8'), ('Content-Length', str(len(data))),
                            ('Cache-Control', 'no-store'), ('Retry-After', '1'),
                            ('X-Content-Type-Options', 'nosniff'), ('X-Frame-Options', 'DENY')]:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def participant(self, c):
        need(self._user, "请先登录并验证邮箱", 401)
        return self._user["participant_id"]

    def token_admin(self):
        if getattr(self, '_user_api', False):
            return False  # An explicit personal credential never falls back to admin cookies/tokens.
        keys = self.headers.get_all('X-API-Key')
        if keys is not None:
            from . import admin_keys
            need(urlparse(self.path).path.startswith('/api/admin/'), '管理员 API 密钥仅用于管理接口', 401)
            need(len(keys) == 1 and admin_keys.authorized(keys[0]), '管理员 API 密钥无效', 401)
            return True
        tok = self.headers.get("X-Admin-Token", "")
        return bool(tok) and hmac.compare_digest(tok.encode(), config.ADMIN_TOKEN.encode())

    def is_admin(self):
        if getattr(self, '_user_api', False):
            return False
        return self.token_admin() or bool(self._user and self._user["role"] == "admin")

    def can_manage_roles(self, c):
        """Only the pinned bootstrap account's active session may change roles."""
        if getattr(self, '_user_api', False) or self.token_admin() or not self._user:
            return False
        if isinstance(self._user, dict) and self._user.get('maintenance'):
            return False
        current = c.execute("SELECT id,participant_id,username,role,disabled,must_change_password FROM users WHERE id=?",
                            (self._user['id'],)).fetchone()
        active_session = c.execute("SELECT 1 FROM sessions WHERE token_hash=? AND user_id=? AND expires>?",
                                   (auth.digest(self.read_session_token()), self._user['id'], time.time())).fetchone()
        return bool(active_session and current and auth.is_primary_admin(c, current)
                    and not current['must_change_password'])

    def is_super_admin(self, c):
        # Business reads in Drive mode contain no active sessions: the host
        # account database is authoritative for revocation and role changes.
        from . import accounts
        if config.STORAGE_BACKEND == 'drive' and accounts.ready():
            with accounts.connect() as identity:
                return self.can_manage_roles(identity)
        return self.can_manage_roles(c)

    def session_cookie(self, value):
        secure = "; Secure" if config.TRUST_PROXY and self.headers.get("X-Forwarded-Proto") == "https" else ""
        self._set_cookie = f"novel-blind-eval_session={value}; Path=/; Max-Age={2592000 if value else 0}; HttpOnly; SameSite=Lax{secure}"

    def read_session_token(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return ""
        entry = jar.get("novel-blind-eval_session") or jar.get("rw_session")
        return entry.value if entry else ""

    def validate_write(self, method, path):
        if method == "GET":
            return
        content_type = 'application/octet-stream' if path == '/api/admin/ops/upload' else 'application/json'
        empty_revoke = (method == 'DELETE' and path in ('/api/admin/system/admin-api-key', '/api/user/api-key')
                        and self.headers.get('Content-Length', '0') == '0' and not self.headers.get('Transfer-Encoding'))
        need(empty_revoke or self.headers.get("Content-Type", "").split(";")[0].strip().lower() == content_type, "提交格式不正确", 415)
        origin = self.headers.get("Origin")
        expected = config.PUBLIC_URL if config.STORAGE_BACKEND == "drive" else None
        need(not origin or (origin == expected if expected else urlparse(origin).netloc == self.headers.get("Host")), "请求来源不正确", 403)
        if self._user and not self.token_admin() and not getattr(self, '_user_api', False):
            need(hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), self._user["csrf"].encode()), "页面已过期，请刷新后重试", 403)

    def has_access(self):
        """私有部署（设了 ACCESS_TOKEN）时，读者要带上读者口令；管理员口令也算。"""
        if not config.PRIVATE or self.is_admin():
            return True
        tok = self.headers.get("X-Access-Token", "")
        return bool(tok) and hmac.compare_digest(tok.encode(), config.ACCESS_TOKEN.encode())

    def account_api(self, method, path):
        """Identity actions commit locally and never enter the Drive lock."""
        from . import accounts, cloud, maintenance
        token = self.read_session_token()
        cookie = None
        with accounts.connect() as c:
            self._user = auth.session(c, token)
            self.require_password_change(path)
            self.validate_write(method, path)
            need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
            if path.startswith('/api/admin/users'):
                need(self.is_admin(), '需要管理员账号', 403 if self._user else 401)
                out = self.admin(c, method, path.split('/')[3:], {})
            else:
                action = path[len('/api/auth/'):]
                if action == 'register':
                    values = integrations.settings(c)
                    if str(values.get('INVITE_REQUIRED', '0')) == '1':
                        invitation = values['ACCESS_TOKEN']
                        need(invitation, '管理员尚未设置邀请口令，暂不开放注册', 503)
                        provided = self.headers.get('X-Access-Token', '') or self.body().get('invitation_code', '')
                        need(isinstance(provided, str) and hmac.compare_digest(provided.encode(), invitation.encode()), '邀请口令不正确', 403)
                if action == 'me' and method == 'GET':
                    user = self._user or maintenance.session(token, identity=c)
                    info = maintenance.public(user) if user and not self._user else auth.user_info(user, c) if user else None
                    out = dict(user=info, csrf=user['csrf'] if user else '',
                               storage_ready=cloud.store.ready())
                else:
                    need(method == 'POST', '没有这个接口', 404)
                    # Old recovery cookies are allowed to log out but cannot mutate accounts.
                    if action == 'logout' and not self._user:
                        self._user = maintenance.session(token, identity=c)
                        self.validate_write(method, path)
                    out, cookie = auth.route(c, action, self.body(), self.client_ip(), self._user, token)
                    if action == 'logout':
                        maintenance.logout(token)
                    if action == 'login':
                        out['storage_ready'] = cloud.store.ready()
        # Mail delivery is account work: do not wrap in Deferred (a Drive task).
        if isinstance(out, auth.Pending):
            out = out.run()
        if cookie is not None:
            self.session_cookie(cookie)
        return self.send_json(out, extra_headers=[('Set-Cookie', self._set_cookie)] if self._set_cookie else [])

    # ------------------------------------------------------------ 分发
    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch('DELETE')

    def dispatch(self, method):
        self._request_started = time.monotonic()
        self._collect_response = True
        self._pending_response = None
        self._body = {}
        self._body_bytes_read = 0
        self._response_status = 0
        self._rate_result = None
        self.connection.settimeout(15)
        try:
            self._dispatch(method)
        finally:
            self._collect_response = False
        if self._pending_response:
            try:
                self._pending_response()
                self.discard_rejected_body()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                self.close_connection = True

    def discard_rejected_body(self):
        """Keep a late small body from resetting an already sent rejection.

        Authentication stays before body parsing. Cleanup happens after the
        response and outside database locks, bounded by both bytes and time.
        """
        if self._response_status < 400 or self.headers.get('Transfer-Encoding'):
            return
        lengths = self.headers.get_all('Content-Length') or []
        if len(lengths) != 1:
            return
        try:
            remaining = min(65536, int(lengths[0]) - self._body_bytes_read)
        except ValueError:
            return
        if remaining <= 0:
            return
        self.close_connection = True
        deadline = time.monotonic() + .1
        try:
            self.wfile.flush()
            while remaining > 0:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                block = self.rfile.read1(min(8192, remaining))
                if not block:
                    break
                remaining -= len(block)
        except (OSError, TimeoutError):
            pass  # The rejection has already been sent; never retry the action.

    def _dispatch(self, method):
        from . import cloud, drive, system, experiments, automation, maintenance, accounts
        self._set_cookie = None
        self._user = None
        self._user_api = False
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            if path == '/api/admin/users' or path.startswith('/api/admin/users/'):
                # Keep identity administration on exactly one dispatch path.
                # urlparse strips semicolon parameters, while int() accepts
                # aliases such as +2; neither may fall through to Drive writes.
                match = re.fullmatch(r'/api/admin/users(?:/([1-9][0-9]{0,18}))?', path)
                need(not url.params and match and (not match[1] or int(match[1]) <= 9223372036854775807),
                     '没有这个账户管理接口', 404)
            if self.headers.get_all('X-API-Key') is not None:
                need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
                keys = self.headers.get_all('X-API-Key')
                need(len(keys) == 1, 'API 密钥头重复', 401)
                if keys[0].startswith('nbe_user_'):
                    from . import user_keys, user_uploads
                    self._user_api = True
                    need((method, path) in user_keys.ALLOWED, '个人 API 密钥无此接口权限', 403)
                    with db.connect() as c:
                        user_uploads.authenticate(self, c)
                else:
                    self.token_admin()
            if path == "/api/health" and method == "GET":
                ready = config.STORAGE_BACKEND != "drive" or cloud.store.ready()
                runtime = self.server.runtime_metrics() if hasattr(self.server, "runtime_metrics") else {}
                return self.send_json({"ok": ready, "instance": os.environ.get("NOVEL_BLIND_EVAL_BOOT_ID", INSTANCE_ID),
                                       "code_sha256": CODE_SHA256, "protocol": 1, "runtime": runtime}, 200 if ready else 503)
            if path == "/api/oauth/callback" and method == "GET":
                return self.oauth_callback(parse_qs(url.query))
            if method == "GET":
                name = PAGES.get(path) or (path[len("/static/"):] if path.startswith("/static/") else "")
                if name and (not name.endswith(".html") or name in ("settings.html", "login.html", "about.html")):
                    return self.static(name)
                if path == "/api/config":
                    return self.send_json(self.api_config(None, [], {}))
                if name.endswith('.html') and config.STORAGE_BACKEND == 'drive':
                    # Host identities are authoritative even when Google is
                    # unreachable, reconnecting, or has an uncertain write.
                    try:
                        self._user = accounts.session(self.read_session_token())
                    except auth.AuthError as exc:
                        if exc.status != 503:
                            raise
                        return self.account_unavailable_page(str(exc))
                    if not self._user and maintenance.session(self.read_session_token()):
                        return self.redirect('/settings')
                    return self.page(name, path, url.query)
            if method != "GET":
                self.validate_write(method, path)
                self.read_body(path)
            if config.STORAGE_BACKEND == 'drive' and (
                    path.startswith('/api/auth/') or path == '/api/admin/users' or re.fullmatch(r'/api/admin/users/\d+', path)) and accounts.ready():
                return self.account_api(method, path)
            if path == '/api/admin/runtime-logs' or path == '/api/admin/recovery' or path.startswith('/api/admin/recovery/'):
                from . import recovery_jobs
                need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
                if not self.token_admin():
                    token = self.read_session_token()
                    if config.STORAGE_BACKEND == 'drive' and accounts.ready():
                        self._user = accounts.session(token)
                    else:
                        try:
                            with db.read() as c:
                                self._user = auth.session(c, token)
                        except cloud.Unavailable:
                            self._user = maintenance.session(token)
                need(self.is_admin(), '需要管理员账号', 403 if self._user else 401)
                self.require_password_change(path)
                self.validate_write(method, path)
                # Logs/status have no Drive writer reservation; reconnect runs in a worker.
                if isinstance(self._user, dict) and self._user.get('maintenance'):
                    need(method == 'GET', '维护会话请先在系统设置恢复云盘，再恢复生成任务', 403)
                out = recovery_jobs.handle(method, path.split('/')[3:], self.body() if method == 'POST' else {}, parse_qs(url.query))
                return self.send_json(out)
            # Drive outages must not lock the administrator out of the repair door.
            # The maintenance session is authenticated with a host-side verifier,
            # while every business request below still requires the Drive store.
            if config.STORAGE_BACKEND == "drive" and path == "/api/auth/login" and method == "POST" and not cloud.store.ready():
                out, cookie = maintenance.login(self.body(), self.client_ip())
                if cookie is not None:
                    self.session_cookie(cookie)
                return self.send_json(out, extra_headers=[("Set-Cookie", self._set_cookie)] if self._set_cookie else [])
            if config.STORAGE_BACKEND == "drive" and path == "/api/auth/me" and method == "GET" and not cloud.store.ready():
                user = maintenance.session(self.read_session_token())
                return self.send_json({"user": user, "csrf": user.get("csrf", "") if user else ""})
            if config.STORAGE_BACKEND == "drive" and path == "/api/auth/logout" and method == "POST" and not cloud.store.ready():
                user = maintenance.session(self.read_session_token())
                if user:
                    maintenance.logout(self.read_session_token())
                    self.session_cookie("")
                    return self.send_json({"ok": True}, extra_headers=[("Set-Cookie", self._set_cookie)])
            if path.startswith('/api/user/'):
                from . import user_uploads
                need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
                return self.send_json(user_uploads.handle(self, method, path, parse_qs(url.query)))
            if path.startswith(('/api/automation/v1/', '/api/admin/automation/')):
                need(self.rate_ok(), '请求太频繁，请稍后重试', 429)
                external = path.startswith('/api/automation/v1/')
                if external:
                    need(automation.authorized(self.headers.get('Authorization', '')), '自动化令牌无效', 401)
                else:
                    if not self.token_admin():
                        with db.connect() as c:
                            self._user = auth.session(c, self.read_session_token())
                    need(self.is_admin(), '需要管理员账号', 403 if self._user else 401)
                    self.require_password_change(path)
                    self.validate_write(method, path)
                with automation.task():
                    out = automation.handle(self, method, path, external)
                code = 202 if method == 'POST' and path.endswith('/texts') else 200
                return self.send_json(out, code)
            if path == "/api/admin/system" or path.startswith("/api/admin/system/"):
                need(self.rate_ok(), "请求太频繁了", 429)
                if not self.token_admin():
                    token = self.read_session_token()
                    if config.STORAGE_BACKEND == 'drive' and accounts.ready():
                        self._user = accounts.session(token)
                    elif config.STORAGE_BACKEND != 'drive' or cloud.store.ready():
                        with db.connect() as c:
                            self._user = auth.session(c, token)
                    if not self._user:
                        self._user = maintenance.session(token)
                    if isinstance(self._user, dict) and self._user.get('maintenance', False):
                        need((method, path) in maintenance.SYSTEM_ACTIONS, '维护会话只能用于恢复操作，请重新登录后使用业务功能', 403)
                    need(self._user, "需要管理员账号或管理口令", 401)
                need(self.is_admin(), "需要管理员账号或管理口令", 403 if self._user else 401)
                self.require_password_change(path)
                self.validate_write(method, path)
                # OAuth, reconnect, restore and update must run outside the database lock.
                out = system.handle(self, method, path)
                return self.send_json(out, extra_headers=[("Set-Cookie", self._set_cookie)] if self._set_cookie else [])
            # Explicit read-only business routes can use the confirmed image
            # while a checkpoint uploads. Account and recovery routing above
            # keeps its own availability policy; GET /next and /battle write.
            readonly = method == "GET" and (
                (path in PAGES and path not in ("/account", "/login", "/settings")) or path in {
                    "/api/batches", "/api/results", "/api/results/catalog", "/api/arena",
                    "/api/admin/human-ai/inventory", "/api/admin/jobs", "/api/admin/generation-schedules",
                    "/api/admin/workspace", "/api/admin/workspace/inventory", "/api/admin/overview", "/api/admin/texts",
                    "/api/admin/settings", "/api/admin/settings/model-test", "/api/admin/logs",
                    "/api/admin/strategies", "/api/admin/batches", "/api/admin/model-groups",
                    "/api/admin/model-profiles", "/api/admin/model-routing",
                } or path.startswith(('/api/human-ai/tasks/', '/api/admin/human-ai/plans', '/api/admin/evolution/', '/api/admin/self-evolution', '/api/admin/long-context', '/api/admin/plot-logic')))
            with (db.read() if readonly else db.connect()) as c:
                token = self.read_session_token()
                self._user = auth.session(c, token)
                self.require_password_change(path)
                if method == "GET" and (path in PAGES or path.startswith("/static/")):
                    # Protect direct /static/foo.html access too; scripts/styles stay public.
                    name = PAGES.get(path) or path[len("/static/"):]
                    return self.page(name, path, url.query)
                if method == "GET" and path == "/api/admin/settings/drive/callback":
                    need(self.is_admin(), "需要管理员账号", 403 if self._user else 401)
                    try:
                        self.admin(c, method, ["settings", "drive", "callback"], parse_qs(url.query))
                        target = "/integrations?drive=connected"
                    except ApiError as e:
                        target = "/integrations?drive=error&message=" + quote(e.msg[:200], safe="")
                    return self.redirect(target)
                need(path.startswith("/api/"), "找不到这个页面", 404)
                need(self.rate_ok(), "请求太频繁了，稍等一会儿再试", 429)
                self.validate_write(method, path)
                if method != "GET" and config.STORAGE_BACKEND == "local":
                    from . import operations, update
                    need(not (operations.root() / 'restore.json').exists(), '正在恢复备份，请稍后重新登录', 503)
                    need(not update._job.get('running'), '正在更新，请稍后提交', 503)
                # The legacy model-test URL is shared by both storage backends.
                if path.startswith('/api/admin/ops/') and not (path == '/api/admin/ops/model-test' and method == 'POST'):
                    need(self.is_admin(), '需要管理员账号', 403 if self._user else 401)
                    need(config.STORAGE_BACKEND == 'local', '云盘模式请在系统设置中管理数据', 409)
                    q = parse_qs(url.query)
                    from . import operations
                    if path == '/api/admin/ops/upload' and method == 'POST':
                        self.connection.settimeout(60)
                        try:
                            length = int(self.headers.get('Content-Length', '0'))
                        except ValueError:
                            raise ApiError(400, '文件长度不正确') from None
                        if 'upload_id' in q:
                            try:
                                offset,total = int(q.get('offset',['-1'])[0]),int(q.get('total',['0'])[0])
                            except ValueError:
                                raise ApiError(400, '上传偏移不正确') from None
                            return self.send_json(operations.receive_chunk(self._upload,length,q.get('kind',[''])[0],q.get('name',[''])[0],q['upload_id'][0],offset,total))
                        return self.send_json(operations.receive(self._upload, length, q.get('kind', [''])[0], q.get('name', [''])[0]))
                    if path == '/api/admin/ops/download' and method == 'GET':
                        file = operations.file_path(q.get('kind', [''])[0], q.get('name', [''])[0])
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/octet-stream')
                        self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(file.name, safe=''))
                        self.send_header('Content-Length', str(file.stat().st_size))
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('X-Content-Type-Options', 'nosniff')
                        self.end_headers()
                        import shutil
                        with file.open('rb') as f:
                            shutil.copyfileobj(f, self.wfile)
                        return
                if path.startswith("/api/auth/"):
                    action = path[len("/api/auth/"):]
                    if action == "register":
                        policy = integrations.settings(c)
                        invite_required = str(policy.get('INVITE_REQUIRED', '0')) == '1'
                        if invite_required:
                            invitation = policy.get('ACCESS_TOKEN', '')
                            need(invitation, "管理员尚未设置邀请口令，暂不开放注册", 503)
                            provided = self.headers.get('X-Access-Token', '') or self.body().get('invitation_code', '')
                            need(isinstance(provided, str) and hmac.compare_digest(provided.encode(), invitation.encode()),
                                 "邀请口令不正确", 403)
                    if method == "GET" and action == "me":
                        out = {"user": auth.user_info(self._user, c) if self._user else None,
                               "csrf": self._user["csrf"] if self._user else ""}
                    else:
                        need(method == "POST", "没有这个接口", 404)
                        out, cookie = auth.route(c, action, self.body(), self.client_ip(), self._user, token)
                        if isinstance(out, auth.Pending):
                            out = Deferred(out.run)
                        if cookie is not None:
                            self.session_cookie(cookie)
                else:
                    if path.startswith("/api/admin/"):
                        need(self.is_admin(), "需要管理员账号", 403 if self._user else 401)
                    elif path != "/api/config":
                        need(self._user, "请先登录并验证邮箱", 401)
                        need(self.has_access(), "需要读者口令", 403)
                    out = self.route(c, method, path, parse_qs(url.query))
            if isinstance(out, Deferred):
                out = out.run()
            headers = [("Set-Cookie", self._set_cookie)] if self._set_cookie else []
            self.send_json(out, 202 if isinstance(out, dict) and out.get('mode') == 'human_ai' and out.get('queued') else 200, extra_headers=headers)
        except Busy as e:
            self.send_json({"error": str(e)}, 503, [("Retry-After", "1")])
        except ApiError as e:
            self.send_json({"error": e.msg}, e.status)
        except automation.Error as e:
            self.send_json({'error': str(e)}, e.status)
        except auth.AuthError as e:
            self.send_json({"error": str(e)}, e.status)
        except (cloud.Unavailable, drive.DriveError) as e:
            self.send_json({"error": str(e)}, 503)
        except (experiments.ExperimentError, llm.ConfigurationChanged) as e:
            self.send_json({"error": str(e)}, 400)
        except (ValueError, TypeError):
            self.send_json({"error": "输入格式不正确，请检查填写内容"}, 400)
        except Exception as e:  # noqa: BLE001
            number = logs.event("http.request", error=e)
            self.send_json({"error": "服务器操作失败（编号 " + number + "），请联系管理员"}, 500)

    def oauth_callback(self, query):
        from . import cloud, credentials, drive
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            jar.clear()
        browser = jar["novel-blind-eval_oauth"].value if "novel-blind-eval_oauth" in jar else ""
        stage = "oauth"
        try:
            auth = drive.oauth.finish((query.get("state") or [""])[0], (query.get("code") or [""])[0], browser,
                                      error=(query.get("error") or [""])[0])
            stage = "busy"
            cloud.store.recovery.cancel()
            with cloud.store.lock:
                if cloud.store.active_tasks or (cloud.store.memory is not None and not cloud.store.error and
                        cloud.store.memory.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone()):
                    raise cloud.Unavailable("请等后台任务结束后再授权")
                stage = "credentials"
                credentials.save(auth)
                stage = "drive"
                cloud.store.attach(drive.Client(auth))
            title = "Google Drive 已连接"
            message = "Google Drive 已连接。数据已从云盘载入，可以返回系统设置。"
            hint = "之后的每次数据修改都会直接保存到你的个人云盘。"
            status = 200
        except Exception as exc:
            title, hint = {
                "oauth": ("Google 授权未完成", "本次授权尚未保存。请按上方原因处理后，从系统设置重新开始授权。"),
                "busy": ("请等后台任务结束", "本次授权凭据尚未保存。请等任务结束后重新授权。"),
                "credentials": ("授权凭据未能保存", "Google 已返回授权，但服务器未能保存凭据。请检查服务器密钥配置目录的写入权限后重新授权。"),
                "drive": ("Google 授权已保存，云盘连接未完成", "授权凭据已保存。请按上方原因处理，再回系统设置点击「重新连接云盘」。仅在提示令牌失效或权限不足时重新授权。"),
            }[stage]
            message = str(exc) if isinstance(exc, (drive.DriveError, cloud.Unavailable)) else "此步骤发生内部错误，请检查配置后重试。"
            status = 400 if stage == "oauth" else 503
        body = ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<meta name='referrer' content='no-referrer'><title>Google Drive 授权 · novel-blind-eval</title>"
                "<link rel='stylesheet' href='/static/app.css'><link rel='stylesheet' href='/static/settings.css'></head>"
                "<body class='oauth-result'><main class='wrap narrow'><p class='eyebrow'>NOVEL-BLIND-EVAL · GOOGLE DRIVE</p>"
                "<section class='card' aria-labelledby='result-title'><h1 id='result-title'>" + html.escape(title) + "</h1>"
                "<p role='status'>" + html.escape(message) + "</p><p class='lead'>" + html.escape(hint) +
                "</p><a class='solid' href='/settings'>返回系统设置</a></section></main></body></html>").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Set-Cookie", "novel-blind-eval_oauth=; Path=/api/oauth/callback; Max-Age=0; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def static(self, name):
        if getattr(self, "_collect_response", False):
            f = (config.STATIC_DIR / name).resolve()
            need(f.is_relative_to(config.STATIC_DIR.resolve()) and f.is_file(), "找不到这个页面", 404)
            self._pending_response = lambda: self.static(name)
            return
        f = (config.STATIC_DIR / name).resolve()
        need(f.is_relative_to(config.STATIC_DIR.resolve()) and f.is_file(), "找不到这个页面", 404)
        etag, packed, immutable = None, None, False
        cache_control = 'no-store'
        if f.suffix == '.html':
            data = version_static_assets(f.read_bytes())
            # Font CSS is optional for first paint. Keep a versioned address for
            # the shared loader without blocking HTML/CSS parsing on this file.
            fonts = config.STATIC_DIR / 'fonts' / 'fonts.css'
            if fonts.is_file():
                font_url = '/static/fonts/fonts.css?v=' + static_assets.read(fonts)[1][:12]
                data = data.replace(b'</head>', f'<meta name="app-fonts" content="{font_url}"></head>'.encode())
            data = data.replace(b'</head>', f'<meta name="app-revision" content="{ASSET_REVISION}"></head>'.encode())
        else:
            data, digest, packed = static_assets.read(f)
            immutable = parse_qs(urlparse(self.path).query).get('v') == [digest[:12]]
            cache_control = 'public, max-age=31536000, immutable' if immutable else 'public, no-cache'
            zipped = packed is not None and static_assets.accepts_gzip(self.headers.get('Accept-Encoding', ''))
            etag = '"' + digest + ('-gzip' if zipped else '') + '"'
            if zipped:
                data = packed
        unchanged = etag and static_assets.matches(self.headers.get('If-None-Match', ''), etag)
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(304 if unchanged else 200)
        self.send_header("Content-Type", ctype)
        if not unchanged:
            self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        if etag:
            self.send_header('ETag', etag)
        if packed is not None:
            self.send_header('Vary', 'Accept-Encoding')
            if zipped:
                self.send_header('Content-Encoding', 'gzip')
        self.send_header('X-App-Revision', ASSET_REVISION)
        if getattr(self, '_page_target', ''):
            self.send_header('X-Page-Target', self._page_target)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if not unchanged:
            self.wfile.write(data)

    def route(self, c, method, path, q):
        from . import experiments
        raw_batch = self.body().get("batch_id") if method != "GET" else None
        raw_batch = raw_batch or q.get("batch_id", [None])[0]
        self._batch_id = int(raw_batch) if raw_batch else None
        if path == "/api/batches":
            need(method == "GET", "没有这个接口", 404)
            return {"batches": db.rows(c.execute("SELECT id,name,status FROM batches ORDER BY id DESC"))}
        if path == "/api/batch/join":
            need(method == "POST" and self._batch_id, "请指定实验批次")
            with db.tx(c):
                mode = experiments.assign(c, self._batch_id, self.participant(c))
            return {"mode": mode, "batch_id": self._batch_id}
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
            ("POST", "human-ai"): self.api_human_ai,
            ("GET", "human-ai"): self.api_human_ai,
            ("GET", "arena"): self.api_arena,
        }
        if parts == ['long-context', 'next'] and method == 'POST':
            from . import long_context_review
            pid = self.participant(c)
            return Deferred(lambda: long_context_review.issue_next(pid), track=False)
        if parts == ['long-context', 'vote'] and method == 'POST':
            from . import long_context_review
            pid, body = self.participant(c), self.body()
            return Deferred(lambda: long_context_review.submit_vote(pid, body), track=False)
        if parts and parts[0] == "admin":
            return self.admin(c, method, parts[1:], q)
        if method == "POST" and parts == ["battle", "skip"]:
            return self.api_battle_skip(c, parts, q)
        if key == ("GET", "variants") and len(parts) == 3 and parts[2] == "highlights":
            return self.api_variant_highlights(c, int(parts[1]))
        need(key in pub, "没有这个接口", 404)
        return pub[key](c, parts, q)

    # ------------------------------------------------------------ 公开接口
    def automation_scope(self, c, allowed, q):
        if q.get('automation_id'):
            from . import automation
            need(not self._batch_id, '自动化开发样本与正式批次不能同时筛选')
            return automation.filter_ids(c, allowed, q['automation_id'][0], to_int(q.get('round', ['1'])[0]))
        return allowed

    def api_config(self, c, parts, q):
        from . import accounts, cloud
        verification = config.EMAIL_VERIFICATION_REQUIRED
        private = config.PRIVATE
        invitation_required = config.INVITE_REQUIRED
        if config.STORAGE_BACKEND == 'drive':
            try:
                # Login loads this endpoint too. Resolve model status against
                # the confirmed snapshot without acquiring the Drive writer.
                with cloud.store.read(timeout=0):
                    models_ready = llm.enabled()
            except cloud.Unavailable:
                models_ready = False
        else:
            models_ready = llm.enabled()
        if config.STORAGE_BACKEND == 'drive' and accounts.ready():
            policy = accounts.policy()
            verification = policy['EMAIL_VERIFICATION_REQUIRED'] != '0'
            private = bool(policy['ACCESS_TOKEN'])
            invitation_required = str(policy.get('INVITE_REQUIRED', '1' if private else '0')) == '1'
        return dict(site_name=config.SITE_NAME, instance=INSTANCE_ID, reveal_after=config.REVEAL_AFTER, good=GOOD, bad=BAD,
                    llm=models_ready, private=private, storage_backend=config.STORAGE_BACKEND,
                    email_verification_required=verification,
                    invitation_required=invitation_required,
                    storage_ready=config.STORAGE_BACKEND != 'drive' or cloud.store.ready(),
                    preview=getattr(config, "PREVIEW_MODE", False),
                    arena_reveal=config.ARENA_REVEAL, arena_min_seconds=config.ARENA_MIN_SECONDS, judge_min_seconds=config.JUDGE_MIN_SECONDS,
                    human_ai_preset=llm.HUMAN_AI_PRESET, human_ai_max_chars=llm.human_ai_max_chars())

    def api_me(self, c, parts, q):
        pid = self.participant(c)
        n = c.execute("SELECT COUNT(*) n FROM judgments WHERE participant_id=?", (pid,)).fetchone()["n"]
        # Keep the legacy response key for older reading pages, but there is
        # only one display identity: the authenticated account username.
        return dict(nickname=self._user['username'], username=self._user['username'], judged=n,
                    needs_username=auth.user_info(self._user, c)['needs_username'])

    def api_set_me(self, c, parts, q):
        self.participant(c)
        # Compatibility for cached pages: obsolete nickname submissions cannot
        # change the login name or create a second display name.
        return {"ok": True, "nickname": self._user['username'], "username": self._user['username']}

    def api_next(self, c, parts, q):
        pid = self.participant(c)
        from . import experiments
        db.archive_stale(c)
        allowed, split = experiments.issuance(c, self._batch_id, pid, "judge")
        allowed = self.automation_scope(c, allowed, q)
        last = c.execute("SELECT t.premise_id FROM judgments j JOIN texts t ON t.id=j.text_id WHERE j.participant_id=? "
                         "ORDER BY j.id DESC LIMIT 1", (pid,)).fetchone()
        # 打过分的不再发；擂台里揭晓过的也不发（否则读者已经知道答案）
        unseen = "t.id NOT IN (SELECT text_id FROM judgments WHERE participant_id=:pid)"
        if config.ARENA_REVEAL:
            unseen += (" AND t.id NOT IN (SELECT text_a FROM battles WHERE participant_id=:pid)"
                       " AND t.id NOT IN (SELECT text_b FROM battles WHERE participant_id=:pid)")
        where = "WHERE t.active=1 AND t.archived=0 AND COALESCE((SELECT mode FROM premises WHERE id=t.premise_id),'standard')='standard' AND t.id IN (" + ",".join(map(str, sorted(allowed))) + ") AND " + db.pool(c) + " AND " + unseen
        cands = c.execute(
            "SELECT t.id, t.content, t.premise_id, (SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n "
            "FROM texts t JOIN variants v ON v.id=t.variant_id " + where +
            " ORDER BY n ASC, RANDOM() LIMIT 12", {"pid": pid}).fetchall()
        if not cands:
            return {"done": True}
        pick = next((r for r in cands if not last or r["premise_id"] != last["premise_id"]), cands[0])
        remaining = c.execute("SELECT COUNT(*) n FROM texts t JOIN variants v ON v.id=t.variant_id " + where,
                              {"pid": pid}).fetchone()["n"]
        with db.tx(c):
            db.issue(c, pid, "judge", pick["id"], batch_id=self._batch_id, split=split)
        return {"text": {"id": pick["id"], "content": pick["content"]}, "remaining": remaining}

    def api_judge(self, c, parts, q):
        pid = self.participant(c)
        b = self.body()
        tid = to_int(b.get("text_id"))
        human, read = b.get("human"), b.get("read")
        need(human in (-2, -1, 0, 1, 2) and read in (-1, 0, 1), "打分不完整")
        tags = b.get("tags") or {}
        tags = {"good": [x for x in tags.get("good", []) if x in GOOD], "bad": [x for x in tags.get("bad", []) if x in BAD]}
        from . import experiments
        with db.tx(c):
            db.archive_stale(c)
            old = c.execute("SELECT human, read, seq, fast, batch_id FROM judgments WHERE participant_id=? AND text_id=?", (pid, tid)).fetchone()
            if old:
                # 同样的提交又来一次（比如网络断了重试）：返回原来的结果，不重复计；内容不一样就是想改分
                need((old["human"], old["read"]) == (human, read), "这篇已经打过分了", 409)
                seq = old["seq"]
                fast = old["fast"]
                batch_id = old["batch_id"]
            else:
                iss = db.issued(c, pid, "judge", tid)
                need(iss and not iss["used_at"], "这篇不是发给你的，换一篇吧（一直出现的话，请允许本站保存 Cookie）", 410)
                experiments.validate_vote(c, iss)
                batch_id = iss["batch_id"]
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
                seq = c.execute("SELECT COUNT(*) n FROM judgments WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
                seconds = read_seconds(b, iss)
                fast = int(seconds < max(config.JUDGE_MIN_SECONDS, 10 if batch_id else 0))
                jid = c.execute("INSERT INTO judgments(participant_id,text_id,human,read,tags,comment,seconds,seq,created_at,fast,quality_source) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,'issued-v1')",
                                (pid, tid, human, read, json.dumps(tags, ensure_ascii=False), clip(b.get("comment"), 1000),
                                 seconds, seq, db.now(), fast)).lastrowid
                c.execute("UPDATE judgments SET batch_id=?,split=? WHERE id=?", (batch_id, iss["split"], jid))
                for quote, kind, tg, cm in hls:
                    c.execute("INSERT INTO highlights(judgment_id,text_id,participant_id,quote,kind,tags,comment) VALUES(?,?,?,?,?,?,?)",
                              (jid, tid, pid, quote, kind, tg, cm))
                c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), iss["id"]))
                c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
        out = {"ok": True, "judged": seq, "counted": not fast}
        n = config.REVEAL_AFTER
        if not batch_id and n > 0 and seq and seq % n == 0:
            rs = c.execute("SELECT j.human, t.content, v.kind, v.name FROM judgments j JOIN texts t ON t.id=j.text_id "
                           "JOIN variants v ON v.id=t.variant_id WHERE j.participant_id=? AND j.seq<=? ORDER BY j.seq DESC LIMIT ?",
                           (pid, seq, n)).fetchall()
            items = [dict(start=r["content"][:40], truth="真人写的" if r["kind"] == "human" else
                          f"AI 写的（{r['name']}）" if config.REVEAL_DETAIL == "name" else "AI 写的",
                          guess=r["human"], right=(None if r["human"] == 0 else (r["human"] > 0) == (r["kind"] == "human")))
                     for r in reversed(rs)]
            out["reveal"] = items
        return out

    def analysis(self, c, action, *args, purpose="ranking", batch_id=None, split=None):
        snap = db.snapshot(c)
        def calculate():
            try:
                db.prepare_snapshot(snap, purpose, batch_id, split)
                return action(snap, *args)
            finally:
                snap.close()
        return Deferred(calculate, track=False)

    def api_results(self, c, parts, q):
        if parts == ['results', 'catalog']:
            return {'batches': db.rows(c.execute('SELECT id,name,status,experiment_type FROM batches ORDER BY id DESC'))}
        return self.analysis(c, stats.leaderboard, batch_id=self._batch_id)

    def api_variants(self, c, parts, q):
        vs = db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,model,author,parent_id,created_at "
                               "FROM variants WHERE status='approved' AND kind='prompt' AND COALESCE(internal,0)=0 ORDER BY id").fetchall())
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
        if parent:
            need(c.execute("SELECT 1 FROM variants WHERE id=? AND status='approved' AND kind='prompt'", (parent,)).fetchone(), '只能基于已公开的写法提交')
        with db.tx(c):
            vid = c.execute("INSERT INTO variants(kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,author,parent_id,status,participant_id,created_at)"
                            " VALUES('prompt',?,?,?,?,?,?,?,?,'pending',?,?)",
                            (name, clip(b.get("description"), 300), sysp, json.dumps(steps, ensure_ascii=False), fin,
                             json.dumps(posts, ensure_ascii=False), clip(b.get("author"), 40), parent, pid, db.now())).lastrowid
        return {"ok": True, "id": vid, "status": "pending",
                "submitted_by": {"user_id": self._user['id'], "username": self._user['username']}}

    def _dataset(self, c, only_retired):
        if not only_retired:
            return {table: db.rows(c.execute(f"SELECT * FROM {table}")) for table in
                    ("premises", "variants", "texts", "participants", "judgments", "highlights", "battles", "jobs", "meta", "summaries", "issues", "skips", "batches", "batch_premises", "batch_variants", "batch_readers")}
        # 公开数据只放已下线、没作废的文章；完整数据带上作废标记，自己分析时再筛
        if not isinstance(c, db.Snapshot):
            snap = db.snapshot(c)
            try:
                db.prepare_snapshot(snap, "training")
                return self._dataset(snap, only_retired)
            finally:
                snap.close()
        cond = " AND t.active=0 AND t.archived=0" if only_retired else ""
        texts = db.rows(c.execute(
            "SELECT t.id, t.premise_id, t.variant_id, v.name AS variant, v.kind, t.content, t.model, t.active, t.archived, "
            "t.chars, t.short, t.created_at FROM texts t JOIN variants v ON v.id=t.variant_id "
            "LEFT JOIN premises p ON p.id=t.premise_id WHERE COALESCE(v.internal,0)=0 "
            "AND COALESCE(p.mode,'standard')='standard'" + cond).fetchall())
        ids = {t["id"] for t in texts}
        salt = config.ADMIN_TOKEN.encode()
        anon = lambda p: hashlib.sha256(salt + p.encode()).hexdigest()[:12]  # noqa: E731
        js = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, text_id, human, read, tags, comment, seconds, seq, created_at FROM judgments WHERE fast=0").fetchall())
            if r["text_id"] in ids]
        hs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT judgment_id, battle_id, text_id, participant_id, quote, kind, tags, comment FROM highlights").fetchall()) if r["text_id"] in ids]
        bs = [dict(r, participant_id=anon(r["participant_id"])) for r in db.rows(c.execute(
            "SELECT id, participant_id, premise_id, text_a, text_b, winner, ai_guess, seconds, fast, seq, comment, created_at "
            "FROM battles WHERE fast=0").fetchall()) if r["text_a"] in ids and r["text_b"] in ids]
        premises = {t["premise_id"] for t in texts}
        return dict(premises=[p for p in db.rows(c.execute("SELECT id,text,genre,target_chars FROM premises")) if p["id"] in premises],
                    variants=db.rows(c.execute("SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,post_steps,model,author,parent_id "
                                               "FROM variants WHERE status='approved' AND COALESCE(internal,0)=0").fetchall()),
                    texts=texts, judgments=js, highlights=hs, battles=bs)

    # ------------------------------------------------------------ 擂台
    def api_human_ai(self, c, parts, q):
        """Create a private human-vs-AI battle from a server-selected public fragment."""
        pid = self.participant(c)
        b = self.body()
        from . import human_ai_tasks
        if len(parts) >= 3 and parts[1] == 'tasks':
            if self.command == 'GET' and len(parts) == 3:
                return human_ai_tasks.status(c, pid, parts[2])
            need(self.command == 'POST' and len(parts) == 4 and parts[3] in ('cancel', 'retry') and not b, '准备任务操作不正确')
            return Deferred(lambda: human_ai_tasks.control(pid, parts[2], parts[3]), track=False)
        need(self.command == 'POST' and parts in (['human-ai'], ['human-ai', 'warm']), '没有这个接口', 404)
        need(isinstance(b, dict) and set(b) <= {"mode", "request_key"}, "盲测协议不接受用户文本或来源字段")
        need(b.get('mode', 'shared') == 'shared', "人工 AI 擂台只支持公共书库盲测")
        need(self._batch_id is None, "人工对战请从擂台首页发起，不属于实验批次")
        need(llm.enabled(), "还没有配置大模型，暂时不能生成 AI 对照篇")
        from . import blind_protocol
        generator = blind_protocol.snapshot(llm.endpoint())
        key = b.get("request_key") or uuid.uuid4().hex
        need(isinstance(key, str), "request_key格式不正确")
        need(len(key) <= 120 and re.fullmatch(r"[A-Za-z0-9._:-]+", key), "request_key格式不正确")
        return Deferred(lambda: human_ai_tasks.request(pid, generator, key if parts == ['human-ai'] else None), track=False)

    def api_battle_next(self, c, parts, q):
        pid = self.participant(c)
        from . import experiments
        db.archive_stale(c)
        allowed, split = experiments.issuance(c, self._batch_id, pid, "battle")
        allowed = self.automation_scope(c, allowed, q)
        last = c.execute("SELECT premise_id FROM battles WHERE participant_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        played = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"]
        got = arena.pick(c, pid, last["premise_id"] if last else None, allowed=allowed)
        if not got:
            return {"done": True, "played": played}
        prem_id, x, y = got
        if random.random() < 0.5:                       # 左右随机，位置偏差在排行榜里单独统计
            x, y = y, x
        with db.tx(c):
            db.issue(c, pid, "battle", x, y, batch_id=self._batch_id, split=split)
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
        from . import experiments
        with db.tx(c):
            db.archive_stale(c)
            old = c.execute("SELECT * FROM battles WHERE participant_id=? AND ((text_a=? AND text_b=?) OR (text_a=? AND text_b=?))",
                            (pid, ta, tb, tb, ta)).fetchone()
            if old:
                # 同样的票又来一次（比如网络断了重试）：返回原来的结果，不重复计；换了左右或改了选择就是重复投票
                need((old["text_a"], old["text_b"], old["winner"], old["ai_guess"]) == (ta, tb, winner, guess), "这一场已经投过票了", 409)
                return self._battle_result(c, old)
            # 只认发给这位读者的这一对（左右也要一致），并且提交时文章还在池里、没在别处揭晓过
            iss = db.issued(c, pid, "battle", ta, tb)
            need(iss and not iss["used_at"], "这一场不是发给你的，换一场吧（一直出现的话，请允许本站保存 Cookie）", 410)
            experiments.validate_vote(c, iss)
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
            fast = int(seconds < max(config.ARENA_MIN_SECONDS, 20 if iss["batch_id"] else 0))
            seq = c.execute("SELECT COUNT(*) n FROM battles WHERE participant_id=?", (pid,)).fetchone()["n"] + 1
            bid = c.execute("INSERT INTO battles(participant_id,premise_id,text_a,text_b,winner,ai_guess,seconds,fast,seq,comment,created_at,quality_source) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,'issued-v1')",
                            (pid, A["premise_id"], ta, tb, winner, guess, seconds, fast, seq, clip(b.get("comment"), 1000), db.now())).lastrowid
            c.execute("UPDATE battles SET batch_id=?,split=? WHERE id=?", (iss["batch_id"], iss["split"], bid))
            for tid, quote, kind, tg, cm in hls:
                c.execute("INSERT INTO highlights(judgment_id,battle_id,text_id,participant_id,quote,kind,tags,comment) VALUES(0,?,?,?,?,?,?,?)",
                          (bid, tid, pid, quote, kind, tg, cm))
            c.execute("UPDATE issues SET used_at=? WHERE id=?", (db.now(), iss["id"]))
            c.execute("UPDATE participants SET last_seen=? WHERE id=?", (db.now(), pid))
            bt = c.execute("SELECT * FROM battles WHERE id=?", (bid,)).fetchone()
        return self._battle_result(c, bt)

    def api_battle_skip(self, c, parts, q):
        pid, b = self.participant(c), self.body()
        ta, tb = to_int(b.get("a")), to_int(b.get("b"))
        reason = b.get("reason", "其他")
        need(reason in arena.SKIP_REASONS, "跳过原因不正确")
        with db.tx(c):
            iss = db.issued(c, pid, "battle", ta, tb)
            need(iss and not iss["used_at"], "这场未发出或已经提交", 410)
            p = c.execute("SELECT premise_id FROM texts WHERE id=?", (ta,)).fetchone()
            need(p, "文章不存在", 410)
            c.execute("INSERT INTO skips(participant_id,premise_id,text_a,text_b,reason,seconds,created_at) VALUES(?,?,?,?,?,?,?)",
                      (pid, p["premise_id"], ta, tb, reason, read_seconds(b, iss), db.now()))
            c.execute("UPDATE issues SET used_at=? WHERE participant_id=? AND mode='battle' AND "
                      "((text_a=? AND text_b=?) OR (text_a=? AND text_b=?))", (db.now(), pid, ta, tb, tb, ta))
        return {"ok": True, "whole_premise": reason in arena.SKIP_WHOLE_PREMISE}

    def _battle_result(self, c, bt):
        """记下的一票 → 给读者的结果。第一次提交和重发都用它，重发拿到的和第一次一样。"""
        premise = c.execute("SELECT mode FROM premises WHERE id=?", (bt["premise_id"],)).fetchone()
        mode = premise["mode"] if premise else "standard"
        out = {"ok": True, "played": bt["seq"], "counted": not bt["fast"], "winner": bt["winner"],
               "mode": mode, "ranked": mode != "human_ai" and not bt["fast"]}
        if config.ARENA_REVEAL and not bt["batch_id"]:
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

    def api_arena(self, c, parts, q):
        return self.analysis(c, arena.standings, clip((q.get("genre") or [""])[0], 20), batch_id=self._batch_id)

    def api_export_public(self, c, parts, q):
        """公开数据：只包含已经下线的文章（还在测的文章不公开答案）。读者 ID 已经匿名化。"""
        return self._dataset(c, only_retired=True)

    # ------------------------------------------------------------ 管理接口
    def drive_redirect_uri(self):
        """The exact Google OAuth callback URL for the address the admin opened."""
        if config.PUBLIC_URL:
            return config.PUBLIC_URL.rstrip('/') + '/api/admin/settings/drive/callback'
        scheme = self.headers.get("X-Forwarded-Proto", "http").split(",", 1)[0].strip() if config.TRUST_PROXY else "http"
        host = (self.headers.get("Host") or "").strip()
        need(scheme in ("http", "https") and host and re.fullmatch(r"[A-Za-z0-9.:[\]-]+", host),
             "无法确定网站地址，请通过域名访问后再连接 Google Drive")
        return f"{scheme}://{host}/api/admin/settings/drive/callback"

    def admin(self, c, method, parts, q):
        from . import management
        if parts and parts[0] == 'model-governance':
            from . import model_governance as governance
            if method == 'GET' and len(parts) == 1:
                return {**governance.status(c), 'can_manage': self.is_super_admin(c)}
            try:
                with db.tx(c):
                    need(self.is_super_admin(c), '全站资源治理需要主管理员会话', 403)
                    if method == 'PUT' and len(parts) == 1:
                        return governance.configure(c, self.body())
                    if method == 'POST' and len(parts) == 3 and parts[2] == 'acknowledge':
                        return governance.acknowledge(c, parts[1], self._user['id'], self.body().get('acknowledge_uncertain'))
                    raise ApiError(404, '没有这个资源治理接口')
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
        if parts and parts[0] == 'evolution':
            from . import evolution
            body = self.body() if method in ('POST', 'PUT', 'DELETE') else {}
            try:
                if method != 'GET':
                    with db.write():
                        need(self.is_super_admin(c), '只有已登录的主管理员 admin 可以执行提示词演进操作', 403)
                        return evolution.handle(c, method, parts[1:], dict(self._user), body, Deferred)
                need(self.is_admin(), '需要管理员账号', 403 if self._user else 401)
                return evolution.handle(c, method, parts[1:], dict(self._user) if self._user else None, body, Deferred)
            except (ValueError, RuntimeError) as e:
                raise ApiError(409 if isinstance(e, RuntimeError) else 400, str(e)) from None
        if parts and parts[0] in management.RESOURCES:
            return management.handle(c, method, parts, self.body() if method in ('POST', 'PUT', 'DELETE') else {}, reader=self._user)
        from . import model_diagnostics
        if parts == ['settings', 'model-test'] and method == 'GET':
            return model_diagnostics.get(q.get('task_id', [''])[0])
        if parts == ['settings', 'models'] and method == 'GET':
            endpoint = llm.endpoint()
            need(endpoint['base_url'] and endpoint['key'], '请先保存模型地址和密钥')
            return Deferred(lambda: {'models': self._ask(model_diagnostics.models, endpoint)})
        if parts == ["logs"] and method == "GET":
            return {"lines": logs.tail()}
        if parts in (["settings", "model-test"], ["ops", "model-test"]) and method == "POST":
            self.body()
            need(llm.enabled(), "请先在当前页保存模型地址、名称和密钥")
            endpoint = llm.endpoint()
            if self.body().get('background'):
                return Deferred(lambda: model_diagnostics.start(endpoint))
            def test_model():
                self._ask(llm.chat, [{"role": "user", "content": "Reply OK."}], max_tokens=1024, ep=endpoint, timeout=45, attempts=1)
                return {"ok": True}
            return Deferred(test_model)
        if config.STORAGE_BACKEND == "drive" and parts and (parts[0] in ("ops", "update") or parts[:2] in (["settings", "drive"], ["settings", "drive-test"])):
            raise ApiError(409, "云盘模式请在系统设置中授权、导入、恢复和更新；本地训练运维仅限显式本地模式")
        b = self.body() if method in ("POST", "PUT") else {}
        if parts == ['human-ai', 'inventory']:
            from . import human_ai_inventory
            if method == 'GET':
                return dict(human_ai_inventory.status(c), can_edit=self.is_super_admin(c))
            if method == 'PUT':
                need(self.is_super_admin(c), '库存计划配置需要主管理员会话', 403)
                return dict(human_ai_inventory.save(c, b, require_revision=True), can_edit=True)
        if parts[:2] == ['human-ai', 'plans']:
            from . import human_ai_plans
            if method == 'GET' and len(parts) in (2, 3):
                out = human_ai_plans.listing(c) if len(parts) == 2 else human_ai_plans.status(c, parts[2])
                return dict(out, can_edit=self.is_super_admin(c))
            need(self.is_super_admin(c), '库存计划配置需要主管理员会话', 403)
            if method == 'POST' and len(parts) == 2:
                return dict(human_ai_plans.create(c, b), can_edit=True)
            if len(parts) == 3 and method in ('PUT', 'DELETE'):
                return dict(human_ai_plans.save(c, self.body() if method == 'DELETE' else b, parts[2], require_revision=True, archive=method == 'DELETE'), can_edit=True)
            if len(parts) == 6 and parts[3] == 'tasks' and parts[5] in ('retry', 'cancel') and method == 'POST':
                need(isinstance(b, dict) and set(b) <= {'acknowledge_uncertain'} and type(b.get('acknowledge_uncertain', False)) is bool, '任务操作字段不正确')
                need(c.execute('SELECT 1 FROM human_ai_plan_tasks WHERE plan_id=? AND task_id=?', (parts[2], parts[4])).fetchone(), '此任务不属于该计划', 404)
                from . import human_ai_tasks
                if parts[5] == 'retry':
                    human_ai_plans.check(c, human_ai_tasks.get(c, '', parts[4], admin=True))
                return Deferred(lambda: human_ai_tasks.control('', parts[4], parts[5], acknowledge=b.get('acknowledge_uncertain', False), admin=True), track=False)
        if len(parts) == 4 and parts[:2] == ['human-ai', 'tasks'] and parts[3] == 'retry' and method == 'POST':
            need(self.is_super_admin(c), '未知结果恢复需要主管理员会话', 403)
            need(set(b) <= {'acknowledge_uncertain'} and b.get('acknowledge_uncertain') is True, '请明确确认可能重复计费')
            from . import human_ai_tasks
            return Deferred(lambda: human_ai_tasks.control('', parts[2], 'retry', acknowledge=True, admin=True), track=False)
        if parts and parts[0] == 'long-context':
            from . import long_context_arena
            if len(parts) > 1 and parts[1] == 'reviews':
                from . import long_context_supply
                if parts == ['long-context', 'reviews']:
                    if method == 'POST':
                        from . import blind_protocol
                        payload = dict(b)
                        payload['model_snapshot'] = blind_protocol.snapshot(llm.endpoint())
                        return Deferred(lambda: long_context_supply.request_external(payload), track=False)
                    if method == 'GET':
                        return dict(reviews=[long_context_supply.evidence(c, r[0]) for r in c.execute('SELECT id FROM long_context_reviews ORDER BY created_at DESC LIMIT 100')])
                if len(parts) == 3 and method == 'GET':
                    return long_context_supply.evidence(c, parts[2])
                if len(parts) == 4 and method == 'POST':
                    need(isinstance(b, dict) and not set(b) - {'acknowledge_uncertain'}, '复评操作字段不正确')
                    if b.get('acknowledge_uncertain'):
                        need(self.is_super_admin(c), '未知结果恢复需要主管理员会话', 403)
                    return long_context_supply.action(c, parts[2], parts[3], b.get('acknowledge_uncertain') is True)
                raise ApiError(404, '复评接口不存在')
            if len(parts) > 1 and parts[1] in ('tasks', 'task-limits'):
                from . import long_context_tasks
                try:
                    return long_context_tasks.handle(c, method, parts[1:], b)
                except long_context_tasks.Error as exc:
                    raise ApiError(exc.status, str(exc)) from None
            if len(parts) == 4 and parts[1] == 'comparisons' and parts[3] == 'publish' and method == 'POST':
                from . import long_context_review
                return long_context_review.publish(c, parts[2])
            if parts == ['long-context', 'dashboard'] and method == 'GET':
                return long_context_arena.dashboard(c, q.get("run_id", [None])[0])
            if len(parts) == 4 and parts[1] == 'runs' and parts[3] == 'dashboard' and method == 'GET':
                return long_context_arena.dashboard(c, int(parts[2]))
            if len(parts) == 6 and parts[1] == 'runs' and parts[3] == 'steps' and parts[5] == 'score' and method == 'POST':
                return long_context_arena.score(c, int(parts[2]), int(parts[4]), b,
                                                scorer=self._user['username'] if self._user else 'admin-token')
            if len(parts) == 6 and parts[1] == 'runs' and parts[3] == 'steps' and parts[5] == 'memory' and method == 'GET':
                from . import long_context_memory
                return long_context_memory.evidence(c, int(parts[2]), int(parts[4]))
            if parts == ['long-context'] and method == 'GET':
                return long_context_arena.listing(c)
            if parts in (['long-context', 'runs'], ['long-context', 'comparisons']) and method == 'POST':
                from . import blind_protocol
                payload = dict(b, model_snapshot=blind_protocol.profile_snapshot(c, b['profile_id']) if b.get('profile_id') else blind_protocol.snapshot(llm.endpoint()))
                if parts[-1] == 'comparisons':
                    result = long_context_arena.create_comparison(c, payload)
                    return result
                result = long_context_arena.create(c, payload)
                return Deferred(lambda: long_context_arena.start(result['id']))
            if len(parts) == 3 and parts[1] == 'runs':
                run_id = int(parts[2])
                if method == 'GET':
                    return long_context_arena.dashboard(c, run_id)
            if len(parts) == 4 and parts[1] == 'runs' and method == 'POST':
                run_id = int(parts[2])
                need(not c.execute('SELECT 1 FROM long_context_task_runs WHERE run_id=?', (run_id,)).fetchone(), '此运行由具名自动任务管理，请在自动任务上启停或重试', 409)
                from . import long_context_supply
                need(not long_context_supply.owner(c, run_id), '此运行由复评管理，请在复评上启停或重试', 409)
                if parts[3] == 'pause':
                    return long_context_arena.pause(c, run_id)
                if parts[3] in ('retry', 'resume'):
                    long_context_arena.retry(c, run_id, b.get('acknowledge_uncertain') is True)
                    return Deferred(lambda: long_context_arena.start(run_id))
            raise ApiError(404, '长上下文研究接口不存在')
        from . import experiments
        if parts and parts[0] == "self-evolution":
            from . import self_evolution
            actor = self._user["username"] if self._user else "admin"
            if parts == ["self-evolution"] and method == "GET":
                return self_evolution.list_runs(c)
            if parts == ["self-evolution", "runs"] and method == "POST":
                return self_evolution.create(c, b, actor=actor)
            if len(parts) == 3 and parts[1] == "runs" and method == "GET":
                return self_evolution.get(c, parts[2], detail=True)
            if len(parts) == 5 and parts[1] == "runs" and parts[3] in ("approve", "rollback") and method == "POST":
                return self_evolution.transition(c, parts[2], parts[4], parts[3], actor=actor)
            raise ApiError(404, "离线策略评测接口不存在")
        if parts and parts[0] == "plot-logic":
            from . import blind_protocol, plot_logic
            if parts == ["plot-logic"] and method == "GET":
                return plot_logic.leaderboard(c, (q.get("candidate", [""])[0] or "").strip())
            if parts == ["plot-logic", "runs"] and method == "POST":
                need(isinstance(b, dict), "剧情逻辑评测参数不正确")
                need(set(b) <= {"name", "request_key", "profile_id", "candidates"}, "剧情逻辑评测不接受来源文本或隐藏提示")
                need(isinstance(b.get("candidates"), list) and 1 <= len(b["candidates"]) <= 30, "请选择候选")
                need(all(isinstance(x, dict) and set(x) <= {"key", "name"} for x in b["candidates"]), "公共盲测不接受预写正文")
                pid = self.participant(c)
                key = str(b.get("request_key") or uuid.uuid4().hex)
                need(len(key) <= 120 and re.fullmatch(r"[A-Za-z0-9._:-]+", key), "request_key格式不正确")
                snapshot = blind_protocol.profile_snapshot(c, b['profile_id']) if b.get('profile_id') else blind_protocol.snapshot(llm.endpoint())
                return Deferred(lambda: plot_logic.public_request(pid, key, b, snapshot))
            if len(parts) == 3 and parts[1] == "runs" and method == "GET":
                return plot_logic.get(int(parts[2]), expose_context=False)
            if len(parts) == 6 and parts[1] == "runs" and parts[3] == "samples" and parts[5] == "score" and method == "POST":
                return plot_logic.score(c, int(parts[2]), int(parts[4]), b, scorer="admin")
            raise ApiError(404, "剧情逻辑榜单接口不存在")
        if parts and parts[0] == "batches":
            if len(parts) == 1 and method == "GET":
                return {"batches": db.rows(c.execute("SELECT * FROM batches ORDER BY id DESC"))}
            if len(parts) == 1 and method == "POST":
                with db.tx(c):
                    return experiments.create(c, b)
            need(len(parts) in (2, 3), "批次接口不存在", 404)
            bid = int(parts[1])
            batch = experiments.get(c, bid)
            if len(parts) == 2 and method == "GET":
                return dict(batch=batch, premises=db.rows(c.execute("SELECT * FROM batch_premises WHERE batch_id=?", (bid,))),
                            readers=db.rows(c.execute("SELECT mode,COUNT(*) count FROM batch_readers WHERE batch_id=? GROUP BY mode", (bid,))))
            if parts[-1] == "candidate" and method == "POST":
                with db.tx(c):
                    return experiments.add_candidate(c, bid, b.get("variant_id"))
            if parts[-1] == "freeze" and method == "POST":
                with db.tx(c):
                    return experiments.freeze(c, bid, b.get("candidate_id"))
            if parts[-1] == "report" and method in ("GET", "POST"):
                if batch["report"]:
                    return json.loads(batch["report"])
                if method == "GET" and batch["status"] != "revealed":
                    return {"status": batch["status"], "message": "留出成绩在结束并揭晓后提供；揭晓后不能继续收票或将本批留出书籍作为未见验证集。"}
                need(batch["status"] in ("holdout", "revealed"), "请先冻结候选并完成留出评价")
                with db.tx(c):
                    c.execute("UPDATE batches SET status='revealed',revealed_at=COALESCE(revealed_at,?) WHERE id=?", (db.now(), bid))
                snap = db.snapshot(c)
                def report():
                    try:
                        db.prepare_snapshot(snap, "ranking", bid, "holdout")
                        result = experiments.dual_report(snap, bid)
                    finally:
                        snap.close()
                    with db.write(), db.connect() as target:
                        target.execute("UPDATE batches SET report=? WHERE id=?", (json.dumps(result, ensure_ascii=False), bid))
                    return result
                return Deferred(report)
            raise ApiError(404, "批次接口不存在")
        if parts == ["training-export"] and method == "GET":
            from . import trainset
            def training(snap):
                premises = {r["id"]: dict(r) for r in snap.execute("SELECT * FROM premises")}
                texts = trainset.text_scores(snap, 2)
                return {"sft": trainset.sft_distill(texts, premises, .5), "dpo": trainset.dpo_pairs(texts, premises, .5),
                        "policy": "排除留出书籍、快速票及过期文章；按来源书分组"}
            return self.analysis(c, training, purpose="training", batch_id=self._batch_id)
        if parts == ["settings"]:
            if method == "GET":
                out = integrations.public(c)
                out["drive_redirect_uri"] = self.drive_redirect_uri()
                out["storage_backend"] = config.STORAGE_BACKEND
                return out
            if method == "PUT":
                from . import operations
                if config.STORAGE_BACKEND == "local":
                    operations.require_idle()
                return integrations.save(c, b)
        if parts and parts[0] == 'ops':
            from . import operations, update
            if parts == ['ops', 'status'] and method == 'GET':
                return operations.status()
            if parts == ['ops', 'files'] and method == 'GET':
                return {'files': operations.files(q.get('kind', ['backups'])[0])}
            if parts == ['ops', 'jobs'] and method == 'POST':
                return operations.start_job(b)
            if parts == ['ops', 'cancel'] and method == 'POST':
                return operations.cancel(b.get('id'))
            if parts == ['ops', 'delete'] and method == 'POST':
                operations.require_idle()
                need(b.get('kind') in ('books', 'backups', 'train'), '这个文件分类不支持删除')
                operations.file_path(b['kind'], b.get('name')).unlink()
                return {'ok': True}
            if parts in (['ops', 'restore'], ['ops', 'restart']) and method == 'POST':
                need(self._user and auth.check_password(str(b.get('password', ''))[:129], self._user['password_hash']), '请输入当前管理员密码')
                operations.require_idle()
                if parts[-1] == 'restore':
                    return operations.schedule_restore(b.get('name'))
                need(update.supervised(), '当前部署未配置自动重启，需要首次安装时配置进程守护', 409)
                update._restart_soon()
                return {'ok': True}
            raise ApiError(404, '没有这个运维接口')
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
        if parts == ["settings", "mail-preview"] and method == "POST":
            from .mail_templates import render
            mail_settings = integrations.settings(c)
            mail_settings.update(integrations.validate_patch(c, b))
            subject, content = render(mail_settings, "示例读者", "123456", "注册验证")
            return dict(subject=subject, body=content, format=mail_settings["EMAIL_TEMPLATE_FORMAT"])
        if parts == ["settings", "mail-test"] and method == "POST":
            email = str(b.get("email", "")).strip()
            need(len(email) <= 254 and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email), "请输入有效邮箱")
            mail_settings = integrations.settings(c)
            from .mail_templates import render
            subject, content = render(mail_settings, "示例读者", "123456", "邮件测试（示例验证码，不可用于登录）")
            def deliver():
                auth.send_mail(mail_settings, email, subject, content)
                return {"ok": True}
            return Deferred(deliver)
        if parts == ["settings", "drive-test"] and method == "POST":
            from .drive_backup import DriveClient, DriveError
            try:
                return DriveClient(integrations.settings(c)).check_folder()
            except DriveError as e:
                raise ApiError(400, str(e)) from e
        if parts == ["users"] and method == "GET":
            rows = db.rows(c.execute("SELECT id,participant_id,username,email,role,verified,disabled,created_at FROM users ORDER BY id DESC LIMIT 500").fetchall())
            for row in rows:
                row['is_primary_admin'] = auth.is_primary_admin(c, row)
                row.pop('participant_id')
            return {"users": rows, "can_manage_roles": self.can_manage_roles(c),
                    "is_primary_admin": auth.is_primary_admin(c, self._user)}
        if len(parts) == 2 and parts[0] == "users" and method == "PUT":
            uid = to_int(parts[1])
            need(set(b) in ({'disabled'}, {'role'}), "账户字段不正确")
            target = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            need(target, "账户不存在", 404)
            if 'role' in b:
                need(self.can_manage_roles(c), "只有主管理员登录会话可以修改角色", 403)
                need(b['role'] in ('admin', 'reader'), "角色不正确")
                need(not auth.is_primary_account(c, target), "主管理员账号不能修改")
                if target['role'] == b['role']:
                    return {"ok": True, "changed": False}
                if target['role'] == 'admin' and b['role'] != 'admin':
                    available = c.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[0]
                    need(available > 1, "至少保留一个可用管理员", 409)
                with db.tx(c):
                    # Authorization may have waited for the write lock.  Re-read
                    # the exact Cookie session after acquiring it so a concurrent
                    # password change or logout cannot commit a stale request.
                    need(self.can_manage_roles(c), "主管理员会话已失效", 403)
                    # Re-read under the transaction so a revoked session cannot
                    # race authorization into a committed role change.
                    actor = c.execute("SELECT * FROM users WHERE id=?", (self._user['id'],)).fetchone()
                    need(actor and auth.is_primary_admin(c, actor) and not actor['must_change_password'],
                         "主管理员会话已失效", 403)
                    current = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                    need(current and current['role'] == target['role'], "账户状态已变化，请刷新后重试", 409)
                    c.execute("UPDATE users SET role=? WHERE id=?", (b['role'], uid))
                    c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
                    c.execute("INSERT INTO account_audit(actor_user_id,actor_username,target_user_id,target_username,action,previous_role,new_role,details,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                              (actor['id'], actor['username'], current['id'], current['username'], 'role.change',
                               current['role'], b['role'], 'sessions_revoked=1', db.now()))
                return {"ok": True, "changed": True, "revoked_sessions": True}
            need(isinstance(b['disabled'], bool), "状态不正确")
            need(not auth.is_primary_account(c, target), "主管理员账号不能停用")
            need(target['role'] != 'admin', "不能停用管理员")
            with db.tx(c):
                c.execute("UPDATE users SET disabled=? WHERE id=?", (int(b['disabled']), uid))
                c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            return {"ok": True}
        if len(parts) == 2 and parts[0] == "users" and method == "DELETE":
            raise ApiError(403, "账户删除未开放，主管理员账号必须保留")
        if parts and parts[0] == "update":                 # 从 GitHub 更新，见 novel_blind_eval/update.py
            from . import update
            if method == 'POST' and parts[-1] in ('apply', 'rollback'):
                from . import operations
                operations.require_idle()
            try:
                return update.admin(method, parts[1:], b)
            except update.UpdateError as e:
                raise ApiError(e.status, str(e)) from e
        if method == "GET" and parts == ["overview"]:
            vs = db.rows(c.execute(
                "SELECT v.*, (SELECT username FROM users WHERE participant_id=v.participant_id) AS submitted_by_username, "
                "(SELECT id FROM users WHERE participant_id=v.participant_id) AS submitted_by_user_id, "
                "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.archived=0) AS n_texts, "
                "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.active=1) AS n_active FROM variants v WHERE COALESCE(v.internal,0)=0 ORDER BY v.id").fetchall())
            # 前文只带最后 600 字给页面看，免得情境一多，概览数据大得拖慢页面
            prem = db.rows(c.execute("SELECT p.id, p.text, p.genre, substr(p.context, -600) AS context, p.beats, p.source, "
                                     "p.target_chars, p.bible, p.active, p.created_at, p.source_file_id, p.uploaded_by, "
                                     "(SELECT COUNT(*) FROM texts t WHERE t.premise_id=p.id AND t.archived=0) AS n_texts "
                                     "FROM premises p WHERE COALESCE(p.mode,'standard')='standard' ORDER BY p.id").fetchall())
            h = llm.health(c)
            for v in vs:
                v.update(h["variants"].get(v["id"], {}))
            for p in prem:
                p["n_stale"] = h["premises"].get(p["id"], 0)
                p['uploaded_by'] = json.loads(p['uploaded_by'] or '{}')
            jobs = llm.job_rows(c)
            return dict(variants=vs, premises=prem, jobs=jobs, llm=llm.enabled(), model=config.LLM_MODEL, storage=config.STORAGE_BACKEND)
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
                from . import evolution
                need(b['status'] == 'rejected' or not evolution.revoked_variant(c, int(parts[1])), '已回滚写法不能通过通用管理接口重新启用', 403)
                c.execute("UPDATE variants SET status=? WHERE id=? AND kind!='human'", (b["status"], int(parts[1])))
            return {"ok": True}
        if method == "PUT" and len(parts) == 2 and parts[0] == "variants":
            fields = variant_fields(b)
            need(config.STORAGE_BACKEND != "drive" or not (fields.get("model") or fields.get("base_url")), "新模型须从系统设置 → 模型服务的分组目录选择")
            if b.get('model_profile_id'):
                from . import models
                snapshot = models.select_snapshot(c, b['model_profile_id'])
                fields.update(model_profile_id=b['model_profile_id'], model_snapshot=models.encode(snapshot), model='', base_url='')
            if "name" in fields:
                fields["name"] = fields["name"] or "未命名"
            old = db.row(c.execute("SELECT * FROM variants WHERE id=?", (int(parts[1]),)).fetchone())
            need(old and old["kind"] != "human", "写法不存在或不能修改")
            from . import evolution
            need(not evolution.revoked_variant(c, old['id']), '已回滚写法不能通过通用管理接口修改', 403)
            if fields and (c.execute("SELECT 1 FROM texts WHERE variant_id=?", (old["id"],)).fetchone()
                           or c.execute("SELECT 1 FROM jobs WHERE variant_id=? AND status='running'", (old["id"],)).fetchone()
                           or c.execute("SELECT 1 FROM batch_variants WHERE variant_id=?", (old["id"],)).fetchone()):
                merged = variant_fields(old)
                merged.update({k: old[k] for k in ("model_profile_id", "model_snapshot", "strategy_id", "strategy_version_id")})
                merged.update(fields)
                return {"ok": True, "versioned": True, "id": insert_variant(c, merged, kind=old["kind"], status=old["status"], parent_id=old["id"])}
            if fields:
                with db.tx(c):
                    c.execute(f"UPDATE variants SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), int(parts[1])))
                    from . import models
                    models.attach_strategy(c, int(parts[1]), old['parent_id'])
            return {"ok": True}
        if method == "POST" and parts == ["variants"]:
            # 管理员直接新建（或复制出）一种写法，不用审核
            need(b.get("kind") in ("external", "prompt"), "类型不对")
            fields = variant_fields(b)
            need(config.STORAGE_BACKEND != "drive" or not (fields.get("model") or fields.get("base_url")), "新模型须从系统设置 → 模型服务的分组目录选择")
            if b.get('model_profile_id'):
                from . import models
                snapshot = models.select_snapshot(c, b['model_profile_id'])
                fields.update(model_profile_id=b['model_profile_id'], model_snapshot=models.encode(snapshot), model='', base_url='')
            fields["name"] = fields.get("name") or "未命名"
            parent = b.get("parent_id")
            return {"ok": True, "id": insert_variant(c, fields, kind=b["kind"], status="approved",
                                                     parent_id=int(parent) if str(parent or "").isdigit() else None)}
        if method == "GET" and parts == ["generation"]:
            vids = [int(q["variant_id"][0])] if q.get("variant_id") else [r[0] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved' AND COALESCE(internal,0)=0 AND id NOT IN (SELECT variant_id FROM automation_rounds WHERE variant_id IS NOT NULL)")]
            if q.get('variant_id'):
                need(not c.execute('SELECT 1 FROM automation_rounds WHERE variant_id=?', (vids[0],)).fetchone(), '此写法由自动导入任务管理，请到自动导入与迭代页续跑；用于其他情境时请先复制写法', 409)
            if self._batch_id and not q.get("variant_id"):
                batch = experiments.get(c, self._batch_id)
                vids = [batch["baseline_id"], *(batch["candidate_ids"] if batch["status"] == "development" else [batch["frozen_candidate"]])]
            mode, samples = q.get("mode", ["fill"])[0], int(q.get("samples", [1])[0])
            ids = [int(x) for x in q["premise_ids"][0].split(",")] if q.get("premise_ids") else None
            vids, ids = experiments.generation_request(c, self._batch_id, vids, ids)
            return {"plans": [llm.generation_plan(c, vid, ids, samples, mode) for vid in vids]}
        if method == "POST" and (parts == ["generate-all"] or (len(parts) == 3 and parts[0] == "variants" and parts[2] == "generate")):
            vids = [r[0] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved' AND COALESCE(internal,0)=0 AND id NOT IN (SELECT variant_id FROM automation_rounds WHERE variant_id IS NOT NULL)")] if parts == ["generate-all"] else [int(parts[1])]
            ids = [int(x) for x in b["premise_ids"]] if b.get("premise_ids") is not None else None
            if self._batch_id and parts == ["generate-all"]:
                batch = experiments.get(c, self._batch_id)
                vids = [batch["baseline_id"], *(batch["candidate_ids"] if batch["status"] == "development" else [batch["frozen_candidate"]])]
            vids, ids = experiments.generation_request(c, self._batch_id, vids, ids)
            samples, mode = int(b.get("samples", 1)), b.get("mode", "fill")
            need(parts != ["generate-all"] or mode == "fill", "批量生成仅支持补缺")
            # Validate the whole request before starting any paid work.
            plans = [llm.generation_plan(c, vid, ids, samples, mode) for vid in vids]
            if any(p["total"] and p["configuration_changed"] for p in plans):
                raise llm.ConfigurationChanged("生成参数已改变，请先复制为新写法")
            need(all(not p["total"] or p["configured"] for p in plans), "请先配置模型服务")
            def generate():
                try:
                    jobs = [llm.start_job(vid, ids, samples, mode, batch_id=self._batch_id) for vid in vids]
                    return {"ok": True, "job_ids": jobs, "job_id": jobs[0] if len(jobs) == 1 else None}
                except llm.JobRunning as e:
                    raise ApiError(409, str(e)) from None
            return Deferred(generate)
        if method == "POST" and len(parts) == 3 and parts[0] == "premises" and parts[2] == "bible":
            p = db.row(c.execute("SELECT * FROM premises WHERE id=?", (int(parts[1]),)).fetchone())
            need(p and p["context"], "仅续写情境可生成设定卡")
            need(llm.enabled(), "请先配置模型")
            def card():
                from . import novel
                value = novel.cached_bible([("前文", p["context"]), (p["text"], "")], 1)
                with db.write(), db.connect() as target:
                    current = target.execute("SELECT context FROM premises WHERE id=?", (p["id"],)).fetchone()
                    need(current and current[0] == p["context"], "生成期间情境已改变，请重试", 409)
                    target.execute("UPDATE premises SET bible=? WHERE id=?", (value, p["id"]))
                    db.archive_stale(target)
                return {"ok": True}
            return Deferred(card)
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
            snap = db.snapshot(c)
            def draft():
                try:
                    db.prepare_snapshot(snap, "feedback", self._batch_id)
                    fb = stats.feedback(snap, v["id"])
                    need(fb["n"] >= 3, "这种写法的文章还没被读几次（至少 3 次），反馈太少，起草不出东西")
                    # 目前得分最高的另一种写法，给模型参考
                    board = [x for x in stats.leaderboard(snap)["variants"] if x["kind"] == "prompt" and x["human"] is not None]
                    mine = next((x["human"] for x in board if x["id"] == v["id"]), None)
                    best = max((x for x in board if x["id"] != v["id"]), key=lambda x: x["human"], default=None)
                    rival = None
                    if best and (mine is None or best["human"] > mine):
                        rival = dict(db.row(snap.execute("SELECT * FROM variants WHERE id=?", (best["id"],)).fetchone()), human=best["human"])
                finally:
                    snap.close()
                d = self._ask(llm.draft_improvement, v, fb, rival)
                d = {"pre_steps": v.get("pre_steps") or [], "post_steps": v.get("post_steps") or [], **d}   # 没给就沿用原来的
                d.update(name=d["name"] or v["name"] + "（AI改）", author="AI 根据读者反馈起草", model=v["model"], base_url=v["base_url"])
                with db.write(), db.connect() as target:
                    return {"ok": True, "id": insert_variant(target, variant_fields(d), kind="prompt", status="pending", parent_id=v["id"])}
            return Deferred(draft)
        if method == "GET" and parts == ["preferences"]:
            sums = db.rows(c.execute("SELECT s.*, v.name AS variant_name, v.status AS variant_status FROM summaries s "
                                     "LEFT JOIN variants v ON v.id=s.variant_id ORDER BY s.id DESC LIMIT 20").fetchall())
            return self.analysis(c, lambda snap: dict(prefs=stats.preferences(snap), summaries=sums, min_judgments=MIN_SUMMARY), purpose="feedback", batch_id=self._batch_id)
        if method == "POST" and parts == ["summarize"]:
            # 根据全体读者的选择总结出读者偏好，再据此起草一种新写法（待审核，parent 指向目前得分最高的写法）
            need(llm.enabled(), "还没有配置大模型，没法总结")
            snap = db.snapshot(c)
            def summarize():
                try:
                    db.prepare_snapshot(snap, "feedback", self._batch_id)
                    prefs = stats.preferences(snap)
                    need(prefs["n_ai_judgments"] >= MIN_SUMMARY,
                         f"AI 写的文章一共才被读了 {prefs['n_ai_judgments']} 次，至少要 {MIN_SUMMARY} 次才总结得出东西")
                    score = {x["id"]: x["human"] for x in prefs["ranking"]}
                    full = {r["id"]: db.row(r) for r in snap.execute(
                        f"SELECT * FROM variants WHERE id IN ({','.join('?' * len(score))})", tuple(score))} if score else {}
                    ranked = [dict(full[i], human=score[i]) for i in score if i in full]
                    top, bottom = ranked[:3], ranked[3:][-2:]
                finally:
                    snap.close()
                d = self._ask(llm.summarize, prefs, top, bottom)
                d.update(name=d["name"] or "读者偏好总结版", author="AI 根据全体读者的选择总结")
                with db.write(), db.connect() as target:
                    vid = insert_variant(target, variant_fields(d), kind="prompt", status="pending", parent_id=top[0]["id"] if top else None)
                    with db.tx(target):
                        sid = target.execute("INSERT INTO summaries(findings,rules,n_judgments,variant_id,created_at) VALUES(?,?,?,?,?)",
                                        (json.dumps(d["findings"], ensure_ascii=False), json.dumps(d["rules"], ensure_ascii=False),
                                         prefs["n_judgments"], vid, db.now())).lastrowid
                    return {"ok": True, "id": vid, "summary_id": sid, "findings": d["findings"], "rules": d["rules"]}
            return Deferred(summarize)
        raise ApiError(404, "没有这个管理接口")

    @staticmethod
    def _ask(fn, *args, **kwargs):
        """调用大模型起草 / 总结，把出错变成管理页面能看懂的提示。"""
        try:
            return fn(*args, **kwargs)
        except llm.Blocked:
            raise ApiError(422, "模型未返回正文，可能是内容过滤或接口输出不兼容，请检查模型服务")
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
    if 'workflow' in b:
        need(b['workflow'] in ('classic', 'reviewed'), '请选择有效的写作流程')
        out['workflow'] = b['workflow']
    if "pre_steps" in b:
        out["pre_steps"] = json.dumps(pre_steps(b["pre_steps"]), ensure_ascii=False)
    if "post_steps" in b:
        out["post_steps"] = json.dumps(post_steps(b["post_steps"]), ensure_ascii=False)
    return out


def insert_variant(c, fields, **extra):
    f = {**fields, **extra, "created_at": db.now()}
    from . import evolution
    need(not f.get('parent_id') or not evolution.revoked_variant(c, f['parent_id']), '不能从已回滚写法重新启用或复制生成策略', 403)
    if f.get('parent_id') and 'model_snapshot' not in f:
        parent = c.execute('SELECT model_profile_id,model_snapshot FROM variants WHERE id=?', (f['parent_id'],)).fetchone()
        if parent:
            f.update(dict(parent))
    if f.get('kind') == 'prompt' and not f.get('parent_id') and 'model_snapshot' not in f and not (f.get('model') or f.get('base_url')):
        from . import models
        routes = json.loads(db.get_meta(c, 'model_routing') or '{}')
        if routes.get('generation'):
            snap = models.select_snapshot(c, routes['generation'])
            f.update(model_profile_id=snap['profile_id'], model_snapshot=models.encode(snap))
    with db.tx(c):
        vid = c.execute(f"INSERT INTO variants({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values())).lastrowid
        from . import models
        if f.get('kind') == 'prompt':
            models.attach_strategy(c, vid, f.get('parent_id'))
        return vid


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
            from .runtime import periodic
            periodic(db.backup)("auto")
            previous = time.monotonic()
        except Exception as e:  # noqa: BLE001
            pass  # 云盘状态通过系统页面显示，不向日志写入业务内容。


def serve(*, bootstrap=None):
    logs.setup()
    if config.STORAGE_BACKEND == "local":
        db.init()
    httpd = BoundedHTTPServer((config.HOST, config.PORT), Handler,
                              limits={'read': (config.HTTP_MAX_WORKERS, 8), 'write': (4, 8),
                                      'cpu': (2, 2), 'control': (2, 4),
                                      'health': (config.HTTP_RESERVED_WORKERS, 8), 'upload': (1, 1)},
                              pending_limit=config.HTTP_QUEUE_LIMIT)
    print(f"{config.SITE_NAME} 已启动：http://{'localhost' if config.HOST in ('0.0.0.0', '') else config.HOST}:{config.PORT}")
    if config.ADMIN_TOKEN_GENERATED:
        print(f"首次管理口令：{config.ADMIN_TOKEN}（请保管，并在系统设置中更换）")
    print("大模型：" + ("云盘连接后加载配置" if bootstrap is not None else
                     f"已配置（{config.LLM_MODEL}）" if llm.enabled() else "未配置（不能自动生成文章，但可以手动添加文章）"))
    print("业务数据：Google Drive（运行时仅在内存）" if config.STORAGE_BACKEND == "drive" else f"数据目录：{config.DATA_DIR}")
    print("读者口令：" + ("已设置（私有模式）" if config.PRIVATE else "未设置（读者仍需注册并验证邮箱）"))
    threading.Thread(target=_auto_backup, daemon=True).start()
    from . import schedules
    schedules.start()
    from . import automation
    automation.start_worker()
    from . import evolution_worker
    evolution_worker.start()
    from . import human_ai_tasks
    human_ai_tasks.start()
    from . import long_context_tasks
    long_context_tasks.start()
    from . import downloads
    downloads.start_worker()
    from . import storage_recovery
    storage_recovery.start()
    from .runtime import Monitor
    monitor = Monitor(httpd)
    startup = None
    try:
        if bootstrap is not None:
            # Accept account/recovery HTTP traffic while Google is slow. The
            # store remains unavailable until its existing confirmation finishes.
            startup = threading.Thread(target=bootstrap, name='drive-bootstrap', daemon=True)
            startup.start()
        logs.event('runtime.start')
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if startup is not None and startup.is_alive():
            from . import cloud
            cloud.store.recovery.cancel()
        storage_recovery.stop()
        monitor.close()
        httpd.server_close()
        logs.event('runtime.exit')
