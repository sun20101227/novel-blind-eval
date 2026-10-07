"""SQLite accounts, expiring email codes, and revocable server-side sessions."""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import smtplib
import ssl
import time
import uuid
import unicodedata
from email.message import EmailMessage

from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
 email TEXT UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,
 username_key TEXT NOT NULL DEFAULT '', email_key TEXT NOT NULL DEFAULT '',
 role TEXT NOT NULL DEFAULT 'reader' CHECK(role IN ('reader','admin')),
 verified INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0,
 participant_id TEXT NOT NULL UNIQUE REFERENCES participants(id), created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
 token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 csrf TEXT NOT NULL, expires REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_session_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS email_codes(
 user_id INTEGER PRIMARY KEY REFERENCES users(id), digest TEXT NOT NULL,
 expires REAL NOT NULL, sent_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth_limits(key TEXT NOT NULL, stamp REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_auth_limits ON auth_limits(key,stamp);
CREATE TABLE IF NOT EXISTS integration_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# This table belongs to the host-side identity store.  It intentionally contains
# only role-change metadata; passwords, session tokens and API keys are never
# copied into audit details or the Drive business database.
AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_audit(
 id INTEGER PRIMARY KEY,
 actor_user_id INTEGER,
 actor_username TEXT NOT NULL,
 target_user_id INTEGER NOT NULL,
 target_username TEXT NOT NULL,
 action TEXT NOT NULL,
 previous_role TEXT,
 new_role TEXT,
 details TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_account_audit_created ON account_audit(created_at);
"""


class AuthError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Pending:
    """Prepared external work, executed by the handler after releasing its connection."""
    def __init__(self, action, result):
        self.action, self.result = action, result

    def run(self):
        self.action()
        return self.result


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def identity_key(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def normalize_email(value):
    return identity_key(value)


def normalize_username(value):
    return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else ""


def password_hash(password):
    salt = secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return f"scrypt${salt}${value}"


def check_password(password, stored):
    try:
        _, salt, wanted = stored.split("$")
        actual = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
        return hmac.compare_digest(actual, wanted)
    except (ValueError, TypeError):
        return False


def init(c):
    c.executescript(SCHEMA)
    c.executescript(AUDIT_SCHEMA)
    ensure_identity_schema(c)
    if "must_change_password" not in {r["name"] for r in c.execute("PRAGMA table_info(users)")}:
        c.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
    from . import recovery
    c.executescript(recovery.SCHEMA)
    # Startup never resets an existing account's password or role.
    if not c.execute("SELECT 1 FROM users LIMIT 1").fetchone() and db.get_meta(c, 'primary_admin_identity') is None:
        create_user(c, "admin", None, config.ADMIN_TOKEN if config.STORAGE_BACKEND == "drive" else "admin", role="admin", verified=True)
    ensure_primary_admin(c)
    if config.STORAGE_BACKEND == "drive":
        for row in c.execute("SELECT id,password_hash FROM users WHERE role='admin'").fetchall():
            if check_password("admin", row["password_hash"]):
                c.execute("UPDATE users SET must_change_password=1 WHERE id=?", (row["id"],))


def ensure_account_schema(c):
    """Idempotently add host-only account structures to an existing DB.

    ``accounts.connect`` is also used while Drive is unavailable, so it cannot
    call ``init`` (which bootstraps accounts and recovery state).  This helper
    is deliberately limited to additive schema migration.
    """
    c.executescript(AUDIT_SCHEMA)
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
        if "must_change_password" not in {r["name"] for r in c.execute("PRAGMA table_info(users)")}:
            c.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
        ensure_primary_admin(c)


def ensure_primary_admin(c):
    """Pin the legacy bootstrap identity once; names never grant authority later."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        return
    if db.get_meta(c, 'primary_admin_identity') is not None:
        return
    primary = c.execute("SELECT id,participant_id FROM users WHERE username COLLATE BINARY='admin'").fetchone()
    if primary:
        db.set_meta(c, 'primary_admin_identity', json.dumps([primary['id'], primary['participant_id']]))


def is_primary_account(c, user):
    if not user:
        return False
    if config.STORAGE_BACKEND == 'drive' and not getattr(c, 'account_store', False):
        from . import accounts
        if accounts.ready():
            with accounts.connect() as identity:
                return is_primary_account(identity, user)
        return False
    try:
        identity = json.loads(db.get_meta(c, 'primary_admin_identity') or 'null')
        return (isinstance(identity, list) and len(identity) == 2 and type(identity[0]) is int
                and isinstance(identity[1], str) and bool(identity[1])
                and user['id'] == identity[0] and user['participant_id'] == identity[1])
    except (ValueError, TypeError, KeyError, IndexError):
        return False


def is_primary_admin(c, user):
    return bool(is_primary_account(c, user) and user['role'] == 'admin' and not user['disabled'])


def ensure_identity_schema(c):
    cols = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
    if "username_key" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN username_key TEXT NOT NULL DEFAULT ''")
    if "email_key" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN email_key TEXT NOT NULL DEFAULT ''")
    for row in c.execute("SELECT id,username,email FROM users").fetchall():
        c.execute("UPDATE users SET username_key=?,email_key=? WHERE id=?",
                  (identity_key(row["username"]), normalize_email(row["email"]), row["id"]))
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username_key ON users(username_key) WHERE username_key!=''")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email_key ON users(email_key) WHERE email_key!=''")


def create_user(c, username, email, password, *, role="reader", verified=False):
    username = normalize_username(username)
    email = normalize_email(email) if email else None
    pid = uuid.uuid4().hex
    c.execute("INSERT INTO participants(id,nickname,created_at,last_seen) VALUES(?,?,?,?)",
              (pid, username, db.now(), db.now()))
    return c.execute("INSERT INTO users(username,email,username_key,email_key,password_hash,role,verified,participant_id,created_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?)", (username, email, identity_key(username), normalize_email(email), password_hash(password), role, int(verified), pid, db.now())).lastrowid


def user_info(user, c=None):
    primary = is_primary_admin(c, user) if c is not None else False
    return {**{k: user[k] for k in ("id", "username", "email", "role", "verified", "must_change_password")},
            "is_primary_admin": primary,
            "can_manage_roles": primary,
            "needs_username": not valid_username(user['username'], admin=user['role'] == 'admin')}


def valid_username(name, *, admin=False):
    name = normalize_username(name)
    return (bool(re.fullmatch(r'[\w-]{2,32}', name))
            and (admin or identity_key(name) != 'admin'))


def username_input(value):
    name = normalize_username(value)
    if not valid_username(name):
        raise AuthError('请填写 2–32 位用户名（字母、数字、汉字、下划线或连字符）；admin 为保留账号')
    return name


def session(c, token):
    if config.STORAGE_BACKEND == 'drive' and not getattr(c, 'account_store', False):
        from . import accounts
        if accounts.ready():
            return accounts.session(token)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token or ""):
        return None
    return c.execute("SELECT u.*, s.csrf FROM sessions s JOIN users u ON u.id=s.user_id "
                     "WHERE s.token_hash=? AND s.expires>? AND (u.verified=1 OR ?=0) AND u.disabled=0",
                     (digest(token), time.time(), int(verification_required(c)))).fetchone()


def verification_required(c):
    from .integrations import settings
    return settings(c)["EMAIL_VERIFICATION_REQUIRED"] != "0"


def limit(c, key, maximum, seconds):
    now = time.time()
    with db.tx(c):
        c.execute("DELETE FROM auth_limits WHERE stamp<?", (now - 3600,))
        count = c.execute("SELECT COUNT(*) FROM auth_limits WHERE key=? AND stamp>?", (key, now - seconds)).fetchone()[0]
        if count >= maximum:
            raise AuthError("尝试太频繁，请稍后再试", 429)
        c.execute("INSERT INTO auth_limits VALUES(?,?)", (key, now))


def validate_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise AuthError("密码需要 8–128 个字符")


def send_mail(c, address, subject, content):
    from .integrations import settings
    s = c if isinstance(c, dict) else settings(c)
    if not s["SMTP_HOST"] or not s["SMTP_FROM"]:
        raise AuthError("管理员还没有配置验证邮件，请稍后注册", 503)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s["SMTP_FROM"], address, subject
    if s.get("EMAIL_TEMPLATE_FORMAT", "text") == "html":
        from .mail_templates import plain_text
        msg.set_content(plain_text(content))
        msg.add_alternative(content, subtype="html")
    else:
        msg.set_content(content)
    try:
        ctx = ssl.create_default_context()
        port = int(s["SMTP_PORT"])
        if s["SMTP_SECURITY"] == "ssl":
            smtp = smtplib.SMTP_SSL(s["SMTP_HOST"], port, timeout=20, context=ctx)
        else:
            smtp = smtplib.SMTP(s["SMTP_HOST"], port, timeout=20)
        with smtp:
            if s["SMTP_SECURITY"] == "starttls":
                smtp.starttls(context=ctx)
            if s["SMTP_USER"]:
                smtp.login(s["SMTP_USER"], s["SMTP_PASSWORD"])
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException, ValueError):
        raise AuthError("验证邮件发送失败，请检查邮件设置后重发", 503) from None


