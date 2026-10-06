"""Administrator-only integration settings. Secrets are write-only in the API."""
import os
import json
import math
import re
from urllib.parse import urlparse

from . import db
from .auth import AuthError

DEFAULTS = dict(SMTP_HOST="", SMTP_PORT="587", SMTP_SECURITY="starttls", SMTP_USER="", SMTP_PASSWORD="", SMTP_FROM="",
                EMAIL_VERIFICATION_REQUIRED="1", EMAIL_TEMPLATE_FORMAT="text",
                EMAIL_TEMPLATE_SUBJECT="{site_name} · {purpose}",
                EMAIL_TEMPLATE_BODY="你好，{username}：\n\n你正在进行{purpose}，验证码是：{code}\n{minutes} 分钟内有效。请勿向他人提供验证码。\n如果不是你本人操作，请忽略这封邮件。\n\n{site_name}",
                DRIVE_CLIENT_ID="", DRIVE_CLIENT_SECRET="", DRIVE_REFRESH_TOKEN="", DRIVE_FOLDER_ID="",
                DRIVE_ACCOUNT_EMAIL="", DRIVE_CONNECTED_AT="", DRIVE_OAUTH_STATE="", DRIVE_OAUTH_VERIFIER="",
                DRIVE_OAUTH_REDIRECT="", DRIVE_OAUTH_EXPIRES="",
                SITE_NAME="novel-blind-eval", ACCESS_TOKEN="", INVITE_REQUIRED="0", REVEAL_AFTER="10", ARENA_REVEAL="1", REVEAL_DETAIL="kind",
                ARENA_MIN_SECONDS="20", RATE_LIMIT_PER_MIN="120", SUBMIT_LIMIT_PER_DAY="5",
                BACKUP_EVERY_HOURS="0", BACKUP_KEEP="14", LLM_BASE_URL="", LLM_API_KEY="", LLM_MODEL="",
                LLM_TEMPERATURE="0.9", LLM_CONCURRENCY="3", LLM_TIMEOUT="300", LLM_STREAM="1", OTHER_LLM_API_KEY="EMPTY",
                CHAPTER_CHARS="2500", EXCERPT_CHARS="900", CONTEXT_CHARS="2500", CONT_MAX_CHARS="5000",
                PUBLIC_URL="", UPDATE_REPO="sun20101227/novel-blind-eval", UPDATE_CHANNEL="release",
                UPDATE_BRANCH="main", UPDATE_RELEASE_PREFIX="server-v")
SECRETS = {"SMTP_PASSWORD", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_OAUTH_STATE", "DRIVE_OAUTH_VERIFIER",
           "DRIVE_OAUTH_REDIRECT", "DRIVE_OAUTH_EXPIRES", "ACCESS_TOKEN", "LLM_API_KEY", "OTHER_LLM_API_KEY"}
EDITABLE = {"SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM",
            "EMAIL_VERIFICATION_REQUIRED", "EMAIL_TEMPLATE_FORMAT", "EMAIL_TEMPLATE_SUBJECT", "EMAIL_TEMPLATE_BODY",
            "DRIVE_CLIENT_ID", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_FOLDER_ID",
            "SITE_NAME", "ACCESS_TOKEN", "INVITE_REQUIRED", "REVEAL_AFTER", "ARENA_REVEAL", "REVEAL_DETAIL", "ARENA_MIN_SECONDS",
            "RATE_LIMIT_PER_MIN", "SUBMIT_LIMIT_PER_DAY", "BACKUP_EVERY_HOURS", "BACKUP_KEEP", "LLM_BASE_URL",
            "LLM_API_KEY", "LLM_MODEL", "LLM_TEMPERATURE", "LLM_CONCURRENCY", "LLM_TIMEOUT", "LLM_STREAM", "OTHER_LLM_API_KEY",
            "CHAPTER_CHARS", "EXCERPT_CHARS", "CONTEXT_CHARS", "CONT_MAX_CHARS",
            "PUBLIC_URL", "UPDATE_REPO", "UPDATE_CHANNEL", "UPDATE_BRANCH", "UPDATE_RELEASE_PREFIX"}
PUBLIC = EDITABLE | {"DRIVE_REFRESH_TOKEN", "DRIVE_FOLDER_ID", "DRIVE_ACCOUNT_EMAIL", "DRIVE_CONNECTED_AT"}

