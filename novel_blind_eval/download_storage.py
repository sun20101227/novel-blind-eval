"""Bounded TXT retention and original-file reconciliation, never a reconnect loop.

Only the download worker calls stage/resume, under its single-flight lock and a
Store task permit. The one raw body is memory-only; audit envelopes live in Drive.
"""
import json
import threading
from pathlib import Path

from . import cloud, cloud_books, db, drive, logs, runtime

MAX_AUTO_CHECKS = 3


class Blocked(Exception):
    def __init__(self, message, *, discard=False):
        super().__init__(message)
        self.discard = discard


def _local():
    store = cloud.store
    # A status request may initialize this alongside the worker. setdefault
    # cannot replace a state which already holds the worker's only raw body.
    return vars(store).setdefault('_download_original', dict(body=None, probe=None, lock=threading.Lock()))


def _drop(body):
    local = _local()
    with local['lock']:
        if local['body'] is body:
            local['body'] = None


def pending(c, job):
    return c.execute("SELECT * FROM download_originals WHERE job_id=? AND token=? AND state!='done'",
                     (job['id'], job['body_attempt'])).fetchone()


def _identity(env):
    client = cloud.store.client
    return bool(client and client.folder == env['folder'] and client.file_id == env['database_id'])


def _allowed(c, env):
    job = c.execute('SELECT * FROM download_jobs WHERE id=?', (env['job_id'],)).fetchone()
    if (not _identity(env) or not job or job['body_attempt'] != env['token'] or
            job['attempts'] != env['attempt'] or job['status'] not in ('running', 'interrupted', 'failed') or
            not job['rights_confirmed'] or job['rights_confirmed_at'] != env['rights_at']):
        raise Blocked('任务或云盘身份已变化，停止原文续存，请人工核对', discard=True)
    sched = c.execute('SELECT enabled,paused FROM download_scheduler WHERE id=1').fetchone()
    if runtime.paused() or db.get_meta(c, 'download_enabled') == '0' or not sched['enabled'] or sched['paused']:
        raise Blocked('下载已暂停；恢复启用后可核验原文')
    uploader = json.loads(env['uploader'])
    if (job['source_id'] != uploader.get('source_id', '') or
            job['source_item_id'] != uploader.get('source_item_id', '') or
            job['source_revision'] != env['source_revision']):
        raise Blocked('来源身份已变化，停止原文续存，请人工核对', discard=True)
    if job['source_id']:
        src = c.execute('SELECT * FROM download_sources WHERE id=?', (job['source_id'],)).fetchone()
        if not src or src['archived_at'] or not src['enabled'] or not src['rights_scope'] or src['revision'] != env['source_revision']:
            raise Blocked('来源已停用、归档或修改，停止原文续存，请人工核对', discard=True)
    return job


def _authorize(env):
    cloud.store.require()
    with db.read() as c:
        _allowed(c, env)


def stage(row, lease, raw, digest, chapters, title, name, uploader):
    if not 0 < len(raw) <= cloud_books.MAX_BYTES:
        raise ValueError('下载缓存超过大小限制')
    local = _local()
    client = cloud.store.client
    env = dict(job_id=row['id'], token=lease, attempt=row['attempts'] + 1,
               folder=client.folder, database_id=client.file_id, sha256=digest, bytes=len(raw),
               chapters=chapters, title=title, name=Path(name.replace('\\', '/')).name[:200],
               uploader=json.dumps(uploader, ensure_ascii=False, sort_keys=True),
               source_revision=row['source_revision'], rights_at=row['rights_confirmed_at'],
               state='prepared', checks=0, request=0)
    # Retain BEFORE the first metadata commit: even that commit can lose its receipt.
    with local['lock']:
        if local['body'] is not None:
            raise Blocked('已有原文等待保存')
        local['body'] = dict(env=env, raw=raw, sent=False)
    return resume()


def _ensure(env):
    with db.connect() as c:
        _allowed(c, env)
        existing = c.execute('SELECT * FROM download_originals WHERE job_id=? AND token=?',
                             (env['job_id'], env['token'])).fetchone()
        if existing:
            return dict(existing)
        fields = ('job_id', 'token', 'attempt', 'folder', 'database_id', 'sha256', 'bytes',
                  'chapters', 'title', 'name', 'uploader', 'source_revision', 'rights_at')
        c.execute('INSERT INTO download_originals(' + ','.join(fields) + ',created_at,updated_at) VALUES('
                  + ','.join('?' for _ in range(len(fields) + 2)) + ')',
                  tuple(env[k] for k in fields) + (db.now(), db.now()))
        c.execute("UPDATE download_jobs SET checkpoint='validated',message='原文已校验，等待云盘保存',updated_at=? WHERE id=?",
                  (db.now(), env['job_id']))
    return env


def _note(env, message, error_id=''):
    if not cloud.store.ready() or not _identity(env):
        return
    with db.connect() as c:
        c.execute("UPDATE download_jobs SET status='interrupted',checkpoint='validated',lease_token='',lease_until=0,"
                  "retry_at=0,error_code='original_pending',error_stage='upload',error_retryable=0,error_id=?,last_error_at=?,"
                  "message=?,updated_at=? WHERE id=? AND body_attempt=? AND status NOT IN ('saved','cancelled')",
                  (error_id, db.now(), message, db.now(), env['job_id'], env['token']))


def _failed(env, exc):
    # Database failures already notify the unified coordinator in Store.commit.
    if isinstance(exc, drive.DriveError):
        cloud.store.recovery.notify(exc)
    error_id = logs.event('download.original_wait', error=exc, job_id=env['job_id'])
    try:
        _note(env, '原文保存等待核验；不会重新下载。请恢复云盘连接后核验原文', error_id)
    except (cloud.Unavailable, drive.DriveError):
        pass


