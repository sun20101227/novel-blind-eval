"""Host-owned personal upload credentials; never confer the account's admin role."""
import hmac
import json
import os
import re
import secrets

from . import auth, credentials, db

PREFIX = 'nbe_user_'
# An allowlist, not a prefix grant: future user endpoints are denied by default.
ALLOWED = {('GET', '/api/user/books'), ('POST', '/api/user/books'),
           ('POST', '/api/user/books/preview'), ('POST', '/api/user/texts'),
           ('POST', '/api/user/books/chapters'), ('POST', '/api/user/books/fragment'),
           ('GET', '/api/user/shared-books'),
           ('POST', '/api/user/shared-books/chapters'), ('POST', '/api/user/shared-books/fragment'),
           ('GET', '/api/user/variants'), ('POST', '/api/user/variants')}


def path():
    return credentials.path().with_name('user-api-keys.json')


def read():
    try:
        values = json.loads(path().read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(values, dict):
        raise RuntimeError('个人密钥凭据格式无效')
    return values


def save(values):
    dst = path()
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = dst.with_suffix('.new')
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(values, out)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, dst)
    finally:
        temp.unlink(missing_ok=True)


def status(user):
    with credentials._lock:
        record = read().get(user['participant_id'], {})
    if record.get('password_digest') != auth.digest(user['password_hash']):
        record = {}
    return dict(exists=bool(record), masked_key=record.get('masked_key', ''),
                created_at=record.get('created_at', ''))


def regenerate(user):
    key = PREFIX + secrets.token_urlsafe(32)
    record = dict(digest=auth.digest(key), password_digest=auth.digest(user['password_hash']),
                  masked_key=PREFIX+'…'+key[-4:], created_at=db.now())
    with credentials._lock:
        values = read()
        values[user['participant_id']] = record
        save(values)
    return dict(key=key, exists=True, masked_key=record['masked_key'], created_at=record['created_at'])


def revoke(user):
    with credentials._lock:
        values = read()
        values.pop(user['participant_id'], None)
        save(values)
    return {'ok': True}


def authenticate(c, key):
    from . import accounts, config
    if config.STORAGE_BACKEND == 'drive' and not getattr(c, 'account_store', False) and accounts.ready():
        with accounts.connect() as identity:
            user = authenticate(identity, key)
            return dict(user) if user else None
    if not isinstance(key, str) or not re.fullmatch(r'nbe_user_[A-Za-z0-9_-]{43}', key):
        return None
    digest = auth.digest(key)
    with credentials._lock:
        found = next(((pid, record) for pid, record in read().items()
                      if hmac.compare_digest(record['digest'], digest)), None)
    if not found:
        return None
    pid, record = found
    user = c.execute('SELECT * FROM users WHERE participant_id=? AND disabled=0', (pid,)).fetchone()
    if (not user or user['must_change_password'] or
            (not user['verified'] and auth.verification_required(c)) or
            not hmac.compare_digest(record['password_digest'], auth.digest(user['password_hash']))):
        return None
    return user
