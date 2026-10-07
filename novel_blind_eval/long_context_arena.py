"""Bounded, repeatable long-context writing experiments.

This is a research lane, separate from public arena scores.  It stores the
exact model snapshot, prompt, context snapshot and compression strategy for
each turn.  Source text is bounded before it reaches a model and a failed run
can be explicitly retried from its durable step checkpoints.
"""
import hashlib
import json
import re
import time

from . import db, llm, models, textutil

MAX_SOURCE_CHARS = 20000
MAX_CONTEXT_CHARS = 8000
MAX_TURNS = 8
MAX_OUTPUT_CHARS = 5000
STRATEGIES = ('tail', 'rolling_summary', 'hierarchical', 'character_memory', 'event_memory', 'retrieval')
DIMENSIONS = ('causality', 'motivation', 'foreshadowing', 'timeline')

SCHEMA = """
CREATE TABLE IF NOT EXISTS long_context_runs(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
 request TEXT NOT NULL, source_digest TEXT NOT NULL, model_snapshot TEXT NOT NULL,
 retry_count INTEGER NOT NULL DEFAULT 0,
 created_at TEXT, updated_at TEXT, error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS long_context_steps(
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, turn INTEGER NOT NULL,
 strategy TEXT NOT NULL, context_snapshot TEXT NOT NULL, compressed_context TEXT NOT NULL,
 prompt TEXT NOT NULL, response TEXT DEFAULT '', result TEXT DEFAULT '{}',
 status TEXT NOT NULL, model_meta TEXT DEFAULT '{}', created_at TEXT,
 UNIQUE(run_id, turn));
CREATE INDEX IF NOT EXISTS ix_long_context_steps_run ON long_context_steps(run_id, turn)
;
CREATE TABLE IF NOT EXISTS long_context_scores(
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, turn INTEGER NOT NULL,
 causality INTEGER NOT NULL, motivation INTEGER NOT NULL,
 foreshadowing INTEGER NOT NULL, timeline INTEGER NOT NULL,
 total REAL NOT NULL, scorer TEXT NOT NULL DEFAULT 'admin', created_at TEXT,
 UNIQUE(run_id, turn));
CREATE INDEX IF NOT EXISTS ix_long_context_scores_run ON long_context_scores(run_id, turn)
"""


def _chars(value):
    return textutil.nchars(value or '')


def _bounded(value, limit, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label}不能为空')
    value = value.strip()
    if _chars(value) > limit:
        raise ValueError(f'{label}超过{limit}字限制')
    return value


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _request(data):
    if not isinstance(data, dict):
        raise ValueError('评测参数格式不正确')
    name = _bounded(str(data.get('name') or '长上下文研究'), 100, '实验名称')
    source = _bounded(data.get('source'), MAX_SOURCE_CHARS, '源文本')
    turns = data.get('turns', 3)
    if type(turns) is not int or not 1 <= turns <= MAX_TURNS:
        raise ValueError(f'轮数必须在 1–{MAX_TURNS} 之间')
    strategy = data.get('strategy', 'tail')
    if strategy not in STRATEGIES:
        raise ValueError('上下文压缩策略不支持')
    task = _bounded(str(data.get('task') or '接着前文写下一段，并保持人物、时间线和伏笔一致。'), 2000, '续写任务')
    snapshot = data.get('model_snapshot')
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot or '{}')
    if not isinstance(snapshot, dict) or not snapshot.get('model'):
        raise ValueError('必须提供固定的 model_snapshot')
    return dict(name=name, source=source, turns=turns, strategy=strategy, task=task,
                model_snapshot=snapshot, context_limit=MAX_CONTEXT_CHARS,
                output_limit=MAX_OUTPUT_CHARS, schema_version=1)


def _tail(text, limit):
    return textutil.tail_chars(text, limit)


def _paragraphs(history):
    return [part.strip() for part in re.split(r'\n\s*\n+', history) if part.strip()]


def _keywords(text):
    return set(re.findall(r'[\u4e00-\u9fff]{2,8}|[A-Za-z]{2,}', text or ''))


def _memory(history, limit, markers):
    parts = _paragraphs(history)
    selected = [part for part in parts if any(marker in part for marker in markers)]
    return _tail('\n\n'.join(selected[-8:] or parts[-4:]), limit)


