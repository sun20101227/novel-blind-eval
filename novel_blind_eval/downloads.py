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
 rights_confirmed_at TEXT NOT NULL DEFAULT '', checkpoint TEXT NOT NULL DEFAULT 'queued',
 resume_count INTEGER NOT NULL DEFAULT 0, lease_token TEXT NOT NULL DEFAULT '',
 lease_until REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_queue ON download_jobs(status,created_at);
CREATE TABLE IF NOT EXISTS download_events(
 id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, event TEXT NOT NULL,
 message TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_events_job ON download_events(job_id,id);
CREATE TABLE IF NOT EXISTS download_scheduler(
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
 paused INTEGER NOT NULL DEFAULT 0, interval_seconds INTEGER NOT NULL DEFAULT 0,
 last_run_at REAL NOT NULL DEFAULT 0, next_run_at REAL NOT NULL DEFAULT 0,
 revision INTEGER NOT NULL DEFAULT 1, failure_streak INTEGER NOT NULL DEFAULT 0,
 failure_total INTEGER NOT NULL DEFAULT 0, last_failure_at REAL NOT NULL DEFAULT 0,
 last_failure_code TEXT NOT NULL DEFAULT '', last_success_at REAL NOT NULL DEFAULT 0,
 alert_threshold INTEGER NOT NULL DEFAULT 3, alert_active INTEGER NOT NULL DEFAULT 0,
 alert_acknowledged_at REAL NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
INSERT OR IGNORE INTO download_scheduler(id,updated_at) VALUES(1,CURRENT_TIMESTAMP);
"""
MAX_BATCH = 20
MAX_PENDING = 100
DEFAULT_SCHEDULE_INTERVAL = 0
MAX_SCHEDULE_INTERVAL = 86400
ALERT_THRESHOLD = 3
EVENTS_PER_JOB = 100
EVENTS_TOTAL = 5000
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
            # Keep task history useful without letting a long-running queue
            # turn the Drive database into an unbounded event archive.
            c.execute('DELETE FROM download_events WHERE job_id=? AND id NOT IN '
                      '(SELECT id FROM download_events WHERE job_id=? ORDER BY id DESC LIMIT ?)',
                      (str(job_id), str(job_id), EVENTS_PER_JOB))
            c.execute('DELETE FROM download_events WHERE id NOT IN '
                      '(SELECT id FROM download_events ORDER BY id DESC LIMIT ?)', (EVENTS_TOTAL,))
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
                max_pending=MAX_PENDING, max_bytes=cloud_books.MAX_BYTES, schedule=schedule_status(),
                operations=operations_status())


def schedule_status():
    """Return the durable queue scheduler state without exposing its lease."""
    try:
        with db.connect() as c:
            row = c.execute('SELECT enabled,paused,interval_seconds,last_run_at,next_run_at,revision, '
                            'failure_streak,failure_total,last_failure_at,last_failure_code,last_success_at, '
                            'alert_threshold,alert_active,alert_acknowledged_at FROM download_scheduler WHERE id=1').fetchone()
        if not row:
            return dict(enabled=True, paused=False, interval_seconds=DEFAULT_SCHEDULE_INTERVAL,
                        last_run_at=0, next_run_at=0, revision=0, failure_streak=0,
                        failure_total=0, last_failure_at=0, last_failure_code='', last_success_at=0,
                        alert_threshold=ALERT_THRESHOLD, alert_active=False, alert_acknowledged_at=0)
        return dict(enabled=bool(row['enabled']), paused=bool(row['paused']),
                    interval_seconds=int(row['interval_seconds']), last_run_at=float(row['last_run_at']),
                    next_run_at=float(row['next_run_at']), revision=int(row['revision']),
                    failure_streak=int(row['failure_streak']), failure_total=int(row['failure_total']),
                    last_failure_at=float(row['last_failure_at']), last_failure_code=row['last_failure_code'],
                    last_success_at=float(row['last_success_at']), alert_threshold=int(row['alert_threshold']),
                    alert_active=bool(row['alert_active']),
                    alert_acknowledged_at=float(row['alert_acknowledged_at']))
    except Exception:
        # A missing/unavailable store must not make the health/status endpoint hang.
        return dict(enabled=True, paused=False, interval_seconds=DEFAULT_SCHEDULE_INTERVAL,
                    last_run_at=0, next_run_at=0, revision=0)


def set_schedule(body):
    require(isinstance(body, dict) and set(body) <= {'enabled', 'interval_seconds'}, '定时设置字段不正确')
    enabled_value = body.get('enabled', True)
    interval = body.get('interval_seconds', DEFAULT_SCHEDULE_INTERVAL)
    require(type(enabled_value) is bool, '定时启用状态必须是布尔值')
    require(type(interval) is int and 0 <= interval <= MAX_SCHEDULE_INTERVAL,
            f'定时检查间隔应为 0–{MAX_SCHEDULE_INTERVAL} 秒')
    now = time.time()
    with db.write(), db.connect() as c:
        row = c.execute('SELECT revision FROM download_scheduler WHERE id=1').fetchone()
        revision = int(row['revision']) + 1 if row else 1
        c.execute('INSERT INTO download_scheduler(id,enabled,paused,interval_seconds,last_run_at,next_run_at,revision,updated_at) '
                  'VALUES(1,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled,interval_seconds=excluded.interval_seconds,'
                  'next_run_at=excluded.next_run_at,revision=excluded.revision,updated_at=excluded.updated_at',
                  (int(enabled_value), 0, interval, 0, now if interval else 0, revision, db.now()))
    _wake.set()
    logs.event('download.schedule.update')
    return schedule_status()


def set_scheduler_paused(value):
    with db.write(), db.connect() as c:
        c.execute('UPDATE download_scheduler SET paused=?,updated_at=? WHERE id=1', (int(bool(value)), db.now()))
    _wake.set()
    logs.event('download.schedule.paused' if value else 'download.schedule.resumed')
    return schedule_status()


def operations_status():
    """Bounded scheduler diagnostics for administrators; never includes URLs or leases."""
    schedule = schedule_status()
    counts = {}
    events = 0
    oldest_event = ''
    try:
        with db.connect() as c:
            counts = {str(row['status']): int(row['count']) for row in
                      c.execute('SELECT status,COUNT(*) AS count FROM download_jobs GROUP BY status')}
            events = int(c.execute('SELECT COUNT(*) FROM download_events').fetchone()[0])
            oldest = c.execute('SELECT created_at FROM download_events ORDER BY id LIMIT 1').fetchone()
            oldest_event = oldest[0] if oldest else ''
    except Exception:
        # The main status endpoint remains useful during a Drive outage; the
        # existing storage readiness response still tells the operator why.
        pass
    return dict(worker_alive=bool(_worker and _worker.is_alive()), queue=counts,
                events=dict(count=events, max=EVENTS_TOTAL, per_job=EVENTS_PER_JOB,
                            oldest_at=oldest_event), scheduler=schedule,
                alert=dict(active=schedule['alert_active'], threshold=schedule['alert_threshold'],
                           streak=schedule['failure_streak'], total_failures=schedule['failure_total'],
                           last_code=schedule['last_failure_code'], last_at=schedule['last_failure_at'],
                           acknowledged_at=schedule['alert_acknowledged_at']))


def acknowledge_alert():
    with db.write(), db.connect() as c:
        row = c.execute('SELECT last_failure_at FROM download_scheduler WHERE id=1').fetchone()
        require(row, '下载调度器尚未初始化', 503)
        c.execute('UPDATE download_scheduler SET alert_active=0,alert_acknowledged_at=?,updated_at=? WHERE id=1',
                  (float(row['last_failure_at'] or 0), db.now()))
    logs.event('download.alert.acknowledge')
    return operations_status()


def _failure_code(exc):
    from .server import ApiError
    if isinstance(exc, ApiError):
        return 'http_' + str(max(400, min(599, int(exc.status))))
    if isinstance(exc, (cloud.Unavailable, drive.DriveError)):
        return 'drive_unavailable'
    return 'collector_failure'


def _scheduler_failure(code):
    """Increment a redacted failure counter and activate the threshold alert."""
    stamp = time.time()
    try:
        with db.write(), db.connect() as c:
            row = c.execute('SELECT failure_streak,failure_total,alert_threshold,alert_acknowledged_at FROM download_scheduler WHERE id=1').fetchone()
            if not row:
                return
            streak = int(row['failure_streak']) + 1
            threshold = max(1, min(20, int(row['alert_threshold'] or ALERT_THRESHOLD)))
            active = int(streak >= threshold and float(row['alert_acknowledged_at'] or 0) < stamp)
            c.execute('UPDATE download_scheduler SET failure_streak=?,failure_total=?,last_failure_at=?,last_failure_code=?, '
                      'alert_threshold=?,alert_active=?,updated_at=? WHERE id=1',
                      (streak, int(row['failure_total']) + 1, stamp, str(code)[:40], threshold, active, db.now()))
    except Exception:
        return
    logs.event('download.alert' if active else 'download.failure', category='download', stage=str(code)[:40])


def _scheduler_success():
    try:
        with db.write(), db.connect() as c:
            c.execute('UPDATE download_scheduler SET failure_streak=0,last_success_at=?,alert_active=0, '
                      'alert_acknowledged_at=0,updated_at=? WHERE id=1', (time.time(), db.now()))
    except Exception:
        return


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
        items = [dict(r) for r in c.execute('SELECT id,url,title,status,message,file_id,file_name,sha256,bytes,chapters,attempts,rights_confirmed,rights_confirmed_at,checkpoint,resume_count,created_at,updated_at FROM download_jobs ORDER BY created_at DESC,rowid DESC LIMIT 100')]
        counts = dict(c.execute('SELECT status,count(*) FROM download_jobs GROUP BY status'))
    return dict(items=items, counts=counts)


def action(sid, action):
    with db.write(), db.connect() as c:
        row = c.execute('SELECT * FROM download_jobs WHERE id=?', (sid,)).fetchone()
        require(row, '下载任务不存在', 404)
        if action in ('retry', 'resume'):
            require(enabled(), '下载功能已停用，请联系管理员重新启用', 409)
            connection()
            if action == 'resume':
                require(row['status'] == 'interrupted', '只有中断任务可以恢复', 409)
            else:
                require(row['status'] in ('failed', 'interrupted', 'cancelled'), '此任务不需要重试', 409)
            count = c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0]
            require(count < MAX_PENDING, '下载队列已满', 409)
            state, message = 'queued', '已恢复排队' if action == 'resume' else '已重新排队'
            checkpoint = 'queued'
        elif action == 'cancel':
            require(row['status'] == 'queued', '只能取消尚未开始的任务', 409)
            state, message = 'cancelled', '已取消'
            checkpoint = 'cancelled'
        else:
            require(False, '没有这个操作', 404)
        c.execute("UPDATE download_jobs SET status=?,message=?,checkpoint=?,lease_token='',lease_until=0,resume_count=resume_count+?,"
                  'updated_at=? WHERE id=?', (state, message, checkpoint, int(action in ('retry', 'resume')), db.now(), sid))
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
    with db.write(), db.connect() as c:
        rows = c.execute("SELECT id FROM download_jobs WHERE status='running'").fetchall()
        # Keep the last durable checkpoint (collecting/validated) so a resume
        # can explain where the interrupted attempt stopped; the lease itself
        # is always cleared before an administrator may resume it.
        c.execute("UPDATE download_jobs SET status='interrupted',lease_token='',lease_until=0,message='服务重启或重新连接，请检查小说库后恢复',updated_at=? WHERE status='running'", (db.now(),))
    for row in rows:
        _record(row['id'], 'interrupted', '服务重启或重新连接，等待管理员恢复')


def _schedule_due(c, now):
    row = c.execute('SELECT * FROM download_scheduler WHERE id=1').fetchone()
    if not row or not row['enabled'] or row['paused']:
        return False
    if row['interval_seconds'] and row['next_run_at'] > now:
        return False
    return True


def _reap_expired_leases(now):
    """Fail closed on a dead worker lease before another worker claims work."""
    try:
        with db.write(), db.connect() as c:
            rows = c.execute("SELECT id FROM download_jobs WHERE status='running' AND lease_until>0 AND lease_until<=?",
                             (now,)).fetchall()
            c.execute("UPDATE download_jobs SET status='interrupted',message='下载租约已过期，请由管理员恢复',"
                      "checkpoint=CASE WHEN checkpoint IN ('collecting','validated') THEN checkpoint ELSE 'interrupted' END,"
                      "lease_token='',lease_until=0,updated_at=? WHERE status='running' AND lease_until>0 AND lease_until<=?",
                      (db.now(), now))
    except Exception:
        return
    for row in rows:
        _record(row['id'], 'lease_expired', '下载租约已过期，等待管理员恢复')
        _scheduler_failure('lease_expired')


from .runtime import periodic


@periodic
def tick():
    if config.STORAGE_BACKEND != 'drive' or not enabled() or not _tick_lock.acquire(blocking=False):
        return False
    task = False
    sid = None
    lease = None
    try:
        cloud.store.begin_task()
        task = True
        _reap_expired_leases(time.time())
        with db.write(), db.connect() as c:
            now = time.time()
            if not _schedule_due(c, now):
                return False
            row = c.execute("SELECT * FROM download_jobs WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
            if not row:
                interval = int(c.execute('SELECT interval_seconds FROM download_scheduler WHERE id=1').fetchone()['interval_seconds'] or 0)
                c.execute('UPDATE download_scheduler SET next_run_at=?,updated_at=? WHERE id=1',
                          (now + interval if interval else 0, db.now()))
                return False
            row = dict(row)
            sid = row['id']
            lease = uuid.uuid4().hex
            c.execute("UPDATE download_jobs SET status='running',checkpoint='collecting',lease_token=?,lease_until=?,attempts=attempts+1,message='正在采集，单本最多等待 10 分钟',updated_at=? WHERE id=? AND status='queued'",
                      (lease, now + 720, db.now(), sid))
            if c.execute('SELECT changes()').fetchone()[0] != 1:
                return False
            sched = c.execute('SELECT interval_seconds FROM download_scheduler WHERE id=1').fetchone()
            interval = int(sched['interval_seconds'] if sched else 0)
            c.execute('UPDATE download_scheduler SET last_run_at=?,next_run_at=?,updated_at=? WHERE id=1',
                      (now, now + interval if interval else 0, db.now()))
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
        with db.write(), db.connect() as c:
            c.execute("UPDATE download_jobs SET checkpoint='validated',updated_at=? WHERE id=? AND status='running' AND lease_token=?", (db.now(), sid, lease))
            require(c.execute('SELECT changes()').fetchone()[0] == 1, '下载任务租约已失效，请检查云盘后恢复', 409)
        # Prefer upstream book metadata; don't append job IDs to book identities.
        found = re.search(r'^书名[：:]\s*([^\r\n]{1,160})', text[:1000], re.M)
        title = found.group(1).strip() if found else row['title']
        name = title.replace('/', '_').replace('\\', '_') + '.txt'
        file = cloud_books.upload(name, raw, uploader=cloud_books.actor(source='download'))
        with db.connect() as c:
            c.execute("UPDATE download_jobs SET status='saved',checkpoint='saved',lease_token='',lease_until=0,message=?,title=?,file_id=?,file_name=?,sha256=?,bytes=?,chapters=?,updated_at=? WHERE id=? AND status='running' AND lease_token=?",
                      ('已保存云盘；请预览确认后导入（下载不会调用模型）', title, file['id'], file['name'], digest, len(raw), chapters, db.now(), sid, lease))
            require(c.execute('SELECT changes()').fetchone()[0] == 1, '下载任务租约已失效，请检查云盘后恢复', 409)
        logs.event('download.saved', job_id=sid)
        _record(sid, 'saved', 'TXT 已校验并保存到云盘')
        _scheduler_success()
        return True
    except (cloud.Unavailable, drive.DriveError) as exc:
        # An uncertain Drive commit closes the store. Reconnect runs recover().
        if sid and cloud.store.ready():
            try:
                with db.connect() as c:
                    c.execute("UPDATE download_jobs SET status='failed',checkpoint='failed',lease_token='',lease_until=0,message='云盘保存未完成，请检查小说库后重试',updated_at=? WHERE id=? AND status='running' AND lease_token=?", (db.now(), sid, lease))
            except (cloud.Unavailable, drive.DriveError):
                pass
        logs.event('download.save_failed', error=exc, job_id=sid)
        _record(sid, 'save_failed', '云盘保存未确认，请检查后重试')
        _scheduler_failure(_failure_code(exc))
        return False
    except Exception as exc:
        if sid:
            from .server import ApiError
            message = exc.msg if isinstance(exc, ApiError) else '采集失败，请检查采集服务；修复后可重试'
            try:
                with db.connect() as c:
                    c.execute("UPDATE download_jobs SET status='failed',checkpoint='failed',lease_token='',lease_until=0,message=?,updated_at=? WHERE id=? AND status='running' AND lease_token=?", (message, db.now(), sid, lease))
            except (cloud.Unavailable, drive.DriveError):
                pass
            logs.event('download.failed', error=exc, job_id=sid)
            _record(sid, 'failed', '采集失败，可修复后重试')
            _scheduler_failure(_failure_code(exc))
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
                    state = schedule_status()
                    wait = 5
                    if state['enabled'] and not state['paused'] and state['next_run_at']:
                        wait = max(1, min(5, state['next_run_at'] - time.time()))
                    _wake.wait(wait)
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
    if path == base + '/schedule' and method == 'GET':
        return schedule_status()
    if path == base + '/schedule' and method in ('PUT', 'POST'):
        return set_schedule(handler.body())
    if path == base + '/pause' and method == 'POST':
        return set_scheduler_paused(True)
    if path == base + '/resume' and method == 'POST':
        return set_scheduler_paused(False)
    if path == base + '/ops' and method == 'GET':
        return operations_status()
    if path == base + '/ops/ack-alert' and method == 'POST':
        return acknowledge_alert()
    if path == base and method == 'POST':
        return submit(handler.body())
    parts = path[len(base):].strip('/').split('/')
    if method == 'GET' and len(parts) == 2 and parts[1] == 'log':
        return job_log(parts[0])
    if method == 'POST' and len(parts) == 2:
        return action(*parts)
    require(False, '没有这个下载接口', 404)
