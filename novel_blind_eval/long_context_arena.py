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
import uuid
import math
from contextlib import nullcontext

from . import db, llm, logs, models, textutil, blind_protocol, generation_control, runtime

MAX_SOURCE_CHARS = 20000
MAX_CONTEXT_CHARS = 8000
MAX_TURNS = 8
MAX_OUTPUT_CHARS = 5000
MAX_FULL_CONTEXT_CHARS = 60000
STRATEGIES = ('full', 'tail', 'rolling_summary', 'hierarchical', 'character_memory', 'event_memory', 'retrieval')
from .long_context_memory import STRATEGIES as MODEL_STRATEGIES
ALL_STRATEGIES = STRATEGIES + MODEL_STRATEGIES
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
;
CREATE TABLE IF NOT EXISTS long_context_calls(
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, turn INTEGER NOT NULL,
 status TEXT NOT NULL, reserved_tokens INTEGER NOT NULL, prompt TEXT NOT NULL,
 response TEXT DEFAULT '', model_meta TEXT DEFAULT '{}', elapsed_ms REAL DEFAULT 0,
 created_at TEXT, acknowledged_at TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_long_context_calls_run ON long_context_calls(run_id,turn)
"""


def _chars(value):
    return textutil.nchars(value or '')


def _bounded(value, limit, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label}不能为空')
    value = value.strip()
    if len(value) > limit:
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
    if strategy not in ALL_STRATEGIES:
        raise ValueError('上下文压缩策略不支持')
    task = _bounded(str(data.get('task') or '接着前文写下一段，并保持人物、时间线和伏笔一致。'), 2000, '续写任务')
    snapshot = data.get('model_snapshot')
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot or '{}')
    if not isinstance(snapshot, dict) or not snapshot.get('model'):
        raise ValueError('必须提供固定的 model_snapshot')
    if set(snapshot) - {'group_id', 'profile_id', 'revision', 'endpoint_revision', 'base_url', 'protocol', 'model', 'parameters'}:
        raise ValueError('模型快照只能包含身份和参数，不能包含密钥')
    memory_snapshot = data.get('memory_model_snapshot') or snapshot
    if not isinstance(memory_snapshot, dict) or not memory_snapshot.get('model') or set(memory_snapshot) - {'group_id', 'profile_id', 'revision', 'endpoint_revision', 'base_url', 'protocol', 'model', 'parameters'}:
        raise ValueError('记忆模型快照不正确或包含密钥')
    memory_tokens = data.get('memory_output_tokens', 1000)
    if type(memory_tokens) is not int or not 100 <= memory_tokens <= 4000:
        raise ValueError('记忆输出上限必须是 100–4000 token')
    history_mode = data.get('history_mode', 'independent_rollout')
    references = data.get('reference_chapters', [])
    if history_mode not in ('independent_rollout', 'fixed_history') or not isinstance(references, list):
        raise ValueError('历史比较模式不正确')
    if history_mode == 'fixed_history':
        if len(references) != turns - 1:
            raise ValueError('固定历史须为后续每轮提供共同参考章节')
        references = [_bounded(x, MAX_OUTPUT_CHARS, '共同参考章节') for x in references]
    elif references:
        raise ValueError('独立续写模式不能传入共同参考章节')
    limits = {}
    for key, default, low, high in (('context_limit', MAX_CONTEXT_CHARS, 200, MAX_FULL_CONTEXT_CHARS if strategy == 'full' else MAX_CONTEXT_CHARS),
                                   ('output_tokens', 5000, 100, 8000), ('max_calls', turns * 2, 1, 32),
                                   ('max_tokens', 500000, 100, 2000000), ('seed', 17, 0, 2**31-1)):
        value = data.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{key}必须是 {low}–{high} 的整数')
        limits[key] = value
    split = data.get('split', 'evaluation')
    if split not in ('training', 'evaluation'):
        raise ValueError('实验划分必须为 training 或 evaluation')
    pricing = data.get('pricing')
    if pricing is not None:
        if not isinstance(pricing, dict) or set(pricing) != {'input_per_million', 'output_per_million'} or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in pricing.values()):
            raise ValueError('价格必须是每百万 token 的非负单价')
    return dict(name=name, source=source, turns=turns, strategy=strategy, task=task,
                model_snapshot=snapshot, **limits, split=split, pricing=pricing,
                comparison_id=str(data.get('comparison_id') or '')[:80],
                memory_model_snapshot=memory_snapshot, memory_output_tokens=memory_tokens,
                history_mode=history_mode, reference_chapters=references,
                output_limit=MAX_OUTPUT_CHARS, schema_version=3,
                strategy_version='model-memory-citations-v1' if strategy in MODEL_STRATEGIES else 'extractive-v2')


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
    if strategy == 'full':
        if len(history) > limit:
            raise ValueError('完整上下文超过配置容量，未截断且未调用模型；请提高容量或另建压缩实验')
        return history
    if strategy == 'tail':
        return history[-limit:]
    parts = _paragraphs(history)
    sentences = [re.split(r'(?<=[。！？.!?])', p)[0] for p in parts]
    if strategy == 'rolling_summary':
        # Extractive summaries retain evidence from earlier chapters; they are
        # deliberately labelled, not presented as learned semantic summaries.
        summary = '\n'.join(dict.fromkeys(sentences[:-2]))[:limit // 2]
        return ('【前章摘录摘要】\n' + summary + '\n【最近正文】\n' + history[-limit // 2:])[:limit]
    if strategy == 'hierarchical':
        levels = sentences
        while len('\n'.join(levels)) > limit // 2 and len(levels) > 1:
            levels = [levels[i][:200] for i in range(0, len(levels), 2)]
        return ('【分层摘录】\n' + '\n'.join(levels)[:limit // 2] + '\n【最近正文】\n' + history[-limit // 2:])[:limit]
    if strategy == 'character_memory':
        records = [{'paragraph': i + 1, 'evidence': p[:250]} for i, p in enumerate(parts) if any(m in p for m in ('“', '说', '问', '她', '他', '我'))]
        return _structured_context('人物证据记忆', records, history, limit)
    if strategy == 'event_memory':
        records = [{'sequence': i + 1, 'evidence': p[:250]} for i, p in enumerate(parts) if any(m in p for m in ('发现', '决定', '走', '拿', '回', '打开', '发生', '因此'))]
        return _structured_context('事件证据记忆', records, history, limit)
    if strategy == 'retrieval':
        query = _keywords(task)
        parts = _paragraphs(history)
        ranked = sorted(enumerate(parts), key=lambda item: (len(query & _keywords(item[1])), item[0]), reverse=True)
        picked = [part for _, part in ranked[:8]]
        return ('【关键词检索上下文】\n' + '\n\n'.join(picked))[:limit]
    raise ValueError('未知上下文策略')


def _structured_context(label, records, history, limit):
    selected = []
    for record in records:
        if len(json.dumps(selected + [record], ensure_ascii=False)) > limit // 2:
            break
        selected.append(record)
    return (f'【{label}（启发式摘录）】\n' + json.dumps(selected, ensure_ascii=False) + '\n【最近正文】\n' + history[-limit // 3:])[:limit]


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


def create(c, data, *, commit=True):
    req = _request(data)
    from .long_context_tasks import safe_source
    for material in [req['source'], *req['reference_chapters']]:
        safe_source(c, material, req['split'])
    for row in c.execute('SELECT request FROM long_context_runs WHERE source_digest=?', (_digest(req['source']),)):
        if json.loads(row['request']).get('split', 'evaluation') != req['split']:
            raise ValueError('同源文本不能同时用于训练与留出评测')
    with (db.tx(c) if commit else nullcontext()):
        rid = c.execute("INSERT INTO long_context_runs(name,status,request,source_digest,model_snapshot,created_at,updated_at) VALUES(?,?,?, ?,?,?,?)",
                        (req['name'], 'queued', json.dumps(req, ensure_ascii=False), _digest(req['source']),
                         json.dumps(req['model_snapshot'], ensure_ascii=False), db.now(), db.now())).lastrowid
    return {'id': rid, 'status': 'queued', 'strategy': req['strategy'], 'turns': req['turns']}


def create_comparison(c, data):
    comparison_id = uuid.uuid4().hex
    strategies = data.get('strategies', list(STRATEGIES))
    if not isinstance(strategies, list) or not 2 <= len(strategies) <= len(ALL_STRATEGIES) or len(set(strategies)) != len(strategies):
        raise ValueError('请选择至少两种不同策略')
    payloads = [dict(data, strategy=strategy, comparison_id=comparison_id,
                     context_limit=data.get('full_context_limit', MAX_FULL_CONTEXT_CHARS) if strategy == 'full' else data.get('context_limit', MAX_CONTEXT_CHARS)) for strategy in strategies]
    for payload in payloads:
        _request(payload)
    with db.tx(c):
        runs = [create(c, payload, commit=False) for payload in payloads]
    return {'comparison_id': comparison_id, 'runs': runs}


def model_call(run_id, turn, req, prompt, ep, *, structured=False):
    if structured:
        return _model_part(run_id, turn, req, prompt, ep, structured=True)
    parts = []
    def part(index, messages):
        # Normal chapter/topic/memory keys stay unchanged. Continuations occupy
        # a disjoint positive range, still counted by all existing run/plan caps.
        key = turn if not index else 1000000 + (turn + 1) * 3 + index
        result, meta, elapsed = _model_part(run_id, key, req, prompt, ep,
                                          messages=messages, phase_turn=turn)
        llm._usage.last_result = meta
        parts.append((meta, elapsed))
        return result
    result = llm.write_to_length([dict(role='user', content=prompt)], None, req['output_tokens'], part_call=part)
    if len(result) > req['output_limit']:
        raise ValueError('模型返回正文超过评测上限')
    meta = dict(parts[-1][0])
    if len(parts) > 1:
        meta['usage'] = {key: sum((p.get('usage') or {}).get(key, 0) or 0 for p, _ in parts)
                         for key in ('input_tokens', 'output_tokens', 'prompt_tokens', 'completion_tokens', 'total_tokens')}
        meta['continuations'] = len(parts) - 1
    return result, meta, sum(elapsed for _, elapsed in parts)


def _model_part(run_id, turn, req, prompt, ep, *, structured=False, messages=None, phase_turn=None):
    from .long_context_tasks import mark_phase
    mark_phase(run_id, 'memory' if structured else 'topic' if (turn if phase_turn is None else phase_turn) == -1 else 'chapter')
    messages = messages or [{'role': 'user', 'content': prompt}]
    prompt = prompt if len(messages) == 1 else json.dumps(messages, ensure_ascii=False)
    output_tokens = req.get('output_tokens', 5000)
    reserve = len(prompt.encode('utf-8')) + output_tokens
    generation_control.guard()
    with db.write(), db.connect() as c:
        from .long_context_tasks import safe_source
        for material in [req['source'], *req.get('reference_chapters', [])]:
            safe_source(c, material, req['split'], req.get('source_evidence'))
        if c.execute("SELECT 1 FROM long_context_calls WHERE run_id=? AND turn=? AND status IN ('sending','uncertain')", (run_id, turn)).fetchone():
            raise ValueError('上次调用结果未确认，须确认可能重复计费后恢复')
        saved = c.execute("SELECT * FROM long_context_calls WHERE run_id=? AND turn=? AND status='succeeded' ORDER BY id DESC LIMIT 1", (run_id, turn)).fetchone()
        if not saved:
            from .long_context_tasks import reserve_check
            reserve_check(c, run_id, reserve)
            calls, tokens = c.execute('SELECT COUNT(*),COALESCE(SUM(reserved_tokens),0) FROM long_context_calls WHERE run_id=?', (run_id,)).fetchone()
            if calls >= req.get('max_calls', req['turns'] * 2) or tokens + reserve > req.get('max_tokens', 500000):
                raise ValueError('实验调用或 token 预算不足，未发起模型调用')
            call_id = c.execute("INSERT INTO long_context_calls(run_id,turn,status,reserved_tokens,prompt,created_at) VALUES(?,?,'sending',?,?,?)", (run_id, turn, reserve, prompt, db.now())).lastrowid
    if saved:
        result, meta, elapsed_ms = saved['response'], json.loads(saved['model_meta']), saved['elapsed_ms']
    else:
        started = time.monotonic()
        llm._usage.last_result = {}
        try:
            from .long_context_tasks import check_request
            from .arena_governance import request_scope
            scope = request_scope(subsystem='long_context', task_id=str(run_id),
                operation_id=f'{run_id}:{turn}:' + ('memory' if structured else 'topic' if turn == -1 else 'prose'),
                priority='background', check=lambda: check_request(run_id))
            with scope:
                raw = llm.chat(messages, ep=ep, max_tokens=output_tokens, attempts=1, accept_truncated=not structured)
        except Exception as exc:
            logs.event('long_context.call', error=exc, stage='memory' if structured else 'topic' if turn == -1 else 'chapter')
            from .model_governance import Uncertain as LedgerUncertain
            with db.write(), db.connect() as c:
                # 全站账本在发送前拒绝（上一次结果未知）时这次根本没发出去，不能再记成新的未知结果
                state = ('not_sent' if isinstance(exc, (generation_control.Paused, runtime.Busy, LedgerUncertain)) else
                         'rejected' if getattr(exc, 'uncertain', True) is False else 'uncertain')
                c.execute('UPDATE long_context_calls SET status=? WHERE id=?', (state, call_id))
            raise
        result = raw.strip() if structured else llm._continuation(raw) if turn >= 1000000 else textutil.clean(raw)
        mark_phase(run_id, 'storage')
        elapsed_ms = (time.monotonic() - started) * 1000
        meta = getattr(llm._usage, 'last_result', {}) or {}
        valid = bool(result) and len(result) <= req['output_limit']
        with db.write(), db.connect() as c:
            c.execute('UPDATE long_context_calls SET status=?,response=?,model_meta=?,elapsed_ms=? WHERE id=?',
                      ('succeeded' if valid else 'rejected', result[:24000], json.dumps(meta, ensure_ascii=False), elapsed_ms, call_id))
        if not valid:
            raise ValueError('模型返回正文为空或超过评测上限')
    return result, meta, elapsed_ms


def _run(run_id, step_limit=None):
    with db.write(), db.connect() as c:
        row = c.execute('SELECT * FROM long_context_runs WHERE id=?', (run_id,)).fetchone()
        if not row:
            raise ValueError('研究任务不存在')
        if row['status'] == 'finished':
            return get(run_id)
        if row['status'] != 'queued':
            raise ValueError('请先恢复或重试研究任务')
        c.execute("UPDATE long_context_runs SET status='running',error='',updated_at=? WHERE id=?", (db.now(), run_id))
    req = json.loads(row['request'])
    history = req['source']
    try:
        ep = dict(blind_protocol.resolve(req['model_snapshot']))
        advanced = 0
        for turn in range(req['turns']):
            with db.connect() as c:
                done = c.execute("SELECT response FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'", (run_id, turn)).fetchone()
                state = c.execute('SELECT status FROM long_context_runs WHERE id=?', (run_id,)).fetchone()[0]
            if done:
                if req.get('history_mode') != 'fixed_history':
                    history += '\n\n' + done['response']
                continue
            if state == 'pause_requested' or runtime.paused():
                with db.write(), db.connect() as c:
                    c.execute("UPDATE long_context_runs SET status='paused',updated_at=? WHERE id=?", (db.now(), run_id))
                return get(run_id)
            if req.get('history_mode') == 'fixed_history':
                history = '\n\n'.join([req['source'], *req['reference_chapters'][:turn]])
            memory_metrics = {}
            if req['strategy'] in MODEL_STRATEGIES:
                from . import long_context_memory
                context, memory_metrics = long_context_memory.compress(run_id, turn, history, req)
            else:
                context = _compress(history, req['strategy'], req['context_limit'], req['task'])
            prompt = f"【上下文快照】\n{context}\n\n【任务】\n{req['task']}\n这是第 {turn + 1}/{req['turns']} 轮，只输出正文。"
            if req.get('writing_revision'):
                prompt += '\n【冻结写作要求】\n' + req['writing_revision']['prompt']
            result, meta, elapsed_ms = model_call(run_id, turn, req, prompt, ep)
            usage = meta.get('usage') or meta
            metrics = _score(req['source'], result, history, history, context, elapsed_ms, usage)
            metrics.update(memory_metrics, history_mode=req.get('history_mode', 'independent_rollout'),
                           context_digest=_digest(history), retained_context_digest=_digest(context),
                           metrics_are_quality_proof=False, estimated_cost_scope='generation_only')
            metrics.update(chapter=turn + 1, strategy_version=req.get('strategy_version', 'legacy-v1'), seed=req.get('seed'),
                           model_seed_applied=False, token_usage_reported=bool(usage.get('total_tokens') or usage.get('input_tokens') or usage.get('prompt_tokens')),
                           estimated_cost=None, cost_basis='operator_price_per_million' if req.get('pricing') else 'unconfigured')
            if req.get('pricing') and metrics['token_usage_reported']:
                metrics['estimated_cost'] = (metrics['input_tokens'] * req['pricing']['input_per_million'] + metrics['output_tokens'] * req['pricing']['output_per_million']) / 1000000
            with db.write(), db.connect() as c:
                c.execute("INSERT INTO long_context_steps(run_id,turn,strategy,context_snapshot,compressed_context,prompt,response,result,status,model_meta,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (run_id, turn, req['strategy'], history, context, prompt, result, json.dumps(metrics, ensure_ascii=False), 'succeeded', json.dumps(meta, ensure_ascii=False), db.now()))
            history += '\n\n' + result
            advanced += 1
            if step_limit and advanced >= step_limit and turn + 1 < req['turns']:
                with db.write(), db.connect() as c:
                    c.execute("UPDATE long_context_runs SET status='queued',updated_at=? WHERE id=?", (db.now(), run_id))
                return get(run_id)
        with db.write(), db.connect() as c:
            c.execute("UPDATE long_context_runs SET status='finished',updated_at=? WHERE id=?", (db.now(), run_id))
    except Exception as exc:
        reason = ('context_capacity' if isinstance(exc, ValueError) and '完整上下文' in str(exc) else
                  'budget_exhausted' if isinstance(exc, ValueError) and '预算' in str(exc) else
                  'uncertain_call' if '未确认' in str(exc) else 'model_or_storage_failure')
        with db.write(), db.connect() as c:
            c.execute("UPDATE long_context_runs SET status=?,error=?,updated_at=? WHERE id=?", ('queued' if isinstance(exc, runtime.Busy) else 'paused' if isinstance(exc, generation_control.Paused) else 'failed', 'capacity_wait' if isinstance(exc, runtime.Busy) else reason, db.now(), run_id))
        raise
    return get(run_id)


def run(run_id, step_limit=None):
    with blind_protocol.exclusive('long-context:' + str(run_id)):
        previous = dict(generation_control.local.__dict__)
        generation_control.context()
        generation_control.local.long_task_run = int(run_id)
        try:
            return _run(int(run_id), step_limit=step_limit)
        finally:
            generation_control.local.__dict__.clear()
            generation_control.local.__dict__.update(previous)


def start(run_id):
    # Bounded shared pool; network work never occupies the HTTP DB connection.
    pool = runtime.background()
    lease = pool.reserve()
    from . import cloud, config
    store = cloud.store if config.STORAGE_BACKEND == 'drive' else None
    acquired = False
    try:
        if store:
            store.begin_task()
            acquired = True
        def worker():
            try:
                run(run_id)
            except Exception:
                pass  # Durable run/call states are the user-facing diagnostic.
            finally:
                if acquired:
                    store.end_task()
        pool.run(lease, worker)
    except Exception:
        lease.close()
        if acquired:
            store.end_task()
        raise
    return {'id': int(run_id), 'status': 'queued'}


def pause(c, run_id):
    with db.tx(c):
        row = c.execute('SELECT status FROM long_context_runs WHERE id=?', (int(run_id),)).fetchone()
        if not row:
            raise ValueError('研究任务不存在')
        state = 'pause_requested' if row[0] == 'running' else 'paused' if row[0] == 'queued' else row[0]
        c.execute('UPDATE long_context_runs SET status=?,updated_at=? WHERE id=?', (state, db.now(), int(run_id)))
    return {'id': int(run_id), 'status': state}


def legacy_stream_failure(c, run_id):
    """Read old misclassified stream failures without rewriting paid history."""
    if not c.execute("SELECT 1 FROM long_context_calls WHERE run_id=? AND status='rejected'", (run_id,)).fetchone():
        return False
    return c.execute("SELECT 1 FROM long_context_tasks WHERE error='stream' AND current_run IN ("
                     "SELECT run_id FROM long_context_task_runs WHERE run_id=? UNION "
                     "SELECT t.preparation_run FROM long_context_task_reviews t JOIN long_context_reviews r ON r.id=t.review_id "
                     "WHERE r.baseline_run=? OR r.candidate_run=?)", (run_id, run_id, run_id)).fetchone() is not None


def retry(c, run_id, acknowledge_uncertain=False, *, commit=True):
    row = c.execute('SELECT status FROM long_context_runs WHERE id=?', (int(run_id),)).fetchone()
    if not row:
        raise ValueError('研究任务不存在')
    # Process-local lease tells an active call from a durable interrupted run.
    with blind_protocol._lock:
        active = 'long-context:' + str(run_id) in blind_protocol._active
    if active or (row['status'] == 'running' and not acknowledge_uncertain):
        raise ValueError('研究任务正在运行或中断状态尚未确认')
    if row['status'] == 'finished':
        return {'id': int(run_id), 'status': 'finished'}
    legacy_stream = legacy_stream_failure(c, int(run_id))
    pending = legacy_stream or c.execute("SELECT 1 FROM long_context_calls WHERE run_id=? AND status IN ('sending','uncertain')", (int(run_id),)).fetchone()
    if pending and acknowledge_uncertain is not True:
        raise ValueError('上次调用结果未确认，须确认可能重复计费后恢复')
    # A paired review owns the outer transaction: neither arm may commit
    # before the other arm's confirmation checks have passed.
    with db.tx(c) if commit else nullcontext():
        if pending:
            c.execute("UPDATE long_context_calls SET status='acknowledged',acknowledged_at=? WHERE run_id=? AND status IN ('sending','uncertain')", (db.now(), int(run_id)))
        if legacy_stream:
            c.execute("UPDATE long_context_calls SET status='acknowledged',acknowledged_at=? WHERE run_id=? AND status='rejected'", (db.now(), int(run_id)))
        if acknowledge_uncertain is True:
            from . import model_governance
            model_governance.acknowledge_task(c, 'long_context', [str(int(run_id))], 'long-context-retry')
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
    if not isinstance(data, dict) or set(data) != set(DIMENSIONS):
        raise ValueError("评分只接受四项剧情维度，用途和实验身份不可修改")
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
        'SELECT r.id,r.status,r.request,r.error,COALESCE(r.retry_count,0) retry_count '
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
        strategy = req.get('strategy') if req.get('strategy') in ALL_STRATEGIES else 'unknown'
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
        reader_scores = c.execute('SELECT COUNT(*) n,AVG(total) total,AVG(causality) causality,AVG(motivation) motivation,AVG(foreshadowing) foreshadowing,AVG(timeline) timeline FROM long_context_reader_scores WHERE run_id=?', (row['id'],)).fetchone()
        summary = {
            'run_id': row['id'], 'strategy': strategy, 'status': row['status'],
            'failure_code': row['error'] if row['error'] in ('context_capacity', 'budget_exhausted', 'uncertain_call') else 'model_or_storage_failure' if row['error'] else '',
            'model_label': req.get('model_snapshot', {}).get('model', ''),
            'comparison_id': req.get('comparison_id', ''), 'split': req.get('split', 'evaluation'),
            'seed': req.get('seed'), 'strategy_version': req.get('strategy_version', 'legacy-v1'),
            'metrics': metrics,
            'turns': req.get('turns', 0), 'completed_turns': len(succeeded),
            'retry_count': row['retry_count'], 'recovered': recovered,
            'retry_alert': retry_alert,
            'reader_scores': dict(reader_scores, count=reader_scores['n']),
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
    for strategy in ALL_STRATEGIES:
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