def resume():
    """None: no outstanding original; bool: queue handled or safely held.

    At most one remote check per (attempt, confirmed Store epoch, explicit
    request), and at most three automatic checks in the lifetime of an attempt.
    A new explicit request authorizes one more check, never another collection.
    """
    local = _local()
    body = local['body']
    env = body['env'] if body else None
    with db.read() as c:
        if body:
            job = c.execute('SELECT * FROM download_jobs WHERE id=?', (env['job_id'],)).fetchone()
            if (not _identity(env) or not job or job['body_attempt'] != env['token'] or
                    job['status'] in ('saved', 'cancelled')):
                _drop(body)
                body = None
                env = None
        if env is None:
            found = c.execute("SELECT o.* FROM download_originals o JOIN download_jobs j "
                              "ON j.id=o.job_id AND j.body_attempt=o.token WHERE o.state!='done' "
                              "AND j.status NOT IN ('saved','cancelled') ORDER BY o.created_at,o.job_id LIMIT 1").fetchone()
            if not found:
                return None
            env = dict(found)
        else:
            found = pending(c, job)
            if found:
                env = dict(found)
        try:
            _allowed(c, env)
        except Blocked as exc:
            if exc.discard:
                _drop(body)
            # No DB uploads every five seconds while paused or revoked.
            return False
    marker = (env['token'], cloud.store.read_epoch, env['request'])
    if local['probe'] == marker or env['checks'] >= MAX_AUTO_CHECKS + env['request']:
        return False
    local['probe'] = marker
    try:
        env = _ensure(env)
        with db.connect() as c:
            _allowed(c, env)
            c.execute('UPDATE download_originals SET checks=checks+1,updated_at=? WHERE job_id=? AND token=?',
                      (db.now(), env['job_id'], env['token']))

        def before_create():
            # A retained body knows whether create was ever reached. A restart
            # loses that knowledge: intent + empty lookup must remain blocked.
            if not body or body['sent']:
                return False
            with db.connect() as c:
                _allowed(c, env)
                c.execute("UPDATE download_originals SET state='intent',updated_at=? WHERE job_id=? AND token=?",
                          (db.now(), env['job_id'], env['token']))
            _authorize(env)
            body['sent'] = True
            return True

        file = cloud_books.reconcile_original(env['name'], digest=env['sha256'], size=env['bytes'],
                    uploader=json.loads(env['uploader']), authorize=lambda: _authorize(env),
                    before_create=before_create, raw=body['raw'] if body else None)
        if not file:
            _note(env, '未找到可验证的云盘原文；正文已丢失或写入结果未知，请人工核对。不会重新下载或重复上传')
            return False
        with db.connect() as c:
            job = _allowed(c, env)
            c.execute("UPDATE download_originals SET state='done',file_id=?,updated_at=? WHERE job_id=? AND token=?",
                      (file['id'], db.now(), env['job_id'], env['token']))
            c.execute("UPDATE download_jobs SET status='saved',checkpoint='saved',lease_token='',lease_until=0,"
                      "error_code='',error_stage='',error_retryable=0,error_id='',last_error_at='',retry_at=0,"
                      "last_success_at=?,message='已校验并保存云盘原文（下载不会调用模型）',title=?,file_id=?,file_name=?,"
                      "sha256=?,bytes=?,chapters=?,updated_at=? WHERE id=? AND body_attempt=?",
                      (db.now(), env['title'], file['id'], file['name'], env['sha256'], env['bytes'], env['chapters'],
                       db.now(), env['job_id'], env['token']))
            if job['source_id']:
                c.execute('UPDATE download_sources SET last_import_at=? WHERE id=?', (db.now(), job['source_id']))
        _drop(body)
        from . import downloads
        logs.event('download.saved', job_id=env['job_id'])
        downloads._record(env['job_id'], 'saved', 'TXT 已校验并保存到云盘')
        downloads._scheduler_success()
        return True
    except Blocked as exc:
        if exc.discard:
            _drop(body)
        _note(env, str(exc))  # Application-owned messages only.
        return False
    except Exception as exc:
        _failed(env, exc)
        return False


def request_check(c, job):
    env = pending(c, job)
    if not env:
        body = _local()['body']
        if not body or body['env']['token'] != job['body_attempt']:
            raise Blocked('此任务没有可核验的原文检查点')
        _allowed(c, body['env'])
        _local()['probe'] = None
        return
    _allowed(c, dict(env))
    c.execute('UPDATE download_originals SET request=request+1,updated_at=? WHERE job_id=? AND token=?',
              (db.now(), job['id'], job['body_attempt']))


def discard_revoked():
    body = _local()['body']
    if body:
        try:
            _authorize(body['env'])
        except Blocked as exc:
            if exc.discard:
                _drop(body)
                _note(body['env'], str(exc))


def annotate(c, items):
    """Add redacted admin-only status; never return raw bytes or Drive identity."""
    envelopes = {r['job_id']: r for r in c.execute(
        "SELECT o.job_id,o.state,o.checks FROM download_originals o JOIN download_jobs j "
        "ON j.id=o.job_id AND j.body_attempt=o.token WHERE o.state!='done'")}
    body = _local()['body']
    for item in items:
        env = envelopes.get(item['id'])
        retained = bool(body and body['env']['job_id'] == item['id'] and _identity(body['env']))
        if env or retained:
            item['original_recovery'] = dict(state=env['state'] if env else 'prepared',
                                             retained=retained, checks=env['checks'] if env else 0)
