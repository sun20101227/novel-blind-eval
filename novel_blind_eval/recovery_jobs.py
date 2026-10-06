"""Bounded administrator recovery batches; no implicit model migration or replay."""
import copy
import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict

from . import config, db, diagnostics as diag, generation_control as control, llm, logs, models

_lock = threading.RLock()
_batches = OrderedDict()
_active = None
MAX_BATCHES = 32


class Skip(Exception):
    def __init__(self, category):
        self.category = category


def checked(condition, category):
    if not condition:
        raise Skip(category)


def start(body):
    global _active
    request_id = body.get('request_id')
    models.require(isinstance(request_id, str) and 8 <= len(request_id) <= 80 and diag.identifier(request_id, 80), '请提供有效的恢复请求编号')
    ids = body.get('job_ids')
    models.require(ids is None or isinstance(ids, list) and 0 < len(ids) <= 100 and all(type(j) is int and j > 0 for j in ids), '请选择 1–100 个任务')
    confirmed = body.get('confirm_retry') is True
    models.require(not confirmed or ids, '明确重试必须指定任务')
    replacements = body.get('replacement_profiles') or {}
    models.require(isinstance(replacements, dict) and len(replacements) <= 100 and all(str(k).isdigit() and isinstance(v, str) and diag.identifier(v, 80) for k, v in replacements.items()), '新模型映射无效')
    models.require(not replacements or ids and body.get('confirm_migration') is True, '更换模型必须明确确认创建新方案')
    identity = models.encode([sorted(set(ids)) if ids else None, confirmed, replacements])
    with _lock:
        for batch in _batches.values():
            if batch['_request_id'] == request_id:
                models.require(batch['_identity'] == identity, '同一恢复编号不能用于不同请求')
                return _public(batch)
        if _active:
            return _public(_batches[_active])
        bid = uuid.uuid4().hex
        batch = dict(id=bid, status='checking', created_at=db.now(), items=[], checks=[],
                     _request_id=request_id, _identity=identity)
        _batches[bid] = batch
        while len(_batches) > MAX_BATCHES:
            _batches.popitem(last=False)
        _active = bid
        worker = threading.Thread(target=_run, args=(bid, ids, confirmed, replacements), daemon=True, name='recovery')
        try:
            worker.start()
        except BaseException:
            _active = None
            batch['status'] = 'failed'
            raise
        return _public(batch)


def _public(batch):
    return copy.deepcopy({k: v for k, v in batch.items() if not k.startswith('_')})


def get(identifier=''):
    with _lock:
        if not identifier:
            identifier = _active or next(reversed(_batches), '')
        if not identifier:
            return dict(id=None, status='idle', items=[], checks=[])
        models.require(identifier in _batches, '恢复记录已过期，请查看任务列表')
        return _public(_batches[identifier])


def _update(bid, **fields):
    with _lock:
        _batches[bid].update(fields, updated_at=db.now())


def _check(bid, kind, **fields):
    with _lock:
        _batches[bid]['checks'].append(diag.detail(kind, timestamp=db.now(), **fields))


def _item(bid, jid, **fields):
    with _lock:
        item = next((x for x in _batches[bid]['items'] if x['job_id'] == jid), None)
        if item is None:
            item = dict(job_id=jid)
            _batches[bid]['items'].append(item)
        item.update(fields)


def _storage():
    from . import cloud, drive, updater
    checked(not updater.draining.is_set(), 'draining')
    if config.STORAGE_BACKEND == 'drive' and not cloud.store.status()['ready']:
        checked(not cloud.store.maintenance and not cloud.store.active_tasks, 'storage')
        checked(cloud.store.status()['authorized'], 'storage')
        # Attach reconciles an unknown Drive commit before any retry is considered.
        cloud.store.attach(drive.Client())
        logs.event('recovery.drive_reconnected')


