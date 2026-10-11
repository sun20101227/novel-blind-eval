"""Host identity administration. No Drive, model, or external network access here.

The HTTP adapter is deliberately separate so the outage owner can wire one
dispatch hook after their fixed commit. Every write reauthorizes inside a SQLite
write transaction; public projections and audit records are explicit allowlists.
"""
from contextlib import contextmanager
import hmac
import json
import re
import secrets
import time

from . import auth, db, integrations

RESET_SECONDS = 900
ACTIONS = {'role', 'disabled', 'revoke_sessions', 'force_password', 'reset_password'}
AUDIT_ACTIONS = {'role.change', 'user.disable', 'user.enable', 'sessions.revoke',
                 'password.force', 'reset.issue', 'reset.complete', 'reset.delivery_failed'}
PUBLIC_FIELDS = ('id', 'username', 'email', 'role', 'verified', 'disabled',
                 'must_change_password', 'created_at')


def require(condition, message, status=400):
    if not condition:
        raise auth.AuthError(message, status)


@contextmanager
def transaction(c):
    # db.tx serializes this process; IMMEDIATE also excludes other processes.
    with db.tx(c):
        require(not c.in_transaction, '账户事务尚未结束，请重试', 503)
        c.execute('BEGIN IMMEDIATE')
        yield


def ensure_schema(c):
    with transaction(c):
        c.execute('CREATE TABLE IF NOT EXISTS account_management_versions('
                  'user_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1)')
        c.execute('CREATE TABLE IF NOT EXISTS account_password_resets('
                  'user_id INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, '
                  'actor_id INTEGER NOT NULL, expires REAL NOT NULL)')
        c.execute('INSERT OR IGNORE INTO account_management_versions(user_id) SELECT id FROM users')
        c.execute('''CREATE TRIGGER IF NOT EXISTS account_management_insert AFTER INSERT ON users
                     BEGIN INSERT OR IGNORE INTO account_management_versions(user_id) VALUES(NEW.id); END''')
        # Legacy password, email and role paths invalidate pending reset tickets
        # too. No-op key normalization on accounts.connect must not bump revisions.
        columns = ('participant_id', 'username', 'email', 'role', 'verified',
                   'disabled', 'password_hash', 'must_change_password')
        changed = ' OR '.join('OLD.' + k + ' IS NOT NEW.' + k for k in columns)
        c.execute('CREATE TRIGGER IF NOT EXISTS account_management_update AFTER UPDATE ON users '
                  'WHEN ' + changed + ' BEGIN '
                  'UPDATE account_management_versions SET revision=revision+1 WHERE user_id=NEW.id; '
                  'DELETE FROM account_password_resets WHERE user_id=NEW.id; END')
        for event, row in (('INSERT', 'NEW'), ('DELETE', 'OLD')):
            c.execute(f'CREATE TRIGGER IF NOT EXISTS account_management_session_{event.lower()} '
                      f'AFTER {event} ON sessions BEGIN UPDATE account_management_versions '
                      f'SET revision=revision+1 WHERE user_id={row}.user_id; END')


class ApiKey:
    """管理员 API 密钥：代主管理员执行账户管理，不需要登录会话和 CSRF。"""

    def __init__(self, value):
        self._value = value

    def validate(self):
        from . import admin_keys
        require(admin_keys.authorized(self._value), '管理员 API 密钥无效', 401)


def actor(c, token, csrf=None):
    if isinstance(token, ApiKey):
        # Recheck the original credential, including inside change's write
        # transaction after body reads and password hashing have completed.
        token.validate()
        try:
            uid, participant = json.loads(db.get_meta(c, 'primary_admin_identity') or 'null')
        except (TypeError, ValueError):
            uid = participant = None
        current = c.execute('SELECT * FROM users WHERE id=? AND participant_id=?', (uid, participant)).fetchone() if uid else None
        require(current and current['role'] == 'admin' and not current['disabled'],
                '主管理员账户不可用，管理员 API 密钥无法代为管理账户', 409)
        return current
    current = auth.session(c, token)
    require(current, '请重新登录', 401)
    require(current['role'] == 'admin', '需要管理员账户', 403)
    require(not current['must_change_password'], '请先修改密码', 403)
    if csrf is not None:
        require(isinstance(csrf, str) and hmac.compare_digest(csrf, current['csrf']),
                '页面已过期，请刷新后重试', 403)
    return current


