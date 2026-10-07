"""Named server inventory plans; task/case identities and ledgers never move."""
import json
import re
import time
import uuid

from . import auth, blind_protocol as blind, cloud, config, db, llm, models, runtime, schedules

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_plans(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, spec TEXT NOT NULL, revision INTEGER NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, request_key TEXT UNIQUE NOT NULL, request_body TEXT NOT NULL,
 next_due REAL NOT NULL DEFAULT 0, last_served REAL NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS human_ai_plan_tasks(
 task_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, extraction_snapshot TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_human_plan_tasks ON human_ai_plan_tasks(plan_id);
CREATE TABLE IF NOT EXISTS human_ai_plan_service(
 plan_id TEXT NOT NULL, owner TEXT NOT NULL, last_served REAL NOT NULL DEFAULT 0,
 PRIMARY KEY(plan_id,owner));
"""
DEFAULT_ID = 'default'
DEFAULT = dict(enabled=False, owners=[], max_pending=6, interval_seconds=30,
               daily_calls=40, daily_tokens=200000, schedule=None, profile_id=None, extraction_profile_id=None)
OCCUPIED = "('queued','running','ready','failed','uncertain','budget_wait')"


def require(ok, message, status=400):
    if not ok:
        raise auth.AuthError(message, status)


def migrate(c):
    # One transaction, deterministic default id and INSERT OR IGNORE make both
    # repeated startup and interrupted migration safe; no models are resolved.
    with db.tx(c):
        old = dict(DEFAULT, **json.loads(db.get_meta(c, 'human_ai_inventory') or '{}'))
        revision = old.pop('revision', 0)
        c.execute('INSERT OR IGNORE INTO human_ai_plans(id,name,spec,revision,request_key,request_body,next_due,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                  (DEFAULT_ID, '原全站库存计划', blind.encode(old), revision, 'legacy-default', '{}',
                   float(db.get_meta(c, 'human_ai_inventory_next') or 0), db.now(), db.now()))
        c.execute('INSERT OR IGNORE INTO human_ai_plan_tasks(task_id,plan_id) SELECT task_id,? FROM human_ai_inventory_tasks', (DEFAULT_ID,))
        c.execute('INSERT OR IGNORE INTO human_ai_plan_service SELECT ?,owner,last_served FROM human_ai_inventory_service', (DEFAULT_ID,))


def settings(c, pid=DEFAULT_ID):
    row = c.execute('SELECT * FROM human_ai_plans WHERE id=?', (pid,)).fetchone()
    require(row, '找不到库存计划', 404)
    return dict(DEFAULT, **json.loads(row['spec']), id=pid, name=row['name'], revision=row['revision'],
                archived=bool(row['archived']), next_due=row['next_due'], last_served=row['last_served'])


def validate(c, body, previous):
    from .human_ai_inventory import audience
    require(isinstance(body, dict) and not set(body) - (set(DEFAULT) | {'name', 'revision'}), '库存计划包含未知字段')
    value = {k: body.get(k, previous[k]) for k in DEFAULT}
    require(type(value['enabled']) is bool, 'enabled 必须是布尔值')
    require(isinstance(value['owners'], list) and len(value['owners']) <= 100 and all(isinstance(x, str) for x in value['owners']) and len(set(value['owners'])) == len(value['owners']), '请明确选择最多100个不同目标账号')
    if 'owners' in body or value['enabled']:
        require(set(value['owners']) <= {x['participant_id'] for x in audience(c)}, '目标账号不可用')
    require(not value['enabled'] or value['owners'], '启用计划前必须选择目标账号')
    for key, low, high in (('max_pending', 1, 12), ('interval_seconds', 1, 86400), ('daily_calls', 1, 100), ('daily_tokens', 1000, 500000)):
        require(type(value[key]) is int and low <= value[key] <= high, f'{key} 必须为 {low}–{high} 的整数')
    window = value['schedule']
    if window is not None:
        require(isinstance(window, dict) and set(window) == {'utc_offset','weekdays','start','end'}, '运行时段不正确')
        require(type(window['utc_offset']) is int and -720 <= window['utc_offset'] <= 840, '时差不正确')
        require(isinstance(window['weekdays'], list) and 1 <= len(window['weekdays']) <= 7 and all(type(n) is int and 0 <= n <= 6 for n in window['weekdays']), '星期不正确')
        require(all(isinstance(window[k], str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', window[k]) for k in ('start','end')) and window['start'] != window['end'], '时段不正确')
    for key, snapkey, purpose in (('profile_id', 'model_snapshot', 'generation'), ('extraction_profile_id', 'extraction_snapshot', 'analysis')):
        require(value[key] is None or isinstance(value[key], str) and 0 < len(value[key]) <= 100, '请选择有效模型绑定')
        if key not in body and previous.get(snapkey):
            value[snapkey] = previous[snapkey]
        else:
            value[snapkey] = blind.profile_snapshot(c, value[key]) if value[key] else blind.snapshot((models.resolve(purpose='analysis') if purpose == 'analysis' else None) or llm.endpoint())
    name = body.get('name', previous.get('name', '人工 AI 库存计划'))
    require(isinstance(name, str) and 1 <= len(name.strip()) <= 80, '计划名称需要1–80个字符')
    return name.strip(), value


def create(c, body):
    require(isinstance(body, dict), '计划内容不正确')
    key = body.get('request_key')
    require(isinstance(key, str) and 1 <= len(key) <= 100, '需要有效的 request_key')
    spec = {k:v for k,v in body.items() if k != 'request_key'}
    fingerprint = blind.encode(spec)
    with db.tx(c):
        old = c.execute('SELECT id,request_body FROM human_ai_plans WHERE request_key=?', (key,)).fetchone()
        if old:
            require(old['request_body'] == fingerprint, '重复请求标识对应不同配置', 409)
            pid = old['id']
        else:
            require(c.execute('SELECT COUNT(*) FROM human_ai_plans WHERE archived=0').fetchone()[0] < 20, '最多保留20个未归档计划', 409)
            require('revision' not in spec, '新计划不接受 revision')
            name, value = validate(c, spec, DEFAULT)
            pid = uuid.uuid4().hex
            c.execute('INSERT INTO human_ai_plans(id,name,spec,revision,request_key,request_body,created_at,updated_at) VALUES(?,?,?,1,?,?,?,?)',
                      (pid, name, blind.encode(value), key, fingerprint, db.now(), db.now()))
    return status(c, pid)


def save(c, body, pid=DEFAULT_ID, *, require_revision=False, archive=False):
    with db.tx(c):
        previous = settings(c, pid)
        require(isinstance(body, dict), '计划内容不正确')
        if require_revision or 'revision' in body:
            require(type(body.get('revision')) is int and body['revision'] == previous['revision'], '计划已更新，请重新读取后核对再保存', 409)
        require(not previous['archived'], '计划已归档', 409)
        if archive:
            require(set(body) == {'revision'}, '归档只接受 revision')
            name, value = previous['name'], {k:previous[k] for k in DEFAULT}
            value.update({k:previous[k] for k in ('model_snapshot','extraction_snapshot') if k in previous})
            value['enabled'] = False
        else:
            name, value = validate(c, body, previous)
        revision = previous['revision'] + 1
        c.execute('UPDATE human_ai_plans SET name=?,spec=?,revision=?,archived=?,next_due=0,updated_at=? WHERE id=?',
                  (name, blind.encode(value), revision, int(archive), db.now(), pid))
        if pid == DEFAULT_ID:
            db.set_meta(c, 'human_ai_inventory', blind.encode(dict(value, revision=revision)))
            db.set_meta(c, 'human_ai_inventory_next', '0')
        if 'owners' in body:
            for owner in value['owners']:
                db.set_meta(c, 'human_ai_inventory_optout:' + owner, '0')
        for row in c.execute("SELECT t.id,t.owner,t.case_id FROM human_ai_tasks t JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE p.plan_id=? AND t.status IN ('queued','running','ready','budget_wait')", (pid,)).fetchall():
            if not value['enabled'] or row['owner'] not in value['owners']:
                unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],)).fetchone()
                c.execute("UPDATE human_ai_tasks SET status=?,stage='cancelled',updated_at=? WHERE id=?", ('uncertain' if unknown else 'cancelled', db.now(), row['id']))
    return status(c, pid)


def usage(c, pid=DEFAULT_ID):
    row = c.execute('SELECT COUNT(*),COALESCE(SUM(length(CAST(b.messages AS BLOB))+b.max_tokens),0) FROM blind_calls b JOIN human_ai_tasks t ON t.case_id=b.case_id JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE p.plan_id=? AND b.created_at>=?', (pid, db.now()[:10])).fetchone()
    return dict(calls=row[0], reserved_tokens=row[1])


def status(c, pid=DEFAULT_ID):
    from . import human_ai_tasks as tasks
    from .human_ai_inventory import audience
    value = settings(c, pid)
    active = c.execute("SELECT t.owner,t.status,COUNT(*) count FROM human_ai_tasks t JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE p.plan_id=? AND t.status NOT IN ('claimed','cancelled') GROUP BY t.owner,t.status", (pid,)).fetchall()
    recent = c.execute('SELECT t.*,i.revision,b.generator FROM human_ai_tasks t JOIN human_ai_plan_tasks p ON p.task_id=t.id JOIN human_ai_inventory_tasks i ON i.task_id=t.id LEFT JOIN blind_cases b ON b.id=t.case_id WHERE p.plan_id=? ORDER BY t.created_at DESC,t.id DESC LIMIT 50', (pid,)).fetchall()
    entries = [dict(tasks.public(r), owner=r['owner'], revision=r['revision'], generation_model=json.loads(r['target']).get('model', ''), extraction_model=json.loads(r['generator'] or '{}').get('model', '')) for r in recent]
    try:
        extraction = dict(model=(value.get('extraction_snapshot') or models.resolve(purpose='analysis') or llm.endpoint()).get('model', ''), available=True)
    except Exception:
        extraction = dict(model='', available=False)
    conflicts = []
    for owner in value['owners']:
        row = c.execute(f'SELECT t.id,t.status,p.plan_id,n.name FROM human_ai_tasks t LEFT JOIN human_ai_plan_tasks p ON p.task_id=t.id LEFT JOIN human_ai_plans n ON n.id=p.plan_id WHERE t.owner=? AND t.status IN {OCCUPIED} ORDER BY t.created_at,t.id LIMIT 1', (owner,)).fetchone()
        if row:
            conflicts.append(dict(owner=owner, task_id=row['id'], plan_id=row['plan_id'], plan_name=row['name'] or '读者自主任务', status=row['status'],
                                  reason='结果未知，须主管理员核验后恢复或取消' if row['status'] == 'uncertain' else '准备失败，须显式取消或恢复' if row['status'] == 'failed' else '等待账号已有库存被领取或显式处理'))
        elif db.get_meta(c, 'human_ai_inventory_optout:' + owner) == '1':
            conflicts.append(dict(owner=owner, task_id='', plan_id=None, plan_name='', status='optout', reason='读者已取消自动补货；明确重新保存目标账号后恢复'))
    used = usage(c, pid)
    next_due = float(db.get_meta(c, 'human_ai_inventory_next') or 0) if pid == DEFAULT_ID else value['next_due']
    state = ('archived' if value['archived'] else 'disabled' if not value['enabled'] else 'paused' if runtime.paused() else
             'storage_wait' if config.STORAGE_BACKEND == 'drive' and not cloud.store.ready() else
             'worker_stopped' if not tasks._thread or not tasks._thread.is_alive() else
             'schedule_wait' if value['schedule'] and not schedules.current_window(value['schedule']) else
             'budget_wait' if used['calls'] >= value['daily_calls'] or used['reserved_tokens'] >= value['daily_tokens'] else 'scheduled')
    return dict(plan=value, accounts=audience(c), usage=used, inventory=[dict(r) for r in active], tasks=entries,
                conflicts=conflicts, service_state=state, plan_mode='multiple', extraction=extraction,
                next_due=next_due, scope='human_ai_inventory_only', capacity=dict(plan_max=12, all_human_ai_max=24, per_account=1))


def listing(c):
    return dict(plans=[status(c, r['id']) for r in c.execute('SELECT id FROM human_ai_plans ORDER BY archived,created_at,id')], default_plan_id=DEFAULT_ID)


def check(c, task):
    from . import generation_control as control
    from .human_ai_inventory import audience, BudgetWait
    link = c.execute('SELECT plan_id FROM human_ai_plan_tasks WHERE task_id=?', (task['id'],)).fetchone()
    if not link:
        return None
    plan = settings(c, link['plan_id'])
    if plan['archived'] or not plan['enabled'] or task['owner'] not in plan['owners'] or task['owner'] not in {x['participant_id'] for x in audience(c)}:
        raise control.Paused('库存计划已停用或账号已移除')
    if plan['schedule'] and not schedules.current_window(plan['schedule']):
        raise BudgetWait('不在库存计划运行时段，等待后续计划')
    return plan


def check_budget(c, task, messages, max_tokens):
    from .human_ai_inventory import BudgetWait
    plan = check(c, task)
    if not plan:
        return
    used = usage(c, plan['id'])
    if used['calls'] >= plan['daily_calls'] or used['reserved_tokens'] + len(blind.encode(messages).encode()) + max_tokens > plan['daily_tokens']:
        raise BudgetWait('库存计划当日预算不足，UTC次日继续检查')


def tick():
    from . import human_ai_tasks as tasks
    from .human_ai_inventory import audience
    if not tasks._lock.acquire(blocking=False):
        return False
    try:
        with db.write(), db.connect() as c:
            live = {x['participant_id'] for x in audience(c)}
            for record in c.execute('SELECT id FROM human_ai_plans WHERE archived=0 ORDER BY last_served,created_at,id').fetchall():
                plan = settings(c, record['id']); pid = plan['id']
                due = float(db.get_meta(c, 'human_ai_inventory_next') or 0) if pid == DEFAULT_ID else plan['next_due']
                if not plan['enabled'] or time.time() < due or (plan['schedule'] and not schedules.current_window(plan['schedule'])):
                    continue
                next_due = time.time() + plan['interval_seconds']
                c.execute('UPDATE human_ai_plans SET next_due=? WHERE id=?', (next_due, pid))
                if pid == DEFAULT_ID:
                    db.set_meta(c, 'human_ai_inventory_next', str(next_due))
                owners = sorted((o for o in plan['owners'] if o in live and db.get_meta(c, 'human_ai_inventory_optout:' + o) != '1'), key=lambda o: (c.execute('SELECT last_served FROM human_ai_plan_service WHERE plan_id=? AND owner=?', (pid,o)).fetchone() or [0])[0])
                for owner in owners:
                    row = c.execute(f'SELECT t.*,p.plan_id FROM human_ai_tasks t LEFT JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE t.owner=? AND t.status IN {OCCUPIED} ORDER BY t.created_at,t.id LIMIT 1', (owner,)).fetchone()
                    if row:
                        if row['plan_id'] == pid and row['status'] == 'budget_wait' and (row['updated_at'][:10] < db.now()[:10] or '时段' in row['error']):
                            c.execute("UPDATE human_ai_tasks SET status='queued',error='',updated_at=? WHERE id=?", (db.now(), row['id']))
                            c.execute('UPDATE human_ai_plans SET last_served=? WHERE id=?', (time.time(), pid))
                            return True
                        continue
                    count = c.execute(f'SELECT COUNT(*) FROM human_ai_tasks t JOIN human_ai_plan_tasks p ON p.task_id=t.id WHERE p.plan_id=? AND t.status IN {OCCUPIED}', (pid,)).fetchone()[0]
                    used = usage(c, pid)
                    if count >= plan['max_pending'] or used['calls'] >= plan['daily_calls'] or used['reserved_tokens'] >= plan['daily_tokens']:
                        break
                    try:
                        extraction = plan.get('extraction_snapshot') or blind.snapshot(models.resolve(purpose='analysis') or llm.endpoint())
                        row = tasks.enqueue(c, owner, plan['model_snapshot'])
                    except (auth.AuthError, ValueError):
                        continue
                    # Never take ownership of a legacy unknown operation adopted by enqueue.
                    if row['status'] != 'queued' or row['case_id']:
                        continue
                    c.execute('INSERT INTO human_ai_inventory_tasks(task_id,revision,created_at) VALUES(?,?,?)', (row['id'], plan['revision'], db.now()))
                    c.execute('INSERT INTO human_ai_plan_tasks VALUES(?,?,?)', (row['id'], pid, blind.encode(extraction)))
                    c.execute('INSERT INTO human_ai_plan_service VALUES(?,?,?) ON CONFLICT(plan_id,owner) DO UPDATE SET last_served=excluded.last_served', (pid, owner, time.time()))
                    c.execute('UPDATE human_ai_plans SET last_served=? WHERE id=?', (time.time(), pid))
                    return True
        return False
    finally:
        tasks._lock.release()