CONFIG_TYPES = {
    "EMAIL_VERIFICATION_REQUIRED": bool,
    "SITE_NAME": str, "ACCESS_TOKEN": str, "INVITE_REQUIRED": bool, "REVEAL_AFTER": int, "ARENA_REVEAL": bool, "REVEAL_DETAIL": str,
    "ARENA_MIN_SECONDS": int, "RATE_LIMIT_PER_MIN": int, "SUBMIT_LIMIT_PER_DAY": int,
    "BACKUP_EVERY_HOURS": float, "BACKUP_KEEP": int, "LLM_BASE_URL": str, "LLM_API_KEY": str,
    "LLM_MODEL": str, "LLM_TEMPERATURE": float, "LLM_CONCURRENCY": int, "LLM_TIMEOUT": int, "LLM_STREAM": bool,
    "OTHER_LLM_API_KEY": str, "CHAPTER_CHARS": int, "EXCERPT_CHARS": int, "CONTEXT_CHARS": int,
    "CONT_MAX_CHARS": int, "PUBLIC_URL": str, "UPDATE_REPO": str, "UPDATE_CHANNEL": str,
    "UPDATE_BRANCH": str, "UPDATE_RELEASE_PREFIX": str,
}
BOUNDS = dict(REVEAL_AFTER=(0, 1000), ARENA_MIN_SECONDS=(0, 7200), RATE_LIMIT_PER_MIN=(30, 10000),
              SUBMIT_LIMIT_PER_DAY=(0, 1000), BACKUP_EVERY_HOURS=(0, 720), BACKUP_KEEP=(1, 100),
              LLM_TEMPERATURE=(0, 2), LLM_CONCURRENCY=(1, 16), LLM_TIMEOUT=(10, 900),
              CHAPTER_CHARS=(200, 20000), EXCERPT_CHARS=(200, 10000), CONTEXT_CHARS=(200, 20000),
              CONT_MAX_CHARS=(200, 20000))


CREDENTIAL_KEYS = {"SMTP_PASSWORD": "smtp_password", "LLM_API_KEY": "llm_api_key", "OTHER_LLM_API_KEY": "other_llm_api_key"}


def settings(c=None):
    from . import config
    values = {k: os.environ.get(k, v) for k, v in DEFAULTS.items()}
    for k in CONFIG_TYPES:
        v = getattr(config, k, values[k])
        values[k] = str(int(v)) if isinstance(v, bool) else str(v)
    if c is None:
        # A separate GPU worker may only have .env; don't initialize a web database there.
        from . import config
        if config.STORAGE_BACKEND == "local" and not config.DB_PATH.exists():
            return values
        with db.connect() as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='integration_settings'").fetchone():
                return values
            return settings(conn)
    stored = {r["key"]: r["value"] for r in c.execute("SELECT * FROM integration_settings") if r["key"] in DEFAULTS}
    values.update(stored)
    if config.STORAGE_BACKEND == "drive":
        from . import credentials, cloud
        stored.update({k: str(int(v)) if isinstance(v, bool) else str(v) for k, v in json.loads(db.get_meta(c, "web_settings") or "{}").items() if k in DEFAULTS})
        values.update(stored)
        for key, secret in CREDENTIAL_KEYS.items():
            values[key] = credentials.get(secret, values[key])
        values["BACKUP_EVERY_HOURS"] = "0"
    # Missing legacy Drive policy always stays closed, including sites without
    # a token. Only an explicit admin opt-out may make registration public.
    if "INVITE_REQUIRED" not in stored:
        values["INVITE_REQUIRED"] = os.environ.get("INVITE_REQUIRED", "1" if config.STORAGE_BACKEND == "drive" or values["ACCESS_TOKEN"] else "0")
    return values


def public(c):
    values = settings(c)
    return {k: bool(v) if k in SECRETS else v for k, v in values.items() if k in PUBLIC}


