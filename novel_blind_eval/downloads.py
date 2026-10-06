"""Administrator-only download queue. Text bytes flow collector → memory → Drive.

The optional collector is a separate, trusted service; no Java or subprocesses
run inside the web platform. Failed/interrupted tasks require explicit retry.
"""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlsplit, urlunsplit

from . import cloud, cloud_books, config, db, drive, novel, logs

SCHEMA = """
CREATE TABLE IF NOT EXISTS download_jobs(
 id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
 status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', file_id TEXT NOT NULL DEFAULT '',
 file_name TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '',
 bytes INTEGER NOT NULL DEFAULT 0, chapters INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, rights_confirmed INTEGER NOT NULL DEFAULT 0,
 rights_confirmed_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_queue ON download_jobs(status,created_at);
CREATE TABLE IF NOT EXISTS download_events(
 id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, event TEXT NOT NULL,
 message TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_events_job ON download_events(job_id,id);
"""
MAX_BATCH = 20
MAX_PENDING = 100
_worker = None
_worker_lock = threading.Lock()
_tick_lock = threading.Lock()
_wake = threading.Event()
_last_request_at = 0.0


def _record(job_id, event, message=''):
    """Persist a bounded, payload-free task event and mirror its category log."""
    if not job_id:
        return
    try:
        with db.write(), db.connect() as c:
            c.execute('INSERT INTO download_events(job_id,event,message,created_at) VALUES(?,?,?,?)',
                      (str(job_id), str(event)[:40], str(message)[:240], db.now()))
    except Exception:
        # A diagnostic event must never turn a confirmed queue transition into
        # a failed request. The in-memory diagnostic stream still records it.
        pass
    logs.event('download.' + str(event)[:40], job_id=str(job_id))


def require(condition, message, status=400):
    from .server import need
    need(condition, message, status)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the collector credential to another server.


def connection():
    url = os.environ.get('NOVEL_COLLECTOR_URL', '').rstrip('/')
    token = os.environ.get('NOVEL_COLLECTOR_TOKEN', '')
    p = urlsplit(url)
    require(p.scheme in ('http', 'https') and p.hostname and not
            (p.username or p.password or p.query or p.fragment or p.path),
            '请在服务器配置 NOVEL_COLLECTOR_URL（采集服务根地址）', 409)
    require(24 <= len(token) <= 4000 and token.isascii() and not any(c.isspace() for c in token),
            '请配置至少 24 位的 NOVEL_COLLECTOR_TOKEN', 409)
    return url, token