def _compress(history, strategy, limit, task=''):
    if strategy == 'tail':
        return _tail(history, limit)
    if strategy == 'hierarchical':
        parts = _paragraphs(history)
        head = parts[:2]
        tail = parts[-4:]
        return _tail('\n\n'.join(head + (["……（中间内容已压缩）"] if len(parts) > 6 else []) + tail), limit)
    if strategy == 'character_memory':
        return _tail('【人物记忆】\n' + _memory(history, limit, ('“', '”', '说', '问', '她', '他', '我')), limit)
    if strategy == 'event_memory':
        return _tail('【事件记忆】\n' + _memory(history, limit, ('发现', '决定', '走', '拿', '回', '打开', '发生', '因此')), limit)
    if strategy == 'retrieval':
        query = _keywords(task)
        parts = _paragraphs(history)
        ranked = sorted(enumerate(parts), key=lambda item: (len(query & _keywords(item[1])), item[0]), reverse=True)
        picked = [part for _, part in ranked[:8]]
        return _tail('【检索上下文】\n' + '\n\n'.join(picked), limit)
    # The rolling summary is deliberately deterministic and does not call a
    # second model: it records what was retained and avoids hidden token use.
    return _tail('【滚动上下文】\n' + history, limit)


def _score(source, response, prior, context, compressed, elapsed_ms, usage):
    """Transparent research metrics, never a public ranking score."""
    response = response or ''
    prior_words = _keywords(prior or source)
    response_words = _keywords(response)
    contradiction_pairs = (('活着', '死了'), ('打开', '关闭'), ('回来', '离开'), ('有', '没有'))
    contradiction_markers = sum(int(a in response and b in response) for a, b in contradiction_pairs)
    return dict(chars=_chars(response), source_chars=_chars(source), context_chars=_chars(context),
                compressed_chars=_chars(compressed), compression_ratio=round(_chars(compressed) / max(1, _chars(context)), 4),
                repeated_80=any(response[i:i + 80] in source for i in range(0, max(0, len(response) - 80), 80)),
                continuity_hint=bool(prior and any(word in response for word in ('因为', '于是', '仍然', '却'))),
                character_consistency_hints=len(prior_words & response_words),
                foreshadowing_recall_hints=len(_keywords(source) & response_words),
                contradiction_markers=contradiction_markers,
                elapsed_ms=round(elapsed_ms, 2),
                input_tokens=int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0),
                output_tokens=int(usage.get('completion_tokens') or usage.get('output_tokens') or 0),
                total_tokens=int(usage.get('total_tokens') or 0))


def create(c, data):
    req = _request(data)
    with db.tx(c):
        rid = c.execute("INSERT INTO long_context_runs(name,status,request,source_digest,model_snapshot,created_at,updated_at) VALUES(?,?,?, ?,?,?,?)",
                        (req['name'], 'queued', json.dumps(req, ensure_ascii=False), _digest(req['source']),
                         json.dumps(req['model_snapshot'], ensure_ascii=False), db.now(), db.now())).lastrowid
    return {'id': rid, 'status': 'queued', 'strategy': req['strategy'], 'turns': req['turns']}


