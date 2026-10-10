"""Durable host identity store; Drive contains a projection, never the authority.

Only identity rows and mail/access configuration are stored here. No reading
history, prompts, novels or jobs. Lock order is Drive -> accounts, never reverse.
The first migration needs a confirmed Drive database; later outages need none.
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

from . import auth, credentials, db

HOST_IDENTITY_VERSION = 1

_lock = threading.RLock()
# Identity requests must not wait behind an unbounded migration/transaction.
# A busy authority returns 503, never a cached session or an anonymous success.
LOCK_TIMEOUT = 1.0
TABLES = ('users', 'sessions', 'email_codes', 'recovery_codes')
KEYS = {'users': ('id',), 'sessions': ('token_hash',),
        'email_codes': ('user_id',), 'recovery_codes': ('user_id', 'purpose')}
MAIL_KEYS = {'SITE_NAME', 'ACCESS_TOKEN', 'INVITE_REQUIRED', 'EMAIL_VERIFICATION_REQUIRED',
             'EMAIL_TEMPLATE_FORMAT', 'EMAIL_TEMPLATE_SUBJECT', 'EMAIL_TEMPLATE_BODY',
             'SMTP_HOST', 'SMTP_PORT', 'SMTP_SECURITY', 'SMTP_USER', 'SMTP_FROM'}
IDENTITY_LIMITS = ('register:', 'email:', 'verify:', 'login-ip:', 'login-user:', 'password:', 'recovery:', 'username:')


def path():
    return credentials.path().with_name('accounts.sqlite3')


class Connection(sqlite3.Connection):
    account_store = True
    transaction_lock = _lock


@contextmanager
def connect(*, creating=False):
    if not _lock.acquire(timeout=LOCK_TIMEOUT):
        raise auth.AuthError('账户库正忙，请稍后重试；当前登录状态未被清除', 503)
    try:
        dst = path()
        if not creating and not dst.exists():
            raise auth.AuthError('账户库尚未初始化，请管理员先连接一次云盘完成账户迁移', 503)
        if creating:
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(str(dst), os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        if os.name != 'nt':
            dst.chmod(0o600)
        c = sqlite3.connect(str(dst), timeout=LOCK_TIMEOUT, factory=Connection)
        c.row_factory = sqlite3.Row
        c.create_collation('NOCASE', lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold()))
        try:
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('PRAGMA journal_mode=DELETE')
            c.execute('PRAGMA synchronous=FULL')
            # Existing credential volumes can be opened during a Drive outage;
            # make additive account migrations available before checking the
            # initialization marker.  This never imports or resets identities.
            auth.ensure_account_schema(c)
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
                auth.ensure_identity_schema(c)
            if not creating and not db.get_meta(c, 'identity_initialized'):
                raise auth.AuthError('账户迁移未完成，请管理员重新连接云盘', 503)
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()
    except sqlite3.OperationalError as exc:
        if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
            raise auth.AuthError('账户库正忙，请稍后重试；当前登录状态未被清除', 503) from None
        raise
    finally:
        _lock.release()


def ready():
    from . import maintenance
    try:
        if not path().exists():
            if maintenance.identity_required():
                raise auth.AuthError('服务器账户库缺失，请恢复原凭据卷；管理员可在系统设置使用安装管理口令进入救援', 503)
            return False
        with connect(creating=True) as c:
            initialized = (c.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
                           and bool(db.get_meta(c, 'identity_initialized')))
            if not initialized and maintenance.identity_required():
                raise auth.AuthError('服务器账户库未完成加载，请恢复原凭据卷；不能使用旧云盘密码重建账户', 503)
            return bool(initialized)
    except (OSError, ValueError, sqlite3.Error):
        # /api/auth/me must return 503 rather than poisoning the shared browser
        # session promise; installation-token recovery stays reachable.
        raise auth.AuthError('服务器账户库无法读取，请检查凭据卷或恢复账户库；管理员可在系统设置使用安装管理口令进入救援', 503) from None


def snapshot(c):
    return {table: [dict(r) for r in c.execute('SELECT * FROM ' + table)] for table in TABLES}


def rows_by_key(table, rows):
    return {tuple(row[k] for k in KEYS[table]): row for row in rows}


def upsert(c, table, row):
    cols = tuple(row)
    updates = ','.join(k + '=excluded.' + k for k in cols if k not in KEYS[table])
    c.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' for _ in cols)}) "
              f"ON CONFLICT({','.join(KEYS[table])}) DO UPDATE SET {updates}", tuple(row.values()))


def participant(c, row):
    # Identity references only, never copy a reader's activity or reading nickname.
    if not c.execute('SELECT 1 FROM participants WHERE id=?', (row['participant_id'],)).fetchone():
        c.execute('INSERT INTO participants(id,nickname,created_at,last_seen) VALUES(?,?,?,?)',
                  (row['participant_id'], row['username'], row['created_at'], row['created_at']))


def save_policy(c, source):
    from . import integrations
    values = integrations.settings(source)
    for key in MAIL_KEYS:
        c.execute('INSERT INTO integration_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                  (key, values[key]))


def initialize(source):
    """Called only after migration of a confirmed Drive database, under its lock."""
    if ready():
        project(source)
        with connect() as c:
            save_policy(c, source)
        return
    if db.get_meta(source, 'requires_host_accounts'):
        raise auth.AuthError('此站点已使用独立账户库，但服务器账户库缺失。请恢复原服务器凭据卷，不能用旧云盘密码重建账户', 503)
    from . import recovery
    with connect(creating=True) as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS participants(id TEXT PRIMARY KEY,nickname TEXT,created_at TEXT,last_seen TEXT);
            ''' + auth.SCHEMA + recovery.SCHEMA)
        auth.ensure_account_schema(c)
        for table, rows in snapshot(source).items():
            for row in rows:
                if table == 'users':
                    participant(c, row)
                upsert(c, table, row)
        primary = db.get_meta(source, 'primary_admin_identity')
        if primary is not None:
            db.set_meta(c, 'primary_admin_identity', primary)
        auth.ensure_primary_admin(c)
        auth.ensure_identity_schema(c)
        c.executemany('INSERT INTO auth_limits VALUES(?,?)',
                      [tuple(r) for r in source.execute('SELECT key,stamp FROM auth_limits')
                       if r['key'].startswith(IDENTITY_LIMITS)])
        save_policy(c, source)
        db.set_meta(c, 'source_database', db.get_meta(source, 'database_id'))
        db.set_meta(c, 'identity_initialized', '1')
        # Persist the retirement of legacy recovery credentials before exposing
        # migrated accounts; failure rolls back this initial identity import.
        from . import maintenance
        maintenance.require_identity_store()
    project(source)


def project(target):
    """Replay identities into Drive memory; the owning Store confirms the upload.

    Reconnecting/restoring an older business backup never rolls back credentials.
    Unknown remote identities or ID/name conflicts fail closed without deletion.
    """
    with connect() as c:
        if db.get_meta(c, 'source_database') != db.get_meta(target, 'database_id'):
            raise auth.AuthError('云盘与账户库不属于同一个站点，已暂停业务同步；请连接原云盘', 503)
        data = snapshot(c)
        primary = db.get_meta(c, 'primary_admin_identity')
    current = rows_by_key('users', snapshot(target)['users'])
    wanted = rows_by_key('users', data['users'])
    if any(key not in wanted or row['participant_id'] != wanted[key]['participant_id']
           for key, row in current.items()):
        raise auth.AuthError('云盘存在账户身份冲突，已保留双方数据，请管理员核对账户来源', 503)
    try:
        for row in data['users']:
            participant(target, row)
            if current.get((row['id'],)) != row:
                upsert(target, 'users', row)
        # The host owns this identity after migration; old/tampered business
        # backups must never reassign the primary account.
        if primary is not None and db.get_meta(target, 'primary_admin_identity') != primary:
            db.set_meta(target, 'primary_admin_identity', primary)
        # Sessions, rate limits and one-time codes are host-only after migration.
        # A login must not create a Drive write on the next read-only request.
        # Remove legacy credentials so restoring/re-importing a Drive backup
        # cannot resurrect a session or one-time code revoked on this host.
        for table in ('sessions', 'email_codes', 'recovery_codes'):
            if target.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone():
                target.execute('DELETE FROM ' + table)
        # Upload/key-rotation quotas share this legacy table. They remain
        # business counters and must not be cleared on every projection.
        old_limits = [r['rowid'] for r in target.execute('SELECT rowid,key FROM auth_limits')
                      if r['key'].startswith(IDENTITY_LIMITS)]
        if old_limits:
            target.executemany('DELETE FROM auth_limits WHERE rowid=?', ((rowid,) for rowid in old_limits))
        if not db.get_meta(target, 'requires_host_accounts'):
            db.set_meta(target, 'requires_host_accounts', str(HOST_IDENTITY_VERSION))
    except sqlite3.IntegrityError:
        raise auth.AuthError('账户名、邮箱或身份编号冲突，云盘同步已暂停，账户库保持不变', 503) from None


def confirmed(source, baseline):
    """Import only edits made AFTER projection, after their Drive save succeeds.

    Supports legacy administration/import code. Field comparisons prevent a slow
    Drive acknowledgement from undoing concurrent host password/session changes.
    """
    incoming = snapshot(source)
    with connect() as c:
        for table in TABLES:
            before = rows_by_key(table, baseline[table])
            after = rows_by_key(table, incoming[table])
            local = rows_by_key(table, [dict(r) for r in c.execute('SELECT * FROM ' + table)])
            for key, row in after.items():
                if before.get(key) == row:
                    continue
                existing = local.get(key)
                if key not in before:
                    if existing and existing != row:
                        raise auth.AuthError('账户同步发生并发身份冲突，请重新连接核对', 503)
                    if table == 'users':
                        participant(c, row)
                    upsert(c, table, row)
                elif existing:
                    merged = dict(existing)
                    for field, value in row.items():
                        if existing[field] == before[key][field]:
                            merged[field] = value
                    if merged != existing:
                        upsert(c, table, merged)
            for key in before.keys() - after.keys():
                if local.get(key) != before[key]:
                    continue
                where = ' AND '.join(k + '=?' for k in KEYS[table])
                if table == 'users':
                    c.execute('UPDATE users SET disabled=1 WHERE ' + where, key)
                else:
                    c.execute('DELETE FROM ' + table + ' WHERE ' + where, key)
        save_policy(c, source)


def policy():
    from . import integrations
    with connect() as c:
        return integrations.settings(c)


def session(token):
    if not ready():
        return None
    with connect() as c:
        user = auth.session(c, token)
        return dict(user) if user else None
