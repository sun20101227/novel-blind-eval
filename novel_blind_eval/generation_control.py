"""Durable model request accounting and cloud checkpoints, shared by all jobs."""
import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager

from . import db, models, diagnostics, logs
from .model_governance import SCHEMA as GOVERNANCE_SCHEMA
from .runtime import Paused

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_calls(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, request_hash TEXT NOT NULL,
 stage TEXT DEFAULT '',
 job_id INTEGER, window_id TEXT, status TEXT NOT NULL, result TEXT DEFAULT '',
 metadata TEXT DEFAULT '{}', created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_call_replay ON model_calls(run_id,request_hash,status);
CREATE INDEX IF NOT EXISTS ix_call_job_status ON model_calls(job_id,status);
""" + GOVERNANCE_SCHEMA
local = threading.local()
_live, _lock = {}, threading.Lock()


@contextmanager
def request_scope(*, subsystem, task_id, operation_id, owner_id='', priority='background', check=None):
    """Server-owned stable identity and live authorization for one model step."""
    from .model_governance import SUBSYSTEMS
    if subsystem not in SUBSYSTEMS or priority not in ('interactive', 'background'):
        raise ValueError('模型资源范围或优先级不正确')
    values = dict(subsystem=subsystem, task_id=str(task_id), operation_id=str(operation_id),
                  owner_id=str(owner_id), priority=priority, check=check)
    if not values['task_id'] or not values['operation_id'] or any(len(values[k]) > 256 for k in ('task_id', 'operation_id', 'owner_id')):
        raise ValueError('模型步骤身份缺失或过长')
    if check is not None and not callable(check):
        raise ValueError('模型发送复查必须是函数')
    old = getattr(local, 'request_scope', None)
    if old:
        if values['owner_id'] and old['owner_id'] and values['owner_id'] != old['owner_id']:
            raise ValueError('嵌套模型步骤不能改变账号范围')
        values['owner_id'] = values['owner_id'] or old['owner_id']
        values['parent'] = old
    local.request_scope = values
    try:
        yield values
    finally:
        local.request_scope = old


def model_scope(digest):
    explicit = getattr(local, 'request_scope', None)
    if explicit:
        return explicit
    task = getattr(local, 'human_ai_task', None)
    if task:
        return dict(subsystem='human_ai', task_id=str(task), operation_id=digest, owner_id='', priority='background')
    task = getattr(local, 'long_task_run', None)
    if task:
        return dict(subsystem='long_context', task_id=str(task), operation_id=digest, owner_id='', priority='background')
    task = getattr(local, 'evolution_request', None)
    if task:
        return dict(subsystem='evolution', task_id=str(task[0]), operation_id=str(task[1]), owner_id='', priority='background')
    task = getattr(local, 'automation_request', None)
    if task:
        return dict(subsystem='automation', task_id=str(task['id']), operation_id=str(task['round'])+':'+digest, owner_id='', priority='background')
    run = getattr(local, 'run_id', None)
    return dict(subsystem='generation' if run else 'manual', task_id=str(run or uuid.uuid4().hex),
                operation_id=str(getattr(local, 'stage', '') or digest), owner_id='', priority='background')


def context(job_id=None, run_id=None, window_id=None):
    local.job_id, local.run_id, local.window_id = job_id, run_id, window_id
    local.stage = ''


def check(c, *, quota=True):
    from .runtime import paused
    if paused():
        raise Paused('管理员已暂停后台任务；已保存步骤可恢复')
    from .updater import draining
    if draining.is_set():
        raise Paused("正在更新程序，已保存步骤将在启动检查成功后恢复")
    jid = getattr(local, "job_id", None)
    if not jid:
        return
    job = c.execute("SELECT cancelled FROM jobs WHERE id=?", (jid,)).fetchone()
    if not job or job[0]:
        raise Paused("本轮任务已取消")
    wid = getattr(local, "window_id", None)
    if wid:
        from . import schedules
        schedules.check_window(c, wid, quota=quota)


def guard(*, confirmed=False, reserved=False):
    from .runtime import paused
    if paused():
        raise Paused('管理员已暂停后台任务；已保存步骤可恢复')
    from .updater import draining
    if draining.is_set():
        raise Paused("正在更新程序，暂停启动新的模型请求")
    scope = getattr(local, 'request_scope', None)
    while scope:
        if scope.get('check'):
            scope['check']()
        scope = scope.get('parent')
    evolution_request = getattr(local, 'evolution_request', None)
    if evolution_request:
        from .evolution_runtime import check_request
        check_request(*evolution_request)
    human_ai_task = getattr(local, 'human_ai_task', None)
    if human_ai_task:
        from .human_ai_tasks import check as check_human_ai
        check_human_ai(human_ai_task)
    long_task_run = getattr(local, 'long_task_run', None)
    if long_task_run:
        from .long_context_tasks import check_request
        check_request(long_task_run)
    automation_request = getattr(local, 'automation_request', None)
    if automation_request:
        from .automation import check_request
        check_request(automation_request)
    if getattr(local, "job_id", None):
        with (db.read() if confirmed else db.connect()) as c:
            # Admission already charged this call. Still recheck cancellation,
            # schedule/revision and eligibility at the actual send boundary.
            check(c, quota=not reserved)


def request_hash(ep, messages, max_tokens, temperature, stream):
    return hashlib.sha256(models.encode([getattr(local, 'stage', ''), models_identity(ep), messages, max_tokens, temperature, stream]).encode()).hexdigest()


def models_identity(ep):
    return {k: ep.get(k) for k in ("group_id", "base_url", "protocol", "model", "parameters")}


def previous(digest):
    rid = getattr(local, "run_id", None)
    if not rid:
        return None
    with db.connect() as c:
        check(c, quota=False)
        if c.execute("SELECT 1 FROM model_calls WHERE run_id=? AND request_hash=? AND status IN ('sending','uncertain')", (rid, digest)).fetchone():
            raise Paused("上次模型请求结果未确认，请在任务页明确重试")
        row = c.execute("SELECT result,metadata FROM model_calls WHERE run_id=? AND request_hash=? AND status='succeeded' ORDER BY created_at DESC LIMIT 1", (rid, digest)).fetchone()
        return (row[0], json.loads(row[1])) if row else None


def begin(digest):
    rid = getattr(local, "run_id", None)
    if not rid:
        guard()
        return None
    with db.write(), db.connect() as c:
        check(c)
        if local.job_id:
            from . import config
            used = c.execute("SELECT tokens FROM jobs WHERE id=?", (local.job_id,)).fetchone()
            if used and int(used[0] or 0) >= config.BACKGROUND_MAX_TOKENS:
                logs.event('generation.budget_paused', level='warning', job_id=local.job_id,
                           stage=getattr(local, 'stage', ''))
                raise Paused(f"本轮已达到 token 预算上限（{config.BACKGROUND_MAX_TOKENS}），请调整预算后恢复")
        wid = getattr(local, "window_id", None)
        if wid:
            c.execute("UPDATE schedule_runs SET calls=calls+1 WHERE id=?", (wid,))
        cid = uuid.uuid4().hex
        c.execute("INSERT INTO model_calls(id,run_id,request_hash,job_id,window_id,status,stage,created_at) VALUES(?,?,?,?,?,'sending',?,?)",
                  (cid, rid, digest, local.job_id, wid, getattr(local, 'stage', ''), db.now()))
        logs.event('model.start', job_id=local.job_id, stage=getattr(local, 'stage', ''))
        return cid


def finish(cid, result=None, *, uncertain=False, error=None):
    if not cid:
        return
    metadata = dict(model=result.model, usage=result.usage, finish_reason=result.finish_reason, request_id=result.request_id, elapsed=result.elapsed) if result else {}
    if error:
        category = diagnostics.category(error, uncertain=uncertain)
        code = diagnostics.status_code(getattr(error, 'code', None))
        number = logs.event('model.finish', error=error, status=code, category=category,
                            job_id=getattr(local, 'job_id', None), stage=getattr(local, 'stage', ''))
        metadata = dict(category=category, error=diagnostics.CATALOG[category][0], code=code, error_id=number)
    else:
        logs.event('model.finish', elapsed=result.elapsed if result else None,
                   job_id=getattr(local, 'job_id', None), stage=getattr(local, 'stage', ''),
                   model=result.model if result else None)
    with db.write(), db.connect() as c:
        c.execute("UPDATE model_calls SET status=?,result=?,metadata=? WHERE id=?",
                  ("succeeded" if result else "uncertain" if uncertain else "failed", result.text if result else "", models.encode(metadata), cid))


def preview(delta):
    jid = getattr(local, "job_id", None)
    if jid:
        with _lock:
            value = _live.setdefault(jid, {"text": "", "updated_at": 0})
            value.update(text=(value["text"] + delta)[-3000:], updated_at=time.time())


def live(jid):
    with _lock:
        return dict(_live.get(jid, {}))


def clear_live(jid):
    with _lock:
        _live.pop(jid, None)


def step(v, stage, call, validate=lambda x: x):
    rid = v.get("_run_id")
    if rid:
        with db.connect() as c:
            row = c.execute("SELECT output FROM generation_steps WHERE run_id=? AND stage=?", (rid, stage)).fetchone()
        if row:
            return validate(row[0])
    guard()
    if getattr(local, "job_id", None):
        with _lock:
            _live[local.job_id] = {"text": "", "stage": stage, "updated_at": time.time()}
    old_stage = getattr(local, 'stage', '')
    local.stage = stage
    try:
        raw = call()
        try:
            value = validate(raw)
        except (ValueError, TypeError, KeyError):
            if rid:
                from . import model_governance
                with db.write(), db.connect() as c:
                    c.execute("UPDATE model_calls SET status='rejected' WHERE run_id=? AND stage=? AND status='succeeded'", (rid, stage))
                    model_governance.reject_result(c, model_scope(''))
            raise
    finally:
        local.stage = old_stage
    if rid:
        from . import llm
        with db.write(), db.connect() as c:
            c.execute("INSERT OR IGNORE INTO generation_steps(run_id,stage,output,calls,tokens,created_at) VALUES(?,?,?,?,?,?)",
                      (rid, stage, raw, getattr(llm._usage, "calls", 0), getattr(llm._usage, "tokens", 0), db.now()))
            c.execute("UPDATE jobs SET calls=calls+?,tokens=tokens+?,message=?,updated_at=? WHERE id=?",
                      (getattr(llm._usage, "calls", 0), getattr(llm._usage, "tokens", 0), "已保存阶段："+stage, db.now(), v.get("_job_id")))
        llm._usage.calls = llm._usage.tokens = 0
    return value


def retry(job_id):
    """Explicit acknowledgement authorizes another call for an uncertain outcome."""
    from . import llm
    with db.write(), db.connect() as c:
        job = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        models.require(job and job["status"] != "running", "任务正在执行或不存在")
        request = json.loads(job["request"] or "{}")
        models.require(request, "旧任务请从生成预览重新补缺")
        defer_to_window = False
        if job['schedule_run_id']:
            from . import schedules
            window = c.execute('SELECT * FROM schedule_runs WHERE id=?', (job['schedule_run_id'],)).fetchone()
            if window and not window['manual'] and window['window_end'] <= time.time():
                defer_to_window = True
            else:
                schedules.check_window(c, job['schedule_run_id'])
                request['schedule_run_id'] = job['schedule_run_id']
        c.execute("UPDATE model_calls SET status='acknowledged' WHERE job_id=? AND status IN ('sending','uncertain')", (job_id,))
        from . import model_governance
        runs = [str(r[0]) for r in c.execute("SELECT id FROM generation_runs WHERE last_job_id=?", (job_id,))]
        model_governance.acknowledge_task(c, 'generation', runs, 'job-retry')
        c.execute("UPDATE generation_runs SET status='pending',blocked_window='',error='' WHERE last_job_id=? AND status IN ('pending','uncertain','paused','failed')", (job_id,))
        c.execute("UPDATE jobs SET cancelled=0 WHERE id=?", (job_id,))
    if defer_to_window:
        with db.connect() as c:
            c.execute("UPDATE jobs SET message='已确认重试；在计划的下个有效窗口继续' WHERE id=?", (job_id,))
        logs.event('generation.retry_deferred', level='info', job_id=job_id)
        return job_id
    if request.get('kind') == 'import':
        from . import import_jobs
        retry_id = import_jobs.start(request['file_id'], request['count'], request['genre'], request)['job_id']
    else:
        retry_id = llm.start_job(**request)
    logs.event('generation.retry_started', level='info', job_id=retry_id)
    return retry_id


def cancel(job_id):
    from . import llm
    with llm._jobs_lock, db.write(), db.connect() as c:
        c.execute("UPDATE jobs SET cancelled=1,message='已请求取消；当前步骤保存后停止' WHERE id=?", (job_id,))
    logs.event('generation.cancel_requested', level='warning', job_id=job_id)


def recover():
    from . import llm
    # Reconnect may already hold the Drive lock while admission holds _jobs_lock.
    # Defer to the next scheduler tick instead of reversing that lock order.
    if not llm._jobs_lock.acquire(blocking=False):
        return False
    try:
        with db.write(), db.connect() as c:
            # The scheduler may start after HTTP admission: never recover a live job.
            live = list(llm._active_jobs)
            marks = ','.join('?' for _ in live) or 'NULL'
            c.execute(f"UPDATE jobs SET status='interrupted',message='服务重启，等待自动检查已保存步骤' WHERE status='running' AND id NOT IN ({marks})" if live else
                      "UPDATE jobs SET status='interrupted',message='服务重启，等待自动检查已保存步骤' WHERE status='running'", live)
            c.execute(f"UPDATE model_calls SET status='uncertain' WHERE status='sending' AND run_id NOT LIKE 'evolution:%' AND (job_id IS NULL OR job_id NOT IN ({marks}))" if live else
                      "UPDATE model_calls SET status='uncertain' WHERE status='sending' AND run_id NOT LIKE 'evolution:%'", live)
            c.execute("UPDATE generation_runs SET status='uncertain',error='上游结果未确认，请在任务页明确重试' WHERE id IN (SELECT run_id FROM model_calls WHERE status='uncertain') AND status!='finished' AND status!='uncertain'")
    finally:
        llm._jobs_lock.release()


def resume_interrupted():
    """Resume authorized fill work only, using the original immutable checkpoints.

    Scheduled work remains owned by its window. Legacy/untracked calls, rejected
    output, changed inputs, cancellation and ambiguous outcomes require review.
    """
    from . import llm
    from .runtime import Busy
    guard()
    resumed = []
    with llm._jobs_lock:
        with db.read() as c:
            jobs = [dict(r) for r in c.execute("SELECT * FROM jobs WHERE status='interrupted' AND cancelled=0 AND schedule_run_id IS NULL ORDER BY id LIMIT 20")]
        for job in jobs:
            try:
                request = json.loads(job['request'] or '{}')
                if request.get('kind') or request.get('mode') != 'fill':
                    continue
                with db.connect() as c:
                    runs = [dict(r) for r in c.execute('SELECT * FROM generation_runs WHERE last_job_id=?', (job['id'],))]
                    if not runs or len(runs) != job['total']:
                        continue
                    if any(r['status'] not in ('pending', 'paused', 'finished') for r in runs):
                        continue
                    if c.execute("SELECT 1 FROM model_calls WHERE run_id IN (SELECT id FROM generation_runs WHERE last_job_id=?) AND status IN ('sending','uncertain','rejected','failed')", (job['id'],)).fetchone():
                        continue
                    v = db.row(c.execute('SELECT * FROM variants WHERE id=?', (job['variant_id'],)).fetchone())
                    if not v or v['status'] != 'approved' or v.get('model_snapshot') in (None, '', '{}'):
                        continue
                    for run in runs:
                        saved = json.loads(run['snapshot'])
                        p = dict(c.execute('SELECT * FROM premises WHERE id=?', (run['premise_id'],)).fetchone() or {})
                        models.require(p.get('active') and llm.generation_record(v, p) == llm.generation_record(saved['variant'], saved['premise']), '任务配置已改变，自动续跑已暂停')
                new_id = llm.start_job(**request)
                with db.write(), db.connect() as c:
                    c.execute("UPDATE jobs SET status='resumed',message=? WHERE id=? AND status='interrupted'", ('已自动续跑为任务 #' + str(new_id), job['id']))
                resumed.append(new_id)
            except Busy:
                break  # Admission stays bounded; retry on the next scheduler tick.
            except (ValueError, KeyError, TypeError, llm.LLMError):
                continue
    return resumed