def request(path, body=None):
    url, token = connection()
    req = urllib.request.Request(url + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(req, timeout=660 if body is not None else 5) as response:
            limit = cloud_books.MAX_BYTES if body is not None else 65536
            raw = response.read(limit + 1)
            require(len(raw) <= limit, '采集结果超出大小上限', 502)
            expected = 'text/plain' if body is not None else 'application/json'
            require(response.headers.get_content_type() == expected, '采集服务返回了不支持的内容类型', 502)
            return raw
    except urllib.error.HTTPError as exc:
        messages = {401: '采集服务令牌不匹配', 403: '书源未被采集服务允许',
                    409: '采集服务忙，请稍后重试', 413: '小说超过 16 MiB 上限',
                    422: '未得到完整 TXT，请检查书源和章节下载情况', 504: '单本采集超时，请稍后重试'}
        require(False, messages.get(exc.code, '采集服务请求失败，请检查服务配置'), 502)
    except (OSError, TimeoutError, ValueError):
        require(False, '无法连接采集服务，请检查部署、网络和令牌', 502)


def status():
    configured = bool(os.environ.get('NOVEL_COLLECTOR_URL') and os.environ.get('NOVEL_COLLECTOR_TOKEN'))
    return dict(configured=configured, enabled=enabled(), interval_seconds=interval_seconds(),
                backend=config.STORAGE_BACKEND, max_batch=MAX_BATCH,
                max_pending=MAX_PENDING, max_bytes=cloud_books.MAX_BYTES)


def enabled():
    default = os.environ.get('NOVEL_DOWNLOAD_ENABLED', '1').strip().lower() not in ('0', 'false', 'off', 'no')
    try:
        with db.connect() as c:
            value = db.get_meta(c, 'download_enabled')
            return default if value is None else value == '1'
    except Exception:
        return default


def set_enabled(value):
    with db.write(), db.connect() as c:
        db.set_meta(c, 'download_enabled', '1' if value else '0')
    _wake.set()
    logs.event('download.enabled' if value else 'download.disabled')
    return {'ok': True, 'enabled': bool(value)}


def interval_seconds():
    try:
        return max(0, min(3600, int(os.environ.get('NOVEL_DOWNLOAD_INTERVAL_SECONDS', '0'))))
    except (TypeError, ValueError):
        return 0


def health():
    r = json.loads(request('/health'))
    require(isinstance(r, dict) and r.get('engine') == 'so-novel' and r.get('protocol') == 1,
            '采集服务协议不兼容', 502)
    return {k: r.get(k) for k in ('engine', 'protocol', 'revision', 'allowed_hosts', 'ready')}


def normalize_url(value):
    require(isinstance(value, str) and len(value) <= 2000 and not any(c.isspace() for c in value), '小说链接格式不正确')
    try:
        p = urlsplit(value)
        require(p.scheme in ('http', 'https') and p.hostname and not (p.username or p.password or p.fragment)
                and p.port in (None, 80, 443), '请使用不带账号、片段和特殊端口的 HTTP(S) 书籍详情页链接')
        host = p.hostname.encode('idna').decode().lower()
        require(':' not in host and not host.endswith('.'), '小说域名格式不正确')
        return urlunsplit((p.scheme, host + (':' + str(p.port) if p.port else ''), p.path or '/', p.query, ''))
    except ValueError:
        require(False, '小说链接格式不正确')


def submit(body):
    require(isinstance(body, dict) and set(body) <= {'books', 'rights_confirmed', 'dry_run'}, '下载请求字段不正确')
    require(isinstance(body, dict) and body.get('rights_confirmed') is True, '请确认你有权下载和使用这些作品')
    dry_run = body.get('dry_run', False)
    require(type(dry_run) is bool, 'dry_run 必须是布尔值')
    require(enabled() or dry_run, '下载功能已停用，请联系管理员重新启用', 409)
    values = body.get('books')
    require(isinstance(values, list) and 1 <= len(values) <= MAX_BATCH, f'每批提交 1–{MAX_BATCH} 本小说')
    connection()
    books = []
    for value in values:
        require(isinstance(value, dict), '书单条目必须是对象')
        url = normalize_url(value.get('url'))
        title = value.get('title', '')
        require(isinstance(title, str) and len(title) <= 160 and not any(ord(c) < 32 for c in title), '书名最多 160 字且不能含控制字符')
        books.append((url, title.strip()))
    with db.write(), db.connect() as c:
        unique = {u for u, _ in books}
        new = [u for u in unique if not c.execute('SELECT 1 FROM download_jobs WHERE url=?', (u,)).fetchone()]
        if dry_run:
            items = []
            for url, title in books:
                old = c.execute('SELECT id,status FROM download_jobs WHERE url=?', (url,)).fetchone()
                items.append(dict(id=old['id'] if old else '', url=url, title=title or urlsplit(url).hostname,
                                  status=old['status'] if old else 'would_queue', existing=bool(old)))
            logs.event('download.dry_run')
            return dict(dry_run=True, items=items, new=len(new), existing=len(books)-len(new))
        pending = c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0]
        require(pending + len(new) <= MAX_PENDING, '下载队列已满，请等待现有任务结束', 409)
        items = []
        for url, title in books:
            old = c.execute('SELECT id,status FROM download_jobs WHERE url=?', (url,)).fetchone()
            if old:
                items.append(dict(id=old['id'], status=old['status'], existing=True))
                continue
            sid = uuid.uuid4().hex
            c.execute("INSERT INTO download_jobs(id,url,title,status,rights_confirmed,rights_confirmed_at,created_at,updated_at) VALUES(?,?,?,'queued',1,?,?,?)",
                      (sid, url, title or urlsplit(url).hostname, db.now(), db.now(), db.now()))
            items.append(dict(id=sid, status='queued', existing=False))
    _wake.set()
    for item in items:
        if not item.get('existing'):
            _record(item['id'], 'queued', '已确认下载与使用授权')
    logs.event('download.submit')
    return dict(items=items)


def listing():
    with db.connect() as c:
        items = [dict(r) for r in c.execute('SELECT * FROM download_jobs ORDER BY created_at DESC,rowid DESC LIMIT 100')]
        counts = dict(c.execute('SELECT status,count(*) FROM download_jobs GROUP BY status'))
    return dict(items=items, counts=counts)


def action(sid, action):
    with db.write(), db.connect() as c:
        row = c.execute('SELECT * FROM download_jobs WHERE id=?', (sid,)).fetchone()
        require(row, '下载任务不存在', 404)
        if action == 'retry':
            require(enabled(), '下载功能已停用，请联系管理员重新启用', 409)
            connection()
            require(row['status'] in ('failed', 'interrupted', 'cancelled'), '此任务不需要重试', 409)
            count = c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0]
            require(count < MAX_PENDING, '下载队列已满', 409)
            state, message = 'queued', '已重新排队'
        elif action == 'cancel':
            require(row['status'] == 'queued', '只能取消尚未开始的任务', 409)
            state, message = 'cancelled', '已取消'
        else:
            require(False, '没有这个操作', 404)
        c.execute('UPDATE download_jobs SET status=?,message=?,updated_at=? WHERE id=?', (state, message, db.now(), sid))
    _wake.set()
    _record(sid, action, message)
    return dict(ok=True)


