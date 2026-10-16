"""Server public comparisons, with participant-bound requests and read history."""
import json
import threading
import time
import uuid

from . import auth, blind_protocol as blind, config, db, experiments, generation_control, llm, runtime
from . import public_inventory as stock, inventory_quotas as quotas

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_tasks(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL,
 target TEXT NOT NULL, case_id TEXT DEFAULT '', error TEXT DEFAULT '', error_code TEXT DEFAULT '',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started REAL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_human_tasks ON human_ai_tasks(owner,status);
CREATE TABLE IF NOT EXISTS human_ai_requests(
 owner TEXT NOT NULL, request_key TEXT NOT NULL, task_id TEXT NOT NULL,
 PRIMARY KEY(owner,request_key));
CREATE INDEX IF NOT EXISTS ix_human_request_task ON human_ai_requests(task_id);
""" + stock.SCHEMA
MAX_PENDING = 24
DAILY_CALLS = 100
DAILY_TOKENS = 500000
STAGE_SECONDS = 180
_lock = threading.RLock()
_worker_lock = threading.Lock()
_wake, _stop = threading.Event(), threading.Event()
_thread = None
_live = set()


def public(row, *, admin=False):
    value = dict(row)
    status = value['status']
    return dict(id=value['id'], kind='human_ai', status=status, stage=value['stage'],
                error=value['error'], error_code=value['error_code'],
                retryable=admin and status in ('failed', 'cancelled', 'budget_wait'), needs_ack=status == 'uncertain',
                claimable=status in ('ready', 'claimed'), cancellable=admin and status in ('queued', 'running', 'ready', 'budget_wait'),
                scope='server_public', can_control=admin,
                updated_at=value['updated_at'])


def get(c, owner, task_id, admin=False):
    row = c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (task_id,)).fetchone()
    blind.require(row and (admin or row['owner'] == owner or stock.contains(c, task_id)), '找不到此准备任务', 404)
    return row


def status(c, owner, task_id):
    return dict(mode='human_ai', task=public(get(c, owner, task_id)))


def enqueue(c, owner, target, *, automatic=False, plan=None):
    if not automatic:
        ready = stock.candidates(c, owner)
        if ready:
            return ready[0]
        row = c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                        "WHERE t.status IN ('queued','running','budget_wait') ORDER BY t.created_at,t.id LIMIT 1").fetchone()
        if row:
            return row
        unresolved = c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                               "WHERE t.status='uncertain' ORDER BY t.created_at,t.id LIMIT 1").fetchone()
        if unresolved:
            return unresolved
    # Carry pre-queue cases forward too: a new key cannot bypass an unknown bill.
    legacy = c.execute("SELECT bc.* FROM blind_cases bc WHERE bc.owner=? AND NOT EXISTS (SELECT 1 FROM human_ai_tasks t WHERE t.case_id=bc.id) AND EXISTS (SELECT 1 FROM blind_calls b WHERE b.case_id=bc.id AND b.status IN ('sending','uncertain')) LIMIT 1", (owner,)).fetchone()
    if legacy and not automatic:
        return adopt(c, legacy, target)
    blind.require(c.execute("SELECT COUNT(*) FROM human_ai_tasks WHERE status IN ('queued','running','budget_wait')").fetchone()[0] < MAX_PENDING,
                  '准备队列已满，请稍后重试', 429)
    guard = stock.admission(c)
    if guard['reason'] and not automatic:
        blocked = c.execute("SELECT t.* FROM human_ai_tasks t JOIN human_ai_public_tasks p ON p.task_id=t.id "
                            "WHERE t.status IN ('failed','uncertain') ORDER BY t.updated_at DESC,t.id LIMIT 1").fetchone()
        if blocked:
            return blocked
    quota_reason, group = quotas.admission(c, plan)
    blind.require(not quota_reason, '公共库存配额暂缓：' + str(quota_reason), 409)
    blind.require(not guard['reason'] or (group and guard['reason'] == 'failure_backoff'), '公共库存补库暂缓：' + guard['reason'], 429)
    if target is None:
        blind.require(llm.enabled(), '还没有配置大模型，暂时不能生成 AI 对照篇')
        target = blind.snapshot(llm.endpoint())
    tid = uuid.uuid4().hex
    c.execute("INSERT INTO human_ai_tasks(id,owner,status,stage,target,created_at,updated_at) VALUES(?,?,'queued','queued',?,?,?)",
              (tid, owner, blind.encode(target), db.now(), db.now()))
    stock.register(c, tid, 'plan' if automatic else 'reader')
    quotas.register(c, tid, target, group['genre'] if group else None)
    return get(c, owner, tid)


def adopt(c, case, target):
    row = c.execute('SELECT * FROM human_ai_tasks WHERE case_id=?', (case['id'],)).fetchone()
    if row:
        return row
    frozen = case['target'] or blind.encode(target)
    unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (case['id'],)).fetchone()
    claimed = c.execute('SELECT 1 FROM blind_battles WHERE case_id=?', (case['id'],)).fetchone()
    ready = c.execute('SELECT 1 FROM blind_outputs WHERE case_id=? AND target=?', (case['id'], frozen)).fetchone()
    state = 'claimed' if claimed else 'uncertain' if unknown else 'ready' if ready else 'queued'
    tid = uuid.uuid4().hex
    c.execute('INSERT INTO human_ai_tasks(id,owner,status,stage,target,case_id,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
              (tid, case['owner'], state, state, frozen, case['id'], '上次模型结果未知，请管理员核对后恢复。' if unknown else '', db.now(), db.now()))
    if case['protocol'] == blind.VERSION and not case['request_key'].startswith('plot:'):
        c.execute("INSERT OR IGNORE INTO human_ai_public_tasks VALUES(?,'legacy','')", (tid,))
    return get(c, case['owner'], tid)


def request(owner, target, request_key=None):
    # Short durable admission only; source reads and both model calls run in worker.
    with _lock:
        with db.write(), db.connect() as c:
            old = c.execute('SELECT task_id FROM human_ai_requests WHERE owner=? AND request_key=?', (owner, request_key)).fetchone() if request_key else None
            legacy = c.execute('SELECT * FROM blind_cases WHERE owner=? AND request_key=?', (owner, request_key)).fetchone() if request_key and not old else None
            row = get(c, owner, old[0]) if old else adopt(c, legacy, target) if legacy else enqueue(c, owner, target)
            if request_key and not old:
                bound = c.execute('SELECT request_key FROM human_ai_requests WHERE task_id=? AND owner=? ORDER BY rowid LIMIT 1', (row['id'], owner)).fetchone()
                # A new browser key must not mint another charged task while one exists.
                c.execute('INSERT INTO human_ai_requests VALUES(?,?,?)', (owner, request_key, row['id']))
                if bound:
                    request_key = bound[0]
            row = dict(row)
        if request_key and row['status'] in ('ready', 'claimed'):
            with blind.exclusive('human:' + owner):
                if row['status'] in ('ready', 'claimed'):
                    try:
                        validate_remote(row)
                        with db.read() as c:
                            validate_source(c, row)
                    except Exception as exc:
                        fail(row['id'], exc)
                        with db.read() as c:
                            return dict(mode='human_ai', queued=True, task=public(get(c, owner, row['id'])), request_key=request_key)
                result = blind._human_battle(row['case_id'], owner, json.loads(row['target']), prepared=True, task_id=row['id'])
                kick()
                return result
    kick()
    return dict(mode='human_ai', queued=True, task=public(row), request_key=request_key)


def validate_source(c, task):
    if not task['case_id']:
        return
    case = c.execute('SELECT * FROM blind_cases WHERE id=?', (task['case_id'],)).fetchone()
    blind.require(case, '原文记录不可用，请联系管理员', 409)
    source = case['source_ref']
    blind.require(experiments.book_key(source) not in experiments.heldout_books(c), '原文已转为留出用途，准备已停止', 409)
    from .long_context_tasks import safe_source, Error
    try:
        safe_source(c, case['fragment'], 'training', dict(file_id=case['source_file_id'], text_id=case['source_id'],
                    source_hash=case['source_hash'], book_keys=[experiments.book_key(source)]))
    except Error as exc:
        raise auth.AuthError('原文与留出用途冲突，准备已停止：' + str(exc), 409) from exc
    from . import evolution_feedback
    blind.require(not evolution_feedback.intersects_holdout(evolution_feedback.holdout_material(c), case['source_hash'], case['fragment']),
                  '原文已转为留出用途，准备已停止', 409)
    if not case['source_file_id']:
        row = c.execute("SELECT 1 FROM texts t JOIN premises p ON p.id=t.premise_id JOIN variants v ON v.id=t.variant_id WHERE t.id=? AND t.active=1 AND t.archived=0 AND p.active=1 AND v.kind='human' AND v.status='approved'", (case['source_id'],)).fetchone()
        blind.require(row, '公共原文已下线，准备已停止', 409)


def validate_remote(task):
    # No network calls while holding a database connection/lock.
    with db.read() as c:
        row = c.execute('SELECT source_file_id FROM blind_cases WHERE id=?', (task['case_id'],)).fetchone()
    if row and row[0]:
        from . import cloud, cloud_books
        cloud.store.begin_task()
        try:
            item = cloud.store.client.file_info(row[0], ('raw',))
            blind.require(cloud_books.shared_allowed(item), '公共原文已下线或不再符合资格，准备已停止', 409)
        finally:
            cloud.store.end_task()


def check(task_id, *, remote=True, sending=True):
    with db.read() as c:
        row = c.execute('SELECT * FROM human_ai_tasks WHERE id=?', (task_id,)).fetchone()
        if not row or row['status'] != 'running':
            raise generation_control.Paused('准备任务已取消或暂停')
        if time.time() - row['started'] > STAGE_SECONDS:
            raise generation_control.Paused('等待模型超时，请稍后恢复')
        validate_source(c, row)
        from . import human_ai_inventory
        human_ai_inventory.check(c, row, sending=sending)
        if sending:
            quotas.check_send(c,row)
    if remote:
        validate_remote(row)
        check(task_id, remote=False, sending=sending)


def phase(task_id, stage):
    check(task_id)
    with db.write(), db.connect() as c:
        c.execute("UPDATE human_ai_tasks SET stage=?,started=?,updated_at=? WHERE id=? AND status='running'",
                  (stage, time.time(), db.now(), task_id))


def check_budget(c, task_id, messages, max_tokens):
    row = get(c, '', task_id, admin=True)
    blind.require(row['status'] == 'running', '准备任务已取消', 409)
    from . import human_ai_inventory
    human_ai_inventory.check_budget(c, row, messages, max_tokens)
    quotas.check_send(c,row)
    from . import model_governance
    limits = model_governance.settings(c)
    site_used = model_governance.totals(c, db.now()[:10])
    if limits['paused'] or site_used['calls'] >= limits['daily_calls'] or site_used['tokens'] >= limits['daily_tokens']:
        raise human_ai_inventory.BudgetWait('全站模型预算不足或已暂停，等待预算恢复')
    used = c.execute("SELECT COUNT(*),COALESCE(SUM(length(CAST(b.messages AS BLOB))+b.max_tokens),0) FROM blind_calls b JOIN human_ai_tasks t ON t.case_id=b.case_id WHERE b.created_at>=?", (db.now()[:10],)).fetchone()
    reservation = len(blind.encode(messages).encode()) + max_tokens
    if used[0] >= DAILY_CALLS or used[1] + reservation > DAILY_TOKENS:
        raise human_ai_inventory.BudgetWait('今日准备调用预算已用完，UTC次日继续检查')


def control(owner, task_id, action, *, acknowledge=False, admin=False):
    if action != 'cancel' or (admin and acknowledge is True):
        with _worker_lock:
            blind.require(task_id not in _live, '本次调用尚未结束，请等待再恢复', 409)
    with db.write(), db.connect() as c:
        row = get(c, owner, task_id, admin)
        blind.require(admin or not stock.contains(c, task_id), '公共库存任务由管理员维护，读者只记录自己的评测历史', 403)
        if action == 'cancel':
            blind.require(row['status'] != 'claimed', '已经领取的对战不能取消准备', 409)
            blind.require(not c.execute('SELECT 1 FROM blind_battles WHERE case_id=?', (row['case_id'],)).fetchone(), '已经领取的对战不能取消准备', 409)
            unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],)).fetchone()
            # A local acknowledgement cannot prove the remote call terminated or
            # clear site-wide unknown gates. Cancellation keeps its account lease.
            state = 'uncertain' if unknown else 'cancelled'
            c.execute("UPDATE human_ai_tasks SET status=?,stage='cancelled',updated_at=? WHERE id=?", (state, db.now(), task_id))
            if c.execute('SELECT 1 FROM human_ai_inventory_tasks WHERE task_id=?', (task_id,)).fetchone():
                db.set_meta(c, 'human_ai_inventory_optout:' + row['owner'], '1')
        else:
            blind.require(row['status'] in ('failed', 'uncertain', 'cancelled','budget_wait'), '此任务无需恢复', 409)
            blind.require(c.execute("SELECT COUNT(*) FROM human_ai_tasks WHERE status IN ('queued','running','budget_wait')").fetchone()[0] < MAX_PENDING, '准备队列已满，请稍后重试', 429)
            unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],)).fetchone()
            blind.require(not unknown or (admin and acknowledge is True), '上次调用结果未知，需要管理员核对并确认可能重复计费', 409)
            if unknown:
                c.execute("UPDATE blind_calls SET status='acknowledged' WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],))
            if admin and acknowledge is True:
                from . import model_governance
                model_governance.acknowledge_task(c, 'human_ai', [task_id], 'human-ai-retry')
            c.execute("UPDATE human_ai_tasks SET status='queued',stage='queued',error='',error_code='',updated_at=? WHERE id=?", (db.now(), task_id))
            db.set_meta(c, 'human_ai_inventory_optout:' + row['owner'], '0')
    kick()
    with db.read() as c:
        return status(c, row['owner'], task_id)


def fail(task_id, exc):
    from . import logs
    from .human_ai_inventory import BudgetWait
    from .model_governance import Budget
    number = logs.event('human_ai.prepare', error=exc)
    with db.write(), db.connect() as c:
        row = get(c, '', task_id, admin=True)
        case = row['case_id'] or c.execute('SELECT id FROM blind_cases WHERE owner=? AND request_key=?', (row['owner'], 'pool:' + task_id)).fetchone()
        cid = case[0] if case and not isinstance(case, str) else case
        uncertain = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (cid or '',)).fetchone()
        plan = c.execute('SELECT p.spec,p.archived FROM human_ai_plans p JOIN human_ai_plan_tasks l ON l.plan_id=p.id '
                         'WHERE l.task_id=?',(task_id,)).fetchone()
        stopped = plan and (plan['archived'] or not json.loads(plan['spec']).get('enabled'))
        cancelled = row['stage'] == 'cancelled' or (stopped and isinstance(exc,generation_control.Paused))
        state = 'uncertain' if uncertain else 'cancelled' if cancelled else 'budget_wait' if isinstance(exc, (BudgetWait, Budget)) else 'failed'
        reason = '上次模型结果未知；请管理员核对后确认恢复，系统不会自动重发。' if uncertain else (str(exc) if isinstance(exc, (auth.AuthError, generation_control.Paused)) else '准备失败，请稍后重试；若持续失败请联系管理员。')
        if row['stage'] == 'selecting' and isinstance(exc, auth.AuthError) and '公共书库' in str(exc):
            number = 'source_unavailable'
        c.execute("UPDATE human_ai_tasks SET status=?,case_id=?,error=?,error_code=?,updated_at=? WHERE id=? AND status!='cancelled'", (state, cid or '', reason, number, db.now(), task_id))


def process(task_id):
    from . import cloud
    acquired = False
    prior = getattr(generation_control.local, 'human_ai_task', None)
    with _worker_lock:
        _live.add(task_id)
    try:
        if config.STORAGE_BACKEND == 'drive':
            cloud.store.begin_task(); acquired = True
        with db.write(), db.connect() as c:
            row = dict(get(c, '', task_id, admin=True))
            if row['status'] != 'queued':
                return
            c.execute("UPDATE human_ai_tasks SET status='running',stage='selecting',started=?,updated_at=? WHERE id=?", (time.time(), db.now(), task_id))
        generation_control.local.human_ai_task = task_id
        check(task_id)
        with db.read() as c:
            saved = c.execute('SELECT * FROM blind_cases WHERE id=?', (row['case_id'],)).fetchone()
            binding = c.execute('SELECT extraction_snapshot FROM human_ai_plan_tasks WHERE task_id=?', (task_id,)).fetchone()
            group = c.execute('SELECT genre FROM human_ai_public_groups WHERE task_id=?', (task_id,)).fetchone()
        extraction = json.loads(binding[0]) if binding and binding[0] else None
        genre = group[0] if group and group[0] != '*' else None
        case = dict(saved) if saved else blind.select_case(row['owner'], 'pool:' + task_id, json.loads(row['target']), extraction_snapshot=extraction, source_genre=genre)
        with db.write(), db.connect() as c:
            c.execute('UPDATE human_ai_tasks SET case_id=?,updated_at=? WHERE id=?', (case['id'], db.now(), task_id))
            quotas.source_selected(c, task_id, case['id'])
        check(task_id)
        validate_remote(dict(row, case_id=case['id']))
        blind.generate(case, json.loads(row['target']), max_calls=4)
        check(task_id, sending=False)
        with db.write(), db.connect() as c:
            c.execute("UPDATE human_ai_tasks SET status='ready',stage='ready',updated_at=? WHERE id=? AND status='running'", (db.now(), task_id))
    except Exception as exc:
        try:
            fail(task_id, exc)
        except Exception:
            pass  # Unconfirmed storage is never converted to a ready result.
    finally:
        generation_control.local.human_ai_task = prior
        if acquired:
            cloud.store.end_task()
        with _worker_lock:
            _live.discard(task_id)
        _wake.set()


def tick():
    if runtime.paused():
        return False
    from . import human_ai_inventory
    human_ai_inventory.tick()
    with _worker_lock:
        if _live:
            return False
        with db.write(), db.connect() as c:
            # A persisted running row without this process's lease is interrupted.
            for row in c.execute("SELECT id,case_id FROM human_ai_tasks WHERE status='running'").fetchall():
                unknown = c.execute("SELECT 1 FROM blind_calls WHERE case_id=? AND status IN ('sending','uncertain')", (row['case_id'],)).fetchone()
                c.execute("UPDATE human_ai_tasks SET status=?,stage=?,error=?,updated_at=? WHERE id=?", ('uncertain' if unknown else 'queued', 'uncertain' if unknown else 'queued', '服务重启，上次调用结果未知；请管理员核对后恢复。' if unknown else '', db.now(), row['id']))
            row = c.execute("SELECT id FROM human_ai_tasks WHERE status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
        if not row:
            return False
        pool = runtime.background()
        lease = pool.reserve()
        _live.add(row['id'])
        try:
            pool.run(lease, process, row['id'])
        except Exception:
            _live.discard(row['id'])
            raise
    return True


def kick():
    _wake.set()


def start():
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    def loop():
        from . import cloud
        while not _stop.is_set():
            _wake.clear()
            try:
                if config.STORAGE_BACKEND != 'drive' or cloud.store.ready():
                    runtime.periodic(tick)()
            except Exception:
                pass
            _wake.wait(2)
    _thread = threading.Thread(target=loop, daemon=True, name='human-ai-preparation')
    _thread.start()
