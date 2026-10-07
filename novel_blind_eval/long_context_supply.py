"""Fresh, frozen comparisons with bounded generation and new reader evidence."""
import json
import re
import time
import uuid

from . import auth, blind_protocol as blind, config, db, generation_control as control
from . import long_context_arena as arena

SCHEMA = """
CREATE TABLE IF NOT EXISTS long_context_reviews(
 id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
 comparison_id TEXT UNIQUE NOT NULL, baseline_run INTEGER NOT NULL, candidate_run INTEGER NOT NULL,
 manifest TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
 status TEXT NOT NULL DEFAULT 'queued', error TEXT DEFAULT '',
 last_served REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
"""
MAX_ACTIVE = 24


def require(ok, message, status=400):
    if not ok:
        raise auth.AuthError(message, status)


def revision(value):
    require(isinstance(value, dict) and set(value) == {'id', 'revision', 'prompt', 'fingerprint'}, '写法需要 id、revision、prompt 和 fingerprint')
    require(all(isinstance(value[k], str) and 0 < len(value[k]) <= 120 for k in ('id', 'revision')), '写法身份或修订不正确')
    require(isinstance(value['prompt'], str) and 0 < len(value['prompt'].strip()) <= 4000, '写作提示最长 4000 字')
    require(value['fingerprint'] == blind.digest({k: value[k] for k in ('id', 'revision', 'prompt')}), '写法修订指纹不匹配', 409)
    return value


def source_gate(c, source, split, evidence):
    from . import experiments, long_context_tasks
    # Caller-supplied book keys/hashes are never qualifications or exemptions.
    require(isinstance(evidence, dict) and not set(evidence) - {'text_id', 'file_id'}, '来源证据只接受服务端 text_id 或 file_id')
    require(not (evidence.get('text_id') and evidence.get('file_id')), '一次只能绑定一个来源')
    derived = {}
    if evidence.get('text_id'):
        row = c.execute("SELECT t.*,p.source,p.mode FROM texts t JOIN premises p ON p.id=t.premise_id JOIN variants v ON v.id=t.variant_id WHERE t.id=? AND t.active=1 AND t.archived=0 AND p.active=1 AND p.mode='standard' AND v.kind='human' AND v.status='approved'", (evidence['text_id'],)).fetchone()
        require(row and source in (row['full_content'] or row['content']), '公共来源已失效或内容不匹配', 409)
        derived['book_keys'] = [experiments.book_key(row['source'])]
        require(not set(derived['book_keys']) & experiments.heldout_books(c), '公共来源已封存留出', 409)
    if evidence.get('file_id'):
        require(isinstance(evidence['file_id'], str) and 0 < len(evidence['file_id']) <= 200 and config.STORAGE_BACKEND == 'drive', '云端来源不可用')
        derived['file_id'] = evidence['file_id']
    long_context_tasks.safe_source(c, source, split, derived)


def remote_source(req):
    fid = req.get('source_evidence', {}).get('file_id')
    if fid:
        from . import cloud_books, novel
        _, raw = cloud_books.read(fid, shared=True)
        require(req['source'] in novel.decode(raw), '公共来源内容已改变，需重新授权评测', 409)


