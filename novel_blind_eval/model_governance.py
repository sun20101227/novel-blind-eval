"""One durable model budget for every subsystem. No credentials or public prose API."""
import hashlib
import json
import threading
import uuid

from . import db
from .runtime import Paused

SCHEMA = """
CREATE TABLE IF NOT EXISTS site_model_calls(
 id TEXT PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
 subsystem TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
 reserved_tokens INTEGER NOT NULL, actual_tokens INTEGER,
 result TEXT NOT NULL DEFAULT '', metadata TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, acknowledged_by TEXT NOT NULL DEFAULT '', task_key TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_site_model_operation ON site_model_calls(operation,created_at);
CREATE INDEX IF NOT EXISTS ix_site_model_day ON site_model_calls(day,status);
"""
DEFAULTS = dict(daily_calls=1000, daily_tokens=10_000_000, paused=False)
SUBSYSTEMS = frozenset(('generation', 'automation', 'evolution', 'long_context', 'human_ai', 'analysis', 'manual'))


class Budget(Paused):
    uncertain = False


class Uncertain(ValueError):
    uncertain = True


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def settings(c):
    return {**DEFAULTS, **json.loads(db.get_meta(c, 'site_model_limits') or '{}')}


def configure(c, body):
    if not isinstance(body, dict) or set(body) - set(DEFAULTS):
        raise ValueError('全站预算配置字段不正确')
    values = settings(c)
    for key, value in body.items():
        if key == 'paused':
            if type(value) is not bool:
                raise ValueError('暂停设置必须为布尔值')
        elif type(value) is not int or not 1 <= value <= (100_000 if key == 'daily_calls' else 1_000_000_000):
            raise ValueError('预算上限必须为范围内的正整数')
        values[key] = value
    db.set_meta(c, 'site_model_limits', encode(values))
    return values


def check_pause():
    with db.read() as c:
        if settings(c)['paused']:
            raise Budget('全站模型调用已暂停；已确认的结果仍可保存')


def scope_identity(scope):
    return hashlib.sha256(encode([scope[k] for k in ('subsystem', 'task_id', 'operation_id', 'owner_id')]).encode()).hexdigest()


def request_fingerprint(ep, messages, max_tokens, temperature, stream):
    # Credentials can rotate on the same endpoint without invalidating the step.
    identity = {k: ep.get(k) for k in ('group_id', 'base_url', 'protocol', 'model', 'parameters')}
    return hashlib.sha256(encode([identity, messages, max_tokens, temperature, stream]).encode()).hexdigest()


def reservation(ep, messages, max_tokens):
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError('输出上限必须为正整数')
    limit = min(max_tokens, ep.get('parameters', {}).get('max_tokens', max_tokens))
    extra = 0
    if ep.get('protocol') == 'gemini':
        extra = {'low': 1024, 'medium': 4096, 'high': 8192}.get(ep.get('parameters', {}).get('reasoning'), 0)
    return len(encode(messages).encode('utf-8')) + 512 + 64 * len(messages) + limit + extra


def totals(c, day):
    row = c.execute("SELECT COUNT(*),COALESCE(SUM(MAX(reserved_tokens,COALESCE(actual_tokens,0))),0) "
                    "FROM site_model_calls WHERE day=? AND status!='not_sent'", (day,)).fetchone()
    return dict(calls=row[0], tokens=row[1])


def _previous(c, operation, fingerprint):
    rows = c.execute('SELECT * FROM site_model_calls WHERE operation=? ORDER BY rowid DESC', (operation,)).fetchall()
    if any(r['fingerprint'] != fingerprint for r in rows):
        raise Budget('同一步骤的模型或请求已改变，请创建新步骤版本')
    if any(r['status'] in ('sending', 'uncertain') for r in rows):
        raise Uncertain('全站账本记录上次请求结果未知，需主管理员明确确认可能重复计费')
    for row in rows:
        if row['status'] == 'succeeded':
            return dict(text=row['result'], **json.loads(row['metadata']))
    return None


def previous(scope, fingerprint):
    with db.read() as c:
        return _previous(c, scope_identity(scope), fingerprint)


def begin(scope, fingerprint, tokens):
    """Return only after the reservation has been durably committed to Drive."""
    operation = scope_identity(scope)
    with db.write(), db.connect() as c:
        result = _previous(c, operation, fingerprint)
        if result is not None:
            return None, result
        cfg, day = settings(c), db.now()[:10]
        if cfg['paused']:
            raise Budget('全站模型调用已暂停')
        used = totals(c, day)
        if used['calls'] >= cfg['daily_calls'] or used['tokens'] + tokens > cfg['daily_tokens']:
            raise Budget('今日全站模型调用或 token 预留额度已用完，UTC 次日恢复')
        cid = uuid.uuid4().hex
        c.execute("INSERT INTO site_model_calls(id,operation,fingerprint,subsystem,day,status,reserved_tokens,created_at,task_key) "
                  "VALUES(?,?,?,?,?,'sending',?,?,?)", (cid, operation, fingerprint, scope['subsystem'], day, tokens, db.now(),
                                                      task_key(scope['subsystem'], scope['task_id'])))
    return cid, None


