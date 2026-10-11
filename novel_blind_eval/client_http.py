"""Exact desktop allowlist, separated from browser and administrative credentials."""
import hmac
import re
import sqlite3
from urllib.parse import parse_qs, urlparse

from . import auth, client_auth, client_prompts, cloud, config, db, drive

ROOT = '/api/client/v1/'
PUBLIC = {'auth/device': 'POST', 'auth/token': 'POST'}
BROWSER = {'auth/approve': 'POST', 'grants': 'GET', 'grants/revoke': 'POST'}
BEARER = {'me': 'GET', 'prompts': 'GET', 'auth/revoke': 'POST'}
PAGES = {'/desktop-connect', '/static/desktop-connect.html'}
require = client_auth.require


def origin():
    value = config.PUBLIC_URL.rstrip('/')
    parsed = urlparse(value)
    require(parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1', '::1')),
            'server_configuration', 503)
    require(parsed.netloc and not parsed.username and not parsed.password and parsed.path in ('', '/')
            and not parsed.query and not parsed.fragment and not parsed.params, 'server_configuration', 503)
    return value


def body(handler):
    require(not handler.headers.get_all('Transfer-Encoding'), 'invalid_request')
    lengths = handler.headers.get_all('Content-Length') or []
    require(len(lengths) == 1 and re.fullmatch(r'[0-9]{1,5}', lengths[0]), 'invalid_request')
    require(int(lengths[0]) <= 4096, 'request_too_large', 413)
    require(handler.headers.get('Content-Type', '').split(';')[0].strip().lower() == 'application/json', 'invalid_request', 415)
    handler.read_body(handler.path)
    require(isinstance(handler.body(), dict), 'invalid_request')
    return handler.body()


def bearer(handler):
    headers = handler.headers.get_all('Authorization') or []
    require(len(headers) == 1 and headers[0].startswith('Bearer '), 'invalid_token', 401)
    return headers[0][7:]


def access(handler):
    # Scoped desktop credentials never inherit an administrator's bypass.
    tokens = handler.headers.get_all('X-Access-Token') or []
    require(len(tokens) <= 1, 'access_denied', 403)
    if config.PRIVATE:
        require(len(tokens) == 1 and bool(tokens[0]) and
                hmac.compare_digest(tokens[0].encode(), config.ACCESS_TOKEN.encode()), 'access_denied', 403)


def dispatch(handler, method):
    url = urlparse(handler.path)
    path = url.path
    targeted = path.startswith('/api/client/') or path in PAGES
    explicit = any(client_auth.PREFIX in value for name in ('Authorization', 'X-API-Key', 'X-Admin-Token')
                   for value in handler.headers.get_all(name) or [])
    if not targeted:
        require(not explicit, 'access_denied', 403)
        return False
    try:
        require(handler.rate_ok(), 'rate_limited', 429)
        require(not url.params, 'not_found', 404)
        require(not handler.headers.get_all('X-API-Key') and not handler.headers.get_all('X-Admin-Token'), 'access_denied', 403)
        if path in PAGES:
            require(method == 'GET' and not url.query and not handler.headers.get_all('Authorization'), 'access_denied', 403)
            # Only a shell; existing login, verification and CSRF remain mandatory.
            handler.static('desktop-connect.html')
            return True
        require(path.startswith(ROOT), 'not_found', 404)
        action = path[len(ROOT):]
        require(action in {**PUBLIC, **BROWSER, **BEARER}, 'not_found', 404)
        require(method == {**PUBLIC, **BROWSER, **BEARER}[action], 'method_not_allowed', 405)
        query = parse_qs(url.query, keep_blank_values=True)
        require((action == 'prompts' and set(query) <= {'revision'} and
                 all(len(value) == 1 and re.fullmatch(r'[a-f0-9]{64}', value[0]) for value in query.values()))
                or not url.query, 'invalid_request')
        base = origin()
        if method != 'GET':
            origins = handler.headers.get_all('Origin') or []
            require(not origins or origins == [base], 'access_denied', 403)
        if action in BROWSER:
            require(not handler.headers.get_all('Authorization'), 'access_denied', 403)
            require(len(handler.headers.get_all('Cookie') or []) <= 1 and
                    len(handler.headers.get_all('X-CSRF-Token') or []) <= 1, 'access_denied', 403)
            session = handler.read_session_token()
            csrf = handler.headers.get('X-CSRF-Token', '')
            with client_auth.identity() as c:
                client_auth.browser_user(c, session, csrf if method != 'GET' else None)
            data = body(handler) if method != 'GET' else {}
            with client_auth.identity() as c:
                if action == 'auth/approve':
                    result = client_auth.approve(c, session, csrf, data, handler.client_ip())
                elif action == 'grants/revoke':
                    require(set(data) == {'id'}, 'invalid_request')
                    result = client_auth.revoke(c, session=session, csrf=csrf, grant_id=data['id'])
                else:
                    result = client_auth.grants(c, session)
        else:
            require(not any(handler.headers.get_all('Cookie') or []), 'access_denied', 403)
            if action in PUBLIC:
                require(not handler.headers.get_all('Authorization'), 'access_denied', 403)
                data = body(handler)
                with client_auth.identity() as c:
                    result = (client_auth.create(c, data, handler.client_ip()) if action == 'auth/device'
                              else client_auth.exchange(c, data))
                if action == 'auth/device':
                    result['verification_uri'] = base + '/desktop-connect'
            else:
                token = bearer(handler)
                with client_auth.identity() as c:
                    user, record = client_auth.authenticate(c, token)
                    result = client_auth.me(user, record)
                    account_id = user['id']
                if action == 'auth/revoke':
                    require(body(handler) == {}, 'invalid_request')
                    with client_auth.identity() as c:
                        result = client_auth.revoke(c, token=token)
                elif action == 'prompts':
                    access(handler)
                    # Never acquire Drive while holding the account lock.
                    with db.read() as c:
                        result = client_prompts.snapshot(c, account_id, (query.get('revision') or [''])[0])
                    with client_auth.identity() as c:
                        client_auth.authenticate(c, token)
                    access(handler)
        handler.send_json(result, extra_headers=[('Referrer-Policy', 'no-referrer')])
    except auth.AuthError as exc:
        handler.send_json({'error': str(exc)}, exc.status,
                          [('Retry-After', '5')] if exc.status in (429, 503) else [])
    except (sqlite3.Error, OSError, cloud.Unavailable, drive.DriveError):
        handler.send_json({'error': 'temporarily_unavailable'}, 503, [('Retry-After', '5')])
    return True
