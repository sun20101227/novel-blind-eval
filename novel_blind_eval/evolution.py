"""安全的提示词演进闭环。

这里的表和执行器与生产写法分开：反馈只能生成评测集，评测只能生成候选，
只有真实的主管理员会话才能把已通过候选显式发布成新的 variants 版本。
"""
import hashlib
import json
import re
import time

from . import db, llm, textutil

MAX_CASES = 50
MAX_CALLS = 100
MAX_CONCURRENCY = 2
MIN_APPROVAL_CASES = 1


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


def dataset_from_feedback(c, user, body):
    name = _clip(body.get("name"), 80) or "读者反馈评测集"
    description = _clip(body.get("description"), 300)
    try:
        maximum = max(1, min(MAX_CASES, int(body.get("max_cases") or 20)))
    except (TypeError, ValueError):
        raise ValueError("max_cases 不正确") from None
    include_comments = bool(body.get("include_comments", True))
    # A holdout split, internal sample, human-AI sample, and archived text are
    # never eligible. The query uses actual judged AI text only.
    rows = c.execute(
        "SELECT t.id text_id,t.premise_id,t.content,t.source_note,j.id judgment_id,j.comment,j.tags "
        "FROM judgments j JOIN texts t ON t.id=j.text_id JOIN variants v ON v.id=t.variant_id "
        "LEFT JOIN premises p ON p.id=t.premise_id "
        "WHERE j.fast=0 AND t.archived=0 AND COALESCE(v.internal,0)=0 AND v.kind='prompt' "
        "AND COALESCE(p.mode,'standard')='standard' AND COALESCE(j.split,'')!='holdout' "
        "ORDER BY j.id DESC LIMIT ?", (maximum * 4,)).fetchall()
    selected = []
    seen = set()
    for r in rows:
        input_text = _clip(r["source_note"] or "", 1200)
        if not input_text:
            premise = c.execute("SELECT text FROM premises WHERE id=?", (r["premise_id"],)).fetchone()
            input_text = _clip(premise[0] if premise else "", 1200)
        if not input_text:
            continue
        notes = _clip(r["comment"] if include_comments else "", 1000)
        digest = _case_hash(r["text_id"], r["judgment_id"], input_text, notes)
        if digest in seen:
            continue
        seen.add(digest)
        selected.append((r, input_text, notes, digest))
        if len(selected) >= maximum:
            break
    need = len(selected)
    uid, _ = _actor(user)
    # Dataset approval is an explicit human action, separate from collecting cases.
    status = "draft"
    now = db.now()
    with db.tx(c):
        did = c.execute("INSERT INTO evolution_datasets(name,description,source,status,created_by,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)", (name, description, "feedback", status, uid, now, now)).lastrowid
        c.executemany("INSERT INTO evolution_cases(dataset_id,premise_id,text_id,judgment_id,input_text,target_notes,tags,source_hash,created_at) "
                      "VALUES(?,?,?,?,?,?,?,?,?)", ((did, r["premise_id"], r["text_id"], r["judgment_id"], text, notes,
                                                      r["tags"] or "[]", digest, now) for r, text, notes, digest in selected))
        _audit(c, user, "dataset.create_from_feedback", details=f"dataset={did};cases={need}")
    return dataset(c, did)


def approve_dataset(c, user, dataset_id):
    row = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (dataset_id,)).fetchone()
    if not row:
        raise ValueError("评测集不存在")
    count = c.execute("SELECT COUNT(*) FROM evolution_cases WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
    if not count:
        raise ValueError("评测集没有案例")
    with db.tx(c):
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


def create_candidate(c, user, body):
    try:
        dataset_id = int(body.get("dataset_id"))
    except (TypeError, ValueError):
        raise ValueError("请指定评测集") from None
    ds = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (dataset_id,)).fetchone()
    if not ds or ds["status"] != "approved":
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
    uid, _ = _actor(user)
    now = db.now()
    with db.tx(c):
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
    return c.execute("SELECT id FROM evolution_runs WHERE status IN ('queued','running') LIMIT 1").fetchone()