def set_values(c, patch):
    """Internal writes used by OAuth; never returns these values to a browser."""
    from . import config, credentials, cloud
    if set(patch) - DEFAULTS.keys():
        raise AuthError("设置格式不正确")
    if config.STORAGE_BACKEND == "drive" and any(k.startswith("DRIVE_") for k in patch):
        raise AuthError("请在系统设置中授权主存储云盘")
    secret_patch = {}
    with db.tx(c):
        saved = json.loads(db.get_meta(c, "web_settings") or "{}") if config.STORAGE_BACKEND == "drive" else {}
        for k, v in patch.items():
            if config.STORAGE_BACKEND == "drive" and k in CREDENTIAL_KEYS:
                secret_patch[CREDENTIAL_KEYS[k]] = str(v)
                c.execute("DELETE FROM integration_settings WHERE key=?", (k,))
            elif config.STORAGE_BACKEND == "drive" and k in cloud.settings.fields:
                typ = cloud.settings.fields[k]
                saved[k] = str(v) == "1" if typ is bool else typ(v)
                c.execute("DELETE FROM integration_settings WHERE key=?", (k,))
            else:
                c.execute("INSERT INTO integration_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
        if config.STORAGE_BACKEND == "drive":
            db.set_meta(c, "web_settings", json.dumps(saved, ensure_ascii=False))
    if secret_patch:
        credentials.save(secret_patch)


def apply_config(c):
    """Apply web-managed settings to the running process after the database is ready."""
    from . import config
    values = settings(c)
    for key, kind in CONFIG_TYPES.items():
        if key not in values:
            continue
        raw = values[key]
        try:
            if kind is bool:
                value = str(raw) == "1"
            elif kind is str:
                value = str(raw)
            else:
                value = kind(raw)
            if key == "REVEAL_DETAIL" and value not in ("kind", "name"):
                continue
            setattr(config, key, value)
        except (TypeError, ValueError):
            continue
    config.PRIVATE = bool(config.ACCESS_TOKEN)


def validate_patch(c, body):
    values = settings(c)
    patch = {}
    clears = body.get('_clear', [])
    if not isinstance(clears, list) or any(not isinstance(k, str) or k not in SECRETS & EDITABLE for k in clears):
        raise AuthError('清除密钥的选项不正确')
    for k, v in body.items():
        if k == '_clear':
            continue
        multiline = k == "EMAIL_TEMPLATE_BODY"
        if (k not in EDITABLE or not isinstance(v, str) or len(v) > (20000 if multiline else 4096)
                or (not multiline and ("\n" in v or "\r" in v)) or "\x00" in v):
            raise AuthError("设置格式不正确")
        # Empty password inputs preserve saved secrets; explicit null/clear isn't accepted accidentally.
        if k in SECRETS and not v:
            continue
        patch[k] = v.strip()
    patch.update({k: '' for k in clears})
    values.update(patch)
    if "DRIVE_CLIENT_ID" in patch and patch["DRIVE_CLIENT_ID"] != settings(c)["DRIVE_CLIENT_ID"]:
        patch.update(DRIVE_REFRESH_TOKEN="", DRIVE_FOLDER_ID="", DRIVE_ACCOUNT_EMAIL="", DRIVE_CONNECTED_AT="")
    try:
        if not 1 <= int(values["SMTP_PORT"]) <= 65535:
            raise ValueError
    except ValueError:
        raise AuthError("SMTP 端口需要在 1–65535 之间") from None
    if values["SMTP_SECURITY"] not in ("ssl", "starttls"):
        raise AuthError("邮件连接需要 SSL 或 STARTTLS")
    if values["EMAIL_VERIFICATION_REQUIRED"] not in ("0", "1"):
        raise AuthError("邮件验证开关必须为 0 或 1")
    from . import mail_templates
    mail_templates.validate(values)
    for k, kind in CONFIG_TYPES.items():
        if k not in patch:
            continue
        try:
            if kind is bool:
                if patch[k] not in ("0", "1"):
                    raise ValueError
            elif kind is not str:
                v = kind(patch[k])
                if not math.isfinite(v) or not BOUNDS[k][0] <= v <= BOUNDS[k][1]:
                    raise ValueError
        except (TypeError, ValueError):
            raise AuthError(f"{k} 的格式不正确") from None
    for k, allowed in {'REVEAL_DETAIL': ('kind', 'name'), 'UPDATE_CHANNEL': ('release', 'branch')}.items():
        if k in patch and patch[k] not in allowed:
            raise AuthError(f'{k} 的选项不正确')
    for k in ('LLM_BASE_URL', 'PUBLIC_URL'):
        if patch.get(k):
            u = urlparse(patch[k])
            if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise AuthError(f'{k} 需要有效的 HTTP(S) 地址，不能含密码或查询参数')
            if k == 'PUBLIC_URL' and (u.path not in ('', '/') or (u.scheme != 'https' and u.hostname not in ('localhost', '127.0.0.1'))):
                raise AuthError('网站公开地址需要 HTTPS 域名，不含子路径；本机测试可用 HTTP')
            patch[k] = patch[k].rstrip('/')
    if 'SITE_NAME' in patch and not 1 <= len(patch['SITE_NAME']) <= 80:
        raise AuthError('网站名称需要 1–80 个字符')
    if 'UPDATE_REPO' in patch and not re.fullmatch(r'[\w.-]+/[\w.-]+', patch['UPDATE_REPO']):
        raise AuthError('仓库格式为 所有者/仓库名')
    for k in ('UPDATE_BRANCH', 'UPDATE_RELEASE_PREFIX'):
        if k in patch and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]{0,120}', patch[k]):
            raise AuthError(f'{k} 格式不正确')
    from . import config
    if config.STORAGE_BACKEND == "drive" and float(patch.get("BACKUP_EVERY_HOURS", "0")) > 0:
        raise AuthError("Google Drive 定期备份暂不开放；主文件在每次修改后立即保存")
    return patch


def save(c, body):
    from .models import reject_legacy_edits
    reject_legacy_edits(c, body)
    set_values(c, validate_patch(c, body))
    apply_config(c)
    return public(c)
