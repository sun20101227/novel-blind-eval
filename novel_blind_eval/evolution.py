"""安全的提示词演进闭环。

这里的表和执行器与生产写法分开：反馈只能生成评测集，评测只能生成候选，
只有真实的主管理员会话才能把已通过候选显式发布成新的 variants 版本。
"""
import hashlib
import json
import re
import time
from contextlib import nullcontext

from . import config, db, llm, textutil
from .generation_control import Paused

MAX_CASES = 50
MAX_CALLS = 100
MAX_CONCURRENCY = 2
MIN_APPROVAL_CASES = 1


class Revoked(Paused):
    """A revoked baseline needs a new approved configuration, not auto retry."""
    pass


def _clip(value, limit):
    return str(value or "").strip()[:limit]


def _actor(user):
    if not user:
        return None, "unknown"
    return user.get("id"), str(user.get("username") or "unknown")


def _audit(c, user, action, *, candidate_id=None, run_id=None, previous=None, new=None, details=""):
    uid, username = _actor(user)
    # Details are deliberately supplied by callers as short, non-secret facts.
    c.execute("INSERT INTO evolution_audit(actor_user_id,actor_username,action,candidate_id,run_id,"
              "previous_status,new_status,details,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
              (uid, username, action, candidate_id, run_id, previous, new, _clip(details, 500), db.now()))


def _json(value, fallback):
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return fallback


