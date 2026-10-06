"""Email binding and password reset, separate from registration verification."""
import hmac
import re
import secrets
import sqlite3
import time

from . import auth, config, db

SCHEMA = '''CREATE TABLE IF NOT EXISTS recovery_codes(
 user_id INTEGER NOT NULL, purpose TEXT NOT NULL, email TEXT NOT NULL,
 digest TEXT NOT NULL, expires REAL NOT NULL, sent_at REAL NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,purpose));'''


def route(c, action, body, ip, user):
    auth.limit(c, 'recovery:' + ip, 20, 3600)
    email = auth.normalize_email(body.get('email'))
    if len(email) > 254 or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', email):
        raise auth.AuthError('请输入有效邮箱')
    binding = action in ('email-start', 'email-confirm')
    if binding:
        if not user:
            raise auth.AuthError('请先登录', 401)
        if not auth.check_password(str(body.get('current', ''))[:129], user['password_hash']):
            raise auth.AuthError('当前密码不正确')
        target = user
    else:
        target = c.execute('SELECT * FROM users WHERE email_key=? AND verified=1 AND disabled=0', (email,)).fetchone()
    purpose = 'bind' if binding else 'reset'
    if action in ('email-start', 'forgot'):
        if target:
            uid = target['id']
            code = f'{secrets.randbelow(1_000_000):06d}'
            stamp = time.time()
            with db.tx(c):
                old = c.execute('SELECT sent_at FROM recovery_codes WHERE user_id=? AND purpose=?', (uid, purpose)).fetchone()
                if old and stamp - old[0] < 60:
                    if binding:
                        raise auth.AuthError('请等一分钟再发送', 429)
                    return {'ok': True, 'message': '如果邮箱已绑定账户，找回验证码已发送'}, None
                c.execute('INSERT INTO recovery_codes VALUES(?,?,?,?,?,?,0) ON CONFLICT(user_id,purpose) DO UPDATE SET '
                          'email=excluded.email,digest=excluded.digest,expires=excluded.expires,sent_at=excluded.sent_at,attempts=0',
                          (uid,purpose,email,auth.digest(f'{uid}:{purpose}:{code}'),stamp+600,stamp))
            from .integrations import settings
            mail_settings = settings(c)
            from .mail_templates import render
            subject, content = render(mail_settings, target['username'], code, '绑定邮箱' if binding else '找回密码')
            from . import accounts
            connect = accounts.connect if getattr(c, 'account_store', False) else db.connect
            def deliver():
                try:
                    auth.send_mail(mail_settings,email,subject,content)
                except auth.AuthError:
                    with connect() as target, db.tx(target):
                        target.execute('DELETE FROM recovery_codes WHERE user_id=? AND purpose=? AND sent_at=?', (uid,purpose,stamp))
                    if binding:
                        raise
            return auth.Pending(deliver, {'ok': True, 'message': '绑定验证码已发送' if binding else '如果邮箱已绑定账户，找回验证码已发送'}), None
        return {'ok': True, 'message': '绑定验证码已发送' if binding else '如果邮箱已绑定账户，找回验证码已发送'}, None
    if action not in ('reset', 'email-confirm'):
        raise auth.AuthError('未知账户操作')
    if not binding:
        auth.validate_password(body.get('password'))
        hashed = auth.password_hash(body['password'])
    valid = False
    with db.tx(c):
        row = c.execute('SELECT * FROM recovery_codes WHERE user_id=? AND purpose=? AND email=?',
                        (target['id'],purpose,email)).fetchone() if target else None
        if row and row['expires'] > time.time() and row['attempts'] < 5:
            c.execute('UPDATE recovery_codes SET attempts=attempts+1 WHERE user_id=? AND purpose=?', (target['id'],purpose))
            valid = hmac.compare_digest(row['digest'], auth.digest(f"{target['id']}:{purpose}:{str(body.get('code',''))[:10]}"))
            if valid:
                if binding:
                    try:
                        c.execute('UPDATE users SET email=?,email_key=?,verified=1 WHERE id=?', (email,auth.normalize_email(email),target['id']))
                    except sqlite3.IntegrityError:
                        raise auth.AuthError('此邮箱已被其他账户使用') from None
                else:
                    c.execute('UPDATE users SET password_hash=?,must_change_password=0 WHERE id=?', (hashed,target['id']))
                    c.execute('DELETE FROM sessions WHERE user_id=?', (target['id'],))
                c.execute('DELETE FROM recovery_codes WHERE user_id=?', (target['id'],))
                c.execute('DELETE FROM email_codes WHERE user_id=?', (target['id'],))
    if not valid:
        raise auth.AuthError('验证码不正确、已过期或尝试次数过多')
    return {'ok': True}, None if binding else ''
