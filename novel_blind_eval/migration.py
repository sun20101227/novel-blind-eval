"""Sanitize legacy databases before any upload, including migration backups."""
import json

from . import credentials

KEYS = {"LLM_API_KEY": "llm_api_key", "SMTP_PASSWORD": "smtp_password",
        "OTHER_LLM_API_KEY": "other_llm_api_key", "GITHUB_TOKEN": "github_token"}
DROP = {"DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_OAUTH_STATE",
        "DRIVE_OAUTH_VERIFIER", "DRIVE_OAUTH_REDIRECT", "DRIVE_OAUTH_EXPIRES"}


def sanitize(c):
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    legacy = dict(c.execute("SELECT key,value FROM integration_settings")) if "integration_settings" in tables else {}
    row = c.execute("SELECT value FROM meta WHERE key='web_settings'").fetchone() if "meta" in tables else None
    web = json.loads(row[0] or "{}") if row else {}
    values = {**legacy, **web}
    current = credentials.read()
    patch = {new: values[old] for old, new in KEYS.items() if values.get(old) and not current.get(new)}
    # A failed host write must leave the candidate and current Drive database intact.
    if patch:
        credentials.save(patch)
    remove = (set(KEYS) | DROP) & set(values)
    if not remove:
        return
    c.execute("PRAGMA secure_delete=ON")
    if "integration_settings" in tables:
        c.executemany("DELETE FROM integration_settings WHERE key=?", [(k,) for k in remove])
    if row:
        for key in remove:
            web.pop(key, None)
        c.execute("UPDATE meta SET value=? WHERE key='web_settings'", (json.dumps(web, ensure_ascii=False),))
    c.commit()
    # Remove old copies from free pages as well as live SQL rows.
    c.execute("VACUUM")