def _load(c, jid, *, confirmed=False, replacement=None, check_claim=True):
    job = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
    checked(job is not None, 'manual')
    job = dict(job)
    checked(not job['cancelled'], 'cancelled')
    checked(job['status'] != 'running' and jid not in llm._active_jobs, 'running')
    checked(job['status'] not in ('finished', 'satisfied') or job['failed'] > 0, 'finished')
    checked(job['status'] in ('failed', 'interrupted', 'paused', 'finished'), 'manual')
    request = json.loads(job['request'] or '{}')
    checked(request and request.get('variant_id') == job['variant_id'], 'manual')
    checked(request.get('mode', 'fill') == 'fill' and not request.get('kind') and not job['schedule_run_id'] and not request.get('schedule_run_id'), 'manual')
    checked(not replacement or not request.get('batch_id'), 'manual')
    vid = job['variant_id']
    checked(not c.execute("SELECT 1 FROM jobs WHERE variant_id=? AND status='running'", (vid,)).fetchone(), 'running')
    # A successor for the same request is authoritative, even if it finished.
    for newer in c.execute('SELECT request FROM jobs WHERE variant_id=? AND id>?', (vid, jid)):
        checked(json.loads(newer[0] or '{}') != request, 'duplicate')
    if check_claim:
        checked(not c.execute("SELECT 1 FROM recovery_items WHERE job_id=? AND status IN ('dispatching','queued','succeeded')", (jid,)).fetchone(), 'dispatch_unknown')
    v = c.execute('SELECT * FROM variants WHERE id=?', (vid,)).fetchone()
    checked(v and v['kind'] == 'prompt' and v['status'] == 'approved' and not v['internal'], 'manual')
    v = dict(v)
    checked(not c.execute('SELECT 1 FROM automation_rounds WHERE variant_id=?', (vid,)).fetchone(), 'manual')
    snap = json.loads(v['model_snapshot'] or '{}')
    historical = c.execute("SELECT * FROM model_calls WHERE job_id=? AND status IN ('failed','uncertain','sending') ORDER BY created_at DESC,id DESC LIMIT 1", (jid,)).fetchone()
    history = diag.failure(dict(historical), job_id=jid, variant_id=vid, model=snap.get('model')) if historical else None
    uncertain = bool(c.execute("SELECT 1 FROM model_calls m JOIN generation_runs r ON r.id=m.run_id WHERE r.variant_id=? AND m.status IN ('sending','uncertain')", (vid,)).fetchone()
                     or c.execute("SELECT 1 FROM model_calls WHERE job_id=? AND status IN ('sending','uncertain')", (jid,)).fetchone())
    checked(confirmed or not uncertain, 'uncertain')
    if replacement:
        p = c.execute('SELECT snapshot FROM model_profiles WHERE id=?', (replacement,)).fetchone()
        checked(p, 'profile_removed')
        snap = json.loads(p[0])
    binding = diag.binding(c, snap)
    checked(binding['category'] == 'ok', binding['category'])
    # A diagnostic probe alone is not permission to replay authentication failures.
    checked(confirmed or replacement or not history or history['category'] not in ('auth', 'permission'), history['category'] if history else 'failed')
    g = models.validate_snapshot(c, snap)
    token = hashlib.sha256(models.encode([v, request, snap, dict(g)]).encode()).hexdigest()
    return job, v, request, snap, token, history


def probe(snap):
    """One small synthetic call through the same queue/protocol, never user prose."""
    started = time.monotonic()
    control.context()
    ep = models.resolve({'model_snapshot': snap})
    llm.chat([{'role': 'user', 'content': 'Reply with OK only.'}], ep=ep,
             max_tokens=min(1024, snap['parameters']['max_tokens']), timeout=45, attempts=1)
    logs.event('recovery.connection', elapsed=time.monotonic()-started, model=snap.get('model'), profile_id=snap.get('profile_id'))


