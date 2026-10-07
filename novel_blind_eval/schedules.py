"""Single-instance, server-owned generation windows. All durable state is in Drive."""
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from . import config, db, experiments, llm, models
from .generation_control import Paused

SCHEMA = """
CREATE TABLE IF NOT EXISTS generation_schedules(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, revision INTEGER DEFAULT 1, enabled INTEGER DEFAULT 0,
 spec TEXT NOT NULL, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS schedule_runs(
 id TEXT PRIMARY KEY, schedule_id TEXT NOT NULL, revision INTEGER NOT NULL, window_start TEXT NOT NULL,
 window_end REAL NOT NULL, manual INTEGER DEFAULT 0, spec TEXT NOT NULL, calls INTEGER DEFAULT 0,
 status TEXT DEFAULT 'waiting', message TEXT DEFAULT '', created_at TEXT,
 UNIQUE(schedule_id,revision,window_start));
"""
_tick_lock = threading.Lock()
_started = False


def current_window(spec, now=None):
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(timezone(timedelta(minutes=spec["utc_offset"])))
    h, m = map(int, spec["start"].split(":"))
    eh, em = map(int, spec["end"].split(":"))
    for day in (local.date(), local.date()-timedelta(days=1)):
        begin = datetime(day.year, day.month, day.day, h, m, tzinfo=local.tzinfo)
        end = begin.replace(hour=eh, minute=em)
        if end <= begin:
            end += timedelta(days=1)
        if day.weekday() in spec["weekdays"] and begin <= local < end:
            return begin.astimezone(timezone.utc), end.astimezone(timezone.utc)
    return None


def next_window(spec, now=None):
    now = now or datetime.now(timezone.utc)
    active = current_window(spec, now)
    if active:
        return {"start": active[0].isoformat(), "end": active[1].isoformat(), "active": True}
    local = now.astimezone(timezone(timedelta(minutes=spec["utc_offset"])))
    h, m = map(int, spec["start"].split(":"))
    for days in range(8):
        candidate = (local+timedelta(days=days)).replace(hour=h, minute=m, second=0, microsecond=0)
        if candidate > local and candidate.weekday() in spec["weekdays"]:
            win = current_window(spec, candidate)
            return {"start": win[0].isoformat(), "end": win[1].isoformat(), "active": False}