def request_review(c, body):
    allowed = {'request_key', 'baseline', 'candidate', 'source', 'source_evidence', 'source_authorized',
               'task', 'split', 'model_snapshot', 'strategy', 'turns', 'context_limit', 'output_tokens',
               'max_calls', 'max_tokens', 'seed', 'review_scope', 'minimum_readers', 'axis', 'strategies',
               'memory_model_snapshot', 'memory_output_tokens', 'history_mode', 'reference_chapters'}
    require(isinstance(body, dict) and not set(body) - allowed, '复评包含未知字段')
    key = body.get('request_key')
    require(isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,120}', key), '复评 request_key 必填')
    fingerprint = blind.digest(body)
    old = c.execute('SELECT id,fingerprint FROM long_context_reviews WHERE request_key=?', (key,)).fetchone()
    if old:
        require(old['fingerprint'] == fingerprint, '同一复评请求键的内容不同', 409)
        return evidence(c, old['id'])
    require(body.get('source_authorized') is True, '需明确确认来源使用授权')
    require(isinstance(body.get('task'), str) and body['task'].strip(), '必须冻结共同续写任务')
    baseline, candidate = revision(body.get('baseline')), revision(body.get('candidate'))
    axis = body.get('axis', 'prompt')
    require(axis in ('prompt', 'strategy'), '比较变量不正确')
    if axis == 'prompt':
        require(baseline['fingerprint'] != candidate['fingerprint'] and baseline['prompt'] != candidate['prompt'], '候选提示必须是新修订')
        require('strategies' not in body, '提示比较不得同时改变策略')
        strategies = [body.get('strategy', 'tail')] * 2
    else:
        require(baseline == candidate, '策略比较必须使用同一写法修订')
        strategies = body.get('strategies')
        require(isinstance(strategies, list) and len(strategies) == 2 and len(set(strategies)) == 2, '策略比较需要两种不同策略')
    scope = body.get('review_scope', 'both')
    require(scope in ('chapter', 'overall', 'both'), '送评范围不正确')
    minimum = body.get('minimum_readers', 3)
    require(type(minimum) is int and 1 <= minimum <= 100, '独立读者门槛必须为 1–100')
    require(c.execute("SELECT COUNT(*) FROM long_context_reviews WHERE status NOT IN ('closed','cancelled')").fetchone()[0] < MAX_ACTIVE, '待评容量已满，请先关闭已完成对照', 429)
    cid, rid = uuid.uuid4().hex, uuid.uuid4().hex
    payloads = [dict(body, strategy=s, comparison_id=cid) for s in strategies]
    reqs = [arena._request(p) for p in payloads]
    ev = body.get('source_evidence', {})
    for req in reqs:
        source_gate(c, req['source'], req['split'], ev)
        for text in req.get('reference_chapters', []):
            source_gate(c, text, req['split'], {})
    with db.tx(c):
        ids = []
        for req, descriptor in zip(reqs, (baseline, candidate)):
            run = arena.create(c, req, commit=False)['id']
            req.update(comparison_id=cid, writing_revision=descriptor, source_evidence=ev,
                       source_authorized=True, review_id=rid, comparison_axis=axis, review_scope=scope)
            c.execute('UPDATE long_context_runs SET request=? WHERE id=?', (blind.encode(req), run))
            ids.append(run)
        manifest = dict(axis=axis, baseline=baseline, candidate=candidate, source_digest=arena._digest(reqs[0]['source']),
                        source_evidence=ev, source_authorized=True, task=body['task'], split=reqs[0]['split'],
                        review_scope=scope, minimum_readers=minimum, history_mode=reqs[0].get('history_mode', 'independent_rollout'),
                        model_snapshot=reqs[0]['model_snapshot'], strategies=strategies)
        c.execute('INSERT INTO long_context_reviews(id,request_key,fingerprint,comparison_id,baseline_run,candidate_run,manifest,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                  (rid, key, fingerprint, cid, *ids, blind.encode(manifest), db.now(), db.now()))
    return evidence(c, rid)


def owner(c, run_id):
    return c.execute('SELECT * FROM long_context_reviews WHERE baseline_run=? OR candidate_run=?', (run_id, run_id)).fetchone()


def check_request(c, run_id):
    row = owner(c, run_id)
    if not row:
        return
    if not row['enabled'] or row['status'] in ('cancelled', 'closed', 'needs_review'):
        raise control.Paused('该复评已停止或等待确认')
    req = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (run_id,)).fetchone()[0])
    source_gate(c, req['source'], req['split'], req.get('source_evidence', {}))
    for text in req.get('reference_chapters', []):
        source_gate(c, text, req['split'], {})


def reserve_check(c, run_id, tokens):
    row = owner(c, run_id)
    if not row:
        return
    check_request(c, run_id)
    # Independent local lane cap; the shared resource ledger may impose less.
    used = c.execute('SELECT COUNT(*),COALESCE(SUM(reserved_tokens),0) FROM long_context_calls WHERE created_at>=? AND run_id IN (SELECT baseline_run FROM long_context_reviews UNION SELECT candidate_run FROM long_context_reviews)', (db.now()[:10],)).fetchone()
    require(used[0] < 200 and used[1] + tokens <= 2000000, '复评通道每日预算不足', 429)


def action(c, rid, operation, acknowledge=False):
    row = c.execute('SELECT * FROM long_context_reviews WHERE id=?', (rid,)).fetchone()
    require(row, '复评不存在', 404)
    require(operation in ('pause', 'resume', 'cancel', 'close'), '复评操作不正确')
    with db.tx(c):
        if operation == 'resume':
            require(row['status'] not in ('closed', 'cancelled'), '已关闭复评不能重启', 409)
            for run in (row['baseline_run'], row['candidate_run']):
                arena.retry(c, run, acknowledge)
                c.execute("UPDATE long_context_calls SET status='acknowledged',acknowledged_at=? WHERE run_id=? AND status='rejected'", (db.now(), run))
            c.execute("UPDATE long_context_reviews SET enabled=1,status='queued',error='',updated_at=? WHERE id=?", (db.now(), rid))
        else:
            state = {'pause': 'paused', 'cancel': 'cancelled', 'close': 'closed'}[operation]
            c.execute('UPDATE long_context_reviews SET enabled=0,status=?,updated_at=? WHERE id=?', (state, db.now(), rid))
    return evidence(c, rid)