def _new_variant(c, v, snap):
    # Preserve the old row, its texts, experiment bindings and saved steps exactly.
    identity = hashlib.sha256(models.encode([models.strategy_body(v), snap]).encode()).hexdigest()
    old = c.execute("SELECT id FROM variants WHERE scheme_key=? AND status='approved'", (identity,)).fetchone()
    if old:
        checked(old[0] != v['id'], 'configuration_changed')
        return old[0]
    fields = {k: v[k] for k in ('system_prompt', 'pre_steps', 'post_steps', 'final_prefix', 'workflow', 'strategy_id', 'strategy_version_id')}
    fields.update(kind='prompt', status='approved', name=(v['name']+' · 恢复版本')[:120], parent_id=v['id'],
                  model_profile_id=snap['profile_id'], model_snapshot=models.encode(snap), scheme_key=identity, created_at=db.now())
    return c.execute(f"INSERT INTO variants({','.join(fields)}) VALUES({','.join('?' for _ in fields)})", tuple(fields.values())).lastrowid


def _dispatch(bid, jid, token, confirmed, replacement):
    from . import updater
    # Serialize with ordinary generation/cancel. Revalidate after the network probe.
    with llm._jobs_lock, db.write():
        checked(not updater.draining.is_set(), 'draining')
        with db.connect() as c:
            job, v, request, snap, current, _ = _load(c, jid, confirmed=confirmed, replacement=replacement)
            checked(token == current, 'configuration_changed')
            vid = _new_variant(c, v, snap) if replacement else v['id']
            request = {**request, 'variant_id': vid}
            if not replacement:
                # Refuse automatic archival of changed historical articles.
                plan = llm.generation_plan(c, vid, request.get('premise_ids'), request.get('samples', 1), 'fill')
                checked(not plan['configuration_changed'] and not plan['stale'], 'configuration_changed')
                checked(plan['running_job'] is None, 'running')
                checked(plan['total'] > 0, 'finished')
                if confirmed:
                    # Acknowledge only this job. Other uncertain runs remain blocked.
                    c.execute("UPDATE model_calls SET status='acknowledged' WHERE job_id=? AND status IN ('sending','uncertain')", (jid,))
                    c.execute("UPDATE generation_runs SET status='pending',blocked_window='',error='' WHERE last_job_id=? AND status IN ('uncertain','paused','failed')", (jid,))
            c.execute("INSERT INTO recovery_items(batch_id,job_id,old_variant_id,new_variant_id,status,created_at,updated_at) VALUES(?,?,?,?,'dispatching',?,?)",
                      (bid, jid, v['id'], vid, db.now(), db.now()))
        # Durable claim precedes any model request. Unknown launch outcomes stay claimed.
        retry_id = llm.start_job(**request)
        with db.connect() as c:
            c.execute("UPDATE recovery_items SET status='queued',retry_job_id=?,updated_at=? WHERE batch_id=? AND job_id=?", (retry_id, db.now(), bid, jid))
        return retry_id, vid


