"""A host-owned, digest-only administrator API key, independent of Drive restores."""
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone

from . import credentials, logs

PREFIX = 'nbe_admin_'


def _path():
    return credentials.path().with_name('admin-api-key.json')


def _read():
    try:
        data = json.loads(_path().read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or (data and (
            set(data) != {'digest', 'masked_key', 'created_at'} or
            not re.fullmatch('[0-9a-f]{64}', str(data.get('digest', ''))) or
            not re.fullmatch(r'nbe_admin_…[A-Za-z0-9_-]{4}', str(data.get('masked_key', ''))) or
            not isinstance(data.get('created_at'), str))):
        raise RuntimeError('管理员密钥凭据格式无效')
    return data


def _save(data):
    dst = _path()
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = dst.with_suffix('.new')
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, dst)
    finally:
        temp.unlink(missing_ok=True)


def status():
    with credentials._lock:
        data = _read()
    return dict(exists=bool(data), masked_key=data.get('masked_key', ''), created_at=data.get('created_at', ''))


def regenerate():
    key = PREFIX + secrets.token_urlsafe(32)
    data = dict(digest=hashlib.sha256(key.encode('ascii')).hexdigest(), masked_key=PREFIX+'…'+key[-4:],
                created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    with credentials._lock:
        _save(data)
    logs.event('admin_key.rotate')
    return dict(key=key, exists=True, masked_key=data['masked_key'], created_at=data['created_at'])


def revoke():
    with credentials._lock:
        _save({})
    logs.event('admin_key.revoke')
    return {'ok': True}


def authorized(key):
    if not isinstance(key, str) or not re.fullmatch(r'nbe_admin_[A-Za-z0-9_-]{43}', key):
        return False
    with credentials._lock:
        expected = _read().get('digest', '')
    return bool(expected and hmac.compare_digest(hashlib.sha256(key.encode('ascii')).hexdigest(), expected))
