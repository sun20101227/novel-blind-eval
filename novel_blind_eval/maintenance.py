"""Administrator recovery authentication, independent of business storage.

Only confirmed administrator credential verifiers are persisted. Recovery and
cached account sessions are memory-only and authorize the maintenance allowlist.
"""
import json
import os
import secrets
import threading
import time
from collections import defaultdict

from . import auth, config, credentials, logs

_lock = threading.RLock()
_sessions = {}
_account_sessions = {}
_attempts = defaultdict(list)
_blocked = set()
TTL = 3600
SYSTEM_ACTIONS = {
    ('GET', '/api/admin/system'), ('POST', '/api/admin/system/oauth/start'),
    ('POST', '/api/admin/system/reconnect'), ('GET', '/api/admin/system/files'),
    ('POST', '/api/admin/system/recovery/cancel'),
    ('POST', '/api/admin/system/restore'), ('POST', '/api/admin/system/update/check'),
    ('POST', '/api/admin/system/update/install'), ('POST', '/api/admin/system/update/rollback'),
}


def path():
    return credentials.path().with_name('admin-recovery.json')


def state():
    try:
        value = json.loads(path().read_text(encoding='utf-8'))
        if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('admins'), list):
            raise ValueError('invalid recovery credentials')
        return value
    except FileNotFoundError:
        return {'version': 1, 'admins': []}


def read():
    return state()['admins']


def identity_required():
    return state().get('host_accounts') is True


def require_identity_store():
    with _lock:
        if not identity_required():
            write(read(), host_accounts=True)


def write(admins, *, host_accounts=False):
    dst = path()
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = dst.with_suffix('.new')
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(dict(version=1, admins=admins, host_accounts=host_accounts), out, ensure_ascii=False)
            out.flush(); os.fsync(out.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, dst)
    finally:
        temp.unlink(missing_ok=True)


def snapshot(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone():
        return None
    if 'must_change_password' not in {r['name'] for r in c.execute('PRAGMA table_info(users)')}:
        return None
    return [dict(id=r['id'], username=r['username'], password_hash=r['password_hash'],
                 identities=sorted({auth.digest(v.strip().casefold()) for v in (r['username'], r['email']) if v}))
            for r in c.execute("SELECT * FROM users WHERE role='admin' AND verified=1 AND disabled=0 AND must_change_password=0 ORDER BY id")]


def prepare(admins):
    """Validate the local credential store before a Drive commit.

    The old verifier remains usable until the new Drive snapshot is confirmed;
    this keeps the repair door open if the cloud write fails halfway through.
    """
    if admins is None:
        return
    with _lock:
        read()


def confirmed(c, admins):
    if admins is None:
        return
    with _lock:
        key = str(path())
        try:
            # A sticky credential-volume marker prevents a missing identity DB
            # from re-enabling older, cloud-projected administrator passwords.
            from . import db
            required = identity_required() or bool(db.get_meta(c, 'requires_host_accounts'))
            if read() != admins or identity_required() != required:
                write(admins, host_accounts=required)
            _blocked.discard(key)
            by_id = {a['id']: a for a in admins}
            _account_sessions[key] = {
                r['token_hash']: dict(user=by_id[r['user_id']], csrf=r['csrf'],
                                     expires=min(r['expires'], time.time() + TTL))
                for r in c.execute('SELECT * FROM sessions WHERE expires>?', (time.time(),)) if r['user_id'] in by_id
            }
        except (OSError, ValueError):
            logs.event('maintenance.credentials', error=RuntimeError('credential sync unavailable'))


def _limit(ip, identity):
    now = time.time()
    with _lock:
        for key in list(_attempts):
            _attempts[key] = [t for t in _attempts[key] if t > now - 900]
            if not _attempts[key]:
                del _attempts[key]
        if len(_attempts) > 10000:
            raise auth.AuthError('维护登录尝试太频繁，请稍后再试', 429)
        for key, maximum in ((str(path()) + ':ip:' + ip, 30), (str(path()) + ':user:' + identity, 10)):
            if len(_attempts[key]) >= maximum:
                raise auth.AuthError('维护登录尝试太频繁，请稍后再试', 429)
        for key in (str(path()) + ':ip:' + ip, str(path()) + ':user:' + identity):
            _attempts[key].append(now)


def login(body, ip):
    if config.STORAGE_BACKEND != 'drive':
        raise auth.AuthError('本地演示模式请使用普通登录', 400)
    identity = auth.digest(str(body.get('username', '')).strip().casefold()[:254])
    _limit(ip, identity)
    key = str(path())
    if body.get('mode') == 'token':
        value = str(body.get('admin_token', ''))[:4001]
        if not value or not secrets.compare_digest(value.encode(), config.ADMIN_TOKEN.encode()):
            raise auth.AuthError('管理口令不正确', 401)
        user = dict(id=0, username='站点管理员', authority=auth.digest(config.ADMIN_TOKEN))
    else:
        try:
            with _lock:
                admins = read() if key not in _blocked else []
        except (OSError, ValueError):
            admins = []
        if not admins:
            raise auth.AuthError('管理员恢复凭据尚未同步，请从维护页使用安装时的站点管理口令。', 503)
        user = next((a for a in admins if identity in a['identities']), None)
        stored = user['password_hash'] if user else 'scrypt$dummy$' + '0' * 128
        if not auth.check_password(str(body.get('password', ''))[:129], stored) or not user:
            raise auth.AuthError('管理员账号或密码不正确', 401)
    raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with _lock:
        # A confirmed password change during verification must not issue an old session.
        if user['id'] and (key in _blocked or user not in read()):
            raise auth.AuthError('管理员凭据已变化，请重新登录', 401)
        sessions = _sessions.setdefault(key, {})
        for token in list(sessions):
            if sessions[token]['expires'] <= time.time():
                del sessions[token]
        sessions[auth.digest(raw)] = dict(user=user, csrf=csrf, expires=time.time() + TTL)
    return dict(user=public(user), csrf=csrf, maintenance=True), raw


def public(user):
    return dict(id=user['id'], username=user['username'], email=None, role='admin', verified=True,
                must_change_password=False, maintenance=True)


def session(raw, identity=None):
    key = str(path())
    with _lock:
        digest = auth.digest(raw or '')
        s = _sessions.get(key, {}).get(digest) or _account_sessions.get(key, {}).get(digest)
        if not s or s['expires'] <= time.time():
            return None
        s = dict(s)
    user = s['user']
    if user['id'] == 0:
        valid = secrets.compare_digest(user['authority'], auth.digest(config.ADMIN_TOKEN))
    else:
        try:
            from . import accounts
            if identity is not None:
                # Account HTTP routes already own this connection; opening a
                # second migrating connection would wait on its write lock.
                valid = user in snapshot(identity)
            elif accounts.ready():
                with accounts.connect() as c:
                    valid = user in snapshot(c)
            else:
                valid = key not in _blocked and user in read()
        except (OSError, ValueError, auth.AuthError):
            valid = False
    return {**public(user), 'csrf': s['csrf']} if valid else None


def logout(raw):
    with _lock:
        key, digest = str(path()), auth.digest(raw or '')
        _sessions.get(key, {}).pop(digest, None)
        _account_sessions.get(key, {}).pop(digest, None)


def status():
    from . import cloud, system, updater
    return dict(storage=cloud.store.status(), updates=updater.status(),
                google_client_id=credentials.get('google_client_id'), redirect_uri=system.redirect_uri())
