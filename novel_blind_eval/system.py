"""Authenticated web operations which remain available before Drive is connected."""
import base64
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit

from . import cloud, config, credentials, db, drive, llm, novel


def redirect_uri():
    parsed = urlsplit(config.PUBLIC_URL)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("PUBLIC_URL 必须是网站的根地址")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("Google 授权需要 HTTPS；只有本机开发地址可以使用 HTTP")
    return config.PUBLIC_URL + "/api/oauth/callback"


def handle(handler, method, path):
    from .server import need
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
        need(llm.enabled(), "请先在系统设置中填写模型地址、密钥和模型名称")
        raw = decode_upload(b, 16 * 1024 * 1024)
        name = Path(str(b.get("name", "novel.txt")).replace("\\", "/")).name[:200]
        need(name.lower().endswith(".txt"), "请选择小说 TXT 文件")
        n = int(b.get("n", 20))
        need(1 <= n <= 200, "每次导入 1 到 200 章")
        genre = str(b.get("genre", ""))[:20]
        need(len(novel.chapters(novel.decode(raw))) >= 5, "没有识别到足够章节（至少 5 章，每章至少 800 字）")
        reserved = False
        try:
            with db.write(), db.connect() as c:
                need(not c.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone(), "请等当前任务结束后再导入")
                cloud.store.client.create(name, raw, "raw")
                jid = c.execute("INSERT INTO jobs(status,total,created_at,updated_at,message) VALUES('running',?,?,?,?)",
                                (n, db.now(), db.now(), "正在导入小说")).lastrowid
                cloud.store.begin_task()
                reserved = True
        except Exception:
            if reserved:
                cloud.store.end_task()
            raise

        def run():
            try:
                count = novel.import_content(Path(name).stem, raw, n, genre, log=lambda _: None)
                with db.connect() as c:
                    c.execute("UPDATE jobs SET status='finished', done=?, message='导入完成', updated_at=? WHERE id=?", (count, db.now(), jid))
            except Exception:
                try:
                    with db.connect() as c:
                        c.execute("UPDATE jobs SET status='failed', failed=1, message='导入失败，请检查云盘连接和模型配置后重试', updated_at=? WHERE id=?", (db.now(), jid))
                except cloud.Unavailable:
                    pass
            finally:
                cloud.store.end_task()
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "job_id": jid}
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