def start_evaluation(c, user, candidate_id, body):
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    ds = c.execute("SELECT * FROM evolution_datasets WHERE id=?", (cand["dataset_id"],)).fetchone()
    if not ds or ds["status"] != "approved":
        raise ValueError("评测集尚未批准")
    if _active_run(c):
        raise RuntimeError("已有提示词演进任务正在运行")
    try:
        max_cases = int(body.get("max_cases") or MAX_CASES)
        max_calls = int(body.get("max_calls") or MAX_CALLS)
        concurrency = int(body.get("concurrency") or 1)
    except (TypeError, ValueError):
        raise ValueError("评测上限不正确") from None
    if not 1 <= max_cases <= MAX_CASES or not 1 <= max_calls <= MAX_CALLS or not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"评测上限为 {MAX_CASES} 案例、{MAX_CALLS} 次调用、并发 {MAX_CONCURRENCY}")
    cases = c.execute("SELECT id FROM evolution_cases WHERE dataset_id=? ORDER BY id LIMIT ?", (ds["id"], max_cases)).fetchall()
    if not cases:
        raise ValueError("评测集没有可用案例")
    uid, _ = _actor(user)
    now = db.now()
    with db.tx(c):
        run_id = c.execute("INSERT INTO evolution_runs(candidate_id,dataset_id,status,requested_by,max_cases,max_calls,concurrency,created_at) "
                           "VALUES(?,?,?,?,?,?,?,?)", (candidate_id, ds["id"], "queued", uid, len(cases), max_calls, concurrency, now)).lastrowid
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
    """Execute a fixed snapshot. The caller runs this after releasing request DB locks."""
    with db.write(), db.connect() as target:
        run_row = target.execute("SELECT * FROM evolution_runs WHERE id=?", (run_id,)).fetchone()
        if not run_row or run_row["status"] not in ("queued", "running"):
            return {"run": db.row(run_row)} if run_row else {"error": "运行不存在"}
        cand = target.execute("SELECT * FROM evolution_candidates WHERE id=?", (run_row["candidate_id"],)).fetchone()
        cases = target.execute("SELECT r.id result_id,c.* FROM evolution_results r JOIN evolution_cases c ON c.id=r.case_id "
                               "WHERE r.run_id=? ORDER BY r.id", (run_id,)).fetchall()
        strategy = _json(cand["strategy_json"], {})
        parent = db.row(target.execute("SELECT * FROM variants WHERE id=?", (cand["parent_variant_id"],)).fetchone()) if cand["parent_variant_id"] else {}
        variant = {**(parent or {}), **strategy}
        target.execute("UPDATE evolution_runs SET status='running',started_at=? WHERE id=?", (db.now(), run_id))
        target.commit()
    calls = tokens = 0
    failures = 0
    for item in cases:
        if calls >= run_row["max_calls"]:
            failures += 1
            with db.write(), db.connect() as target:
                target.execute("UPDATE evolution_results SET status='failed',error=? WHERE id=?", ("达到调用上限", item["result_id"]))
            continue
        try:
            before = getattr(llm._usage, "calls", 0)
            output = llm.chat(_messages(strategy, item["input_text"]), max_tokens=4000, ep=llm.endpoint(variant), attempts=1)
            calls += max(1, getattr(llm._usage, "calls", 0) - before)
            tokens += int(getattr(llm._usage, "tokens", 0) or 0)
            score = 1.0 if textutil.nchars(output) >= 20 else 0.0
            with db.write(), db.connect() as target:
                target.execute("UPDATE evolution_results SET status='succeeded',output=?,score=? WHERE id=?", (output[:20000], score, item["result_id"]))
        except Exception as exc:  # noqa: BLE001 - preserve failure for the admin UI
            failures += 1
            calls += 1
            with db.write(), db.connect() as target:
                target.execute("UPDATE evolution_results SET status='failed',error=? WHERE id=?", (_clip(str(exc), 300), item["result_id"]))
    status = "succeeded" if failures == 0 and cases else "failed"
    error = "部分案例评测失败" if failures else ""
    with db.write(), db.connect() as target:
        target.execute("UPDATE evolution_runs SET status=?,calls=?,tokens=?,finished_at=?,error=?,checkpoint=? WHERE id=?",
                       (status, calls, tokens, db.now(), error, json.dumps({"completed": len(cases) - failures, "total": len(cases)}), run_id))
        target.execute("UPDATE evolution_candidates SET status=?,failure_reason=?,updated_at=? WHERE id=?",
                       ("draft" if status == "succeeded" else "rejected", error, db.now(), run_row["candidate_id"]))
        return {"run": db.row(target.execute("SELECT * FROM evolution_runs WHERE id=?", (run_id,)).fetchone()),
                "results": db.rows(target.execute("SELECT * FROM evolution_results WHERE run_id=? ORDER BY id", (run_id,)).fetchall())}


