"""Opt-in server inventory for an explicit administrator-selected audience."""
import json
import re
import time
from contextlib import nullcontext

from . import accounts, auth, blind_protocol as blind, cloud, config, db, generation_control as control, llm, models, runtime, schedules

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_inventory_tasks(
 task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS human_ai_inventory_service(
 owner TEXT PRIMARY KEY, last_served REAL NOT NULL DEFAULT 0);
"""
DEFAULT = dict(enabled=False, owners=[], max_pending=6, interval_seconds=30,
               daily_calls=40, daily_tokens=200000, schedule=None, profile_id=None)


class BudgetWait(control.Paused):
    pass


def require(ok, message, status=400):
    if not ok:
        raise auth.AuthError(message, status)


def audience(c):
    # Host account store is authoritative in Drive mode; lock order is DB -> accounts.
    with (accounts.connect() if config.STORAGE_BACKEND == 'drive' and accounts.ready() else nullcontext(c)) as identity:
        return [dict(row) for row in identity.execute('SELECT participant_id,username FROM users WHERE disabled=0 AND verified=1 ORDER BY id')]


def settings(c):
    return dict(DEFAULT, **json.loads(db.get_meta(c, 'human_ai_inventory') or '{}'))


def save(c, body):
    require(isinstance(body, dict) and not set(body) - set(DEFAULT), '库存计划包含未知字段')
    previous = settings(c)
    value = {k: body.get(k, previous[k]) for k in DEFAULT}
    require(type(value['enabled']) is bool, 'enabled 必须是布尔值')
    require(isinstance(value['owners'], list) and len(value['owners']) <= 100 and all(isinstance(x, str) for x in value['owners']) and len(set(value['owners'])) == len(value['owners']), '请明确选择最多100个不同目标账号')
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
    value['model_snapshot'] = blind.profile_snapshot(c, value['profile_id']) if value['profile_id'] else blind.snapshot(llm.endpoint())
    value['revision'] = previous.get('revision', 0) + 1
    with db.tx(c):
        db.set_meta(c, 'human_ai_inventory', blind.encode(value))
        db.set_meta(c, 'human_ai_inventory_next', '0')
        if 'owners' in body:
            for owner in value['owners']:
                db.set_meta(c, 'human_ai_inventory_optout:' + owner, '0')
        for row in c.execute("SELECT t.id,t.owner,t.case_id FROM human_ai_tasks t JOIN human_ai_inventory_tasks p ON p.task_id=t.id WHERE t.status IN ('queued','running','ready','budget_wait')").fetchall():
            if not value['enabled'] or row['owner'] not in value['owners']:
                unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],)).fetchone()
                c.execute("UPDATE human_ai_tasks SET status=?,stage='cancelled',updated_at=? WHERE id=?", ('uncertain' if unknown else 'cancelled', db.now(), row['id']))
    return status(c)


def usage(c):
    row = c.execute('SELECT COUNT(*),COALESCE(SUM(length(CAST(b.messages AS BLOB))+b.max_tokens),0) FROM blind_calls b JOIN human_ai_tasks t ON t.case_id=b.case_id JOIN human_ai_inventory_tasks p ON p.task_id=t.id WHERE b.created_at>=?', (db.now()[:10],)).fetchone()
    return dict(calls=row[0], reserved_tokens=row[1])


def status(c):
    from . import human_ai_tasks as tasks
    value = settings(c)
    active = c.execute("SELECT t.owner,t.status,COUNT(*) count FROM human_ai_tasks t JOIN human_ai_inventory_tasks p ON p.task_id=t.id WHERE t.status NOT IN ('claimed','cancelled') GROUP BY t.owner,t.status").fetchall()
    recent = c.execute('SELECT t.*,p.revision,b.generator FROM human_ai_tasks t JOIN human_ai_inventory_tasks p ON p.task_id=t.id LEFT JOIN blind_cases b ON b.id=t.case_id ORDER BY t.created_at DESC,t.id DESC LIMIT 50').fetchall()
    entries = [dict(tasks.public(r), owner=r['owner'], revision=r['revision'],
                    generation_model=json.loads(r['target']).get('model', ''),
                    extraction_model=json.loads(r['generator'] or '{}').get('model', '')) for r in recent]
    try:
        extraction = dict(model=(models.resolve(purpose='analysis') or llm.endpoint()).get('model', ''), available=True)
    except Exception:
        extraction = dict(model='', available=False)
    used = usage(c)
    next_due = float(db.get_meta(c, 'human_ai_inventory_next') or 0)
    state = ('disabled' if not value['enabled'] else 'paused' if runtime.paused() else
             'storage_wait' if config.STORAGE_BACKEND == 'drive' and not cloud.store.ready() else
             'worker_stopped' if not tasks._thread or not tasks._thread.is_alive() else
             'schedule_wait' if value['schedule'] and not schedules.current_window(value['schedule']) else
             'budget_wait' if used['calls'] >= value['daily_calls'] or used['reserved_tokens'] >= value['daily_tokens'] else
             'scheduled')
    return dict(plan=value, accounts=audience(c), usage=used, inventory=[dict(r) for r in active],
                tasks=entries, service_state=state, plan_mode='singleton', extraction=extraction,
                next_due=next_due, scope='human_ai_inventory_only',
                capacity=dict(plan_max=12, all_human_ai_max=24, per_account=1))


def check(c, task):
    if not c.execute('SELECT 1 FROM human_ai_inventory_tasks WHERE task_id=?', (task['id'],)).fetchone():
        return None
    plan = settings(c)
    if not plan['enabled'] or task['owner'] not in plan['owners'] or task['owner'] not in {x['participant_id'] for x in audience(c)}:
        raise control.Paused('库存计划已停用或账号已移除')
    if plan['schedule'] and not schedules.current_window(plan['schedule']):
        raise BudgetWait('不在库存计划运行时段，等待后续计划')
    return plan


def check_budget(c, task, messages, max_tokens):
    plan = check(c, task)
    if not plan:
        return
    used = usage(c)
    if used['calls'] >= plan['daily_calls'] or used['reserved_tokens'] + len(blind.encode(messages).encode()) + max_tokens > plan['daily_tokens']:
        raise BudgetWait('库存计划当日预算不足，UTC次日继续检查')


def tick():
    from . import human_ai_tasks as tasks
    if not tasks._lock.acquire(blocking=False):
        return False
    try:
        with db.write(), db.connect() as c:
            plan = settings(c)
            if not plan['enabled'] or time.time() < float(db.get_meta(c, 'human_ai_inventory_next') or 0):
                return False
            if plan['schedule'] and not schedules.current_window(plan['schedule']):
                return False
            db.set_meta(c, 'human_ai_inventory_next', str(time.time() + plan['interval_seconds']))
            live = {x['participant_id'] for x in audience(c)}
            # Stable rotation survives restart. Blocked/ready accounts keep just their existing task.
            owners = sorted((o for o in plan['owners'] if o in live and db.get_meta(c, 'human_ai_inventory_optout:' + o) != '1'), key=lambda o: (c.execute('SELECT last_served FROM human_ai_inventory_service WHERE owner=?', (o,)).fetchone() or [0])[0])
            for owner in owners:
                row = c.execute("SELECT t.* FROM human_ai_tasks t WHERE owner=? AND status IN ('queued','running','ready','failed','uncertain','budget_wait') LIMIT 1", (owner,)).fetchone()
                if row:
                    if row['status'] == 'budget_wait' and (row['updated_at'][:10] < db.now()[:10] or '时段' in row['error']):
                        c.execute("UPDATE human_ai_tasks SET status='queued',error='',updated_at=? WHERE id=?", (db.now(), row['id']))
                        return True
                    continue
                count = c.execute("SELECT COUNT(*) FROM human_ai_tasks t JOIN human_ai_inventory_tasks p ON p.task_id=t.id WHERE t.status IN ('queued','running','ready','budget_wait')").fetchone()[0]
                if count >= plan['max_pending'] or usage(c)['calls'] >= plan['daily_calls'] or usage(c)['reserved_tokens'] >= plan['daily_tokens']:
                    return False
                try:
                    row = tasks.enqueue(c, owner, plan['model_snapshot'])
                except auth.AuthError:
                    continue
                c.execute('INSERT OR IGNORE INTO human_ai_inventory_tasks VALUES(?,?,?)', (row['id'], plan['revision'], db.now()))
                c.execute('INSERT INTO human_ai_inventory_service VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET last_served=excluded.last_served', (owner, time.time()))
                return True
        return False
    finally:
        tasks._lock.release()