def revision(c, uid):
    return c.execute('SELECT revision FROM account_management_versions WHERE user_id=?', (uid,)).fetchone()[0]


def capabilities(c, operator, target):
    if operator['id'] == target['id'] or auth.is_primary_account(c, target):
        return []
    primary = auth.is_primary_admin(c, operator)
    if target['role'] == 'admin' and not primary:
        return []
    allowed = ['revoke_sessions']
    if target['role'] == 'reader':
        allowed.append('disabled')
    if not target['disabled']:
        allowed += ['force_password', 'reset_password']
    if primary:
        allowed.append('role')
    return allowed


def public_user(c, operator, target):
    result = {key: target[key] for key in PUBLIC_FIELDS}
    result.update(is_primary_admin=auth.is_primary_account(c, target),
                  revision=revision(c, target['id']), actions=capabilities(c, operator, target))
    result['active_sessions'] = c.execute('SELECT COUNT(*) FROM sessions WHERE user_id=? AND expires>?',
                                         (target['id'], time.time())).fetchone()[0]
    mail = integrations.settings(c)
    result['reset_email_available'] = bool(target['email'] and target['verified']
                                           and mail['SMTP_HOST'] and mail['SMTP_FROM'])
    return result


def number(value, default, maximum):
    if value is None:
        return default
    require(isinstance(value, str) and bool(re.fullmatch(r'[1-9][0-9]{0,8}', value)), '分页参数不正确')
    require(int(value) <= maximum, '分页参数超出范围')
    return int(value)


def list_users(c, token, query):
    operator = actor(c, token)
    require(not set(query) - {'q', 'role', 'state', 'page', 'page_size'}, '查询字段不正确')
    page, size = number(query.get('page'), 1, 1000000), number(query.get('page_size'), 25, 100)
    search = query.get('q', '').strip()
    require(len(search) <= 254, '搜索内容太长')
    role, state = query.get('role', ''), query.get('state', '')
    require(role in ('', 'primary', 'admin', 'reader'), '角色筛选不正确')
    require(state in ('', 'active', 'disabled', 'unverified', 'must_change_password'), '状态筛选不正确')
    where, values = ['1=1'], []
    if search:
        # instr treats %, _ and quotes literally; identity keys use NFKC/casefold.
        where.append('(instr(username_key,?)>0 OR instr(email_key,?)>0 OR CAST(id AS TEXT)=?)')
        values += [auth.identity_key(search), auth.identity_key(search), search]
    # Resolve the pinned identity in constant time; never scan every account to
    # discover the primary while serving a page of at most 100 users.
    primary = None
    try:
        marker = json.loads(db.get_meta(c, 'primary_admin_identity') or 'null')
        if isinstance(marker, list) and len(marker) == 2 and type(marker[0]) is int:
            candidate = c.execute('SELECT id,participant_id FROM users WHERE id=?', (marker[0],)).fetchone()
            if auth.is_primary_account(c, candidate):
                primary = candidate['id']
    except (ValueError, TypeError):
        pass
    if role == 'primary':
        where.append('id=?'); values.append(primary or -1)
    elif role:
        where.append('role=?'); values.append(role)
        if role == 'admin':
            where.append('id!=?'); values.append(primary or -1)
    if state:
        where.append({'active': 'disabled=0', 'disabled': 'disabled=1',
                      'unverified': 'verified=0 AND disabled=0',
                      'must_change_password': 'must_change_password=1'}[state])
    clause = ' AND '.join(where)
    total = c.execute('SELECT COUNT(*) FROM users WHERE ' + clause, values).fetchone()[0]
    rows = c.execute('SELECT * FROM users WHERE ' + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                     values + [size, (page - 1) * size]).fetchall()
    return dict(users=[public_user(c, operator, row) for row in rows], total=total, page=page,
                page_size=size, can_manage_roles=auth.is_primary_admin(c, operator),
                is_primary_admin=auth.is_primary_admin(c, operator))