def run_detail(c, run_id):
    run_row = c.execute("SELECT * FROM evolution_runs WHERE id=?", (run_id,)).fetchone()
    if not run_row:
        raise ValueError("运行不存在")
    return {"run": db.row(run_row), "results": db.rows(c.execute("SELECT * FROM evolution_results WHERE run_id=? ORDER BY id", (run_id,)).fetchall())}


def approve(c, user, candidate_id):
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    if cand["status"] == "approved":
        return candidate(c, candidate_id)
    run_row = c.execute("SELECT * FROM evolution_runs WHERE candidate_id=? AND status='succeeded' ORDER BY id DESC LIMIT 1", (candidate_id,)).fetchone()
    if not run_row:
        raise ValueError("候选尚未通过离线评测")
    good = c.execute("SELECT COUNT(*) FROM evolution_results WHERE run_id=? AND status='succeeded'", (run_row["id"],)).fetchone()[0]
    if good < MIN_APPROVAL_CASES:
        raise ValueError("有效评测案例不足")
    with db.tx(c):
        c.execute("UPDATE evolution_candidates SET status='approved',failure_reason='',updated_at=? WHERE id=?", (db.now(), candidate_id))
        _audit(c, user, "candidate.approve", candidate_id=candidate_id, run_id=run_row["id"], previous=cand["status"], new="approved",
               details=f"cases={good}")
    return candidate(c, candidate_id)


def publish(c, user, candidate_id):
    cand = c.execute("SELECT * FROM evolution_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not cand:
        raise ValueError("候选不存在")
    if cand["status"] not in ("approved", "published"):
        raise ValueError("只有已批准候选才能发布")
    previous = c.execute("SELECT * FROM evolution_releases WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()
    if cand["status"] == "published":
        existing = c.execute("SELECT * FROM evolution_releases WHERE candidate_id=? ORDER BY id DESC LIMIT 1", (candidate_id,)).fetchone()
        return {"release": db.row(existing), "candidate": candidate(c, candidate_id)}
    from .server import insert_variant, variant_fields
    strategy = _json(cand["strategy_json"], {})
    parent = db.row(c.execute("SELECT * FROM variants WHERE id=?", (cand["parent_variant_id"],)).fetchone()) if cand["parent_variant_id"] else {}
    fields = variant_fields({**(parent or {}), **strategy})
    fields["name"] = strategy.get("name") or cand["name"]
    # Preserve the immutable model binding snapshot when the candidate inherited one.
    for key in ("model_profile_id", "model_snapshot", "strategy_id", "strategy_version_id", "workflow"):
        if strategy.get(key) not in (None, "", "{}"):
            fields[key] = strategy[key]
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
        previous = None
        if release["previous_release_id"]:
            previous = c.execute("SELECT * FROM evolution_releases WHERE id=?", (release["previous_release_id"],)).fetchone()
            if previous:
                c.execute("UPDATE evolution_releases SET status='active' WHERE id=?", (previous["id"],))
        _audit(c, user, "release.rollback", candidate_id=release["candidate_id"], previous="active", new="rolled_back",
               details=f"release={release_id};restored={previous['id'] if previous else 'none'}")
    return {"release": db.row(c.execute("SELECT * FROM evolution_releases WHERE id=?", (release_id,)).fetchone()),
            "restored": db.row(previous) if previous else None}


def releases(c):
    return {"releases": db.rows(c.execute("SELECT * FROM evolution_releases ORDER BY id DESC").fetchall()),
            "audit": db.rows(c.execute("SELECT * FROM evolution_audit ORDER BY id DESC LIMIT 200").fetchall())}


def handle(c, method, parts, user, body, deferred):
    """Route the isolated admin API. `deferred` wraps model work outside DB locks."""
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
        run_id = start_evaluation(c, user, int(parts[1]), body)
        return deferred(lambda: run(c, run_id))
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