def send_code(c, user):
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = time.time()
    hashed = digest(f"{user['id']}:{code}")
    with db.tx(c):
        previous = c.execute("SELECT sent_at FROM email_codes WHERE user_id=?", (user["id"],)).fetchone()
        if previous and now - previous[0] < 60:
            raise AuthError("请等一分钟再重发验证码", 429)
        c.execute("INSERT INTO email_codes VALUES(?,?,?,?,0) ON CONFLICT(user_id) DO UPDATE SET "
                  "digest=excluded.digest, expires=excluded.expires, sent_at=excluded.sent_at, attempts=0",
                  (user["id"], hashed, now + 600, now))
    from .integrations import settings
    mail_settings, user = settings(c), dict(user)
    from .mail_templates import render
    subject, content = render(mail_settings, user["username"], code, "注册验证")
    from . import accounts
    connect = accounts.connect if getattr(c, 'account_store', False) else db.connect
    def deliver():
        try:
            send_mail(mail_settings, user["email"], subject, content)
        except AuthError:
            with connect() as target, db.tx(target):
                target.execute("DELETE FROM email_codes WHERE user_id=? AND digest=?", (user["id"], hashed))
            raise
    return deliver


def route(c, action, body, ip, user=None, token=""):
    """Return (JSON, optional raw session cookie value). Never return passwords/codes."""
    if action in ('email-start', 'email-confirm', 'forgot', 'reset'):
        from . import recovery
        return recovery.route(c, action, body, ip, user)
    if action == "register":
        if set(body) - {"username", "email", "password", "invitation_code"}:
            raise AuthError("注册字段不正确")
        invitation = body.get("invitation_code")
        if invitation is not None and (not isinstance(invitation, str) or len(invitation) > 4096):
            raise AuthError("邀请口令格式不正确")
        limit(c, "register:" + ip, 8, 3600)
        name = username_input(body.get("username"))
        email = normalize_email(body.get("email"))
        password = body.get("password", "")
        if len(email) > 254 or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email):
            raise AuthError("请输入有效的邮箱地址")
        validate_password(password)
        from .integrations import settings
        required = verification_required(c)
        if required and (not settings(c)["SMTP_HOST"] or not settings(c)["SMTP_FROM"]):
            raise AuthError("管理员还没有配置验证邮件，请稍后注册", 503)
        with db.tx(c):
            try:
                uid = create_user(c, name, email, password)
            except sqlite3.IntegrityError:
                raise AuthError("注册信息不可用，请检查后重试", 409) from None
        if not required:
            return {"ok": True, "email": email, "verification_required": False}, None
        delivery = send_code(c, c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
        return Pending(delivery, {"ok": True, "email": email, "verification_required": True}), None
    if action == "resend":
        limit(c, "email:" + ip, 8, 3600)
        email = normalize_email(body.get("email"))[:254]
        pending = c.execute("SELECT * FROM users WHERE email_key=? AND verified=0 AND disabled=0", (email,)).fetchone()
        if pending:
            return Pending(send_code(c, pending), {"ok": True, "message": "如果邮箱尚未验证，验证码已发送"}), None
        return {"ok": True, "message": "如果邮箱尚未验证，验证码已发送"}, None
    if action == "verify":
        limit(c, "verify:" + ip, 30, 900)
        email = normalize_email(body.get("email"))[:254]
        code = str(body.get("code", ""))[:10]
        valid = False
        with db.tx(c):
            pending = c.execute("SELECT e.*,u.disabled FROM email_codes e JOIN users u ON u.id=e.user_id WHERE u.email_key=?", (email,)).fetchone()
            if pending and not pending["disabled"] and pending["expires"] > time.time() and pending["attempts"] < 5:
                c.execute("UPDATE email_codes SET attempts=attempts+1 WHERE user_id=?", (pending["user_id"],))
                valid = hmac.compare_digest(pending["digest"], digest(f"{pending['user_id']}:{code}"))
                if valid:
                    c.execute("UPDATE users SET verified=1 WHERE id=?", (pending["user_id"],))
                    c.execute("DELETE FROM email_codes WHERE user_id=?", (pending["user_id"],))
        if not valid:
            raise AuthError("验证码不正确、已过期或尝试次数过多，请重新获取")
        return {"ok": True}, None
    if action == "login":
        login = normalize_email(body.get("username"))[:254]
        password = str(body.get("password", ""))[:129]
        limit(c, "login-ip:" + ip, 30, 900)
        limit(c, "login-user:" + digest(login.casefold()), 10, 900)
        row = c.execute("SELECT * FROM users WHERE username_key=? OR email_key=? OR username=?", (login, login, login)).fetchone()
        stored = row["password_hash"] if row else "scrypt$dummy$" + "0" * 128
        if not check_password(password, stored) or not row or row["disabled"]:
            raise AuthError("账号或密码不正确", 401)
        if not row["verified"] and verification_required(c):
            raise AuthError("请先验证邮箱再登录", 403)
        raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with db.tx(c):
            c.execute("DELETE FROM sessions WHERE expires<? OR token_hash=?", (time.time(), digest(token)))
            c.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(raw), row["id"], csrf, time.time() + 30 * 86400))
        return {"user": user_info(row, c), "csrf": csrf}, raw
    if action == "logout":
        with db.tx(c):
            c.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token),))
        return {"ok": True}, ""
    if action == 'username':
        if not user:
            raise AuthError('请先登录', 401)
        name = username_input(body.get('username'))
        limit(c, 'username:' + str(user['id']), 10, 900)
        try:
            with db.tx(c):
                current = c.execute('SELECT * FROM users WHERE id=?', (user['id'],)).fetchone()
                if not current or current['disabled']:
                    raise AuthError('请重新登录', 401)
                # Completing a missing legacy name must not become an unrestricted
                # rename endpoint. Repeating the successful completion is harmless.
                if valid_username(current['username'], admin=current['role'] == 'admin'):
                    if current['username'] != name:
                        raise AuthError('账户已有有效用户名，无需重新设置', 409)
                else:
                    try:
                        c.execute('UPDATE users SET username=?,username_key=? WHERE id=?', (name, identity_key(name), user['id']))
                    except sqlite3.IntegrityError:
                        raise AuthError('这个用户名已被使用，请换一个', 409) from None
                    c.execute('UPDATE participants SET nickname=? WHERE id=?', (name, current['participant_id']))
                current = c.execute('SELECT * FROM users WHERE id=?', (user['id'],)).fetchone()
        except sqlite3.IntegrityError:
            raise AuthError('这个用户名已被使用，请换一个', 409) from None
        return {'ok': True, 'user': user_info(current, c)}, None
    if action == "password":
        if not user:
            raise AuthError("请先登录", 401)
        limit(c, "password:" + str(user["id"]), 10, 900)
        if not check_password(str(body.get("current", ""))[:129], user["password_hash"]):
            raise AuthError("当前密码不正确")
        validate_password(body.get("password"))
        new_hash = password_hash(body["password"])
        with db.tx(c):
            c.execute("UPDATE users SET password_hash=?,must_change_password=0 WHERE id=?", (new_hash, user["id"]))
            c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM recovery_codes WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM email_codes WHERE user_id=?", (user["id"],))
        return {"ok": True}, ""
    raise AuthError("没有这个接口", 404)