def detail(c, token, uid):
    operator = actor(c, token)
    target = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    require(target, '账户不存在', 404)
    return {'user': public_user(c, operator, target)}


def audit(c, operator, target, action, old_role=None, new_role=None):
    require(action in AUDIT_ACTIONS, '审计动作不正确')
    c.execute('INSERT INTO account_audit(actor_user_id,actor_username,target_user_id,target_username,'
              'action,previous_role,new_role,details,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
              (operator['id'], operator['username'], target['id'], target['username'],
               action, old_role, new_role, '', db.now()))


def audit_list(c, token, query):
    operator = actor(c, token)
    require(not set(query) - {'user_id', 'page', 'page_size'}, '查询字段不正确')
    uid = number(query.get('user_id'), None, 999999999)
    page, size = number(query.get('page'), 1, 1000000), number(query.get('page_size'), 25, 100)
    where, values = ['1=1'], []
    if uid:
        where.append('target_user_id=?'); values.append(uid)
    if not auth.is_primary_admin(c, operator):
        where.append('actor_user_id=?'); values.append(operator['id'])
    clause = ' AND '.join(where)
    total = c.execute('SELECT COUNT(*) FROM account_audit WHERE ' + clause, values).fetchone()[0]
    rows = c.execute('SELECT id,actor_user_id,target_user_id,action,previous_role,new_role,created_at '
                     'FROM account_audit WHERE ' + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                     values + [size, (page - 1) * size]).fetchall()
    # Legacy free-form details/usernames are deliberately never exposed here.
    output = []
    for row in rows:
        item = dict(row)
        if item['action'] not in AUDIT_ACTIONS:
            item['action'] = 'account.change'
        for key in ('previous_role', 'new_role'):
            if item[key] not in ('admin', 'reader'):
                item[key] = None
        output.append(item)
    return dict(events=output, total=total, page=page, page_size=size)


def clear_credentials(c, uid):
    for table in ('sessions', 'email_codes', 'recovery_codes', 'account_password_resets'):
        c.execute('DELETE FROM ' + table + ' WHERE user_id=?', (uid,))