def _run(bid, ids, confirmed, replacements):
    global _active
    queued = []
    try:
        _storage()
        _check(bid, 'ok', stage='storage')
        with db.read() as c:
            jobs = [dict(r) for r in c.execute('SELECT id,variant_id FROM jobs '+('WHERE id IN ('+','.join('?' for _ in ids)+') ' if ids else "WHERE status IN ('failed','interrupted','paused') ")+'ORDER BY id DESC LIMIT 100', ids or [])]
        with db.write(), db.connect() as c:
            with _lock:
                request_id = _batches[bid]['_request_id']
            if c.execute('SELECT 1 FROM recovery_batches WHERE request_id=?', (request_id,)).fetchone():
                raise Skip('dispatch_unknown')
            c.execute("INSERT INTO recovery_batches(id,request_id,status,confirm_retry,created_at,updated_at,total) VALUES(?,?,'checking',?,?,?,?)", (bid, request_id, int(confirmed), db.now(), db.now(), len(jobs)))
        seen, probes = set(), {}
        checks_deadline = time.monotonic()+600
        for job in jobs:
            jid, vid = job['id'], job['variant_id']
            _item(bid, jid, variant_id=vid, status='checking')
            try:
                checked(time.monotonic() < checks_deadline, 'manual')
                checked(vid not in seen, 'duplicate')
                seen.add(vid)
                replacement = replacements.get(str(vid))
                with db.read() as c:
                    _, _, _, snap, token, history = _load(c, jid, confirmed=confirmed, replacement=replacement)
                if history:
                    _item(bid, jid, historical=history)
                _item(bid, jid, status='testing')
                signature = models.encode(snap)
                if signature not in probes:
                    try:
                        probe(snap)
                        probes[signature] = diag.detail('ok', model=snap.get('model'), profile_id=snap.get('profile_id'), timestamp=db.now())
                    except Exception as exc:
                        code = getattr(exc, 'code', None)
                        number = logs.event('recovery.connection', error=exc, job_id=jid, model=snap.get('model'), profile_id=snap.get('profile_id'))
                        probes[signature] = diag.detail(diag.category(exc), http_status=code, error_id=number, timestamp=db.now(), model=snap.get('model'), profile_id=snap.get('profile_id'))
                connection = probes[signature]
                _item(bid, jid, connection=connection)
                checked(connection['category'] == 'ok', connection['category'])
                _item(bid, jid, status='dispatching')
                retry_id, new_vid = _dispatch(bid, jid, token, confirmed, replacement)
                _item(bid, jid, status='queued', retry_job_id=retry_id, new_variant_id=new_vid)
                queued.append((jid, retry_id))
                logs.event('recovery.queued', job_id=retry_id, variant_id=new_vid)
            except Skip as exc:
                _item(bid, jid, status='skipped', diagnostics=diag.detail(exc.category, job_id=jid, variant_id=vid, timestamp=db.now()))
            except Exception as exc:
                number = logs.event('recovery.job', error=exc, job_id=jid)
                _item(bid, jid, status='failed', diagnostics=diag.detail('dispatch_unknown', job_id=jid, error_id=number, timestamp=db.now()))
        _update(bid, status='monitoring' if queued else 'finished')
        # One bounded worker per batch; status requests only copy its memory snapshot.
        deadline = time.monotonic()+3600
        while queued and time.monotonic() < deadline:
            time.sleep(1)
            with db.read() as c:
                remaining = []
                for jid, rid in queued:
                    row = c.execute('SELECT status,done,total,failed,cancelled FROM jobs WHERE id=?', (rid,)).fetchone()
                    if row:
                        state = 'cancelled' if row['cancelled'] else 'succeeded' if row['status'] == 'finished' and not row['failed'] else 'failed' if row['status'] != 'running' else 'running'
                        _item(bid, jid, status=state, done=row['done'], total=row['total'])
                        if state == 'running':
                            remaining.append((jid, rid))
                    else:
                        _item(bid, jid, status='failed', diagnostics=diag.detail('dispatch_unknown'))
                queued = remaining
        _update(bid, status='handed_off' if queued else 'finished')
    except Skip as exc:
        _check(bid, exc.category)
        _update(bid, status='failed')
    except Exception as exc:
        number = logs.event('recovery.batch', error=exc)
        _check(bid, 'storage', error_id=number)
        _update(bid, status='failed')
    finally:
        control.context()
        # Persist the completion summary once; status polling never writes to Drive.
        try:
            state = get(bid)
            with db.write(), db.connect() as c:
                c.execute('UPDATE recovery_batches SET status=?,updated_at=?,queued=?,skipped=?,failed=? WHERE id=?',
                          (state['status'], db.now(), sum(bool(x.get('retry_job_id')) for x in state['items']),
                           sum(x['status']=='skipped' for x in state['items']), sum(x['status']=='failed' for x in state['items']), bid))
        except Exception:
            logs.event('recovery.summary_unconfirmed', level='warning', category='storage')
        with _lock:
            if _active == bid:
                _active = None


def handle(method, parts, body=None, query=None):
    """Call only after admin authentication/CSRF, outside all DB/Drive scopes."""
    if parts == ['runtime-logs'] and method == 'GET':
        return logs.query(query)
    if parts == ['recovery'] and method == 'POST':
        return start(body or {})
    if parts and parts[0] == 'recovery' and method == 'GET' and len(parts) <= 2:
        return get(parts[1] if len(parts) == 2 else '')
    raise ValueError('没有这个恢复接口')