def job_log(sid):
    with db.connect() as c:
        require(c.execute('SELECT 1 FROM download_jobs WHERE id=?', (sid,)).fetchone(), '下载任务不存在', 404)
        rows = c.execute('SELECT event,message,created_at FROM download_events WHERE job_id=? ORDER BY id DESC LIMIT 100',
                         (sid,)).fetchall()
    return {'job_id': sid, 'events': [dict(row) for row in reversed(rows)]}


def recover():
    with db.connect() as c:
        c.execute("UPDATE download_jobs SET status='interrupted',message='服务重启或重新连接，请检查小说库后重试',updated_at=? WHERE status='running'", (db.now(),))


from .runtime import periodic


@periodic
def tick():
    if config.STORAGE_BACKEND != 'drive' or not enabled() or not _tick_lock.acquire(blocking=False):
        return False
    task = False
    sid = None
    try:
        cloud.store.begin_task()
        task = True
        with db.write(), db.connect() as c:
            row = c.execute("SELECT * FROM download_jobs WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
            if not row:
                return False
            row = dict(row)
            sid = row['id']
            c.execute("UPDATE download_jobs SET status='running',attempts=attempts+1,message='正在采集，单本最多等待 10 分钟',updated_at=? WHERE id=?", (db.now(), sid))
        global _last_request_at
        wait = interval_seconds() - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()
        logs.event('download.start', job_id=sid)
        _record(sid, 'running', '采集任务开始')
        raw = request('/download', dict(url=row['url']))
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeError:
            require(False, '采集结果不是 UTF-8 TXT', 502)
        require(text.strip() and '\x00' not in text and not text.lstrip().lower().startswith(('<!doctype', '<html')),
                '采集结果为空或不是小说 TXT', 502)
        chapters = len(novel.chapters(text))
        digest = hashlib.sha256(raw).hexdigest()
        # Prefer upstream book metadata; don't append job IDs to book identities.
        found = re.search(r'^书名[：:]\s*([^\r\n]{1,160})', text[:1000], re.M)
        title = found.group(1).strip() if found else row['title']
        name = title.replace('/', '_').replace('\\', '_') + '.txt'
        file = cloud_books.upload(name, raw, uploader=cloud_books.actor(source='download'))
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET status='saved',message=?,title=?,file_id=?,file_name=?,sha256=?,bytes=?,chapters=?,updated_at=? WHERE id=?",
                      ('已保存云盘；请预览确认后导入（下载不会调用模型）', title, file['id'], file['name'], digest, len(raw), chapters, db.now(), sid))
        logs.event('download.saved', job_id=sid)
        _record(sid, 'saved', 'TXT 已校验并保存到云盘')
        return True
    except (cloud.Unavailable, drive.DriveError) as exc:
        # An uncertain Drive commit closes the store. Reconnect runs recover().
        if sid and cloud.store.ready():
            try:
                with db.connect() as c:
                    c.execute("UPDATE download_jobs SET status='failed',message='云盘保存未完成，请检查小说库后重试',updated_at=? WHERE id=?", (db.now(), sid))
            except (cloud.Unavailable, drive.DriveError):
                pass
        logs.event('download.save_failed', error=exc, job_id=sid)
        _record(sid, 'save_failed', '云盘保存未确认，请检查后重试')
        return False
    except Exception as exc:
        if sid:
            from .server import ApiError
            message = exc.msg if isinstance(exc, ApiError) else '采集失败，请检查采集服务；修复后可重试'
            try:
                with db.connect() as c:
                    c.execute("UPDATE download_jobs SET status='failed',message=?,updated_at=? WHERE id=?", (message, db.now(), sid))
            except (cloud.Unavailable, drive.DriveError):
                pass
            logs.event('download.failed', error=exc, job_id=sid)
            _record(sid, 'failed', '采集失败，可修复后重试')
        return False
    finally:
        if task:
            cloud.store.end_task()
        _tick_lock.release()


def start_worker():
    global _worker
    if config.STORAGE_BACKEND != 'drive':
        return
    with _worker_lock:
        if _worker and _worker.is_alive():
            return
        def run():
            while True:
                if not tick():
                    _wake.wait(5)
                    _wake.clear()
        _worker = threading.Thread(target=run, name='novel-downloads', daemon=True)
        _worker.start()


def handle(handler, method, path):
    base = '/api/admin/system/downloads'
    if path == base and method == 'GET':
        return {**status(), **listing()}
    if path == base + '/check' and method == 'POST':
        return health()
    if path == base + '/enable' and method == 'POST':
        return set_enabled(True)
    if path == base + '/disable' and method == 'POST':
        return set_enabled(False)
    if path == base and method == 'POST':
        return submit(handler.body())
    parts = path[len(base):].strip('/').split('/')
    if method == 'GET' and len(parts) == 2 and parts[1] == 'log':
        return job_log(parts[0])
    if method == 'POST' and len(parts) == 2:
        return action(*parts)
    require(False, '没有这个下载接口', 404)
