"""Offline strategy evolution evaluations.

Candidates are immutable records evaluated from frozen human feedback and plot
logic evidence.  Approval changes the evaluation ledger only; production
variants and routing are never edited by this module.
"""
import hashlib
import json
import uuid

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS self_evolution_runs(
 id TEXT PRIMARY KEY, base_variant_id INTEGER NOT NULL, base_strategy_version TEXT NOT NULL,
 prompt_version TEXT NOT NULL, context_strategy TEXT NOT NULL, model_snapshot TEXT NOT NULL,
 request TEXT NOT NULL, max_calls INTEGER NOT NULL, max_tokens INTEGER NOT NULL,
 reserved_calls INTEGER NOT NULL DEFAULT 0, reserved_tokens INTEGER NOT NULL DEFAULT 0,
 approved_candidate_id TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'evaluated',
 created_at TEXT, updated_at TEXT, error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS self_evolution_candidates(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, parent_candidate_id TEXT DEFAULT '', version INTEGER NOT NULL,
 name TEXT NOT NULL, fingerprint TEXT NOT NULL, strategy TEXT NOT NULL,
 feedback_snapshot TEXT NOT NULL, plot_logic_snapshot TEXT NOT NULL,
 human_score REAL NOT NULL, logic_score REAL NOT NULL, composite_score REAL NOT NULL,
 estimated_calls INTEGER NOT NULL, estimated_tokens INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', created_at TEXT, approved_at TEXT, rolled_back_at TEXT);
CREATE TABLE IF NOT EXISTS self_evolution_events(
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, candidate_id TEXT DEFAULT '', action TEXT NOT NULL,
 actor TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_self_evolution_candidates_run ON self_evolution_candidates(run_id,composite_score DESC);
CREATE INDEX IF NOT EXISTS ix_self_evolution_events_run ON self_evolution_events(run_id,created_at);
"""

DIMENSIONS = ("causality", "motivation", "foreshadowing", "timeline")
MAX_CANDIDATES = 30


def migrate_legacy_tables(c):
    """Separate the old offline ledger from the production evolution schema.

    Early branches used the same table names for incompatible workflows. Only
    rename tables whose columns identify the offline ledger; never reinterpret
    production release records or silently discard either copy.
    """
    required = {
        'evolution_runs': set('id base_variant_id base_strategy_version prompt_version context_strategy model_snapshot request max_calls max_tokens reserved_calls reserved_tokens approved_candidate_id status created_at updated_at error'.split()),
        'evolution_candidates': set('id run_id parent_candidate_id version name fingerprint strategy feedback_snapshot plot_logic_snapshot human_score logic_score composite_score estimated_calls estimated_tokens status created_at approved_at rolled_back_at'.split()),
        'evolution_events': set('id run_id candidate_id action actor detail created_at'.split()),
    }
    existing = {table: {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}
                for table in required}
    offline = ('base_variant_id' in existing['evolution_runs'] or
               'run_id' in existing['evolution_candidates'])
    if not offline:
        # A failed mixed-schema init could leave an empty events table beside
        # the production tables. Keep it intact, but never ignore actual data.
        if existing['evolution_events'] and c.execute('SELECT 1 FROM evolution_events LIMIT 1').fetchone():
            raise RuntimeError('离线演进账本结构不完整，请先核对云盘恢复点')
        return
    if any(not columns <= existing[table] for table, columns in required.items()):
        raise RuntimeError('离线演进账本结构不完整，请先核对云盘恢复点')
    moves = [(old, 'self_' + old) for old in required]
    for _, new in moves:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (new,)).fetchone():
            raise RuntimeError('两份离线演进账本同时存在，请先核对云盘恢复点')
    with db.tx(c):
        # sqlite3 does not begin a transaction for DDL automatically.
        # The savepoint makes all three renames roll back together on failure.
        c.execute('SAVEPOINT split_self_evolution')
        for old, new in moves:
            c.execute(f'ALTER TABLE {old} RENAME TO {new}')
        c.execute('RELEASE SAVEPOINT split_self_evolution')


def _text(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label}不能为空且不能超过{limit}字")
    return value.strip()


def _number(value, low, high, label, integer=False):
    if integer:
        if type(value) is not int:
            raise ValueError(f"{label}必须是整数")
    elif not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{label}必须是数字")
    value = float(value)
    if not low <= value <= high:
        raise ValueError(f"{label}超出范围")
    return int(value) if integer else value


def _object(value, label):
    if isinstance(value, str):
        try:
            value = json.loads(value or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label}格式不正确") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label}格式不正确")
    return value


def _model_snapshot(value):
    snap = _object(value, "模型快照")
    if not snap.get("model"):
        raise ValueError("必须固定目标模型快照")
    forbidden = {"key", "api_key", "secret", "token", "password"}
    if forbidden & set(snap):
        raise ValueError("模型快照不能包含密钥")
    return snap


def _feedback(value):
    data = _object(value, "人类反馈")
    score = data.get("human_score", data.get("score"))
    if score is None:
        raise ValueError("人类反馈需要 human_score")
    data["human_score"] = _number(score, 0, 5, "human_score")
    if "sample_count" in data:
        data["sample_count"] = _number(data["sample_count"], 0, 1000000, "sample_count", integer=True)
    return data


def _plot_logic(value):
    data = _object(value, "剧情逻辑反馈")
    for key in DIMENSIONS:
        data[key] = _number(data.get(key), 0, 5, key)
    data["score"] = sum(data[key] for key in DIMENSIONS) / len(DIMENSIONS)
    return data


def _strategy(value):
    data = _object(value, "候选策略")
    allowed = ("system_prompt", "pre_steps", "final_prefix", "post_steps", "workflow")
    if not any(data.get(k) for k in allowed):
        raise ValueError("候选策略不能为空")
    return {k: data.get(k, [] if k in ("pre_steps", "post_steps") else "") for k in allowed}


def _candidate(item, run, feedback, logic, index):
    if not isinstance(item, dict):
        raise ValueError("候选策略格式不正确")
    name = _text(str(item.get("name") or f"候选 {index}"), 120, "候选名称")
    strategy = _strategy(item.get("strategy"))
    estimated_calls = _number(item.get("estimated_calls", 0), 0, run["max_calls"], "estimated_calls", integer=True)
    estimated_tokens = _number(item.get("estimated_tokens", 0), 0, run["max_tokens"], "estimated_tokens", integer=True)
    evidence = _object(item.get("offline_evidence") or {}, "离线证据")
    human = _number(evidence.get("human_score", feedback["human_score"]), 0, 5, "候选 human_score")
    logic_values = {key: _number(evidence.get(key, logic[key]), 0, 5, f"候选 {key}") for key in DIMENSIONS}
    logic_score = sum(logic_values.values()) / len(DIMENSIONS)
    composite = round(human * .55 + logic_score * .45, 4)
    identity = {
        "base_variant_id": run["base_variant_id"], "prompt_version": run["prompt_version"],
        "context_strategy": run["context_strategy"], "model_snapshot": run["model_snapshot"],
        "strategy": strategy,
    }
    fingerprint = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return dict(name=name, strategy=strategy, fingerprint=fingerprint,
                feedback_snapshot=feedback, plot_logic_snapshot=logic_values,
                human_score=human, logic_score=logic_score, composite_score=composite,
                estimated_calls=estimated_calls, estimated_tokens=estimated_tokens,
                version=index)


def create(c, data, actor="admin"):
    if not isinstance(data, dict):
        raise ValueError("离线评测参数不正确")
    try:
        base_id = int(data.get("base_variant_id"))
    except (TypeError, ValueError):
        raise ValueError("必须选择基础写法") from None
    base = c.execute("SELECT id,kind,status,COALESCE(strategy_version_id,'') strategy_version_id FROM variants WHERE id=?", (base_id,)).fetchone()
    if not base or base["kind"] != "prompt" or base["status"] != "approved":
        raise ValueError("基础写法必须是已通过的提示词写法")
    prompt_version = _text(str(data.get("prompt_version") or ""), 80, "提示词版本")
    context_strategy = _text(str(data.get("context_strategy") or ""), 80, "上下文策略")
    snapshot = _model_snapshot(data.get("model_snapshot"))
    feedback = _feedback(data.get("human_feedback"))
    logic = _plot_logic(data.get("plot_logic"))
    caps = _object(data.get("cost_cap") or {}, "成本上限")
    max_calls = _number(caps.get("calls"), 1, 100000, "最大调用次数", integer=True)
    max_tokens = _number(caps.get("tokens"), 1, 100000000, "最大 token 数", integer=True)
    items = data.get("candidates")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_CANDIDATES:
        raise ValueError(f"候选数量必须在 1–{MAX_CANDIDATES} 之间")
    run = dict(base_variant_id=base_id, prompt_version=prompt_version, context_strategy=context_strategy,
               model_snapshot=snapshot, max_calls=max_calls, max_tokens=max_tokens)
    candidates = [_candidate(item, run, feedback, logic, i + 1) for i, item in enumerate(items)]
    calls = sum(item["estimated_calls"] for item in candidates)
    tokens = sum(item["estimated_tokens"] for item in candidates)
    if calls > max_calls or tokens > max_tokens:
        raise ValueError("候选离线评测预估成本超过上限")
    rid = uuid.uuid4().hex
    now = db.now()
    with db.tx(c):
        c.execute("INSERT INTO self_evolution_runs(id,base_variant_id,base_strategy_version,prompt_version,context_strategy,model_snapshot,request,max_calls,max_tokens,reserved_calls,reserved_tokens,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, base_id, base["strategy_version_id"], prompt_version, context_strategy, json.dumps(snapshot, ensure_ascii=False),
                   json.dumps(data, ensure_ascii=False), max_calls, max_tokens, calls, tokens, "evaluated", now, now))
        for item in candidates:
            cid = uuid.uuid4().hex
            item["id"] = cid
            c.execute("INSERT INTO self_evolution_candidates(id,run_id,parent_candidate_id,version,name,fingerprint,strategy,feedback_snapshot,plot_logic_snapshot,human_score,logic_score,composite_score,estimated_calls,estimated_tokens,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, rid, "", item["version"], item["name"], item["fingerprint"], json.dumps(item["strategy"], ensure_ascii=False),
                       json.dumps(item["feedback_snapshot"], ensure_ascii=False), json.dumps(item["plot_logic_snapshot"], ensure_ascii=False),
                       item["human_score"], item["logic_score"], item["composite_score"], item["estimated_calls"], item["estimated_tokens"], "pending", now))
        c.execute("INSERT INTO self_evolution_events(run_id,action,actor,detail,created_at) VALUES(?,?,?,?,?)",
                  (rid, "evaluated", actor, json.dumps({"candidates": len(candidates), "offline": True}, ensure_ascii=False), now))
    return get(c, rid, detail=True)


def _decode(row):
    out = dict(row)
    for key in ("model_snapshot", "request", "strategy", "feedback_snapshot", "plot_logic_snapshot"):
        if key in out and isinstance(out[key], str):
            out[key] = json.loads(out[key] or "{}")
    return out


def get(c, run_id, detail=False):
    run = c.execute("SELECT * FROM self_evolution_runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        raise ValueError("离线评测不存在")
    out = _decode(run)
    out["candidates"] = [_decode(r) for r in c.execute("SELECT * FROM self_evolution_candidates WHERE run_id=? ORDER BY composite_score DESC,version", (run_id,))]
    if detail:
        out["events"] = [dict(r) for r in c.execute("SELECT * FROM self_evolution_events WHERE run_id=? ORDER BY id", (run_id,))]
    return out


def list_runs(c):
    return {"runs": [dict(r) for r in c.execute("SELECT id,base_variant_id,prompt_version,context_strategy,max_calls,max_tokens,reserved_calls,reserved_tokens,approved_candidate_id,status,created_at,updated_at FROM self_evolution_runs ORDER BY created_at DESC")],
            "production_auto_apply": False}


def transition(c, run_id, candidate_id, action, actor="admin"):
    row = c.execute("SELECT * FROM self_evolution_candidates WHERE id=? AND run_id=?", (candidate_id, run_id)).fetchone()
    if not row:
        raise ValueError("候选策略不存在")
    now = db.now()
    with db.tx(c):
        if action == "approve":
            if row["status"] == "rolled_back":
                raise ValueError("已回滚的候选不能重新批准")
            c.execute("UPDATE self_evolution_candidates SET status='superseded' WHERE run_id=? AND status='approved'", (run_id,))
            c.execute("UPDATE self_evolution_candidates SET status='approved',approved_at=?,rolled_back_at='' WHERE id=?", (now, candidate_id))
            c.execute("UPDATE self_evolution_runs SET approved_candidate_id=?,status='approved',updated_at=? WHERE id=?", (candidate_id, now, run_id))
        elif action == "rollback":
            if row["status"] != "approved":
                raise ValueError("只有已批准候选可以回滚")
            c.execute("UPDATE self_evolution_candidates SET status='rolled_back',rolled_back_at=? WHERE id=?", (now, candidate_id))
            c.execute("UPDATE self_evolution_runs SET approved_candidate_id='',status='rolled_back',updated_at=? WHERE id=?", (now, run_id))
        else:
            raise ValueError("不支持的候选操作")
        c.execute("INSERT INTO self_evolution_events(run_id,candidate_id,action,actor,detail,created_at) VALUES(?,?,?,?,?,?)",
                  (run_id, candidate_id, action, actor, json.dumps({"production_auto_apply": False}, ensure_ascii=False), now))
    return get(c, run_id, detail=True)
