"""Authenticated web operations which remain available before Drive is connected."""
import base64
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from . import cloud, config, credentials, db, drive, llm, novel, logs


def redirect_uri():
    parsed = urlsplit(config.PUBLIC_URL)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("PUBLIC_URL 必须是网站的根地址")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("Google 授权需要 HTTPS；只有本机开发地址可以使用 HTTP")
    return config.PUBLIC_URL + "/api/oauth/callback"


def handle(handler, method, path):
    from .server import need
    from . import cloud_books
    b = handler.body() if method in ("POST", "PUT") else {}
    handler.revalidate_admin_key()
    if path == '/api/admin/system/admin-api-key' or path == '/api/admin/system/admin-api-key/regenerate':
        from . import admin_keys
        if method == 'GET' and path.endswith('/admin-api-key'):
            return admin_keys.status()
        if method == 'POST' and path.endswith('/regenerate'):
            need(handler.is_super_admin(), '管理员 API 密钥管理需要主管理员或当前有效管理员 API 密钥', 403)
            return admin_keys.regenerate()
        if method == 'DELETE' and path.endswith('/admin-api-key'):
            need(handler.is_super_admin(), '管理员 API 密钥管理需要主管理员或当前有效管理员 API 密钥', 403)
            return admin_keys.revoke()
        need(False, '此接口不支持该操作', 405)
    if method == "GET" and path == "/api/admin/system":
        from . import updater
        status = cloud.store.status() if config.STORAGE_BACKEND == "drive" else dict(backend="local", ready=True)
        settings, settings_error = None, ''
        if status['ready']:
            try:
                if config.STORAGE_BACKEND == 'drive':
                    # Optional business settings must not block the repair UI.
                    # Keep the real storage state; contention is not an outage.
                    with cloud.store.read(timeout=0):
                        settings = cloud.settings.public()
                else:
                    settings = cloud.settings.public()
            except cloud.Unavailable as exc:
                settings_error = str(exc)
        from . import health
        read = (lambda: cloud.store.read(timeout=0)) if config.STORAGE_BACKEND == 'drive' else db.connect
        return dict(storage=status, settings=settings, settings_error=settings_error,
                    google_client_id=credentials.get("google_client_id"), redirect_uri=redirect_uri(),
                    updates=updater.status(), health=health.summary(status, read))
    need(config.STORAGE_BACKEND == "drive", "这些操作需要 Drive 存储模式")
    if method == "POST" and path == "/api/admin/system/oauth/start":
        url, browser = drive.oauth.start(str(b.get("client_id") or credentials.get("google_client_id")).strip(),
                                         str(b.get("client_secret") or credentials.get("google_client_secret")).strip(), redirect_uri())
        secure = "; Secure" if config.PUBLIC_URL.startswith("https://") else ""
        handler._set_cookie = f"novel-blind-eval_oauth={browser}; Path=/api/oauth/callback; Max-Age=600; HttpOnly; SameSite=Lax{secure}"
        return {"url": url}
    if method == "POST" and path == "/api/admin/system/reconnect":
        cloud.store.attach(drive.Client())
        return {"ok": True}
    if method == 'POST' and path == '/api/admin/system/recovery/cancel':
        need(isinstance(b, dict) and not b, '暂停自动恢复无需额外字段')
        return dict(ok=True, recovery=cloud.store.recovery.cancel())
    if path not in ("/api/admin/system/files", "/api/admin/system/restore", "/api/admin/system/credentials"):
        cloud.store.require()
    if method == "PUT" and path == "/api/admin/system/settings":
        from .models import reject_legacy_edits
        with db.connect() as c:
            reject_legacy_edits(c, b)
        cloud.settings.update(b)
        return {"ok": True}
    if path == '/api/admin/system/downloads' or path.startswith('/api/admin/system/downloads/'):
        from . import downloads
        cloud.store.begin_task()
        try:
            return downloads.handle(handler, method, path)
        finally:
            cloud.store.end_task()
    if method == "PUT" and path == "/api/admin/system/credentials":
        allowed = {"admin_token", "github_token", "llm_api_key"}
        need(isinstance(b, dict) and set(b) <= allowed, "凭据字段不正确")
        values = {k: str(v).strip() for k, v in b.items()}
        need(all(len(v) <= 4000 for v in values.values()), "凭据太长")
        if "admin_token" in values:
            need(len(values["admin_token"]) >= 24 and values["admin_token"].isascii(), "管理口令至少 24 位，请使用 ASCII 字符")
        if "llm_api_key" in values:
            from .models import reject_legacy_edits
            with db.connect() as c:
                reject_legacy_edits(c, values)
        credentials.save(values)
        config.ADMIN_TOKEN = credentials.get("admin_token", config.ADMIN_TOKEN)
        config.LLM_API_KEY = credentials.get("llm_api_key", config.LLM_API_KEY)
        return {"ok": True}
    if method == "GET" and path == "/api/admin/system/files":
        with cloud.store.lock:
            need(cloud.store.client and cloud.store.client.folder, "请先连接云盘工作目录")
            return {"files": [dict(x, kind=kind) for kind in ("backup", "auto-backup", "export", "raw")
                              for x in cloud.store.client.files(kind)]}
    if method == "POST" and path == "/api/admin/system/restore":
        need(b.get("confirm") == "恢复", "请确认恢复操作")
        if b.get("file_id"):
            need(cloud.store.client and cloud.store.client.folder, "请先连接云盘工作目录")
            data = cloud.store.client.read_file(str(b["file_id"]), ("backup", "auto-backup"))
        else:
            data = decode_upload(b, 128 * 1024 * 1024)
        handler.revalidate_admin_key()
        cloud.store.restore(data)
        return {"ok": True}
    if method == "POST" and path == "/api/admin/system/import":
        file_id = str(b.get('file_id') or '')
        if not file_id:
            uploaded = cloud_books.upload(b.get('name', 'novel.txt'), decode_upload(b, cloud_books.MAX_BYTES), uploader=upload_actor(handler))
            file_id = uploaded['id']
        from . import import_jobs
        return import_jobs.start(file_id, int(b.get('n', 20)), str(b.get('genre', '')))
    if path == '/api/admin/system/books':
        if method == 'POST':
            return cloud_books.upload(b.get('name', 'novel.txt'), decode_upload(b, cloud_books.MAX_BYTES), uploader=upload_actor(handler))
        if method == 'GET':
            page = parse_qs(urlsplit(handler.path).query).get('page', [''])[0]
            return cloud_books.listing(page)
    if path == '/api/admin/system/books/preview' and method == 'POST':
        return cloud_books.preview(str(b.get('file_id') or ''))
    if path.startswith("/api/admin/system/update/") and method == "POST":
        from . import updater
        action = path.rsplit("/", 1)[-1]
        if action == "check":
            return updater.check()
        if action == "install":
            need(b.get("confirm") == "更新", "请确认安装更新")
            return updater.install(str(b.get("sha", "")))
        if action == "rollback":
            need(b.get("confirm") == "回滚", "请确认回滚")
            return updater.rollback()
    need(False, "没有这个系统接口", 404)


def upload_actor(handler):
    from . import cloud_books
    if handler.headers.get_all('X-API-Key') is not None:
        return cloud_books.actor(source='admin_api')
    if handler.token_admin():
        return cloud_books.actor(source='admin_token')
    return cloud_books.actor(handler._user, 'admin_web')


def decode_upload(body, limit):
    from .server import need
    encoded = body.get("data", "")
    need(isinstance(encoded, str) and len(encoded) <= (limit + 2) // 3 * 4, "上传文件太大", 413)
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise ValueError("上传文件编码不正确") from None
    need(0 < len(data) <= limit, "文件为空或超过大小限制")
    return data