def _run(run_id):
    with db.connect() as c:
        row = c.execute('SELECT * FROM long_context_runs WHERE id=?', (run_id,)).fetchone()
    if not row:
        raise ValueError('研究任务不存在')
    req = json.loads(row['request'])
    snap = req['model_snapshot']
    ep = models.resolve({'model_snapshot': snap})
    with db.write(), db.connect() as c:
        c.execute("UPDATE long_context_runs SET status='running',error='',updated_at=? WHERE id=?", (db.now(), run_id))
    history = req['source']
    try:
        for turn in range(req['turns']):
            with db.connect() as c:
                done = c.execute('SELECT response FROM long_context_steps WHERE run_id=? AND turn=? AND status=\'succeeded\'', (run_id, turn)).fetchone()
            if done:
                response = done['response']
                history += '\n\n' + response
                continue
            context = _compress(history, req['strategy'], req['context_limit'], req['task'])
            prompt = f"【上下文快照】\n{context}\n\n【任务】\n{req['task']}\n这是第 {turn + 1}/{req['turns']} 轮，只输出正文。"
            started = time.monotonic()
            llm._usage.last_result = {}
            result = llm.chat([{'role': 'user', 'content': prompt}], ep=ep, max_tokens=req['output_limit'], attempts=1)
            elapsed_ms = (time.monotonic() - started) * 1000
            result = textutil.clean(result)
            if not result or _chars(result) > req['output_limit']:
                raise ValueError('模型返回正文为空或超过评测上限')
            meta = getattr(llm._usage, 'last_result', {})
            metrics = _score(req['source'], result, history, history, context, elapsed_ms, meta or {})
            with db.write(), db.connect() as c:
                c.execute("INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,result,status,model_meta,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (run_id, turn, req['strategy'], history, context, prompt, result, json.dumps(metrics, ensure_ascii=False), 'succeeded', json.dumps(meta, ensure_ascii=False), db.now()))
            history += '\n\n' + result
        with db.write(), db.connect() as c:
            c.execute("UPDATE long_context_runs SET status='finished',updated_at=? WHERE id=?", (db.now(), run_id))
    except Exception as exc:
        with db.write(), db.connect() as c:
            c.execute("UPDATE long_context_runs SET status='failed',error=?,updated_at=? WHERE id=?", (str(exc)[:400], db.now(), run_id))
        raise
    return get(run_id)


def run(run_id):
    return _run(int(run_id))


def retry(c, run_id):
    row = c.execute('SELECT status FROM long_context_runs WHERE id=?', (int(run_id),)).fetchone()
    if not row:
        raise ValueError('研究任务不存在')
    if row['status'] == 'running':
        raise ValueError('研究任务正在运行')
    with db.tx(c):
        c.execute("UPDATE long_context_runs SET status='queued',retry_count=COALESCE(retry_count,0)+1,updated_at=? WHERE id=?", (db.now(), int(run_id)))
    return {'id': int(run_id), 'status': 'queued'}


def get(run_id):
    with db.connect() as c:
        row = c.execute('SELECT * FROM long_context_runs WHERE id=?', (int(run_id),)).fetchone()
        if not row:
            raise ValueError('研究任务不存在')
        steps = db.rows(c.execute('SELECT turn,strategy,context_snapshot,compressed_context,response,result,status,model_meta FROM long_context_steps WHERE run_id=? ORDER BY turn', (int(run_id),)))
    out = dict(row)
    out['request'] = json.loads(out['request']); out['model_snapshot'] = json.loads(out['model_snapshot']); out['steps'] = [dict(x, result=json.loads(x['result'] or '{}'), model_meta=json.loads(x['model_meta'] or '{}')) for x in steps]
    return out


def listing(c):
    return dashboard(c)


def _score_value(value, label):
    if type(value) is not int or not 0 <= value <= 5:
        raise ValueError(f'{label}评分必须是 0–5 的整数')
    return value


def score(c, run_id, turn, data, scorer='admin'):
    """Save a human logic score without returning any source or model data."""
    try:
        run_id, turn = int(run_id), int(turn)
    except (TypeError, ValueError):
        raise ValueError('评测轮次不正确') from None
    row = c.execute('SELECT request FROM long_context_runs WHERE id=?', (run_id,)).fetchone()
    if not row:
        raise ValueError('研究任务不存在')
    request = json.loads(row['request'])
    if turn < 0 or turn >= request['turns']:
        raise ValueError('评测轮次不存在')
    step = c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (run_id, turn)).fetchone()
    if not step:
        raise ValueError('只能为已完成的轮次评分')
    values = [_score_value((data or {}).get(key), key) for key in DIMENSIONS]
    total = round(sum(values) / len(values), 4)
    with db.tx(c):
        c.execute("INSERT INTO long_context_scores(run_id,turn,causality,motivation,foreshadowing,timeline,total,scorer,created_at) VALUES(?,?,?,?,?,?,?,?,?) "
                  "ON CONFLICT(run_id,turn) DO UPDATE SET causality=excluded.causality,motivation=excluded.motivation,foreshadowing=excluded.foreshadowing,timeline=excluded.timeline,total=excluded.total,scorer=excluded.scorer,created_at=excluded.created_at",
                  (run_id, turn, *values, total, str(scorer or 'admin')[:80], db.now()))
    return {'run_id': run_id, 'turn': turn, 'dimensions': dict(zip(DIMENSIONS, values)), 'total': total}


def _mean(values):
    return round(sum(values) / len(values), 4) if values else None


def _safe_result(value):
    try:
        result = json.loads(value or '{}') if isinstance(value, str) else value
    except (TypeError, ValueError):
        result = {}
    return result if isinstance(result, dict) else {}