def change(c, token, csrf, uid, body):
    action = body.get('action')
    require(isinstance(action, str) and action in ACTIONS, '账户操作不正确')
    required = {'action', 'revision', 'confirm'}
    if action in ('role', 'disabled'):
        required.add('value')
    if action == 'reset_password':
        required.add('delivery')
    require(set(body) == required and body.get('confirm') is True, '请确认此项账户操作')
    require(type(body.get('revision')) is int and body['revision'] > 0, '请刷新账户详情后再操作', 409)
    if action == 'role':
        require(body['value'] in ('admin', 'reader'), '角色不正确')
    if action == 'disabled':
        require(type(body['value']) is bool, '状态不正确')
    if action == 'reset_password':
        require(body['delivery'] in ('email', 'manual'), '请选择重置链接交付方式')
    operator = actor(c, token, csrf)
    auth.limit(c, 'account-management:' + str(operator['id']), 30, 3600)
    # CPU work outside the transaction. The replacement is unguessable, never
    # shown, and immediately invalidates password-bound personal API credentials.
    replacement = auth.password_hash(secrets.token_urlsafe(48)) if action == 'reset_password' else None
    raw = secrets.token_urlsafe(32) if action == 'reset_password' else None
    with transaction(c):
        operator = actor(c, token, csrf)
        target = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        require(target, '账户不存在', 404)
        require(action in capabilities(c, operator, target), '无权对这个账户执行此操作', 403)
        require(revision(c, uid) == body['revision'], '账户状态已变化，请重新加载并确认', 409)
        if action == 'reset_password' and body['delivery'] == 'email':
            require(public_user(c, operator, target)['reset_email_available'],
                    '需要已验证邮箱和 SMTP；可明确选择手动交付一次性链接', 409)
        if action in ('role', 'disabled'):
            column = action
            if target[column] == body['value']:
                return {'ok': True, 'changed': False}
            c.execute('UPDATE users SET ' + column + '=? WHERE id=?', (body['value'], uid))
            clear_credentials(c, uid)
            event = 'role.change' if action == 'role' else 'user.disable' if body['value'] else 'user.enable'
        elif action == 'revoke_sessions':
            clear_credentials(c, uid)
            event = 'sessions.revoke'
        elif action == 'force_password':
            c.execute('UPDATE users SET must_change_password=1 WHERE id=?', (uid,))
            clear_credentials(c, uid)
            event = 'password.force'
        else:
            c.execute('UPDATE users SET password_hash=?,must_change_password=1 WHERE id=?', (replacement, uid))
            clear_credentials(c, uid)
            c.execute('INSERT INTO account_password_resets VALUES(?,?,?,?)',
                      (uid, auth.digest(raw), operator['id'], time.time() + RESET_SECONDS))
            event = 'reset.issue'
        # Bump even if there were no sessions/other changed fields (CAS/ABA).
        c.execute('UPDATE account_management_versions SET revision=revision+1 WHERE user_id=?', (uid,))
        audit(c, operator, target, event, target['role'] if action == 'role' else None,
              body['value'] if action == 'role' else None)
        result = {'ok': True, 'changed': True}
        if raw:
            # This private envelope is consumed by the HTTP adapter; only the
            # manual response can reveal the raw ticket, once, after commit.
            result.update(_reset_token=raw, _email=target['email'], _mail=integrations.settings(c),
                          _actor_id=operator['id'], _target_id=uid, expires_in=RESET_SECONDS)
        return result


def redeem(c, body, ip):
    require(set(body) == {'token', 'password'}, '重置字段不正确')
    raw = body.get('token')
    require(isinstance(raw, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', raw), '链接无效或已过期')
    auth.limit(c, 'account-reset:' + auth.digest(ip), 20, 3600)
    auth.validate_password(body.get('password'))
    hashed = auth.password_hash(body['password'])
    with transaction(c):
        ticket = c.execute('SELECT * FROM account_password_resets WHERE digest=? AND expires>?',
                           (auth.digest(raw), time.time())).fetchone()
        require(ticket, '链接无效或已过期')
        target = c.execute('SELECT * FROM users WHERE id=?', (ticket['user_id'],)).fetchone()
        issuer = c.execute('SELECT * FROM users WHERE id=?', (ticket['actor_id'],)).fetchone()
        require(target and issuer and not target['disabled'] and not issuer['disabled']
                and not issuer['must_change_password'] and issuer['role'] == 'admin'
                and 'reset_password' in capabilities(c, issuer, target), '链接无效或已过期')
        c.execute('UPDATE users SET password_hash=?,must_change_password=0 WHERE id=?', (hashed, target['id']))
        clear_credentials(c, target['id'])
        audit(c, issuer, target, 'reset.complete')
    return {'ok': True, 'message': '新密码已保存，请重新登录。'}


def delivery_failed(c, uid, raw, operator_id):
    with transaction(c):
        # Never cancel a newer reset issued while SMTP was sending.
        c.execute('DELETE FROM account_password_resets WHERE user_id=? AND digest=?', (uid, auth.digest(raw)))
        target = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        operator = c.execute('SELECT * FROM users WHERE id=?', (operator_id,)).fetchone()
        if target and operator:
            audit(c, operator, target, 'reset.delivery_failed')
