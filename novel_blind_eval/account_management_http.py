"""One explicit dispatch seam for account management, independent of Drive work.

Handler._dispatch calls this before business dispatch, including legacy account
aliases. Legacy writes must use the same confirmation and revision contract.
"""
from contextlib import contextmanager
import re
import sqlite3
from urllib.parse import parse_qs, urlparse

from . import accounts, auth, config, db
from . import account_management as management


@contextmanager
def identity():
    connect = accounts.connect if config.STORAGE_BACKEND == 'drive' else db.connect
    with connect() as c:
        # accounts.connect performs additive migration before yielding.
        c.commit()
        management.ensure_schema(c)
        yield c


def reset_link(raw):
    # Fragment never reaches HTTP access logs or Referer. Never trust Host.
    base = config.PUBLIC_URL.rstrip('/')
    url = urlparse(base)
    management.require(url.scheme == 'https' or (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')),
                       '请先设置 HTTPS PUBLIC_URL，再发起重置', 503)
    management.require(url.netloc and not url.username and not url.password and not url.query and not url.fragment,
                       'PUBLIC_URL 配置不正确', 503)
    return base + '/reset-password#token=' + raw


def deliver(result, mode):
    raw = result.pop('_reset_token', None)
    if not raw:
        return result
    email, settings = result.pop('_email'), result.pop('_mail')
    operator_id, uid = result.pop('_actor_id'), result.pop('_target_id')
    link = reset_link(raw)
    if mode == 'manual':
        result.update(delivery='manual', reset_url=link,
                      message='旧凭据已撤销。链接只显示这一次，15 分钟内有效；请通过可信渠道交给本人。')
        return result
    try:
        # Send as plain text regardless of a site's registration HTML template.
        auth.send_mail({**settings, 'EMAIL_TEMPLATE_FORMAT': 'text'}, email,
                       '账户密码重置', '管理员已撤销旧登录凭据。请在 15 分钟内打开以下链接设置新密码：\n' + link)
    except Exception:
        with identity() as c:
            management.delivery_failed(c, uid, raw, operator_id)
        return dict(ok=False, changed=True, delivery='failed',
                    message='旧凭据已撤销，但邮件发送失败，链接已作废。请重新加载后重试或选择手动交付。')
    result.update(delivery='email', message='旧凭据已撤销，重置邮件已发送，15 分钟内有效。')
    return result


def dispatch(handler, method):
    url = urlparse(handler.path)
    path = url.path
    pages = {'/users': 'user-management.html', '/static/user-management.html': 'user-management.html',
             '/reset-password': 'account-reset.html', '/static/account-reset.html': 'account-reset.html'}
    prefix = path.startswith(('/api/admin/accounts', '/api/admin/users'))
    reset = path == '/api/auth/admin-reset'
    if not prefix and not reset and path not in pages:
        return False
    from .server import ApiError
    handler._user = None
    handler._user_api = False
    try:
        management.require(not url.params, '没有这个接口', 404)
        management.require(handler.rate_ok(), '请求太频繁，请稍后重试', 429)
        if path in pages and pages[path] == 'account-reset.html':
            management.require(method == 'GET', '没有这个接口', 404)
            handler.static(pages[path])
            return True
        # Explicit credentials cannot fall back to a privileged browser cookie.
        # The administrator API key is the one exception: it acts as the
        # primary administrator, never as whoever's cookie came along.
        credential = None
        keys = handler.headers.get_all('X-API-Key')
        if keys is not None and not reset and path not in pages:
            from . import admin_keys
            management.require(len(keys) == 1 and admin_keys.authorized(keys[0]), '管理员 API 密钥无效', 401)
            credential = management.ApiKey(keys[0])
        for name in ('X-Admin-Token', 'Authorization') + (() if credential else ('X-API-Key',)):
            management.require(handler.headers.get_all(name) is None, '此操作仅允许账户登录会话或管理员 API 密钥', 403)
        token = credential or handler.read_session_token()
        if path in pages:
            management.require(method == 'GET', '没有这个接口', 404)
            # Page navigation follows the same boundary as the other protected
            # shells: no session redirects to login, authority outages render
            # recovery HTML, and no business/schema writes precede the shell.
            if config.STORAGE_BACKEND == 'drive':
                handler._user = accounts.session(handler.read_session_token())
            else:
                with db.connect() as c:
                    handler._user = auth.session(c, handler.read_session_token())
            handler.page(pages[path], path, url.query)
            return True
        match = re.fullmatch(r'/api/admin/(?:accounts|users)(?:/([1-9][0-9]{0,18}|audit))?', path)
        management.require(reset or match, '没有这个接口', 404)
        tail = match[1] if match else None
        management.require(not tail or tail == 'audit' or int(tail) <= 9223372036854775807, '账户编号不正确', 404)
        if reset:
            management.require(method == 'POST' and not url.query, '没有这个接口', 404)
        else:
            management.require(method == 'GET' or (method == 'PUT' and tail and tail != 'audit'), '没有这个接口', 404)
            with identity() as c:
                handler._user = management.actor(c, token)
        handler.validate_write(method, path)
        if method != 'GET':
            origin = handler.headers.get('Origin')
            scheme = 'https' if config.TRUST_PROXY and handler.headers.get('X-Forwarded-Proto') == 'https' else 'http'
            expected = config.PUBLIC_URL if config.STORAGE_BACKEND == 'drive' else scheme + '://' + handler.headers.get('Host', '')
            management.require(not origin or origin == expected, '请求来源不正确', 403)
            management.require(not url.query, '写入接口不接受查询参数')
            handler.read_body(path)
        query = parse_qs(url.query, keep_blank_values=True)
        management.require(all(len(v) == 1 for v in query.values()), '查询参数不能重复')
        query = {k: v[0] for k, v in query.items()}
        with identity() as c:
            if reset:
                result = management.redeem(c, handler.body(), handler.client_ip())
            elif method == 'PUT':
                if handler.body().get('action') == 'reset_password':
                    reset_link('configuration-check')
                result = management.change(c, token,
                                           handler.headers.get('X-CSRF-Token', ''), int(tail), handler.body())
            else:
                # A consistent read snapshot for count, rows and revisions.
                c.execute('BEGIN')
                if tail == 'audit':
                    result = management.audit_list(c, token, query)
                elif tail:
                    management.require(not query, '详情接口不接受查询参数')
                    result = management.detail(c, token, int(tail))
                else:
                    result = management.list_users(c, token, query)
        # Network I/O is outside identity locks. HTTP never returns the private
        # envelope or logs a mail exception containing a URL or credential.
        result = deliver(result, handler.body().get('delivery'))
        handler.send_json(result, status=502 if result.get('delivery') == 'failed' else 200,
                          extra_headers=[('Referrer-Policy', 'no-referrer')])
    except (auth.AuthError, ApiError) as exc:
        if path in pages and exc.status == 503:
            handler.account_unavailable_page(str(exc))
        else:
            handler.send_json({'error': str(exc)}, exc.status)
    except (sqlite3.Error, OSError):
        if path in pages:
            handler.account_unavailable_page('账户服务暂不可用，请重新加载核对状态')
        else:
            handler.send_json({'error': '账户服务暂不可用，请重新加载核对状态'}, 503)
    return True