def dashboard(c, run_id=None):
    """Return only aggregate, de-identified long-context research metrics."""
    args = []
    where = ''
    if run_id not in (None, ''):
        try:
            args.append(int(run_id))
        except (TypeError, ValueError):
            raise ValueError('研究任务不存在') from None
        where = ' WHERE r.id=?'
    runs = db.rows(c.execute(
        'SELECT r.id,r.status,r.request,COALESCE(r.retry_count,0) retry_count '
        'FROM long_context_runs r' + where + ' ORDER BY r.id DESC LIMIT 100', args))
    if run_id not in (None, '') and not runs:
        raise ValueError('研究任务不存在')
    ids = [r['id'] for r in runs]
    if not ids:
        return {'dimensions': list(DIMENSIONS), 'strategies': [], 'runs': [], 'redacted': True}
    placeholders = ','.join('?' * len(ids))
    steps = db.rows(c.execute(
        f"SELECT run_id,turn,result,status FROM long_context_steps WHERE run_id IN ({placeholders}) ORDER BY run_id,turn", ids))
    scores = db.rows(c.execute(
        f"SELECT run_id,turn,causality,motivation,foreshadowing,timeline,total FROM long_context_scores WHERE run_id IN ({placeholders})", ids))
    step_by_run = {}
    for step in steps:
        step_by_run.setdefault(step['run_id'], []).append(step)
    score_by_run = {}
    for item in scores:
        score_by_run.setdefault(item['run_id'], {})[item['turn']] = item

    summaries = []
    grouped = {}
    for row in runs:
        req = _safe_result(row['request'])
        strategy = req.get('strategy') if req.get('strategy') in STRATEGIES else 'unknown'
        rows = step_by_run.get(row['id'], [])
        succeeded = [x for x in rows if x['status'] == 'succeeded']
        metrics = [_safe_result(x['result']) for x in succeeded]
        scored = list(score_by_run.get(row['id'], {}).values())
        continuity = [bool(x.get('continuity_hint')) for x in metrics if 'continuity_hint' in x]
        non_repeated = [not bool(x.get('repeated_80')) for x in metrics if 'repeated_80' in x]
        recovered = row['retry_count'] > 0 and row['status'] == 'finished'
        retry_alert = {'level': 'warning' if row['retry_count'] and not recovered else ('info' if row['retry_count'] else 'none'),
                       'code': 'retry_recovered' if recovered else ('retry_pending' if row['retry_count'] else ''),
                       'retry_count': row['retry_count'], 'recovered': recovered}
        summary = {
            'run_id': row['id'], 'strategy': strategy, 'status': row['status'],
            'turns': req.get('turns', 0), 'completed_turns': len(succeeded),
            'retry_count': row['retry_count'], 'recovered': recovered,
            'retry_alert': retry_alert,
            'scored_steps': len(scored),
            'scores': [{'turn': item['turn'], 'dimensions': {key: item[key] for key in DIMENSIONS}, 'total': item['total']} for item in sorted(scored, key=lambda x: x['turn'])],
            'consistency': {'continuity_rate': _mean([int(x) for x in continuity]),
                            'non_repetition_rate': _mean([int(x) for x in non_repeated]),
                            'observed_steps': max(len(continuity), len(non_repeated))},
        }
        summaries.append(summary)
        group = grouped.setdefault(strategy, {'runs': [], 'scores': [], 'continuity': [], 'non_repetition': []})
        group['runs'].append(row)
        group['scores'].extend(scored)
        group['continuity'].extend(int(x) for x in continuity)
        group['non_repetition'].extend(int(x) for x in non_repeated)

    strategies = []
    for strategy in STRATEGIES:
        group = grouped.get(strategy, {'runs': [], 'scores': [], 'continuity': [], 'non_repetition': []})
        group_runs = group['runs']
        scored = group['scores']
        retried = [x for x in group_runs if x['retry_count'] > 0]
        recovered = [x for x in retried if x['status'] == 'finished']
        logic = {key: _mean([x[key] for x in scored]) for key in DIMENSIONS}
        logic['total'] = _mean([x['total'] for x in scored])
        strategies.append({
            'strategy': strategy,
            'runs': len(group_runs),
            'finished_runs': sum(x['status'] == 'finished' for x in group_runs),
            'failed_runs': sum(x['status'] == 'failed' for x in group_runs),
            'retried_runs': len(retried), 'recovered_runs': len(recovered),
            'recovery_rate': _mean([int(x['status'] == 'finished') for x in retried]),
            'retry_alerts': {'level': 'warning' if len(retried) != len(recovered) else ('info' if retried else 'none'),
                            'recovered': len(recovered), 'pending': len(retried) - len(recovered)},
            'completed_turns': sum(sum(step['status'] == 'succeeded' for step in step_by_run.get(x['id'], [])) for x in group_runs),
            'scored_steps': len(scored), 'logic': logic,
            'consistency': {
                'continuity_rate': _mean(group['continuity']),
                'non_repetition_rate': _mean(group['non_repetition']),
                'observed_steps': max(len(group['continuity']), len(group['non_repetition'])),
            },
        })
    return {'dimensions': list(DIMENSIONS), 'strategies': strategies, 'runs': summaries, 'redacted': True}
