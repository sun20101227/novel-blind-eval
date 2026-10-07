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

SCHEMA = """
CREATE TABLE IF NOT EXISTS long_context_runs(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
 request TEXT NOT NULL, source_digest TEXT NOT NULL, model_snapshot TEXT NOT NULL,
 created_at TEXT, updated_at TEXT, error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS long_context_steps(
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, turn INTEGER NOT NULL,
 strategy TEXT NOT NULL, context_snapshot TEXT NOT NULL, compressed_context TEXT NOT NULL,
 prompt TEXT NOT NULL, response TEXT DEFAULT '', result TEXT DEFAULT '{}',
 status TEXT NOT NULL, model_meta TEXT DEFAULT '{}', created_at TEXT,
 UNIQUE(run_id, turn));
CREATE INDEX IF NOT EXISTS ix_long_context_steps_run ON long_context_steps(run_id, turn)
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
            result = llm.chat([{'role': 'user', 'content': prompt}], ep=ep, max_tokens=req['output_limit'], attempts=1)
            elapsed_ms = (time.monotonic() - started) * 1000
            result = textutil.clean(result)
            if not result or _chars(result) > req['output_limit']:
                raise ValueError('模型返回正文为空或超过评测上限')
            meta = getattr(llm._usage, 'last_result', {})
            metrics = _score(req['source'], result, history, history, context, elapsed_ms,
                             getattr(llm._usage, 'last_result', {}) or {})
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
    return {'runs': [dict(r) for r in c.execute('SELECT id,name,status,source_digest,created_at,updated_at,error FROM long_context_runs ORDER BY id DESC LIMIT 50')]}
