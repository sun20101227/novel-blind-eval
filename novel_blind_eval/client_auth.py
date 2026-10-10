"""Scoped desktop grants backed by the existing authoritative account store.

No passwords or new identity system. Raw device codes and bearer tokens are
returned once; only digests persist. Grants remain bound to the approving session.
"""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets
import time

from . import accounts, auth, config, db
from .account_management import transaction

SCOPE = 'prompts:read'
PREFIX = 'nbe_client_'
DEVICE_SECONDS = 600
TOKEN_SECONDS = 30 * 86400
INTERVAL = 5


def require(condition, code, status=400):
    if not condition:
        raise auth.AuthError(code, status)


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


@contextmanager
def identity():
    connect = accounts.connect if config.STORAGE_BACKEND == 'drive' else db.connect
    with connect() as c:
        c.commit()
        with transaction(c):
            c.execute('''CREATE TABLE IF NOT EXISTS client_devices(
                digest TEXT PRIMARY KEY, code_digest TEXT UNIQUE NOT NULL,
                challenge TEXT NOT NULL, client_name TEXT NOT NULL,
                expires REAL NOT NULL, next_poll REAL NOT NULL DEFAULT 0,
                poll_interval INTEGER NOT NULL DEFAULT 5, state TEXT NOT NULL DEFAULT 'pending',
                user_id INTEGER, participant_id TEXT, session_hash TEXT, password_digest TEXT)''')
            c.execute('''CREATE TABLE IF NOT EXISTS client_grants(
                id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL, participant_id TEXT NOT NULL,
                session_hash TEXT NOT NULL, password_digest TEXT NOT NULL,
                client_name TEXT NOT NULL, created_at TEXT NOT NULL, expires REAL NOT NULL)''')
        yield c


def browser_user(c, session, csrf=None):
    user = auth.session(c, session)
    require(user, 'login_required', 401)
    require(not user['must_change_password'], 'password_change_required', 403)
    if csrf is not None:
        require(hmac.compare_digest(user['csrf'].encode(), csrf.encode()), 'csrf_invalid', 403)
    return user