def validate(data, *, timed=True):
    require = models.require
    scope = data.get("scope", "ordinary")
    require(scope in ("ordinary", "selected", "batch"), "请选择普通情境、指定情境或实验批次")
    spec = {"scope": scope, "batch_id": int(data.get("batch_id") or 0) or None,
            "variant_ids": sorted(set(int(x) for x in data.get("variant_ids", []))),
            "profile_ids": list(dict.fromkeys(data.get("profile_ids", []))),
            "premise_ids": sorted(set(int(x) for x in data.get("premise_ids", []))),
            "samples": data.get("samples", 1), "call_limit": data.get("call_limit", 100),
            "utc_offset": data.get("utc_offset", 480), "weekdays": sorted(set(data.get("weekdays", range(7)))),
            "start": data.get("start", ""), "end": data.get("end", "")}
    require(type(spec["samples"]) is int and 1 <= spec["samples"] <= 5, "目标篇数应为 1–5")
    require(type(spec["call_limit"]) is int and 1 <= spec["call_limit"] <= 10000, "窗口调用上限应为 1–10000")
    require(type(spec["utc_offset"]) is int and -720 <= spec["utc_offset"] <= 840, "时区偏移无效")
    require(spec["weekdays"] and all(type(x) is int and 0 <= x <= 6 for x in spec["weekdays"]), "请选择有效的星期")
    require(len(spec["variant_ids"]) <= 20 and len(spec["profile_ids"]) <= 20 and len(spec["premise_ids"]) <= 1000, "一次选择的范围过大")
    if timed:
        import re
        require(all(isinstance(spec[k], str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", spec[k]) for k in ("start", "end")) and spec["start"] != spec["end"], "请填写不同的开始与结束时间")
    require(scope != "batch" or spec["batch_id"], "请选择实验批次")
    require(scope != "selected" or spec["premise_ids"], "请选择情境")
    require(scope == "batch" or spec["variant_ids"], "请选择已审核写法")
    return spec


def scope(c, spec):
    if spec["scope"] == "batch":
        b = experiments.get(c, spec["batch_id"])
        variants = [b["baseline_id"], *(b["candidate_ids"] if b["status"] == "development" else [b["frozen_candidate"]])]
        variants, premises = experiments.generation_request(c, b["id"], variants, None)
        return variants, premises, b["id"]
    variants = spec["variant_ids"]
    variants, premises = experiments.generation_request(c, None, variants, spec["premise_ids"] if spec["scope"] == "selected" else None)
    return variants, premises, None


def prepare(c, spec):
    if spec["scope"] != "batch" and spec["profile_ids"]:
        spec = {**spec, "variant_ids": models.ensure_schemes(c, spec["variant_ids"], spec["profile_ids"]), "profile_ids": []}
    variants, ids, batch_id = scope(c, spec)
    for vid in variants:
        v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
        models.require(v and v["kind"] == "prompt" and v["status"] == "approved", "请选择已审核的写法")
        models.require(v.get("workflow", "classic") == "classic", "自动供稿使用直接生成与自定义前后步骤；审稿流程请手动运行")
        models.require(v.get("model_snapshot") not in (None, "", "{}"), "自动供稿需选择从分组目录创建的模型方案")
    # Save an immutable scheme + task-rule fingerprint when enabling a plan.
    spec["fingerprints"] = {str(vid): llm.generation_record(db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone()), {"text": ""}) for vid in variants}
    spec["rules"] = {k: getattr(config, k) for k in ("CHAPTER_CHARS", "EXCERPT_CHARS", "CONTEXT_CHARS", "CONT_MAX_CHARS")}
    return spec


def preview(c, data):
    spec = validate(data, timed=False)
    variants, ids, batch_id = scope(c, spec)
    if spec["scope"] != "batch" and spec["profile_ids"]:
        plans = []
        for vid in variants:
            v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
            models.require(v and v["status"] == "approved" and v["kind"] == "prompt", "请选择已审核写法")
            for pid in spec["profile_ids"]:
                snap = models.select_snapshot(c, pid)
                # Existing scheme is matched by strategy fingerprint without creating records during preview.
                body = models.encode(models.strategy_body(v))
                existing = next((r["id"] for r in c.execute("SELECT * FROM variants WHERE model_snapshot=? AND status='approved'", (models.encode(snap),))
                                 if models.encode(models.strategy_body(dict(r))) == body), None)
                if existing:
                    plan = llm.generation_plan(c, existing, ids, spec["samples"])
                else:
                    total = len(ids) * spec["samples"]
                    plan = dict(total=total, calls=total*(1+len(v["pre_steps"])+len(v["post_steps"])), configured=True, configuration_changed=False)
                plans.append({**plan, "name": v["name"]+" · "+models.profile(c, pid)["name"]})
    else:
        plans = [llm.generation_plan(c, vid, ids, spec["samples"]) for vid in variants]
    return dict(plans=plans, total=sum(p["total"] for p in plans), calls=sum(p["calls"] for p in plans))


def save(c, data, sid=None):
    old = c.execute("SELECT * FROM generation_schedules WHERE id=?", (sid,)).fetchone() if sid else None
    models.require(not sid or old, "自动计划不存在")
    if old and not data.get("spec"):
        enabled = data.get("enabled")
        models.require(type(enabled) is bool, "请选择启用或暂停")
        c.execute("UPDATE generation_schedules SET enabled=?,updated_at=? WHERE id=?", (int(enabled), db.now(), sid))
        return dict(id=sid)
    spec = prepare(c, validate(data.get("spec", data)))
    name = str(data.get("name") or "自动盲测供稿")[:80]
    enabled = data.get("enabled", False)
    models.require(type(enabled) is bool, "启用状态无效")
    sid = sid or uuid.uuid4().hex
    revision = old["revision"]+1 if old else 1
    c.execute("INSERT INTO generation_schedules(id,name,revision,enabled,spec,created_at,updated_at) VALUES(?,?,?,?,?,?,?) "
              "ON CONFLICT(id) DO UPDATE SET name=excluded.name,revision=excluded.revision,enabled=excluded.enabled,spec=excluded.spec,error='',updated_at=excluded.updated_at",
              (sid, name, revision, int(enabled), models.encode(spec), db.now(), db.now()))
    db.set_meta(c, "requires_models_v2", "1")
    return dict(id=sid)


def run_once(c, data):
    spec = prepare(c, validate(data, timed=False))
    sid, wid = uuid.uuid4().hex, uuid.uuid4().hex
    c.execute("INSERT INTO schedule_runs(id,schedule_id,revision,window_start,window_end,manual,spec,created_at) VALUES(?,?,1,?,0,1,?,?)",
              (wid, sid, db.now(), models.encode(spec), db.now()))
    return {"run_id": wid}


def check_window(c, wid, *, quota=True):
    row = c.execute("SELECT * FROM schedule_runs WHERE id=?", (wid,)).fetchone()
    if not row or row["status"] == "cancelled":
        raise Paused("本轮运行已取消")
    spec = json.loads(row["spec"])
    if quota and row["calls"] >= spec["call_limit"]:
        raise Paused("已达到本窗口调用上限")
    if not row["manual"]:
        schedule = c.execute("SELECT * FROM generation_schedules WHERE id=?", (row["schedule_id"],)).fetchone()
        if not schedule or not schedule["enabled"] or schedule["revision"] != row["revision"]:
            raise Paused("自动计划已暂停或修改")
        if time.time() >= row["window_end"]:
            raise Paused("运行时段已结束，已保存步骤将在下个时段继续")
    if spec.get("rules") != {k: getattr(config, k) for k in spec.get("rules", {})}:
        raise Paused("生成篇幅规则已修改，请预览并重新保存计划")


def run_window(wid):
    with db.connect() as c:
        check_window(c, wid)
        run = dict(c.execute("SELECT * FROM schedule_runs WHERE id=?", (wid,)).fetchone())
        spec = json.loads(run["spec"])
        variants, ids, batch_id = scope(c, spec)
    problems, launched = [], []
    # One sample per scheme per pass prevents a large first scheme monopolising the window.
    with db.connect() as c:
        variants.sort(key=lambda vid: sum(p['existing'] for p in llm.generation_plan(c, vid, ids, spec['samples'])['premises']))
    for vid in variants:
        try:
            with db.connect() as c:
                check_window(c, wid)
                if c.execute("SELECT 1 FROM jobs WHERE variant_id=? AND status='running'", (vid,)).fetchone():
                    continue
                v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
                if spec.get("fingerprints", {}).get(str(vid)) != llm.generation_record(v, {"text": ""}):
                    raise Paused("评测方案发生变化，请重新保存计划")
                if c.execute("SELECT 1 FROM generation_runs WHERE variant_id=? AND status!='finished' AND (status='uncertain' OR blocked_window=?)", (vid, wid)).fetchone():
                    problems.append("有执行项等待重试，请查看生成任务")
                    continue
                plan = llm.generation_plan(c, vid, ids, spec["samples"])
            if plan["total"]:
                item = min((p for p in plan['premises'] if p['needed']), key=lambda p: (p['existing'], p['id']))
                launched.append(llm.start_job(vid, [item['id']], item['existing']+1, batch_id=batch_id, schedule_run_id=wid))
        except (ValueError, llm.LLMError) as exc:
            problems.append(str(exc))
    with db.write(), db.connect() as c:
        active = c.execute("SELECT 1 FROM jobs WHERE schedule_run_id=? AND status='running'", (wid,)).fetchone()
        remaining = any(llm.generation_plan(c, vid, ids, spec['samples'])['total'] for vid in variants)
        status, message = "running" if active else "waiting" if problems or remaining else "satisfied", "；".join(problems)[:600]
        c.execute("UPDATE schedule_runs SET status=?,message=? WHERE id=? AND status!='cancelled' AND (status!=? OR message!=?)", (status, message, wid, status, message))
    return launched


from .runtime import periodic


@periodic
def tick(now=None):
    from .updater import draining, state
    if draining.is_set() or state().get('pending'):
        return
    if not _tick_lock.acquire(blocking=False):
        return
    try:
        from .generation_control import recover, resume_interrupted
        if recover() is False:
            return
        resume_interrupted()
        with db.connect() as c:
            saved = [dict(r) for r in c.execute("SELECT * FROM generation_schedules WHERE enabled=1")]
        for schedule in saved:
            window = current_window(json.loads(schedule["spec"]), now)
            if window:
                with db.write(), db.connect() as c:
                    if c.execute("SELECT 1 FROM schedule_runs WHERE schedule_id=? AND revision=? AND window_start=?", (schedule["id"], schedule["revision"], window[0].isoformat())).fetchone():
                        continue
                    c.execute("INSERT OR IGNORE INTO schedule_runs(id,schedule_id,revision,window_start,window_end,spec,created_at) VALUES(?,?,?,?,?,?,?)",
                              (uuid.uuid4().hex, schedule["id"], schedule["revision"], window[0].isoformat(), window[1].timestamp(), schedule["spec"], db.now()))
        with db.connect() as c:
            c.execute("UPDATE schedule_runs SET status='paused',message='运行时段已结束，等待下个窗口' WHERE manual=0 AND window_end<=? AND status IN ('waiting','running')", (time.time(),))
            runs = [dict(r) for r in c.execute("SELECT * FROM schedule_runs WHERE status!='cancelled' AND (manual=1 OR window_end>?) ORDER BY created_at", (time.time(),))]
        for run in runs:
            if run["manual"] and run["status"] in ("satisfied", "paused"):
                continue
            try:
                run_window(run["id"])
            except (ValueError, llm.LLMError) as exc:
                with db.connect() as c:
                    c.execute("UPDATE schedule_runs SET status='paused',message=? WHERE id=? AND (status!='paused' OR message!=?)", (str(exc)[:600], run["id"], str(exc)[:600]))
    finally:
        _tick_lock.release()


def listing(c):
    schedules = []
    for row in c.execute("SELECT * FROM generation_schedules ORDER BY created_at DESC"):
        value = dict(row)
        value["spec"] = json.loads(value["spec"])
        value["next_window"] = next_window(value["spec"]) if value["enabled"] else None
        schedules.append(value)
    runs = [dict(r) for r in c.execute("SELECT id,schedule_id,window_start,window_end,manual,calls,status,message FROM schedule_runs ORDER BY created_at DESC LIMIT 50")]
    return {"schedules": schedules, "runs": runs}


def start():
    global _started
    if _started:
        return
    _started = True
    def loop():
        recovered = False
        while True:
            try:
                if config.STORAGE_BACKEND == "drive":
                    from .cloud import store
                    if not store.ready():
                        time.sleep(5)
                        continue
                if not recovered:
                    from .generation_control import recover
                    if periodic(recover)() is False:
                        time.sleep(1)
                        continue
                    recovered = True
                tick()
            except Exception:
                pass  # A disconnected Drive pauses the scheduler; no local fallback.
            time.sleep(10)
    threading.Thread(target=loop, daemon=True).start()
