"""Administrator-only integration settings. Secrets are write-only in the API."""
import os

from . import db
from .auth import AuthError

DEFAULTS = dict(SMTP_HOST="", SMTP_PORT="587", SMTP_SECURITY="starttls", SMTP_USER="", SMTP_PASSWORD="", SMTP_FROM="",
                DRIVE_CLIENT_ID="", DRIVE_CLIENT_SECRET="", DRIVE_REFRESH_TOKEN="", DRIVE_FOLDER_ID="",
                DRIVE_ACCOUNT_EMAIL="", DRIVE_CONNECTED_AT="", DRIVE_OAUTH_STATE="", DRIVE_OAUTH_VERIFIER="",
                DRIVE_OAUTH_REDIRECT="", DRIVE_OAUTH_EXPIRES="")
SECRETS = {"SMTP_PASSWORD", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_OAUTH_STATE", "DRIVE_OAUTH_VERIFIER",
           "DRIVE_OAUTH_REDIRECT", "DRIVE_OAUTH_EXPIRES"}
EDITABLE = {"SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM",
            "DRIVE_CLIENT_ID", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_FOLDER_ID"}
PUBLIC = EDITABLE | {"DRIVE_REFRESH_TOKEN", "DRIVE_FOLDER_ID", "DRIVE_ACCOUNT_EMAIL", "DRIVE_CONNECTED_AT"}


def settings(c=None):
    values = {k: os.environ.get(k, v) for k, v in DEFAULTS.items()}
    if c is None:
        # A separate GPU worker may only have .env; don't initialize a web database there.
        from . import config
        if not config.DB_PATH.exists():
            return values
        with db.connect() as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='integration_settings'").fetchone():
                return values
            return settings(conn)
    values.update({r["key"]: r["value"] for r in c.execute("SELECT * FROM integration_settings") if r["key"] in DEFAULTS})
    return values


def public(c):
    values = settings(c)
    return {k: bool(v) if k in SECRETS else v for k, v in values.items() if k in PUBLIC}


def set_values(c, patch):
    """Internal writes used by OAuth; never returns these values to a browser."""
    with db.tx(c):
        for k, v in patch.items():
            if k not in DEFAULTS:
                raise AuthError("设置格式不正确")
            c.execute("INSERT INTO integration_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))


def save(c, body):
    values = settings(c)
    patch = {}
    for k, v in body.items():
        if k not in EDITABLE or not isinstance(v, str) or len(v) > 4096 or "\n" in v or "\r" in v:
            raise AuthError("设置格式不正确")
        # Empty password inputs preserve saved secrets; explicit null/clear isn't accepted accidentally.
        if k in SECRETS and not v:
            continue
        patch[k] = v.strip()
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
    set_values(c, patch)
    return public(c)