def _strategy(value, parent=None):
    """Accept prompt strategy fields only; never persist endpoint keys or secrets."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("strategy 必须是对象")
    allowed = ("name", "description", "system_prompt", "final_prefix", "pre_steps", "post_steps", "workflow",
               "model", "base_url", "model_profile_id", "model_snapshot")
    out = {}
    for key in allowed:
        if key not in value:
            continue
        item = value[key]
        if key in ("pre_steps", "post_steps"):
            if not isinstance(item, list):
                raise ValueError("步骤必须是列表")
            out[key] = [_clip(x, 3000) for x in item if str(x).strip()][:4]
        elif key == "model_snapshot":
            if isinstance(item, dict):
                # A model snapshot is safe to keep, but remove any accidentally supplied key.
                out[key] = {k: item[k] for k in item if k != "key"}
        else:
            out[key] = _clip(item, 3000 if key == "system_prompt" else 1500)
    if "workflow" in out and out["workflow"] not in ("classic", "reviewed"):
        raise ValueError("workflow 不正确")
    if parent:
        for key in ("model", "base_url", "model_profile_id", "model_snapshot"):
            if key not in out and parent.get(key):
                out[key] = parent[key]
    out["name"] = out.get("name") or "提示词候选"
    return out


def _case_hash(text_id, judgment_id, input_text, notes):
    value = f"{text_id or ''}:{judgment_id or ''}:{input_text}:{notes}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def datasets(c):
    return {"datasets": db.rows(c.execute(
        "SELECT d.*, (SELECT COUNT(*) FROM evolution_cases e WHERE e.dataset_id=d.id) AS cases "
        "FROM evolution_datasets d ORDER BY d.id DESC").fetchall())}


def dataset(c, dataset_id):
    item = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (dataset_id,)).fetchone()
    if not item:
        raise ValueError("评测集不存在")
    return {"dataset": db.row(item), "cases": db.rows(c.execute(
        "SELECT * FROM evolution_cases WHERE dataset_id=? ORDER BY id", (dataset_id,)).fetchall())}


def dataset_from_feedback(c, user, body, *, preview=False, commit=True):
    from . import evolution_feedback, models
    maximum = max(1, min(MAX_CASES, int(body.get('max_cases') or 20)))
    selected = evolution_feedback.collect(c, maximum)
    if preview:
        return selected
    uid, _ = _actor(user)
    now = db.now()
    with (db.tx(c) if commit else nullcontext()):
        did = c.execute("INSERT INTO evolution_datasets(name,description,source,status,created_by,created_at,updated_at) VALUES(?,?,'feedback','draft',?,?,?)",
                        (_clip(body.get('name'), 80) or '开发集人类反馈', _clip(body.get('description'), 300), uid, now, now)).lastrowid
        for r in selected:
            provenance = r['provenance']
            tags = dict(stratum=provenance.get('stratum', provenance['source_kind']), provenance=provenance)
            c.execute('INSERT INTO evolution_cases(dataset_id,premise_id,text_id,judgment_id,input_text,target_notes,tags,source_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                      (did, r['premise_id'], r['text_id'], r['judgment_id'], r['input_text'], r['target_notes'], models.encode(tags), r['source_hash'], now))
        _audit(c, user, 'dataset.create_from_feedback', details=f'dataset={did};cases={len(selected)}')
    return dataset(c, did)


def holdout_books(c):
    from . import experiments
    return {experiments.book_key(r[0]) for r in c.execute("SELECT p.source FROM evolution_cases e JOIN evolution_datasets d ON d.id=e.dataset_id JOIN premises p ON p.id=e.premise_id WHERE d.source='holdout'")}


def create_holdout(c, user, body):
    """Seal unused public premises by book, never build holdout from feedback."""
    from . import experiments
    ids = body.get('premise_ids')
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_CASES or any(type(x) is not int for x in ids) or len(set(ids)) != len(ids):
        raise ValueError('请选择 1–50 个不同的公共留出情境')
    used = {r[0] for r in c.execute('SELECT DISTINCT book FROM book_usage')}
    used |= {experiments.book_key(r[0]) for r in c.execute("SELECT DISTINCT p.source FROM premises p JOIN texts t ON t.premise_id=p.id WHERE EXISTS(SELECT 1 FROM judgments j WHERE j.text_id=t.id) OR EXISTS(SELECT 1 FROM battles b WHERE b.text_a=t.id OR b.text_b=t.id) OR EXISTS(SELECT 1 FROM issues i WHERE i.text_a=t.id OR i.text_b=t.id)")}
    used |= {experiments.book_key(r[0]) for r in c.execute("SELECT p.source FROM evolution_cases e JOIN evolution_datasets d ON d.id=e.dataset_id JOIN premises p ON p.id=e.premise_id WHERE d.source!='holdout'")}
    cases = []
    for pid in ids:
        p = c.execute("SELECT * FROM premises WHERE id=? AND active=1 AND COALESCE(mode,'standard')='standard'", (pid,)).fetchone()
        if not p or not experiments.book_key(p['source']) or experiments.book_key(p['source']) in used:
            raise ValueError('留出情境必须来自未发给读者、未用于学习的独立书籍')
        cases.append(dict(p))
    uid, _ = _actor(user)
    with db.tx(c):
        did = c.execute("INSERT INTO evolution_datasets(name,source,status,created_by,created_at,updated_at) VALUES(?,'holdout','draft',?,?,?)", (_clip(body.get('name'), 80) or '隔离留出集', uid, db.now(), db.now())).lastrowid
        for p in cases:
            task = llm.task_message(p)
            c.execute("INSERT OR IGNORE INTO book_usage(book,purpose,created_at) VALUES(?,'holdout',?)", (experiments.book_key(p['source']), db.now()))
            c.execute('INSERT INTO evolution_cases(dataset_id,premise_id,input_text,tags,source_hash,created_at) VALUES(?,?,?,?,?,?)',
                      (did, p['id'], task, json.dumps({'stratum': str(p['genre']) + ':' + ('long' if p['target_chars'] > 2000 else 'short')}), hashlib.sha256(task.encode()).hexdigest(), db.now()))
        _audit(c, user, 'dataset.seal_holdout', details=f'dataset={did};cases={len(cases)}')
    return dataset(c, did)


def approve_dataset(c, user, dataset_id, *, commit=True):
    row = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (dataset_id,)).fetchone()
    if not row:
        raise ValueError("评测集不存在")
    count = c.execute("SELECT COUNT(*) FROM evolution_cases WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
    if not count:
        raise ValueError("评测集没有案例")
    with (db.tx(c) if commit else nullcontext()):
        c.execute("UPDATE evolution_datasets SET status='approved',updated_at=? WHERE id=?", (db.now(), dataset_id))
        _audit(c, user, "dataset.approve", details=f"dataset={dataset_id};cases={count}")
    return dataset(c, dataset_id)


def candidates(c):
    out = db.rows(c.execute(
        "SELECT e.*, d.name dataset_name, (SELECT COUNT(*) FROM evolution_runs r WHERE r.candidate_id=e.id) runs "
        "FROM evolution_candidates e LEFT JOIN evolution_datasets d ON d.id=e.dataset_id ORDER BY e.id DESC").fetchall())
    for item in out:
        item["strategy"] = _json(item.pop("strategy_json", "{}"), {})
    return {"candidates": out}


def create_candidate(c, user, body, *, commit=True):
    try:
        dataset_id = int(body.get("dataset_id"))
    except (TypeError, ValueError):
        raise ValueError("请指定评测集") from None
    ds = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (dataset_id,)).fetchone()
    if not ds or ds["status"] != "approved" or ds['source'] == 'holdout':
        raise ValueError("评测集尚未批准或不存在")
    parent = None
    parent_id = body.get("parent_variant_id")
    if parent_id not in (None, ""):
        try:
            parent = db.row(c.execute("SELECT * FROM variants WHERE id=? AND kind='prompt'", (int(parent_id),)).fetchone())
        except (TypeError, ValueError):
            parent = None
        if not parent:
            raise ValueError("父写法不存在")
    strategy = _strategy(body.get("strategy"), parent)
    from . import models
    from .server import variant_fields
    # Freeze inherited executable steps now, not from a mutable parent at publish.
    strategy = {**models.strategy_body(parent or {}), **strategy}
    strategy.update(variant_fields(strategy))
    for key in ('pre_steps', 'post_steps'):
        strategy[key] = _json(strategy[key], [])
    uid, _ = _actor(user)
    now = db.now()
    with (db.tx(c) if commit else nullcontext()):
        cid = c.execute("INSERT INTO evolution_candidates(dataset_id,parent_variant_id,name,strategy_json,status,created_by,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?)", (dataset_id, parent_id or None, strategy["name"],
                                                     json.dumps(strategy, ensure_ascii=False), "draft", uid, now, now)).lastrowid
        _audit(c, user, "candidate.create", candidate_id=cid, new="draft", details=f"dataset={dataset_id}")
    return candidate(c, cid)


def candidate(c, candidate_id):
    item = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not item:
        raise ValueError("候选不存在")
    out = db.row(item)
    out["strategy"] = _json(out.pop("strategy_json", "{}"), {})
    out["runs"] = db.rows(c.execute("SELECT * FROM evolution_runs WHERE candidate_id=? ORDER BY id DESC", (candidate_id,)).fetchall())
    return out


def _active_run(c):
    return c.execute("SELECT id FROM evolution_runs WHERE status IN ('queued','running') AND json_extract(checkpoint,'$.plan_id') IS NULL LIMIT 1").fetchone()


def revoked_variant(c, variant_id):
    return bool(c.execute("SELECT 1 FROM evolution_releases WHERE variant_id=? AND status='rolled_back'", (variant_id,)).fetchone())


def require_live_candidate(c, candidate_id, baseline_id):
    candidate_row = c.execute('SELECT status FROM evolution_candidates WHERE id=?', (candidate_id,)).fetchone()
    baseline = c.execute('SELECT status FROM variants WHERE id=?', (baseline_id,)).fetchone()
    if (not candidate_row or candidate_row['status'] == 'rolled_back' or not baseline
            or baseline['status'] != 'approved' or revoked_variant(c, baseline_id)):
        raise Revoked('候选或基础写法已停用/回滚，禁止继续模型调用')


def frozen_variant(value):
    from . import models, generation_control
    out = {**value, **models.strategy_body(value)}
    if out['workflow'] != 'classic':
        raise ValueError('离线比较只支持受限 classic 策略配置')
    out['_wire_identity'] = generation_control.models_identity(llm.endpoint(out))
    out['_banned'] = value.get('_banned', textutil.load_banned(config.BANNED_WORDS_FILE))
    return out


def start_evaluation(c, user, candidate_id, body, *, commit=True, research_baseline=None, plan_cycle_id=None):
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    if cand['status'] in ('published', 'rolled_back'):
        raise ValueError('已发布或已回滚的候选不能重新评测')
    ds = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (cand["dataset_id"],)).fetchone()
    if not ds or ds["status"] != "approved":
        raise ValueError("评测集尚未批准")
    if not plan_cycle_id and _active_run(c):
        raise RuntimeError("已有提示词演进任务正在运行")
    try:
        max_cases = int(body.get("max_cases") or MAX_CASES)
        max_calls = int(body.get("max_calls") or MAX_CALLS)
        concurrency = int(body.get("concurrency") or 1)
    except (TypeError, ValueError):
        raise ValueError("评测上限不正确") from None
    if not 1 <= max_cases <= MAX_CASES or not 1 <= max_calls <= MAX_CALLS or not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"评测上限为 {MAX_CASES} 案例、{MAX_CALLS} 次调用、并发 {MAX_CONCURRENCY}")
    evaluation_id = int(body.get('holdout_dataset_id') or ds['id'])
    evaluation = c.execute('SELECT * FROM evolution_datasets WHERE id=?', (evaluation_id,)).fetchone()
    if not evaluation or evaluation['status'] != 'approved':
        raise ValueError('评测集尚未批准')
    cases = [dict(r) for r in c.execute("SELECT * FROM evolution_cases WHERE dataset_id=? ORDER BY id LIMIT ?", (evaluation_id, max_cases))]
    if not cases:
        raise ValueError("评测集没有可用案例")
    parent = db.row(c.execute("SELECT * FROM variants WHERE id=? AND status='approved' AND kind='prompt'", (cand['parent_variant_id'],)).fetchone())
    if not parent:
        raise ValueError('比较需要已批准的基础写法')
    if research_baseline is not None:
        parent = {**parent, **research_baseline}
    strategy = _json(cand['strategy_json'], {})
    from . import models
    limits = dict(tokens=int(body.get('max_tokens', 500000)), output_tokens=int(body.get('output_tokens', 2000)),
                  daily_calls=int(body.get('daily_calls', 100)), min_delta=float(body.get('min_delta', .01)))
    if not (1000 <= limits['tokens'] <= 2000000 and 100 <= limits['output_tokens'] <= 4000 and 1 <= limits['daily_calls'] <= 1000 and 0 < limits['min_delta'] <= 1):
        raise ValueError('预算或比较门槛不正确')
    for case in cases:
        tags = _json(case['tags'], {})
        case['stratum'] = tags.get('stratum', 'unspecified') if isinstance(tags, dict) else 'unspecified'
        if evaluation['source'] == 'holdout':
            premise = c.execute('SELECT * FROM premises WHERE id=?', (case['premise_id'],)).fetchone()
            if not premise or llm.task_message(dict(premise)) != case['input_text']:
                raise ValueError('封存留出情境已改变，请重新建立评测集')
            case['premise'] = dict(premise)
    checkpoint = dict(schema='paired-eval-v1', baseline=frozen_variant(parent), variant=frozen_variant({**parent, **strategy}),
                      judge=frozen_variant(parent), cases=cases, limits=limits, isolated_holdout=evaluation['source']=='holdout' and evaluation_id != ds['id'],
                      strategy_hash=hashlib.sha256(cand['strategy_json'].encode()).hexdigest(), loop=bool(body.get('_loop')))
    uid, _ = _actor(user)
    now = db.now()
    with (db.tx(c) if commit else nullcontext()):
        run_id = c.execute("INSERT INTO evolution_runs(candidate_id,dataset_id,status,requested_by,max_cases,max_calls,concurrency,created_at) "
                           "VALUES(?,?,?,?,?,?,?,?)", (candidate_id, evaluation_id, "queued", uid, len(cases), max_calls, concurrency, now)).lastrowid
        c.execute('UPDATE evolution_runs SET checkpoint=? WHERE id=?', (models.encode(checkpoint), run_id))
        c.executemany("INSERT INTO evolution_results(run_id,case_id,created_at) VALUES(?,?,?)", ((run_id, x["id"], now) for x in cases))
        old = cand["status"]
        c.execute("UPDATE evolution_candidates SET status='evaluating',updated_at=? WHERE id=?", (now, candidate_id))
        _audit(c, user, "run.queue", candidate_id=candidate_id, run_id=run_id, previous=old, new="evaluating",
               details=f"cases={len(cases)};max_calls={max_calls};concurrency={concurrency}")
    return run_id


def _messages(strategy, input_text):
    system = strategy.get("system_prompt") or "你是一名中文小说作者，只输出正文。"
    user = input_text
    for step in strategy.get("pre_steps") or []:
        user += "\n\n" + step
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def run(c, run_id):
    from .evolution_runtime import process
    process(run_id)
    with db.read() as target:
        return run_detail(target, run_id)


def run_detail(c, run_id):
    run_row = c.execute("SELECT * FROM evolution_runs WHERE id=?", (run_id,)).fetchone()
    if not run_row:
        raise ValueError("运行不存在")
    return {"run": db.row(run_row), "results": db.rows(c.execute("SELECT * FROM evolution_results WHERE run_id=? ORDER BY id", (run_id,)).fetchall())}


def approve(c, user, candidate_id):
    from . import evolution_reader
    evolution_reader.require_eligible(c, candidate_id)
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    if cand['status'] in ('published', 'rolled_back'):
        raise ValueError('已发布或已回滚的候选不能再次批准')
    if cand["status"] == "approved":
        return candidate(c, candidate_id)
    run_row = c.execute("SELECT * FROM evolution_runs WHERE candidate_id=? AND status='succeeded' ORDER BY id DESC LIMIT 1", (candidate_id,)).fetchone()
    if not run_row:
        raise ValueError("候选尚未通过离线评测")
    good = c.execute("SELECT COUNT(*) FROM evolution_results WHERE run_id=? AND status='succeeded'", (run_row["id"],)).fetchone()[0]
    if good < MIN_APPROVAL_CASES:
        raise ValueError("有效评测案例不足")
    state = _json(run_row['checkpoint'], {})
    if (state.get('schema') != 'paired-eval-v1' or not state.get('isolated_holdout')
            or good != run_row['max_cases'] or not state.get('assessment', {}).get('eligible')
            or state.get('strategy_hash') != hashlib.sha256(cand['strategy_json'].encode()).hexdigest()):
        raise ValueError('未通过隔离留出集的分层成对比较；输出长度不能证明质量提升')
    with db.tx(c):
        c.execute("UPDATE evolution_candidates SET status='approved',failure_reason='',updated_at=? WHERE id=?", (db.now(), candidate_id))
        _audit(c, user, "candidate.approve", candidate_id=candidate_id, run_id=run_row["id"], previous=cand["status"], new="approved",
               details=f"cases={good}")
    return candidate(c, candidate_id)


def publish(c, user, candidate_id):
    from . import evolution_reader
    evolution_reader.require_eligible(c, candidate_id)
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    if cand["status"] not in ("approved", "published"):
        raise ValueError("只有已批准候选才能发布")
    previous = c.execute("SELECT * FROM evolution_releases WHERE status='active' AND variant_id=? ORDER BY id DESC LIMIT 1", (cand['parent_variant_id'],)).fetchone()
    if cand["status"] == "published":
        existing = c.execute("SELECT * FROM evolution_releases WHERE candidate_id=? ORDER BY id DESC LIMIT 1", (candidate_id,)).fetchone()
        return {"release": db.row(existing), "candidate": candidate(c, candidate_id)}
    # Recheck the evidence even if the candidate was approved before migration.
    approved_run = c.execute("SELECT checkpoint FROM evolution_runs WHERE candidate_id=? AND status='succeeded' ORDER BY id DESC LIMIT 1", (candidate_id,)).fetchone()
    state = _json(approved_run[0] if approved_run else '', {})
    if not state.get('isolated_holdout') or not state.get('assessment', {}).get('eligible') or state.get('strategy_hash') != hashlib.sha256(cand['strategy_json'].encode()).hexdigest():
        raise ValueError('发布前必须重新核验固定候选与留出比较')
    from .server import insert_variant, variant_fields
    from . import generation_control
    strategy = state['variant']
    if strategy['_wire_identity'] != generation_control.models_identity(llm.endpoint(strategy)) or strategy['_banned'] != textutil.load_banned(config.BANNED_WORDS_FILE):
        raise ValueError('模型配置或公共禁词已改变，请重新评测')
    fields = variant_fields(strategy)
    fields["name"] = strategy.get("name") or cand["name"]
    # Preserve the immutable model binding snapshot when the candidate inherited one.
    for key in ("model_profile_id", "model_snapshot", "strategy_id", "strategy_version_id", "workflow"):
        if strategy.get(key) not in (None, "", "{}"):
            fields[key] = json.dumps(strategy[key], ensure_ascii=False) if isinstance(strategy[key], dict) else strategy[key]
    uid, _ = _actor(user)
    now = db.now()
    with db.tx(c):
        variant_id = insert_variant(c, fields, kind="prompt", status="approved", parent_id=cand["parent_variant_id"])
        if previous:
            c.execute("UPDATE evolution_releases SET status='superseded' WHERE id=?", (previous["id"],))
        version = f"evolution-{time.strftime('%Y%m%d%H%M%S', time.gmtime())}-{candidate_id}"
        rid = c.execute("INSERT INTO evolution_releases(candidate_id,variant_id,version,status,released_by,released_at,previous_release_id) "
                        "VALUES(?,?,?,?,?,?,?)", (candidate_id, variant_id, version, "active", uid, now, previous["id"] if previous else None)).lastrowid
        c.execute("UPDATE evolution_candidates SET status='published',version=?,updated_at=? WHERE id=?", (version, now, candidate_id))
        _audit(c, user, "candidate.publish", candidate_id=candidate_id, previous="approved", new="published", details=f"release={rid};variant={variant_id}")
    return {"release": db.row(c.execute("SELECT * FROM evolution_releases WHERE id=?", (rid,)).fetchone()), "candidate": candidate(c, candidate_id)}


def rollback(c, user, release_id, reason=""):
    release = c.execute("SELECT * FROM evolution_releases WHERE id=?", (release_id,)).fetchone()
    if not release:
        raise ValueError("发布记录不存在")
    if release["status"] != "active":
        return {"release": db.row(release)}
    with db.tx(c):
        c.execute("UPDATE evolution_releases SET status='rolled_back',rolled_back_at=?,rollback_reason=? WHERE id=?",
                  (db.now(), _clip(reason, 300), release_id))
        c.execute("UPDATE variants SET status='rejected' WHERE id=?", (release['variant_id'],))
        c.execute('UPDATE texts SET active=0,archived=1 WHERE variant_id=?', (release['variant_id'],))
        c.execute("UPDATE jobs SET cancelled=1 WHERE variant_id=? AND status='running'", (release['variant_id'],))
        c.execute("UPDATE evolution_candidates SET status='rolled_back',updated_at=? WHERE id=?", (db.now(), release['candidate_id']))
        previous = None
        if release["previous_release_id"]:
            previous = c.execute("SELECT * FROM evolution_releases WHERE id=?", (release["previous_release_id"],)).fetchone()
            if previous and previous['status'] == 'superseded':
                c.execute("UPDATE evolution_releases SET status='active' WHERE id=?", (previous["id"],))
                previous = c.execute('SELECT * FROM evolution_releases WHERE id=?', (previous['id'],)).fetchone()
        _audit(c, user, "release.rollback", candidate_id=release["candidate_id"], previous="active", new="rolled_back",
               details=f"release={release_id};restored={previous['id'] if previous else 'none'}")
    return {"release": db.row(c.execute("SELECT * FROM evolution_releases WHERE id=?", (release_id,)).fetchone()),
            "restored": db.row(previous) if previous else None}


def releases(c):
    return {"releases": db.rows(c.execute("SELECT * FROM evolution_releases ORDER BY id DESC").fetchall()),
            "audit": db.rows(c.execute("SELECT * FROM evolution_audit ORDER BY id DESC LIMIT 200").fetchall())}


def handle(c, method, parts, user, body, deferred):
    """Route the isolated admin API. `deferred` wraps model work outside DB locks."""
    if parts and parts[0] in ('plans','plan-limits'):
        from . import evolution_plans
        return evolution_plans.handle(c, method, parts, user, body)
    if len(parts)==3 and parts[0]=='candidates' and parts[2]=='reader-evidence' and method=='GET':
        from . import evolution_reader
        return evolution_reader.evidence(c, int(parts[1]))
    if parts == ['continuous']:
        from . import evolution_worker
        if method == 'GET':
            return evolution_worker.status(c)
        if method == 'PUT':
            return evolution_worker.configure(c, user, body)
    if parts == ['datasets', 'holdout'] and method == 'POST':
        return create_holdout(c, user, body)
    if parts == ["datasets"] and method == "GET":
        return datasets(c)
    if parts == ["datasets", "from-feedback"] and method == "POST":
        return dataset_from_feedback(c, user, body)
    if len(parts) == 2 and parts[0] == "datasets" and method == "GET":
        return dataset(c, int(parts[1]))
    if len(parts) == 3 and parts[0] == "datasets" and parts[2] == "approve" and method == "POST":
        return approve_dataset(c, user, int(parts[1]))
    if parts == ["candidates"] and method == "GET":
        return candidates(c)
    if parts == ["candidates"] and method == "POST":
        return create_candidate(c, user, body)
    if len(parts) == 2 and parts[0] == "candidates" and method == "GET":
        return candidate(c, int(parts[1]))
    if len(parts) == 3 and parts[0] == "candidates" and parts[2] == "evaluate" and method == "POST":
        if c.execute('SELECT 1 FROM evolution_plan_cycles WHERE candidate_id=?',(int(parts[1]),)).fetchone():
            raise ValueError('此候选由演进计划管理，请在计划上恢复')
        run_id = start_evaluation(c, user, int(parts[1]), body)
        from . import evolution_worker
        evolution_worker._wake.set()
        return {'run_id': run_id, 'queued': True}
    if len(parts) == 3 and parts[0] == 'runs' and parts[2] == 'retry' and method == 'POST':
        if c.execute('SELECT 1 FROM evolution_plan_cycles WHERE evaluation_run_id=?',(int(parts[1]),)).fetchone():
            raise ValueError('此评测由演进计划管理，请在计划上恢复')
        from . import evolution_runtime, evolution_worker
        result = evolution_runtime.retry(c, int(parts[1]), confirm=body.get('confirm_retry') is True)
        evolution_worker._wake.set()
        return result
    if len(parts) == 3 and parts[0] == "candidates" and parts[2] == "approve" and method == "POST":
        return approve(c, user, int(parts[1]))
    if len(parts) == 3 and parts[0] == "candidates" and parts[2] == "publish" and method == "POST":
        return publish(c, user, int(parts[1]))
    if len(parts) == 2 and parts[0] == "runs" and method == "GET":
        return run_detail(c, int(parts[1]))
    if parts == ["releases"] and method == "GET":
        return releases(c)
    if len(parts) == 3 and parts[0] == "releases" and parts[2] == "rollback" and method == "POST":
        return rollback(c, user, int(parts[1]), body.get("reason", ""))
    raise ValueError("没有这个演进接口")