def actual_usage(usage):
    if not isinstance(usage, dict):
        return None  # Missing usage does not invalidate a confirmed model response.
    value = usage.get('total_tokens', usage.get('totalTokenCount'))
    if value is None and type(usage.get('input_tokens')) is int and type(usage.get('output_tokens')) is int:
        value = usage['input_tokens'] + usage['output_tokens']
    return value if type(value) is int and 0 <= value <= 10**12 else None


def finish(cid, result=None, *, uncertain=False, not_sent=False):
    metadata = {}
    if result is not None:
        metadata = {k: getattr(result, k) for k in ('model', 'usage', 'finish_reason', 'request_id', 'elapsed')}
    with db.write(), db.connect() as c:
        c.execute('UPDATE site_model_calls SET status=?,result=?,metadata=?,actual_tokens=? WHERE id=? AND status=\'sending\'',
                  ('succeeded' if result is not None else 'not_sent' if not_sent else 'uncertain' if uncertain else 'failed',
                   result.text if result is not None else '', encode(metadata), actual_usage(result.usage) if result is not None else None, cid))


def task_key(subsystem, task_id):
    return f'{subsystem}:{task_id}'


def acknowledge_task(c, subsystem, task_ids, actor):
    """任务自己的“确认并重试”同时确认全站账本里属于这个任务的未知结果。

    两本账各记各的：只确认任务那一本时，全站账本仍会拦下重发，而那次拦截又被记成新的未知结果，
    任务就永远卡住。本进程里仍在执行的请求不确认。"""
    keys = [task_key(subsystem, t) for t in task_ids]
    if not keys:
        return 0
    with _active_lock:
        active = set(_active)
    marks = ','.join('?' * len(keys))
    rows = [r[0] for r in c.execute(f"SELECT id FROM site_model_calls WHERE task_key IN ({marks}) AND status IN ('sending','uncertain')", keys)
            if r[0] not in active]
    for cid in rows:
        c.execute("UPDATE site_model_calls SET status='acknowledged',acknowledged_by=? WHERE id=? AND status IN ('sending','uncertain')", (str(actor), cid))
    return len(rows)


def acknowledge(c, cid, actor, confirmed):
    if confirmed is not True:
        raise ValueError('需明确确认再次发送可能重复计费')
    row = c.execute('SELECT status FROM site_model_calls WHERE id=?', (cid,)).fetchone()
    if not row:
        raise ValueError('请求记录不存在')
    # A still-running request must never be acknowledged by the UI.
    with _active_lock:
        if cid in _active:
            raise ValueError('请求仍在本进程执行，不能确认重发')
    if row['status'] not in ('sending', 'uncertain', 'acknowledged'):
        raise ValueError('此记录无需未知结果确认')
    c.execute("UPDATE site_model_calls SET status='acknowledged',acknowledged_by=? WHERE id=? AND status IN ('sending','uncertain')",
              (str(actor), cid))
    return dict(ok=True)


def reject_result(c, scope):
    """A confirmed response failed business validation; retain its paid record."""
    c.execute("UPDATE site_model_calls SET status='rejected' WHERE operation=? AND status='succeeded'",
              (scope_identity(scope),))


def status(c):
    day = db.now()[:10]
    rows = c.execute('SELECT id,subsystem,day,status,reserved_tokens,actual_tokens,created_at FROM site_model_calls ORDER BY rowid DESC LIMIT 100')
    with _active_lock:
        calls = [dict(r, active=r['id'] in _active) for r in rows]
    return dict(limits=settings(c), day=day, timezone='UTC', used=totals(c, day), calls=calls,
                token_policy='conservative-reservation', unknown_usage=sum(r['actual_tokens'] is None for r in calls))


# Runtime ownership only; no replay decisions or budget live solely in memory.
_active, _active_lock = set(), threading.Lock()


def execute(scope, fingerprint, tokens, send, before_send):
    """One physical attempt; failed/unknown attempts never refund charged quota."""
    from .model_transport import Result
    # Do not let an administrator acknowledge between durable admission and
    # registering this live attempt. Never acquire the DB lock under this lock.
    with db.write():
        cid, saved = begin(scope, fingerprint, tokens)
        if cid:
            with _active_lock:
                _active.add(cid)
    if saved is not None:
        return Result(**saved), True
    sent = False
    try:
        before_send()
        check_pause()
        sent = True
        try:
            result = send()
        except Exception as exc:
            finish(cid, uncertain=getattr(exc, 'uncertain', True))
            raise
        # Save before returning: a failed/ambiguous save leaves a durable
        # sending record, preventing a paid result from being silently replayed.
        finish(cid, result)
        return result, False
    except Exception:
        if not sent:
            finish(cid, not_sent=True)
        raise
    finally:
        with _active_lock:
            _active.discard(cid)