def proof(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')


def create(c, body, ip):
    require(set(body) == {'client_name', 'code_challenge', 'code_challenge_method'}, 'invalid_request')
    require(body['code_challenge_method'] == 'S256', 'invalid_request')
    challenge, name = body['code_challenge'], body['client_name']
    require(isinstance(challenge, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', challenge), 'invalid_request')
    require(isinstance(name, str) and 1 <= len(name.strip()) <= 64 and all(ord(x) >= 32 for x in name), 'invalid_request')
    auth.limit(c, 'client-device:' + ip, 10, 600)
    now = time.time()
    device = secrets.token_urlsafe(32)
    code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(8))
    with transaction(c):
        c.execute('DELETE FROM client_devices WHERE expires<=?', (now,))
        c.execute('DELETE FROM client_grants WHERE expires<=? OR session_hash NOT IN (SELECT token_hash FROM sessions)', (now,))
        require(c.execute('SELECT COUNT(*) FROM client_devices').fetchone()[0] < 500, 'temporarily_unavailable', 503)
        c.execute('INSERT INTO client_devices(digest,code_digest,challenge,client_name,expires) VALUES(?,?,?,?,?)',
                  (auth.digest(device), auth.digest(code), challenge, name.strip(), now + DEVICE_SECONDS))
    return dict(device_code=device, user_code=code[:4] + '-' + code[4:],
                expires_in=DEVICE_SECONDS, interval=INTERVAL, scope=SCOPE)


def approve(c, session, csrf, body, ip):
    require(set(body) == {'user_code', 'approve'} and type(body['approve']) is bool, 'invalid_request')
    code = body['user_code']
    require(isinstance(code, str) and re.fullmatch(r'[A-Z2-9]{4}-[A-Z2-9]{4}', code), 'invalid_request')
    user = browser_user(c, session, csrf)
    auth.limit(c, 'client-approve-ip:' + ip, 30, 3600)
    auth.limit(c, 'client-approve:' + str(user['id']), 15, 3600)
    with transaction(c):
        user = browser_user(c, session, csrf)
        record = c.execute('SELECT * FROM client_devices WHERE code_digest=?', (auth.digest(code.replace('-', '')),)).fetchone()
        require(record and record['expires'] > time.time() and record['state'] == 'pending', 'invalid_user_code')
        require(c.execute('SELECT COUNT(*) FROM client_grants WHERE user_id=? AND expires>?',
                          (user['id'], time.time())).fetchone()[0] < 20, 'too_many_grants', 409)
        c.execute('UPDATE client_devices SET state=?,user_id=?,participant_id=?,session_hash=?,password_digest=? WHERE digest=?',
                  ('approved' if body['approve'] else 'denied', user['id'], user['participant_id'],
                   auth.digest(session), auth.digest(user['password_hash']), record['digest']))
    return dict(ok=True, client_name=record['client_name'], scope=SCOPE)


def bound_user(c, record):
    user = c.execute('SELECT u.*,s.expires AS session_expires FROM users u JOIN sessions s ON s.user_id=u.id '
                     'WHERE u.id=? AND u.participant_id=? AND s.token_hash=? AND s.expires>? '
                     'AND u.disabled=0 AND u.must_change_password=0',
                     (record['user_id'], record['participant_id'], record['session_hash'], time.time())).fetchone()
    require(user and (user['verified'] or not auth.verification_required(c)) and
            hmac.compare_digest(record['password_digest'], auth.digest(user['password_hash'])), 'invalid_token', 401)
    return user


def exchange(c, body):
    require(set(body) == {'device_code', 'code_verifier'}, 'invalid_request')
    device, verifier = body['device_code'], body['code_verifier']
    require(isinstance(device, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', device) and
            isinstance(verifier, str) and re.fullmatch(r'[A-Za-z0-9_-]{43,128}', verifier), 'invalid_grant')
    error = None
    with transaction(c):
        now = time.time()
        record = c.execute('SELECT * FROM client_devices WHERE digest=?', (auth.digest(device),)).fetchone()
        require(record and record['expires'] > now, 'expired_token')
        require(hmac.compare_digest(record['challenge'], proof(verifier)), 'invalid_grant')
        if now < record['next_poll']:
            interval = min(60, record['poll_interval'] + 5)
            c.execute('UPDATE client_devices SET next_poll=?,poll_interval=? WHERE digest=?',
                      (now + interval, interval, record['digest']))
            error = 'slow_down'
        else:
            c.execute('UPDATE client_devices SET next_poll=? WHERE digest=?', (now + record['poll_interval'], record['digest']))
            if record['state'] == 'pending':
                error = 'authorization_pending'
            elif record['state'] == 'denied':
                error = 'access_denied'
            else:
                user = bound_user(c, record)
                require(c.execute('SELECT COUNT(*) FROM client_grants WHERE user_id=? AND expires>?',
                                  (user['id'], now)).fetchone()[0] < 20, 'too_many_grants', 409)
                token = PREFIX + secrets.token_urlsafe(32)
                expires = min(now + TOKEN_SECONDS, user['session_expires'])
                c.execute('INSERT INTO client_grants VALUES(?,?,?,?,?,?,?,?,?)',
                          (secrets.token_urlsafe(16), auth.digest(token), user['id'], user['participant_id'],
                           record['session_hash'], record['password_digest'], record['client_name'], stamp(now), expires))
                c.execute('DELETE FROM client_devices WHERE digest=?', (record['digest'],))
                result = dict(access_token=token, token_type='Bearer', scope=SCOPE,
                              expires_in=max(0, int(expires - now)), expires_at=stamp(expires),
                              account=dict(id=user['id'], username=user['username']))
    # Pending/slow-down changes must commit, even though their HTTP status is 400.
    require(not error, error)
    return result


def authenticate(c, token):
    require(isinstance(token, str) and re.fullmatch(r'nbe_client_[A-Za-z0-9_-]{43}', token), 'invalid_token', 401)
    record = c.execute('SELECT * FROM client_grants WHERE digest=?', (auth.digest(token),)).fetchone()
    require(record and record['expires'] > time.time(), 'invalid_token', 401)
    return bound_user(c, record), record


def me(user, record):
    return dict(account=dict(id=user['id'], username=user['username']), scope=SCOPE, expires_at=stamp(record['expires']))


def grants(c, session):
    user = browser_user(c, session)
    rows = c.execute('SELECT * FROM client_grants WHERE user_id=? AND expires>? ORDER BY created_at DESC LIMIT 20',
                     (user['id'], time.time())).fetchall()
    result = []
    for record in rows:
        try:
            bound_user(c, record)
        except auth.AuthError:
            continue
        result.append(dict(id=record['id'], client_name=record['client_name'], created_at=record['created_at'],
                           expires_at=stamp(record['expires']), scope=SCOPE))
    return dict(account=dict(id=user['id'], username=user['username']), grants=result)


def revoke(c, *, token=None, session=None, csrf=None, grant_id=None):
    with transaction(c):
        if token:
            _, record = authenticate(c, token)
            c.execute('DELETE FROM client_grants WHERE id=?', (record['id'],))
        else:
            user = browser_user(c, session, csrf)
            require(isinstance(grant_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{22}', grant_id), 'invalid_request')
            c.execute('DELETE FROM client_grants WHERE id=? AND user_id=?', (grant_id, user['id']))
    return dict(ok=True)
