"""Opt-in shared quotas. All admission decisions run under the existing DB write lock."""
import json
import time
from datetime import datetime
from urllib.parse import urlsplit

from . import auth, db, public_fragments as fragments

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_public_groups(
 task_id TEXT PRIMARY KEY, model_key TEXT NOT NULL, genre TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_public_group ON human_ai_public_groups(model_key,genre,created_at);
"""
MAX_ROWS = 16
UNKNOWN_MODEL = '__unknown_model__'


def model_key(snapshot):
    from . import blind_protocol as blind
    if not isinstance(snapshot, dict) or not snapshot.get('model'):
        return UNKNOWN_MODEL
    # These revisions describe a profile / endpoint, never the credential revision.
    value = {k: snapshot[k] for k in ('group_id', 'profile_id', 'revision', 'endpoint_revision', 'model', 'protocol') if k in snapshot}
    opts = snapshot.get('parameters') or {}
    value['parameters'] = {k: opts[k] for k in ('temperature','max_tokens','timeout','stream','reasoning') if k in opts}
    if not snapshot.get('group_id'):
        try:
            url = urlsplit(snapshot.get('base_url', ''))
            # Never hash credentials, query tokens, or arbitrary secret-bearing URL paths.
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
                return UNKNOWN_MODEL
            if url.path.rstrip('/') not in ('', '/v1', '/api', '/api/v1', '/v1beta', '/openai/v1', '/api/openai/v1'):
                return UNKNOWN_MODEL
            value['endpoint'] = (url.scheme, url.hostname, url.port, url.path.rstrip('/'))
        except ValueError:
            return UNKNOWN_MODEL
    return blind.digest(value)


def group_key(model, genre):
    from . import blind_protocol as blind
    return blind.digest([model, genre])


def validate(rows, target):
    require = lambda ok, msg: None if ok else _error(msg)
    require(isinstance(rows, list) and len(rows) <= MAX_ROWS, '题材配额最多16行')
    result = []
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'genre','target'}, '题材配额字段不正确')
        require(isinstance(row['genre'], str) and len(row['genre']) <= 40, '题材需要1–40个字符或未知分类')
        label = fragments.genre(row['genre'])
        require(len(label) <= 40 and label != '*' and not any(ord(ch) < 32 for ch in label), '题材名称不正确')
        require(type(row['target']) is int and 1 <= row['target'] <= 1000, '配额目标必须为1–1000的整数')
        require(label not in {r['genre'] for r in result}, '不能重复设置同一题材配额')
        result.append(dict(genre=label, target=row['target']))
    require(sum(r['target'] for r in result) <= target, '题材配额合计不能超过计划总目标')
    return result


def _error(message):
    raise auth.AuthError(message, 400)


def policy(c, replacement=None):
    from . import human_ai_plans as plans
    records = [plans.settings(c, r[0]) for r in c.execute('SELECT id FROM human_ai_plans')]
    if replacement is not None:
        records = [p for p in records if p['id'] != replacement['id']] + [replacement]
    active = [p for p in records if p['enabled'] and not p.get('archived')]
    groups = {}
    for plan in active:
        snap = plan.get('model_snapshot') or {}
        mk = model_key(snap)
        for quota in plan.get('quotas', []):
            key = group_key(mk, quota['genre'])
            row = groups.setdefault(key, dict(group_key=key, model_key=mk, model=str(snap.get('model', '未知模型'))[:160],
                        plan_ids=[], genre=quota['genre'], target=0, prepared=0, reserved=0, deficit=0))
            row['target'] = max(row['target'], quota['target'])
            row['plan_ids'].append(plan['id'])
    return dict(target=max((p['target_inventory'] for p in active), default=0), groups=groups)


def validate_global(c, plan):
    # Emergency disable/archive is unconditional, even if removing the highest cap.
    if not plan['enabled'] or plan.get('archived'):
        return
    if plan.get('quotas') and model_key(plan.get('model_snapshot')) == UNKNOWN_MODEL:
        _error('此模型的非秘密身份无法确定，请使用已配置的模型绑定后设置配额')
    value = policy(c, plan)
    if sum(g['target'] for g in value['groups'].values()) > value['target']:
        raise auth.AuthError('全站各模型题材配额合计超过启用计划的全站总目标', 409)


def classification(c, task):
    row = c.execute('SELECT model_key,genre FROM human_ai_public_groups WHERE task_id=?', (task['id'],)).fetchone()
    if row:
        return row['model_key'], row['genre']
    try:
        mk = model_key(json.loads(task['target']))
    except (ValueError, TypeError):
        mk = UNKNOWN_MODEL
    row = c.execute('SELECT f.genre FROM human_ai_public_fragments f WHERE f.case_id=?', (task['case_id'],)).fetchone()
    if not row:
        row = c.execute("SELECT p.genre FROM blind_cases b JOIN texts t ON t.id=b.source_id JOIN premises p ON p.id=t.premise_id "
                        "WHERE b.id=? AND COALESCE(b.source_file_id,'')=''", (task['case_id'],)).fetchone()
    return mk, fragments.genre(row[0] if row else None)


def summary(c, replacement=None):
    from . import public_inventory as stock
    policy_value = policy(c, replacement)
    groups = policy_value['groups']
    ready = stock.candidates(c, validate=False)
    pending = list(c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                             "WHERE t.status IN ('queued','running','budget_wait')"))
    seen = set()
    counts = dict(prepared=0, reserved=0)
    for kind, rows in (('prepared', ready), ('reserved', pending)):
        for task in rows:
            identity = task['case_id'] or 'task:' + task['id']
            if identity in seen:
                continue
            seen.add(identity)
            counts[kind] += 1
            mk, genre = classification(c, task)
            key = group_key(mk, genre)
            if key in groups:
                groups[key][kind] += 1
    for row in groups.values():
        row['deficit'] = max(0, row['target'] - row['prepared'] - row['reserved'])
    total = counts['prepared'] + counts['reserved']
    return dict(summary=dict(target=policy_value['target'], **counts,
                deficit=max(0, policy_value['target'] - total), quota_mode=bool(groups),
                over_target=max(0, total - policy_value['target']),
                quota_conflict=sum(g['target'] for g in groups.values()) > policy_value['target']),
                groups=list(groups.values()))


def group_wait(c, model, genre):
    rows = c.execute('SELECT t.status,t.updated_at FROM human_ai_public_groups g JOIN human_ai_tasks t ON t.id=g.task_id '
                     "JOIN human_ai_public_tasks p ON p.task_id=t.id WHERE p.origin!='legacy' AND "
                     'g.model_key=? AND g.genre=? ORDER BY g.created_at DESC,t.rowid DESC', (model, genre)).fetchall()
    failed = []
    for row in rows:
        if row['status'] not in ('failed', 'uncertain'):
            break
        failed.append(row)
    if not failed:
        return False
    return time.time() < datetime.fromisoformat(failed[0]['updated_at']).timestamp() + min(3600, 60 * 2 ** min(6, len(failed)-1))


def next_group(c, plan, view):
    mk = model_key(plan.get('model_snapshot'))
    allowed = {q['genre'] for q in plan.get('quotas', [])}
    groups = [g for g in view['groups'] if g['model_key'] == mk and g['genre'] in allowed and g['deficit']
              and not group_wait(c, mk, g['genre'])]
    def last(g):
        row = c.execute('SELECT MAX(rowid) FROM human_ai_public_groups WHERE model_key=? AND genre=?', (mk,g['genre'])).fetchone()
        return row[0] or 0
    return min(groups, key=last) if groups else None


def admission(c, plan=None, *, view=None):
    if view is None and not policy(c)['groups']:
        return None, None
    view = summary(c) if view is None else view
    value = view['summary']
    if not value['quota_mode']:
        return None, None
    if value['quota_conflict'] or not value['deficit']:
        return 'quota_capacity', None
    if plan and plan.get('quotas'):
        group = next_group(c, plan, view)
        return (None, group) if group else ('quota_wait', None)
    if value['deficit'] <= sum(g['deficit'] for g in view['groups']):
        return 'quota_reserved', None
    return None, None


def register(c, tid, target, genre=None):
    c.execute('INSERT INTO human_ai_public_groups VALUES(?,?,?,?)',
              (tid, model_key(target), genre if genre is not None else '*', db.now()))


def source_selected(c, tid, cid):
    row = c.execute('SELECT genre FROM human_ai_public_fragments WHERE case_id=?', (cid,)).fetchone()
    if row:
        c.execute('UPDATE human_ai_public_groups SET genre=? WHERE task_id=?', (row[0],tid))


def check_send(c, task):
    from .human_ai_inventory import BudgetWait
    if not policy(c)['groups']:
        return
    view = summary(c)
    value = view['summary']
    if value['quota_mode'] and (value['over_target'] or value['quota_conflict']):
        raise BudgetWait('公共库存总目标或分组配额已变化，等待容量配置恢复')
    key = group_key(*classification(c,task))
    if (value['quota_mode'] and not any(g['group_key'] == key for g in view['groups'])
            and sum(g['deficit'] for g in view['groups']) > value['deficit']):
        raise BudgetWait('已有任务占用了新配额所需容量，请核对原任务和配额配置')


def migrate(c):
    # Freeze historical classification once, without changing tasks or their ledgers.
    for task in c.execute('SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id '
                          'WHERE NOT EXISTS(SELECT 1 FROM human_ai_public_groups g WHERE g.task_id=t.id)').fetchall():
        mk, genre = classification(c,task)
        c.execute('INSERT INTO human_ai_public_groups VALUES(?,?,?,?)',
                  (task['id'],mk,genre if task['case_id'] else '*',task['created_at']))
