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
    if method == "GET" and path == "/api/admin/system":
        from . import updater
        status = cloud.store.status() if config.STORAGE_BACKEND == "drive" else dict(backend="local", ready=True)
        return dict(storage=status, settings=cloud.settings.public() if status["ready"] else None,
                    google_client_id=credentials.get("google_client_id"), redirect_uri=redirect_uri(),
                    updates=updater.status())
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
    if path not in ("/api/admin/system/files", "/api/admin/system/restore", "/api/admin/system/credentials"):
        cloud.store.require()
    if method == "PUT" and path == "/api/admin/system/settings":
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
        cloud.store.restore(data)
        return {"ok": True}
    if method == "POST" and path == "/api/admin/system/import":
        file_id = str(b.get('file_id') or '')
        if not file_id:
            uploaded = cloud_books.upload(b.get('name', 'novel.txt'), decode_upload(b, cloud_books.MAX_BYTES))
            file_id = uploaded['id']
        need(llm.enabled(), "请先在系统设置中填写模型地址、密钥和模型名称")
        n = int(b.get("n", 20))
        need(1 <= n <= 200, "每次导入 1 到 200 章")
        genre = str(b.get("genre", ""))[:20]
        reserved = False
        try:
            with db.write(), db.connect() as c:
                need(not c.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone(), "请等当前任务结束后再导入")
                jid = c.execute("INSERT INTO jobs(status,total,created_at,updated_at,message) VALUES('running',?,?,?,?)",
                                (n, db.now(), db.now(), "正在从云盘读取小说：" + file_id)).lastrowid
                cloud.store.begin_task()
                reserved = True
        except Exception:
            if reserved:
                cloud.store.end_task()
            raise

        def run():
            try:
                name, raw = cloud_books.read(file_id)
                need(len(novel.chapters(novel.decode(raw))) >= 5, "没有识别到足够章节（至少 5 章，每章至少 800 字）")
                report = {}
                count = novel.import_content(Path(name).stem, raw, n, genre, log=lambda _: None, report=report)
                with db.connect() as c:
                    failed = report.get('failed', 0)
                    c.execute("UPDATE jobs SET status=?,total=?,done=?,failed=?,message=?,updated_at=? WHERE id=?",
                              ('failed' if failed else 'finished', report.get('total', count), count, failed,
                               '部分章节失败，再次导入只补未完成章节' if failed else '导入完成' if count else '没有新的可导入章节', db.now(), jid))
            except Exception as exc:
                number = logs.event('novel_import', error=exc)
                try:
                    with db.connect() as c:
                        c.execute("UPDATE jobs SET status='failed', failed=1, message=?, updated_at=? WHERE id=?",
                                  (f'导入失败，请检查章节格式、云盘和模型配置（错误编号 {number}）', db.now(), jid))
                except cloud.Unavailable:
                    pass
            finally:
                cloud.store.end_task()
        try:
            threading.Thread(target=run, daemon=True).start()
        except Exception:
            cloud.store.end_task()
            with db.connect() as c:
                c.execute("UPDATE jobs SET status='failed',failed=total,message='导入任务未能启动，请重试' WHERE id=?", (jid,))
            raise
        return {"ok": True, "job_id": jid, "file_id": file_id}
    if path == '/api/admin/system/books':
        if method == 'POST':
            return cloud_books.upload(b.get('name', 'novel.txt'), decode_upload(b, cloud_books.MAX_BYTES))
        if method == 'GET':
            cloud.store.begin_task()
            try:
                page = parse_qs(urlsplit(handler.path).query).get('page', [''])[0]
                need(len(page) <= 2000, '分页标识太长')
                result = cloud.store.client.books_page(page)
                return {'books': result.get('files', []), 'next_page': result.get('nextPageToken', '')}
            finally:
                cloud.store.end_task()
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
