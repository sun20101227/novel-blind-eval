"""Administrator-only download queue. Text bytes flow collector → memory → Drive.

The optional collector is a separate, trusted service; no Java or subprocesses
run inside the web platform. Only opted-in, pre-upload transient failures retry.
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

from . import cloud, cloud_books, config, db, drive, novel, logs, runtime
from .runtime import periodic

SCHEMA = """
CREATE TABLE IF NOT EXISTS download_jobs(
 id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
 status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', file_id TEXT NOT NULL DEFAULT '',
 file_name TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '',
 bytes INTEGER NOT NULL DEFAULT 0, chapters INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, rights_confirmed INTEGER NOT NULL DEFAULT 0,
 rights_confirmed_at TEXT NOT NULL DEFAULT '', checkpoint TEXT NOT NULL DEFAULT 'queued',
 resume_count INTEGER NOT NULL DEFAULT 0, lease_token TEXT NOT NULL DEFAULT '',
 body_attempt TEXT NOT NULL DEFAULT '',
 source_revision INTEGER NOT NULL DEFAULT 0, auto_retry_count INTEGER NOT NULL DEFAULT 0,
 retry_at REAL NOT NULL DEFAULT 0, last_success_at TEXT NOT NULL DEFAULT '',
 lease_until REAL NOT NULL DEFAULT 0, source_id TEXT NOT NULL DEFAULT '',
 source_item_id TEXT NOT NULL DEFAULT '', source_name TEXT NOT NULL DEFAULT '',
 error_code TEXT NOT NULL DEFAULT '',
 error_stage TEXT NOT NULL DEFAULT '', error_retryable INTEGER NOT NULL DEFAULT 0,
 error_id TEXT NOT NULL DEFAULT '', last_error_at TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_queue ON download_jobs(status,created_at);
CREATE TABLE IF NOT EXISTS download_events(
 id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, event TEXT NOT NULL,
 message TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_download_events_job ON download_events(job_id,id);
CREATE TABLE IF NOT EXISTS download_scheduler(
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
 paused INTEGER NOT NULL DEFAULT 0, interval_seconds INTEGER NOT NULL DEFAULT 0,
 next_request_at REAL NOT NULL DEFAULT 0,
 last_run_at REAL NOT NULL DEFAULT 0, next_run_at REAL NOT NULL DEFAULT 0,
 revision INTEGER NOT NULL DEFAULT 1, failure_streak INTEGER NOT NULL DEFAULT 0,
 failure_total INTEGER NOT NULL DEFAULT 0, last_failure_at REAL NOT NULL DEFAULT 0,
 last_failure_code TEXT NOT NULL DEFAULT '', last_success_at REAL NOT NULL DEFAULT 0,
 alert_threshold INTEGER NOT NULL DEFAULT 3, alert_active INTEGER NOT NULL DEFAULT 0,
 alert_acknowledged_at REAL NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
INSERT OR IGNORE INTO download_scheduler(id,updated_at) VALUES(1,CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS download_recoveries(
 request_id TEXT PRIMARY KEY, result TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS download_sources(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, adapter TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 0, config TEXT NOT NULL DEFAULT '{}',
 rights_scope TEXT NOT NULL DEFAULT '', max_batch INTEGER NOT NULL DEFAULT 20,
 interval_seconds INTEGER NOT NULL DEFAULT 3600, next_run_at REAL NOT NULL DEFAULT 0,
 last_run_at REAL NOT NULL DEFAULT 0, last_error_code TEXT NOT NULL DEFAULT '',
 last_error_at REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, archived_at TEXT NOT NULL DEFAULT '',
 last_success_at REAL NOT NULL DEFAULT 0, last_import_at TEXT NOT NULL DEFAULT '',
 last_discovered INTEGER NOT NULL DEFAULT 0, last_queued INTEGER NOT NULL DEFAULT 0,
 last_skipped INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_download_sources_due ON download_sources(enabled,next_run_at);
CREATE TABLE IF NOT EXISTS download_originals(
 job_id TEXT NOT NULL, token TEXT NOT NULL, attempt INTEGER NOT NULL,
 folder TEXT NOT NULL, database_id TEXT NOT NULL, sha256 TEXT NOT NULL,
 bytes INTEGER NOT NULL, chapters INTEGER NOT NULL, title TEXT NOT NULL, name TEXT NOT NULL,
 uploader TEXT NOT NULL, source_revision INTEGER NOT NULL, rights_at TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'prepared', file_id TEXT NOT NULL DEFAULT '',
 checks INTEGER NOT NULL DEFAULT 0, request INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(job_id,token));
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
_discovery_lock = threading.Lock()
_wake = threading.Event()

# These messages are application-owned. Provider response bodies, URLs and
# exception text never enter the queue database or the administrator UI.
ERROR_CATALOG = {
    'discovery_fanqie_config': ('番茄公开榜单配置未就绪', '设置 COLLECTOR_FANQIE_RANK_ENABLED=1，将 fanqienovel.com 加入两项域名白名单；类别如 0_2_1139，上限 10，仅发现。', False),
    'discovery_unconfigured': ('采集器尚未配置榜单', '在采集器环境填写 COLLECTOR_DISCOVERY_URL、TOKEN 和 ALLOWED_HOSTS 后重新部署。', False),
    'discovery_config': ('榜单接口配置无效', '核对最终 URL、独立榜单令牌、精确域名白名单和采集器代理。', False),
    'discovery_auth': ('榜单服务拒绝授权', '核对 COLLECTOR_DISCOVERY_TOKEN 及榜单访问权限。', False),
    'discovery_redirect': ('榜单接口发生重定向', '填写最终榜单 JSON 地址；不会向跳转地址转发令牌。', False),
    'discovery_rate_limited': ('榜单服务限流', '增加来源发现间隔，按服务提供者要求等待。', True),
    'discovery_protocol': ('榜单服务协议不兼容', '需要有界 JSON items 数组；网页排行榜不是 JSON 接口。', False),
    'discovery_unavailable': ('榜单服务暂不可用', '检查采集器到榜单服务的网络、DNS 和上游状态。', True),
    'queued': ('任务已排队', '等待采集服务领取；如长时间不变，请检查调度器状态。', False),
    'running': ('任务正在采集', '等待本次采集完成；运行中的任务不会被重复领取。', False),
    'saved': ('小说已保存到云盘', '先预览并确认内容，再从云端小说库导入。', False),
    'interrupted': ('任务因服务重启而中断', '先核对云盘文件，再恢复整本采集；检查点只用于审计，不支持章节续传。', True),
    'lease_expired': ('下载租约已过期', '检查采集器和服务器负载，再点击“恢复任务”；不会自动重复发起。', True),
    'cancelled': ('任务已取消', '如需继续，请明确点击“重新下载”。', True),
    'collector_failure': ('采集服务请求失败', '检查采集器容器、网络和允许的书源域名，修复后重新检查并重试。', True),
    'collector_unavailable': ('无法连接采集服务', '检查 NOVEL_COLLECTOR_URL、容器健康状态和网络连通性。', True),
    'collector_auth': ('采集服务令牌不匹配', '核对平台与采集器的 NOVEL_COLLECTOR_TOKEN，再点击“检查采集服务”。', False),
    'collector_config': ('采集服务配置无效', '按部署文档核对根地址和两端令牌；容器间使用服务名及内部端口。', False),
    'collector_busy': ('采集服务忙或被限流', '等待当前任务结束，增加两本之间的间隔，再单独重试。', True),
    'collector_redirect': ('采集接口发生重定向', '填写最终采集根地址；平台不会向跳转地址发送令牌。', False),
    'collector_protocol': ('采集服务协议不兼容', '检查固定版本采集镜像、响应类型和 health 协议，修复后重新检查。', False),
    'result_too_large': ('小说超过 16 MiB 上限', '改用符合大小上限的合法文本；不会自动截断或保存残缺小说。', False),
    'collector_forbidden': ('书源未获采集器允许', '只下载已获授权的作品，并在采集器中精确配置该书源域名。', False),
    'collector_timeout': ('单本采集超时', '检查书源是否可访问和章节权限，适当降低请求频率后重试。', True),
    'invalid_result': ('采集结果不是完整 TXT', '检查书源规则、章节权限和验证码页面；确认后重新采集。', False),
    'drive_unavailable': ('云盘保存未完成', '先重连并检查小说库是否已有该文件，再恢复任务，避免盲目重复保存。', True),
    'result_uncertain': ('云盘写入结果待核对', '先在云盘小说库核对文件；确认不存在后才重新下载。', False),
    'original_pending': ('原文保存等待核验', '云盘恢复后复用当前进程保留的 TXT；可点击“核验原文”。不会重新下载，未知写入查空时仍需人工处理。', False),
    'lease_lost': ('任务租约已失效', '检查云盘状态后点击“恢复任务”；旧检查点不会被静默覆盖。', True),
    'failed': ('下载失败', '查看此页的处理建议，修复配置后再重试。', True),
}

DISCOVERY_MAX_BATCH = 50
DISCOVERY_MAX_SOURCES = 20
DISCOVERY_MAX_RESPONSE = 512 * 1024
AUTO_RETRY_CODES = {'collector_unavailable', 'collector_busy', 'collector_timeout'}


def _catalog(code, status='failed'):
    return ERROR_CATALOG.get(code, ERROR_CATALOG.get(status, ERROR_CATALOG['failed']))


def _error_detail(row):
    row = dict(row)
    status = str(row.get('status') or 'failed')
    code = row.get('error_code') if row.get('error_code') in ERROR_CATALOG else status
    if code not in ERROR_CATALOG:
        code = 'failed'
    summary, hint, default_retryable = _catalog(code, status)
    return {
        'job_id': row.get('id'), 'status': status,
        'checkpoint': row.get('checkpoint') or 'queued',
        'error_code': code, 'summary': summary,
        'next_step': hint, 'retryable': default_retryable,
        'stage': row.get('error_stage') if row.get('error_stage') in
                 ('queue', 'collector', 'validation', 'upload', 'commit', 'recovery', 'scheduler') else '',
        'error_id': row.get('error_id') if re.fullmatch(r'[a-f0-9]{12}', row.get('error_id') or '') else '',
        'attempts': int(row.get('attempts') or 0),
        'resume_count': int(row.get('resume_count') or 0),
        'last_error_at': row.get('last_error_at') or '',
        'updated_at': row.get('updated_at') or '',
    }


def _error_values(code, stage):
    return code, stage, int(_catalog(code)[2]), '', db.now()


def fail(code, status=502):
    from .server import ApiError
    exc = ApiError(status, _catalog(code)[0] + '；' + _catalog(code)[1])
    exc.download_code = code
    raise exc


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
    try:
        p = urlsplit(url)
        valid = p.scheme in ('http', 'https') and p.hostname and not (p.username or p.password or p.query or p.fragment or p.path)
        valid = valid and p.port != 0
    except ValueError:
        valid = False
    if not valid or not (24 <= len(token) <= 4000 and token.isascii() and not any(c.isspace() for c in token)):
        fail('collector_config', 409)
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
            if len(raw) > limit:
                fail('result_too_large')
            expected = 'text/plain' if body is not None else 'application/json'
            if response.headers.get_content_type() != expected:
                fail('collector_protocol')
            return raw
    except urllib.error.HTTPError as exc:
        codes = {401: 'collector_auth', 403: 'collector_forbidden', 409: 'collector_busy',
                 429: 'collector_busy', 413: 'result_too_large', 422: 'invalid_result', 504: 'collector_timeout'}
        code = 'collector_redirect' if 300 <= exc.code < 400 else codes.get(exc.code, 'collector_failure')
        exc.close()
        fail(code)
    except TimeoutError:
        fail('collector_timeout')
    except (OSError, ValueError):
        fail('collector_unavailable')


def request_json(path, body):
    """Call a bounded JSON discovery endpoint without following redirects."""
    url, token = connection()
    req = urllib.request.Request(url + path, data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(req, timeout=30) as response:
            raw = response.read(DISCOVERY_MAX_RESPONSE + 1)
            if len(raw) > DISCOVERY_MAX_RESPONSE:
                fail('result_too_large')
            if response.headers.get_content_type() != 'application/json':
                fail('collector_protocol')
            return json.loads(raw.decode('utf-8'))
    except urllib.error.HTTPError as exc:
        code = 'collector_redirect' if 300 <= exc.code < 400 else ({401: 'collector_auth', 403: 'collector_forbidden',
                 404: 'collector_protocol', 409: 'collector_busy', 429: 'collector_busy', 422: 'invalid_result'}
                 .get(exc.code, 'collector_failure'))
        # Accept only application-owned codes, never upstream messages or URLs.
        try:
            detail = json.loads(exc.read(2048).decode('utf-8'))
            candidate = detail.get('code') if isinstance(detail, dict) else None
            if isinstance(candidate, str) and candidate.startswith('discovery_') and candidate in ERROR_CATALOG:
                code = candidate
        except (OSError, ValueError, UnicodeError):
            pass
        exc.close()
        fail(code)
    except TimeoutError:
        fail('collector_timeout')
    except (OSError, ValueError, UnicodeError):
        fail('collector_protocol')


def status():
    configured = bool(os.environ.get('NOVEL_COLLECTOR_URL') and os.environ.get('NOVEL_COLLECTOR_TOKEN'))
    return dict(configured=configured, enabled=enabled(), interval_seconds=interval_seconds(),
                backend=config.STORAGE_BACKEND, max_batch=MAX_BATCH,
                max_pending=MAX_PENDING, max_bytes=cloud_books.MAX_BYTES, schedule=schedule_status(),
                operations=operations_status(), discovery=discovery_status())


def discovery_status():
    """Return configured discovery adapters, never their credentials or URLs."""
    try:
        with db.read() as c:
            rows = c.execute("SELECT * FROM download_sources WHERE archived_at='' ORDER BY id LIMIT ?",
                             (DISCOVERY_MAX_SOURCES,)).fetchall()
            rows += c.execute("SELECT * FROM download_sources WHERE archived_at!='' ORDER BY archived_at DESC,id LIMIT 100").fetchall()
            counts = c.execute('SELECT source_id,status,count(*) FROM download_jobs GROUP BY source_id,status').fetchall()
    except (cloud.Unavailable, drive.DriveError):
        return dict(state='storage_unavailable', sources=[])
    sources = []
    for row in rows:
        item = dict(row)
        cfg = json.loads(item.pop('config') or '{}')
        item['category'] = cfg.get('category', '')
        item['update_existing'] = bool(cfg.get('update_existing', True))
        item['auto_retry_limit'] = int(cfg.get('auto_retry_limit', 0))
        item['enabled'] = bool(item['enabled'])
        item['configured'] = bool(row['rights_scope'])
        item['download_ready'] = row['adapter'] != 'fanqie-public-rank-v1'
        item['job_counts'] = {state: count for sid, state, count in counts if sid == row['id']}
        code = item['last_error_code']
        item['last_error_summary'] = _catalog(code)[0] if code else ''
        item['last_error_hint'] = _catalog(code)[1] if code else ''
        sources.append(item)
    return dict(state='ready' if any(not s['archived_at'] for s in sources) else 'unconfigured', sources=sources)


def _normalize_sources(sources):
    require(isinstance(sources, list) and len(sources) <= DISCOVERY_MAX_SOURCES, '来源数量超过上限')
    normalized, seen = [], set()
    for item in sources:
        require(isinstance(item, dict) and set(item) <= {'id', 'name', 'adapter', 'enabled', 'rights_scope',
                    'category', 'interval_seconds', 'max_batch', 'update_existing', 'auto_retry_limit'}, '来源字段不正确')
        sid = str(item.get('id') or '').strip()
        require(re.fullmatch(r'[a-zA-Z0-9_-]{1,48}', sid) and sid not in seen, '来源编号无效或重复')
        seen.add(sid)
        adapter = item.get('adapter', 'collector-discover-v1')
        require(adapter in ('collector-discover-v1', 'fanqie-public-rank-v1'), '来源适配器不受支持')
        name = str(item.get('name') or sid).strip()
        category = str(item.get('category') or '').strip()
        scope = str(item.get('rights_scope') or '').strip()
        require(1 <= len(name) <= 80 and len(category) <= 80, '来源名称或榜单分类过长')
        require(len(scope) <= 500 and not any(ord(ch) < 32 for ch in name + category + scope), '来源文本过长或包含控制字符')
        require(not item.get('enabled') or scope, '启用热门来源前必须填写授权范围')
        interval = item.get('interval_seconds', 3600)
        limit = item.get('max_batch', DISCOVERY_MAX_BATCH)
        require(type(item.get('enabled', False)) is bool and type(interval) is int and 300 <= interval <= 86400,
                '来源间隔应为 300–86400 秒')
        require(type(limit) is int and 1 <= limit <= DISCOVERY_MAX_BATCH, '来源每次最多发现 1–50 本')
        if adapter == 'fanqie-public-rank-v1':
            require(re.fullmatch(r'[01]_[12]_[1-9][0-9]{0,5}', category) and limit <= 10,
                    '番茄公开榜单类别格式如 0_2_1139，每次最多 10 本；当前仅发现，不下载')
        update_existing = item.get('update_existing', True)
        require(type(update_existing) is bool, '更新章节开关必须是布尔值')
        retry_limit = item.get('auto_retry_limit', 0)
        require(type(retry_limit) is int and 0 <= retry_limit <= 3, '自动重试上限应为 0–3')
        require(adapter != 'fanqie-public-rank-v1' or retry_limit == 0, '番茄仅发现来源不支持正文重试')
        normalized.append(dict(id=sid, name=name, adapter=adapter, enabled=item.get('enabled', False),
                               rights_scope=scope, category=category, interval_seconds=interval, max_batch=limit,
                               update_existing=update_existing, auto_retry_limit=retry_limit))
    return normalized


def _source_config(row):
    cfg = json.loads(row['config'])
    return dict(id=row['id'], name=row['name'], adapter=row['adapter'], enabled=bool(row['enabled']),
                rights_scope=row['rights_scope'], category=cfg.get('category', ''),
                interval_seconds=row['interval_seconds'], max_batch=row['max_batch'],
                update_existing=cfg.get('update_existing', True), auto_retry_limit=cfg.get('auto_retry_limit', 0))


def _put_source(c, item):
    cfg = json.dumps({key: item[key] for key in ('category', 'update_existing', 'auto_retry_limit')}, ensure_ascii=False)
    c.execute('INSERT INTO download_sources(id,name,adapter,enabled,config,rights_scope,max_batch,interval_seconds,next_run_at,created_at,updated_at) '
              'VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,adapter=excluded.adapter,'
              'enabled=excluded.enabled,config=excluded.config,rights_scope=excluded.rights_scope,max_batch=excluded.max_batch,'
              'interval_seconds=excluded.interval_seconds,revision=revision+1,updated_at=excluded.updated_at',
              (item['id'], item['name'], item['adapter'], int(item['enabled']), cfg, item['rights_scope'],
               item['max_batch'], item['interval_seconds'], time.time(), db.now(), db.now()))
    # Editing a source invalidates any pending automatic retries for its old config.
    c.execute('UPDATE download_jobs SET retry_at=0 WHERE source_id=?', (item['id'],))


def _archive_source(c, sid):
    c.execute("UPDATE download_sources SET enabled=0,archived_at=?,revision=revision+1,updated_at=? WHERE id=? AND archived_at=''",
              (db.now(), db.now(), sid))
    c.execute("UPDATE download_jobs SET status='cancelled',checkpoint='cancelled',retry_at=0,"
              "message='来源已归档，停止后续采集',error_code='cancelled',error_stage='queue',updated_at=? "
              "WHERE source_id=? AND status IN ('queued','running','interrupted')", (db.now(), sid))
    c.execute('UPDATE download_jobs SET retry_at=0 WHERE source_id=?', (sid,))


def configure_discovery(body):
    """Legacy bulk replacement: retain omitted source identities and task history."""
    require(isinstance(body, dict) and set(body) == {'sources'}, '热门来源配置字段不正确')
    normalized = _normalize_sources(body['sources'])
    with db.write(), db.connect() as c:
        active = {x['id'] for x in normalized}
        for row in c.execute("SELECT id FROM download_sources WHERE archived_at='' ").fetchall():
            if row['id'] not in active:
                _archive_source(c, row['id'])
        for item in normalized:
            old = c.execute('SELECT archived_at FROM download_sources WHERE id=?', (item['id'],)).fetchone()
            require(not old or not old['archived_at'], '已归档编号不可重用，请复制为新来源', 409)
            _put_source(c, item)
    _wake.set()
    logs.event('download.discovery.configure')
    from . import download_storage
    download_storage.discard_revoked()
    return discovery_status()


def source_action(method, sid, operation, body):
    require(isinstance(body, dict), '来源请求必须是对象')
    with db.write(), db.connect() as c:
        old = c.execute('SELECT * FROM download_sources WHERE id=?', (sid,)).fetchone() if sid else None
        if sid:
            require(old, '来源不存在', 404)
            if not (operation == 'archive' and old['archived_at']):
                require(type(body.get('revision')) is int and body['revision'] == old['revision'], '来源已被修改，请刷新后重试', 409)
                require(not old['archived_at'] or operation == 'copy', '来源已归档，请复制为新来源', 409)
        if operation == 'archive':
            require(set(body) == {'revision'}, '归档字段不正确')
            _archive_source(c, sid)
        else:
            if operation == 'copy':
                require(set(body) == {'id', 'name', 'revision'}, '复制字段不正确')
                item = _normalize_sources([{**_source_config(old), 'id': body['id'], 'name': body['name'], 'enabled': False}])[0]
            else:
                data = {key: value for key, value in body.items() if key != 'revision'}
                require(not sid or data.get('id', sid) == sid, '不能更改来源编号')
                item = _normalize_sources([{**data, **({'id': sid} if sid else {})}])[0]
            existing = c.execute('SELECT * FROM download_sources WHERE id=?', (item['id'],)).fetchone()
            creating = not sid or operation == 'copy'
            if creating and existing:
                require(not existing['archived_at'] and _source_config(existing) == item, '来源编号已存在，请使用新编号', 409)
            else:
                if creating:
                    require(c.execute("SELECT count(*) FROM download_sources WHERE archived_at='' ").fetchone()[0] < DISCOVERY_MAX_SOURCES,
                            '活动来源最多 20 个，请先归档', 409)
                _put_source(c, item)
    _wake.set()
    logs.event('download.source.' + (operation or ('create' if method == 'POST' else 'edit')))
    from . import download_storage
    download_storage.discard_revoked()
    return discovery_status()


def _discover_source(row):
    cfg = json.loads(row['config'] or '{}')
    path = '/discover/fanqie' if row['adapter'] == 'fanqie-public-rank-v1' else '/discover'
    result = request_json(path, {'category': cfg.get('category', ''), 'limit': int(row['max_batch'])})
    require(isinstance(result, dict) and isinstance(result.get('items'), list), '热门来源返回格式不兼容', 502)
    items = result['items'][:int(row['max_batch'])]
    books = []
    for item in items:
        require(isinstance(item, dict), '热门来源条目格式不兼容', 502)
        url = normalize_url(item.get('url'))
        title = str(item.get('title') or urlsplit(url).hostname).strip()[:160]
        source_item_id = str(item.get('item_id') or item.get('id') or '').strip()[:120]
        books.append((url, title, source_item_id))
    return books


def discover_due():
    try:
        return _discover_guarded() or dict(state='paused', discovered=0, queued=0)
    except (cloud.Unavailable, drive.DriveError):
        return dict(state='storage_unavailable', discovered=0, queued=0)


@periodic
def _discover_guarded():
    if config.STORAGE_BACKEND != 'drive':
        return dict(state='disabled', discovered=0, queued=0)
    if not _discovery_lock.acquire(blocking=False):
        return dict(state='busy', discovered=0, queued=0)
    task = False
    try:
        cloud.store.begin_task()
        task = True
        if not enabled():
            return dict(state='disabled', discovered=0, queued=0)
        state = schedule_status()
        if not state['available'] or not state['enabled'] or state['paused']:
            return dict(state='paused', discovered=0, queued=0)
        return _discover_due()
    finally:
        if task:
            cloud.store.end_task()
        _discovery_lock.release()


def _discover_due():
    """Discover a bounded, authorized source once; no source means no-op."""
    if config.STORAGE_BACKEND != 'drive' or not enabled():
        return dict(state='disabled', discovered=0, queued=0)
    with db.read() as c:
        row = c.execute("SELECT * FROM download_sources WHERE enabled=1 AND archived_at='' AND rights_scope!='' AND next_run_at<=? "
                        'ORDER BY next_run_at,id LIMIT 1', (time.time(),)).fetchone()
    if not row:
        return dict(state='unconfigured', discovered=0, queued=0)
    sid = row['id']
    try:
        books = _discover_source(row)
        queued = []
        with db.write(), db.connect() as c:
            current = c.execute('SELECT * FROM download_sources WHERE id=?', (sid,)).fetchone()
            scheduler = c.execute('SELECT enabled,paused FROM download_scheduler WHERE id=1').fetchone()
            if (runtime.paused() or not current or not current['enabled'] or db.get_meta(c, 'download_enabled') == '0' or
                    not scheduler['enabled'] or scheduler['paused'] or
                    current['archived_at'] or current['revision'] != row['revision']):
                return dict(state='paused', discovered=0, queued=0)
            if row['adapter'] == 'fanqie-public-rank-v1':
                # Metadata discovery is verified separately from TXT delivery.
                # No verified Fanqie download backend ships in this collector.
                _discovery_success(c, row, len(books), 0)
                return dict(state='discovery_only', source_id=sid, discovered=len(books), queued=0,
                            download_ready=False, items=[dict(url=u, title=t, item_id=i) for u, t, i in books])
            pending = int(c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0])
            room = max(0, MAX_PENDING - pending)
            cfg = json.loads(row['config'] or '{}')
            for url, title, item_id in books:
                old = c.execute('SELECT id FROM download_jobs WHERE url=?', (url,)).fetchone()
                if len(queued) >= room:
                    continue
                if old:
                    old_state = c.execute('SELECT status FROM download_jobs WHERE id=?', (old['id'],)).fetchone()[0]
                    # Failed/cancelled/interrupted (including uncertain Drive
                    # writes) require explicit recovery, never a timer replay.
                    if not bool(cfg.get('update_existing', True)) or old_state != 'saved':
                        continue
                    now = db.now()
                    c.execute("UPDATE download_jobs SET status='queued',checkpoint='queued',message='来源发现更新，等待重新采集',"
                              "rights_confirmed=1,rights_confirmed_at=?,source_id=?,source_item_id=?,source_name=?,source_revision=?,"
                              "auto_retry_count=0,retry_at=0,updated_at=? "
                              "WHERE id=? AND status='saved'", (now, row['id'], item_id, row['name'], row['revision'], now, old['id']))
                    if c.execute('SELECT changes()').fetchone()[0] == 1:
                        queued.append(old['id'])
                    continue
                job_id = uuid.uuid4().hex
                now = db.now()
                c.execute("INSERT INTO download_jobs(id,url,title,status,rights_confirmed,rights_confirmed_at,source_id,source_item_id,source_name,source_revision,created_at,updated_at) VALUES(?,?,?,'queued',1,?,?,?,?,?,?,?)",
                          (job_id, url, title, now, row['id'], item_id, row['name'], row['revision'], now, now))
                queued.append(job_id)
            _discovery_success(c, row, len(books), len(queued))
        for job_id in queued:
            _record(job_id, 'discovered', '已由授权热门来源发现并排队')
        logs.event('download.discovery.success', category='download')
        return dict(state='ready', source_id=sid, discovered=len(books), queued=len(queued))
    except Exception as exc:
        code = _failure_info(exc, 'discovery')[0]
        with db.write(), db.connect() as c:
            c.execute('UPDATE download_sources SET last_run_at=?,next_run_at=?,last_error_code=?,last_error_at=?,updated_at=? WHERE id=? AND revision=?',
                      (time.time(), time.time() + int(row['interval_seconds']), code, time.time(), db.now(), sid, row['revision']))
        _scheduler_failure(code)
        return dict(state='error', source_id=sid, discovered=0, queued=0, error_code=code)


def _discovery_success(c, row, discovered, queued):
    now = time.time()
    c.execute("UPDATE download_sources SET last_run_at=?,next_run_at=?,last_success_at=?,last_discovered=?,"
              "last_queued=?,last_skipped=?,last_error_code='',last_error_at=0,updated_at=? WHERE id=?",
              (now, now + row['interval_seconds'], now, discovered, queued, discovered - queued, db.now(), row['id']))


def schedule_status():
    """Return confirmed scheduler state; unavailable storage never looks enabled."""
    fallback = dict(available=False, enabled=False, paused=True, interval_seconds=0,
                    last_run_at=0, next_run_at=0, next_request_at=0, revision=0,
                    failure_streak=0, failure_total=0, last_failure_at=0,
                    last_failure_code='', last_success_at=0, alert_threshold=ALERT_THRESHOLD,
                    alert_active=False, alert_acknowledged_at=0)
    try:
        with db.read() as c:
            row = c.execute('SELECT * FROM download_scheduler WHERE id=1').fetchone()
        if not row:
            return fallback
        out = {key: row[key] for key in fallback if key != 'available'}
        out.update(available=True, enabled=bool(row['enabled']), paused=bool(row['paused']),
                   alert_active=bool(row['alert_active']))
        return out
    except (cloud.Unavailable, drive.DriveError):
        return fallback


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
        with db.read() as c:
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


def _failure_info(exc, stage):
    """Only typed, application-owned categories may be persisted."""
    code = getattr(exc, 'download_code', '')
    if code not in ERROR_CATALOG:
        code = ('drive_unavailable' if isinstance(exc, (cloud.Unavailable, drive.DriveError)) else
                'result_uncertain' if stage in ('upload', 'commit') else 'collector_failure')
    values = list(_error_values(code, stage))
    values[3] = uuid.uuid4().hex[:12]
    return tuple(values)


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
        with db.read() as c:
            value = db.get_meta(c, 'download_enabled')
            return default if value is None else value == '1'
    except (cloud.Unavailable, drive.DriveError):
        return False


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
    try:
        r = json.loads(request('/health'))
    except (ValueError, UnicodeError):
        fail('collector_protocol')
    if not (isinstance(r, dict) and r.get('engine') == 'so-novel' and r.get('protocol') == 1):
        fail('collector_protocol')
    out = {k: r.get(k) for k in ('engine', 'protocol', 'revision', 'allowed_hosts', 'ready')}
    info = r.get('discovery')
    state = info.get('state') if isinstance(info, dict) else None
    out['discovery'] = dict(state=state if state in ('configured', 'unconfigured', 'invalid', 'proxy_unavailable') else 'unsupported',
                            configured=isinstance(info, dict) and info.get('configured') is True,
                            ready=isinstance(info, dict) and info.get('ready') is True,
                            upstream_verified=False)
    native = r.get('fanqie_ranking')
    out['fanqie_ranking'] = dict(configured=isinstance(native, dict) and native.get('configured') is True,
                                download_ready=False, upstream_verified=False)
    return out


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
    from . import download_storage
    with db.read() as c:
        items = [dict(r) for r in c.execute('SELECT id,url,title,status,message,file_id,file_name,sha256,bytes,chapters,attempts,rights_confirmed,rights_confirmed_at,checkpoint,resume_count,source_id,source_item_id,source_name,error_code,error_stage,error_retryable,last_error_at,created_at,updated_at,auto_retry_count,retry_at,last_success_at FROM download_jobs ORDER BY created_at DESC,rowid DESC LIMIT 100')]
        counts = dict(c.execute('SELECT status,count(*) FROM download_jobs GROUP BY status'))
        download_storage.annotate(c, items)
    return dict(items=items, counts=counts)


def action(sid, action):
    from . import download_storage
    with db.write(), db.connect() as c:
        row = c.execute('SELECT * FROM download_jobs WHERE id=?', (sid,)).fetchone()
        require(row, '下载任务不存在', 404)
        if action == 'reconcile':
            try:
                download_storage.request_check(c, row)
            except download_storage.Blocked as exc:
                require(False, str(exc), 409)
            _wake.set()
            return dict(ok=True)
        if action in ('retry', 'resume'):
            require(not download_storage.pending(c, row), '原文保存结果待核验；请使用“核验原文”，不能重新下载', 409)
            body = download_storage._local()['body']
            require(not body or body['env']['job_id'] != sid, '已有下载正文等待保存；请使用“核验原文”', 409)
            require(enabled(), '下载功能已停用，请联系管理员重新启用', 409)
            source = c.execute('SELECT archived_at FROM download_sources WHERE id=?', (row['source_id'],)).fetchone()
            require(not source or not source['archived_at'], '来源已归档，不能恢复其下载任务', 409)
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
            require(row['status'] in ('queued', 'running', 'interrupted') or row['retry_at'] > 0 or
                    download_storage.pending(c, row), '此任务不需要取消', 409)
            state, message = 'cancelled', '已取消'
            checkpoint = 'cancelled'
        else:
            require(False, '没有这个操作', 404)
        c.execute("UPDATE download_jobs SET status=?,message=?,checkpoint=?,lease_token='',lease_until=0,retry_at=0,auto_retry_count=0,"
                  "error_code=?,error_stage=?,error_retryable=?,error_id=?,last_error_at=?,resume_count=resume_count+?,"
                  'updated_at=? WHERE id=?',
                  (state, message, checkpoint, 'cancelled' if action == 'cancel' else '',
                   'queue' if action == 'cancel' else '', 1 if action == 'cancel' else 0,
                   '',
                   db.now() if action == 'cancel' else '', int(action in ('retry', 'resume')), db.now(), sid))
    _wake.set()
    _record(sid, action, message)
    download_storage.discard_revoked()
    return dict(ok=True)


def job_log(sid):
    with db.read() as c:
        require(c.execute('SELECT 1 FROM download_jobs WHERE id=?', (sid,)).fetchone(), '下载任务不存在', 404)
        rows = c.execute('SELECT event,message,created_at FROM download_events WHERE job_id=? ORDER BY id DESC LIMIT 100',
                         (sid,)).fetchall()
    return {'job_id': sid, 'events': [dict(row) for row in reversed(rows)]}


def job_error(sid):
    """Return a safe, actionable error summary for one administrator task."""
    with db.read() as c:
        row = c.execute('SELECT id,status,message,checkpoint,attempts,resume_count,error_code,error_stage,'
                        'error_retryable,error_id,last_error_at,updated_at FROM download_jobs WHERE id=?',
                        (sid,)).fetchone()
    require(row, '下载任务不存在', 404)
    return _error_detail(row)


def recover():
    with db.write(), db.connect() as c:
        rows = c.execute("SELECT id FROM download_jobs WHERE status='running'").fetchall()
        # Keep the last durable checkpoint (collecting/validated) so a resume
        # can explain where the interrupted attempt stopped; the lease itself
        # is always cleared before an administrator may resume it.
        code, stage, retryable, hint, error_at = _error_values('interrupted', 'recovery')
        c.execute("UPDATE download_jobs SET status='interrupted',lease_token='',lease_until=0,"
                  "error_code=?,error_stage=?,error_retryable=?,error_id=?,last_error_at=?,"
                  "message='服务重启或重新连接，请检查小说库后恢复',updated_at=? WHERE status='running'",
                  (code, stage, retryable, hint, error_at, db.now()))
        c.execute("UPDATE download_jobs SET error_code='original_pending',error_retryable=0,"
                  "message='原文保存等待核验；恢复后不会重新下载' WHERE status='interrupted' AND EXISTS "
                  "(SELECT 1 FROM download_originals WHERE job_id=download_jobs.id AND token=download_jobs.body_attempt AND state!='done')")
    for row in rows:
        _record(row['id'], 'interrupted', '服务重启或重新连接，等待管理员恢复')
    return {'interrupted': len(rows)}


def recover_all(body):
    """One explicit, idempotent batch; never replay an uncertain Drive save."""
    from . import download_storage
    require(isinstance(body, dict) and set(body) == {'request_id'}, '恢复请求需包含 request_id')
    request_id = body['request_id']
    require(isinstance(request_id, str) and re.fullmatch(r'[a-zA-Z0-9_-]{16,64}', request_id), '恢复请求编号无效')
    _reap_expired_leases(time.time())
    queued = []
    with db.write(), db.connect() as c:
        old = c.execute('SELECT result FROM download_recoveries WHERE request_id=?', (request_id,)).fetchone()
        if old:
            return json.loads(old[0])
        require(enabled(), '下载功能已停用，请先启用下载队列', 409)
        connection()
        pending = int(c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0])
        capacity = max(0, MAX_PENDING - pending)
        # Only pre-upload checkpoints with recorded authorization are eligible.
        # Validated/unknown checkpoints may already have produced a remote file.
        eligible = ("status='interrupted' AND checkpoint='collecting' AND rights_confirmed=1 AND NOT EXISTS "
                    "(SELECT 1 FROM download_sources WHERE id=download_jobs.source_id AND archived_at!='') AND NOT EXISTS "
                    "(SELECT 1 FROM download_originals WHERE job_id=download_jobs.id AND token=download_jobs.body_attempt AND state!='done')")
        rows = c.execute('SELECT id FROM download_jobs WHERE ' + eligible + ' ORDER BY updated_at,rowid LIMIT ?',
                         (capacity,)).fetchall()
        for row in rows:
            retained = download_storage._local()['body']
            if retained and retained['env']['job_id'] == row['id']:
                continue
            c.execute("UPDATE download_jobs SET status='queued',lease_token='',lease_until=0,"
                      "error_code='',error_stage='',error_retryable=0,error_id='',last_error_at='',"
                      "message='已由管理员恢复排队',resume_count=resume_count+1,updated_at=? WHERE id=? AND status='interrupted'",
                      (db.now(), row['id']))
            queued.append(row['id'])
        counts = dict(c.execute('SELECT status,count(*) FROM download_jobs GROUP BY status'))
        result = dict(ok=True, recovered=len(queued), remaining_interrupted=counts.get('interrupted', 0),
                      failed_left=counts.get('failed', 0),
                      message='仅恢复已确认授权且尚未上传的中断任务；其他任务需核对后单独处理。')
        c.execute('INSERT INTO download_recoveries(request_id,result,created_at) VALUES(?,?,?)',
                  (request_id, json.dumps(result, ensure_ascii=False), db.now()))
    for sid in queued:
        _record(sid, 'recover_all', '管理员一键恢复并重新排队')
    if queued:
        _wake.set()
    return result


def _schedule_due(c, now):
    if runtime.paused() or db.get_meta(c, 'download_enabled') == '0':
        return False
    row = c.execute('SELECT * FROM download_scheduler WHERE id=1').fetchone()
    if not row or not row['enabled'] or row['paused']:
        return False
    if row['next_request_at'] > now or (row['interval_seconds'] and row['next_run_at'] > now):
        return False
    return True


def _reap_expired_leases(now):
    """Fail closed on a dead worker lease before another worker claims work."""
    try:
        with db.write(), db.connect() as c:
            rows = c.execute("SELECT id FROM download_jobs WHERE status='running' AND lease_until>0 AND lease_until<=?",
                             (now,)).fetchall()
            code, stage, retryable, hint, error_at = _error_values('lease_expired', 'scheduler')
            c.execute("UPDATE download_jobs SET status='interrupted',message='下载租约已过期，请由管理员恢复',"
                      "checkpoint=CASE WHEN checkpoint IN ('collecting','validated') THEN checkpoint ELSE 'interrupted' END,"
                      "lease_token='',lease_until=0,error_code=?,error_stage=?,error_retryable=?,error_id=?,last_error_at=?,updated_at=? "
                      "WHERE status='running' AND lease_until>0 AND lease_until<=?",
                      (code, stage, retryable, hint, error_at, db.now(), now))
    except Exception:
        return
    for row in rows:
        _record(row['id'], 'lease_expired', '下载租约已过期，等待管理员恢复')
        _scheduler_failure('lease_expired')


@periodic
def _queue_safe_retry(c, now):
    pending = c.execute("SELECT count(*) FROM download_jobs WHERE status IN ('queued','running')").fetchone()[0]
    if pending >= MAX_PENDING:
        return
    rows = c.execute("SELECT * FROM download_jobs WHERE status='failed' AND retry_at>0 AND retry_at<=? ORDER BY retry_at LIMIT 100",
                     (now,)).fetchall()
    for row in rows:
        source = c.execute('SELECT * FROM download_sources WHERE id=?', (row['source_id'],)).fetchone()
        valid = (source and not source['archived_at'] and source['enabled'] and source['rights_scope'] and
                 source['revision'] == row['source_revision'] and row['rights_confirmed'] and
                 row['error_stage'] == 'collector' and row['checkpoint'] == 'collecting' and row['error_code'] in AUTO_RETRY_CODES)
        if not valid:
            c.execute('UPDATE download_jobs SET retry_at=0 WHERE id=?', (row['id'],))
            continue
        c.execute("UPDATE download_jobs SET status='queued',retry_at=0,message='暂时采集错误，按配置自动重试',updated_at=? WHERE id=?",
                  (db.now(), row['id']))
        return  # One bounded transition; ordinary queue ordering remains unchanged.


def _retry_time(c, row, code, stage):
    if stage != 'collector' or code not in AUTO_RETRY_CODES or not row['rights_confirmed']:
        return 0
    source = c.execute('SELECT * FROM download_sources WHERE id=?', (row['source_id'],)).fetchone()
    if (not source or source['archived_at'] or not source['enabled'] or
            source['revision'] != row['source_revision'] or not source['rights_scope']):
        return 0
    limit = json.loads(source['config']).get('auto_retry_limit', 0)
    if row['auto_retry_count'] >= limit:
        return 0
    return time.time() + 60 * 2 ** row['auto_retry_count']


def tick():
    from . import download_storage
    if config.STORAGE_BACKEND != 'drive' or not enabled() or not _tick_lock.acquire(blocking=False):
        return False
    task = False
    sid = None
    lease = None
    stage = 'collector'
    try:
        cloud.store.begin_task()
        task = True
        recovered = download_storage.resume()
        if recovered is not None:
            return recovered
        _reap_expired_leases(time.time())
        with db.write(), db.connect() as c:
            now = time.time()
            if not _schedule_due(c, now):
                return False
            _queue_safe_retry(c, now)
            row = c.execute("SELECT * FROM download_jobs WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
            if not row:
                interval = int(c.execute('SELECT interval_seconds FROM download_scheduler WHERE id=1').fetchone()['interval_seconds'] or 0)
                c.execute('UPDATE download_scheduler SET next_run_at=?,updated_at=? WHERE id=1',
                          (now + interval if interval else 0, db.now()))
                return False
            row = dict(row)
            sid = row['id']
            lease = uuid.uuid4().hex
            c.execute("UPDATE download_jobs SET status='running',checkpoint='collecting',lease_token=?,body_attempt=?,lease_until=?,attempts=attempts+1,message='正在采集，单本最多等待 10 分钟',updated_at=? WHERE id=? AND status='queued'",
                      (lease, lease, now + 720, db.now(), sid))
            if c.execute('SELECT changes()').fetchone()[0] != 1:
                return False
            sched = c.execute('SELECT interval_seconds FROM download_scheduler WHERE id=1').fetchone()
            interval = int(sched['interval_seconds'] if sched else 0)
            c.execute('UPDATE download_scheduler SET last_run_at=?,next_run_at=?,next_request_at=?,updated_at=? WHERE id=1',
                      (now, now + interval if interval else 0, now + interval_seconds(), db.now()))
        logs.event('download.start', job_id=sid)
        _record(sid, 'running', '采集任务开始')
        raw = request('/download', dict(url=row['url']))
        stage = 'validation'
        if len(raw) > cloud_books.MAX_BYTES:
            fail('result_too_large')
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeError:
            fail('invalid_result')
        if not (text.strip() and '\x00' not in text and not text.lstrip().lower().startswith(('<!doctype', '<html'))):
            fail('invalid_result')
        chapters = len(novel.chapters(text))
        digest = hashlib.sha256(raw).hexdigest()
        # Prefer upstream book metadata; don't append job IDs to book identities.
        found = re.search(r'^书名[：:]\s*([^\r\n]{1,160})', text[:1000], re.M)
        title = found.group(1).strip() if found else row['title']
        name = title.replace('/', '_').replace('\\', '_') + '.txt'
        uploader = cloud_books.actor(source='discovery' if row.get('source_id') else 'download')
        uploader.update(source_id=row.get('source_id', ''), source_item_id=row.get('source_item_id', ''),
                        source_name=row.get('source_name', ''))
        stage = 'upload'
        return download_storage.stage(row, lease, raw, digest, chapters, title, name, uploader)
    except (cloud.Unavailable, drive.DriveError) as exc:
        # An uncertain Drive commit closes the store. Reconnect runs recover().
        if sid and cloud.store.ready():
            try:
                with db.connect() as c:
                    code, stage, retryable, error_id, error_at = _failure_info(exc, 'upload')
                    c.execute("UPDATE download_jobs SET status='failed',checkpoint='failed',lease_token='',lease_until=0,"
                              "error_code=?,error_stage=?,error_retryable=?,error_id=?,last_error_at=?,"
                              "message='云盘保存未完成，请检查小说库后重试',updated_at=? WHERE id=? AND status='running' AND lease_token=?",
                              (code, stage, retryable, error_id, error_at, db.now(), sid, lease))
            except (cloud.Unavailable, drive.DriveError):
                pass
        logs.event('download.save_failed', error=exc, job_id=sid)
        _record(sid, 'save_failed', '云盘保存未确认，请检查后重试')
        _scheduler_failure(_failure_info(exc, 'upload')[0])
        return False
    except Exception as exc:
        if sid:
            code, stage, retryable, error_id, error_at = _failure_info(exc, stage)
            message = _catalog(code)[0] + '；' + _catalog(code)[1]
            try:
                with db.connect() as c:
                    retry_at = _retry_time(c, row, code, stage)
                    checkpoint = 'collecting' if stage == 'collector' else ('validated' if stage in ('upload', 'commit') else 'failed')
                    c.execute("UPDATE download_jobs SET status='failed',checkpoint=?,lease_token='',lease_until=0,"
                              "retry_at=?,auto_retry_count=auto_retry_count+?,"
                              "error_code=?,error_stage=?,error_retryable=?,error_id=?,last_error_at=?,message=?,updated_at=? "
                              "WHERE id=? AND status='running' AND lease_token=?",
                              (checkpoint, retry_at, int(retry_at > 0), code, stage, retryable, error_id, error_at, message, db.now(), sid, lease))
            except (cloud.Unavailable, drive.DriveError):
                pass
            logs.event('download.failed', error=exc, job_id=sid)
            _record(sid, 'failed', '采集失败，可修复后重试')
            _scheduler_failure(code)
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
                discover_due()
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
    if path == base + '/discovery' and method == 'GET':
        return discovery_status()
    if path == base + '/discovery' and method == 'PUT':
        return configure_discovery(handler.body())
    source_base = base + '/discovery/sources'
    if path == source_base and method == 'POST':
        return source_action(method, '', '', handler.body())
    if path.startswith(source_base + '/'):
        parts = path[len(source_base) + 1:].split('/')
        if len(parts) == 1 and method == 'PUT':
            return source_action(method, parts[0], '', handler.body())
        if len(parts) == 2 and parts[1] in ('copy', 'archive') and method == 'POST':
            return source_action(method, parts[0], parts[1], handler.body())
        require(False, '没有这个来源接口', 404)
    if path == base + '/discovery/run' and method == 'POST':
        return discover_due()
    if path == base + '/recover' and method == 'POST':
        return recover_all(handler.body())
    if path == base and method == 'POST':
        return submit(handler.body())
    parts = path[len(base):].strip('/').split('/')
    if method == 'GET' and len(parts) == 2 and parts[1] == 'log':
        return job_log(parts[0])
    if method == 'GET' and len(parts) == 2 and parts[1] == 'error':
        return job_error(parts[0])
    if method == 'POST' and len(parts) == 2:
        return action(*parts)
    require(False, '没有这个下载接口', 404)