def process(rid):
    from . import long_context_review
    with db.read() as c:
        row = c.execute('SELECT * FROM long_context_reviews WHERE id=?', (rid,)).fetchone()
        if not row or not row['enabled']:
            return
        runs = [dict(c.execute('SELECT * FROM long_context_runs WHERE id=?', (run,)).fetchone()) for run in (row['baseline_run'], row['candidate_run'])]
    pending = sorted((r for r in runs if r['status'] != 'finished'), key=lambda r: r['id'])
    if pending:
        # Alternate chapters between both arms, not an entire run at a time.
        with db.read() as c:
            pending.sort(key=lambda r: c.execute("SELECT COUNT(*) FROM long_context_steps WHERE run_id=? AND status='succeeded'", (r['id'],)).fetchone()[0])
        run = pending[0]
        with db.write(), db.connect() as c:
            check_request(c, run['id'])
            require(not c.execute("SELECT 1 FROM long_context_calls WHERE run_id=? AND status IN ('sending','uncertain','rejected')", (run['id'],)).fetchone(), '有未确认或拒绝调用，需明确恢复', 409)
            require(run['status'] not in ('failed', 'paused', 'pause_requested'), '需明确恢复复评', 409)
            c.execute("UPDATE long_context_runs SET status='queued' WHERE id=?", (run['id'],))
        remote_source(json.loads(run['request']))
        arena.run(run['id'], step_limit=1)
    with db.write(), db.connect() as c:
        current = c.execute('SELECT * FROM long_context_reviews WHERE id=?', (rid,)).fetchone()
        if current['enabled'] and all(c.execute("SELECT 1 FROM long_context_runs WHERE id=? AND status='finished'", (run,)).fetchone() for run in (row['baseline_run'], row['candidate_run'])):
            for run in (row['baseline_run'], row['candidate_run']):
                check_request(c, run)
            long_context_review.publish(c, row['comparison_id'])
            c.execute("UPDATE long_context_reviews SET status='awaiting_reviews',error='',updated_at=? WHERE id=?", (db.now(), rid))


def unit(rid):
    from . import cloud
    acquired = False
    try:
        if config.STORAGE_BACKEND == 'drive':
            cloud.store.begin_task(); acquired = True
        control.guard()
        process(rid)
    except Exception as exc:
        from . import logs
        code = logs.event('long_context.review', error=exc)
        with db.write(), db.connect() as c:
            c.execute("UPDATE long_context_reviews SET status='needs_review',error=?,updated_at=? WHERE id=? AND enabled=1", ('generation_or_source_requires_review:' + str(code), db.now(), rid))
    finally:
        if acquired:
            cloud.store.end_task()


def evidence(c, rid):
    row = c.execute('SELECT * FROM long_context_reviews WHERE id=?', (rid,)).fetchone()
    require(row, '复评不存在', 404)
    manifest = json.loads(row['manifest'])
    result = dict(review_id=rid, comparison_id=row['comparison_id'], run_ids=[row['baseline_run'], row['candidate_run']],
                  status=row['status'], enabled=bool(row['enabled']), error=row['error'], split=manifest['split'], axis=manifest['axis'],
                  baseline_fingerprint=manifest['baseline']['fingerprint'], candidate_fingerprint=manifest['candidate']['fingerprint'],
                  manifest_fingerprint=blind.digest(manifest), minimum_readers=manifest['minimum_readers'],
                  history_mode=manifest['history_mode'], fresh_only=True, automatic_quality_claim=False)
    for label, turn_condition in (('chapters', 's.turn>=0'), ('overall', 's.turn=-1')):
        turns = json.loads(c.execute('SELECT request FROM long_context_runs WHERE id=?', (row['baseline_run'],)).fetchone()[0])['turns']
        rows = c.execute(f"SELECT i.participant,s.run_id,AVG(s.total) score FROM long_context_reader_scores s JOIN long_context_review_issues i ON i.id=s.issue_id WHERE i.comparison_id=? AND i.ballot!='' AND s.run_id IN (?,?) AND {turn_condition} GROUP BY i.participant,s.run_id HAVING COUNT(DISTINCT s.turn)=?", (row['comparison_id'], row['baseline_run'], row['candidate_run'], turns if label == 'chapters' else 1)).fetchall()
        paired = {}
        for item in rows:
            paired.setdefault(item['participant'], {})[item['run_id']] = item['score']
        complete = [v for v in paired.values() if len(v) == 2]
        result[label] = dict(independent_readers=len(complete), baseline_mean=arena._mean([v[row['baseline_run']] for v in complete]),
                             candidate_mean=arena._mean([v[row['candidate_run']] for v in complete]),
                             paired_delta=arena._mean([v[row['candidate_run']] - v[row['baseline_run']] for v in complete]))
    scope = manifest['review_scope']
    needed = ['chapters', 'overall'] if scope == 'both' else ['chapters' if scope == 'chapter' else 'overall']
    result['ready_for_decision'] = row['status'] in ('awaiting_reviews', 'closed') and all(result[k]['independent_readers'] >= manifest['minimum_readers'] for k in needed)
    result['usable_for_training'] = result['ready_for_decision'] and manifest['split'] == 'training'
    return result
