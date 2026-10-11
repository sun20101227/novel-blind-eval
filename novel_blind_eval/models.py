"""Cloud-backed key groups, discovered catalogues, immutable model bindings."""
import hashlib
import json
import math
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager

from . import config, credentials, db, model_transport as transport
from .runtime import Pool, Busy, paused

DEFAULT_URL = "https://api.yachiyo8000.cn"
SCHEMA = """
CREATE TABLE IF NOT EXISTS model_groups(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL, protocol TEXT NOT NULL,
 secret_ref TEXT NOT NULL, endpoint_revision INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1, enabled INTEGER DEFAULT 1,
 catalog TEXT DEFAULT '[]', catalog_revision INTEGER DEFAULT 0, discovered_at REAL DEFAULT 0,
 error TEXT DEFAULT '', created_at TEXT, deleted_at TEXT DEFAULT '', manual_models TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS model_profiles(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, group_id TEXT NOT NULL, model TEXT NOT NULL,
 revision INTEGER DEFAULT 1, enabled INTEGER DEFAULT 1, snapshot TEXT NOT NULL,
 tested_at TEXT, test_elapsed REAL, test_error TEXT DEFAULT '', created_at TEXT, deleted_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS model_profile_versions(
 profile_id TEXT NOT NULL, revision INTEGER NOT NULL, snapshot TEXT NOT NULL,
 created_at TEXT, PRIMARY KEY(profile_id,revision));
CREATE TABLE IF NOT EXISTS strategies(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS strategy_versions(
 id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, fingerprint TEXT NOT NULL, body TEXT NOT NULL,
 created_at TEXT, UNIQUE(strategy_id,fingerprint));
"""
_discovering, _discover_lock = set(), threading.Lock()
_slots = threading.Condition()
_inflight = 0
_waiting = deque()
_priority_turn = 0
_priority_cycle = ('interactive', 'interactive', 'interactive', 'background')
_routing = threading.local()
_discovery_pool = Pool(2, 4, 'model-discovery')


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def slot(*, priority='background', check=None):
    global _inflight, _priority_turn
    from . import generation_control as control
    if priority not in ('interactive', 'background'):
        raise ValueError('模型队列优先级不正确')
    ticket = (object(), priority)
    with _slots:
        if len(_waiting) >= 64:
            raise Busy('模型等待队列已满，请稍后重试')
        _waiting.append(ticket)
    acquired = False
    try:
        while not acquired:
            # Never hold the queue lock across database checks. Cancellation,
            # expired windows and shutdown can release waiters immediately.
            control.guard(confirmed=True)
            if check:
                check()
            with _slots:
                selected, turn = None, _priority_turn
                for offset in range(len(_priority_cycle)):
                    turn = (_priority_turn + offset) % len(_priority_cycle)
                    selected = next((t for t in _waiting if t[1] == _priority_cycle[turn]), None)
                    if selected is not None:
                        break
                if selected is ticket and _inflight < max(1, min(10, config.LLM_CONCURRENCY)):
                    _waiting.remove(ticket)
                    _priority_turn = (turn + 1) % len(_priority_cycle)
                    _inflight += 1
                    acquired = True
                    _slots.notify_all()
                else:
                    _slots.wait(.5)
        yield
    finally:
        with _slots:
            if acquired:
                _inflight -= 1
            else:
                _waiting.remove(ticket)
            _slots.notify_all()


@contextmanager
def use(purpose="generation", snapshot=None):
    old = getattr(_routing, "snapshot", None)
    _routing.snapshot = snapshot or default_snapshot(purpose)
    try:
        yield _routing.snapshot
    finally:
        _routing.snapshot = old


def require(condition, message):
    if not condition:
        raise ValueError(message)


def group(c, gid):
    row = c.execute("SELECT * FROM model_groups WHERE id=?", (gid,)).fetchone()
    require(row, "密钥分组不存在")
    require(not row['deleted_at'], "密钥分组已删除，请选择新的模型方案")
    return dict(row)


def profile(c, pid):
    row = c.execute("SELECT * FROM model_profiles WHERE id=?", (pid,)).fetchone()
    require(row, "模型绑定不存在")
    require(not row['deleted_at'], "模型绑定已移除，请选择新的模型方案")
    return dict(row)


def available_models(g):
    """服务商目录里的模型，加上管理员手动填写、并已试调用成功的模型 ID。"""
    return set(json.loads(g["catalog"] or "[]")) | set(json.loads(g.get("manual_models") or "[]"))


def group_public(row):
    data = dict(row)
    data["key_set"] = bool(credentials.model_secret(data.pop("secret_ref")))
    data["catalog"] = json.loads(data["catalog"])
    data["manual_models"] = json.loads(data.get("manual_models") or "[]")
    data["catalog_valid"] = data["catalog_revision"] == data["revision"]
    data["discovering"] = data["id"] in _discovering
    data["directory_url"] = data["base_url"] + "/models"
    return data


def profile_public(row):
    data = dict(row)
    snap = json.loads(data["snapshot"])
    snap.pop("secret_ref", None)
    data["snapshot"] = snap
    data['request_url'] = transport.request_body({**snap, 'parameters': {}}, [], 8000, None, snap['parameters'].get('stream', True))[0]
    return data


def settings(c):
    profiles = []
    for row in c.execute("SELECT * FROM model_profiles WHERE deleted_at='' ORDER BY created_at,id"):
        item = profile_public(row)
        try:
            select_snapshot(c, item['id'])
            item.update(available=True, unavailable_reason='')
        except ValueError as exc:
            item.update(available=False, unavailable_reason=str(exc))
        profiles.append(item)
    return {"default_url": db.get_meta(c, "model_default_url") or DEFAULT_URL,
            "groups": [group_public(r) for r in c.execute("SELECT * FROM model_groups WHERE deleted_at='' ORDER BY created_at,id")],
            "profiles": profiles,
            "pending_cleanup": [dict(id=r['id'], name=r['name']) for r in c.execute("SELECT * FROM model_groups WHERE deleted_at<>''") if credentials.model_secret(r['secret_ref'])],
            "routing": json.loads(db.get_meta(c, "model_routing") or "{}")}


def deletion_preview(c, kind, identifier):
    require(kind in ('group', 'profile'), '删除对象无效')
    table = 'model_groups' if kind == 'group' else 'model_profiles'
    row = c.execute(f'SELECT * FROM {table} WHERE id=?', (identifier,)).fetchone()
    require(row, '配置不存在，请刷新页面')
    target = dict(row)
    profiles = [dict(r) for r in c.execute("SELECT * FROM model_profiles WHERE group_id=? AND deleted_at='' ORDER BY id", (identifier,))] if kind == 'group' else [target]
    ids = {p['id'] for p in profiles}
    configured = json.loads(db.get_meta(c, 'model_routing') or '{}')
    routes = {key: configured.get(key) or configured.get('generation') for key in ('generation', 'analysis', 'improvement')}
    routes = {key: pid for key, pid in routes.items() if pid in ids}
    schemes = sum(json.loads(r['model_snapshot'] or '{}').get('profile_id') in ids for r in c.execute('SELECT model_snapshot FROM variants'))
    token = hashlib.sha256(encode([target, profiles, routes, schemes]).encode()).hexdigest()
    return dict(kind=kind, id=identifier, name=target['name'], deleted=bool(target['deleted_at']),
                profiles=[dict(id=p['id'], name=p['name']) for p in profiles], routes=list(routes), schemes=schemes, confirmation=token)


def remove(kind, identifier, confirmation):
    """Archive configuration, preserving immutable experiment and model history."""
    with db.write():
        with db.connect() as c:
            impact = deletion_preview(c, kind, identifier)
            require(impact['deleted'] or confirmation == impact['confirmation'], '配置已变化，请重新打开删除确认')
            if kind == 'group':
                ref = c.execute('SELECT secret_ref FROM model_groups WHERE id=?', (identifier,)).fetchone()[0]
                c.execute("UPDATE model_groups SET enabled=0,deleted_at=?,catalog='[]',catalog_revision=0,revision=revision+1 WHERE id=? AND deleted_at=''", (db.now(), identifier))
                c.execute("UPDATE model_profiles SET enabled=0,deleted_at=? WHERE group_id=? AND deleted_at=''", (db.now(), identifier))
            else:
                c.execute("UPDATE model_profiles SET enabled=0,deleted_at=? WHERE id=? AND deleted_at=''", (db.now(), identifier))
        # Only erase the local secret after Drive has confirmed the deletion.
        # The archived row retains the opaque reference so a failed cleanup can be retried.
        warning = ''
        if kind == 'group':
            try:
                credentials.model_secret(ref, '')
            except (OSError, ValueError):
                warning = '分组已删除并停止后续调用，但服务器凭据清理失败。请在模型服务中重试清理。'
        return dict(ok=True, warning=warning)


def save_group(data, gid=None, *, discover_catalog=True):
    with db.write(), db.connect() as c:
        old = group(c, gid) if gid else None
        name = str(data.get("name", old["name"] if old else "")).strip()
        require(0 < len(name) <= 80, "请填写分组名称（80 字以内）")
        protocol = data.get("protocol", old["protocol"] if old else "openai")
        require(protocol in ("openai", "anthropic", "gemini"), "请选择有效的目录协议")
        base = transport.normalize_url(data.get("base_url") or (old["base_url"] if old else db.get_meta(c, "model_default_url") or DEFAULT_URL), protocol)
        changed_url = old and (base, protocol) != (old["base_url"], old["protocol"])
        key = data.get("api_key")
        require(key is None or isinstance(key, str), "密钥格式无效")
        changed_key = key is not None and bool(key.strip()) or data.get("clear_key") is True
        secret_ref = uuid.uuid4().hex if not old or changed_url or changed_key else old["secret_ref"]
        if changed_key:
            # Stage a new secret; a failed cloud commit leaves the previous group usable.
            credentials.model_secret(secret_ref, "" if data.get("clear_key") else key)
        gid = gid or uuid.uuid4().hex
        revision = old["revision"] + int(bool(changed_url or changed_key)) if old else 1
        enabled = data.get("enabled", bool(old["enabled"]) if old else True)
        require(type(enabled) is bool, "分组启用状态无效")
        c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,revision,enabled,created_at) VALUES(?,?,?,?,?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET name=excluded.name,base_url=excluded.base_url,protocol=excluded.protocol,"
                  "secret_ref=excluded.secret_ref,revision=excluded.revision,enabled=excluded.enabled",
                  (gid, name, base, protocol, secret_ref, revision, int(enabled), db.now()))
        if old and changed_url:
            c.execute("UPDATE model_groups SET endpoint_revision=endpoint_revision+1 WHERE id=?", (gid,))
            c.execute("UPDATE model_profiles SET enabled=0 WHERE group_id=?", (gid,))
        result = group_public(group(c, gid))
    if discover_catalog:
        start_discovery(gid)
    return result


def discover(gid):
    with db.connect() as c:
        saved = group(c, gid)
    try:
        require(saved["enabled"], "分组已停用")
        key = credentials.model_secret(saved["secret_ref"])
        require(key, "请先填写该分组的 API Key")
        found = transport.discover(saved["base_url"], saved["protocol"], key)
        error = "" if found else "该分组返回空目录，请检查服务商分组权限"
    except (transport.ModelError, ValueError) as exc:
        found, error = None, str(exc)
    except Exception:
        found, error = None, "获取模型目录失败，请检查网络后刷新"
    verified = False
    manual = json.loads(saved.get("manual_models") or "[]")
    if found is None and manual and saved["enabled"]:
        # 不提供目录的服务商：换了密钥后用已手动确认的模型试调用一次，成功就继续可用
        try:
            probe(saved, manual[0])
            verified, error = True, "服务商未提供模型目录；已用手动填写的模型试调用确认密钥可用"
        except ValueError as exc:
            error = error + "；" + str(exc)
    with db.write(), db.connect() as c:
        current = c.execute('SELECT * FROM model_groups WHERE id=?', (gid,)).fetchone()
        if not current or current['deleted_at'] or not current['enabled'] or current["revision"] != saved["revision"]:
            return {"stale": True}
        if verified:
            c.execute("UPDATE model_groups SET catalog_revision=?,error=? WHERE id=?", (saved["revision"], error, gid))
        elif found is not None:
            c.execute("UPDATE model_groups SET catalog=?,catalog_revision=?,discovered_at=?,error=? WHERE id=?",
                      (encode(found), saved["revision"], time.time(), error, gid))
        else:
            c.execute("UPDATE model_groups SET error=? WHERE id=?", (error, gid))
        return group_public(group(c, gid))


def start_discovery(gid):
    if paused():
        raise Busy('管理员已暂停后台任务')
    with _discover_lock:
        if gid in _discovering:
            return
        lease = _discovery_pool.reserve()
        _discovering.add(gid)
    def run():
        try:
            result = discover(gid)
            if result.get("stale"):
                discover(gid)
        except Exception:
            pass  # Store status explains Drive failures; never print provider payloads.
        finally:
            with _discover_lock:
                _discovering.discard(gid)
    try:
        _discovery_pool.run(lease, run)
    except BaseException:
        with _discover_lock:
            _discovering.discard(gid)
        raise


def parameters(data):
    result = {"temperature": .9, "max_tokens": 8000, "timeout": 300, "stream": True, "reasoning": ""}
    require(isinstance(data, dict) and not set(data)-result.keys(), "模型参数包含不支持的字段")
    result.update(data)
    t = result["temperature"]
    require(t is None or type(t) in (int, float) and math.isfinite(t) and 0 <= t <= 2, "温度应为 0–2 或服务商默认")
    for key, low, high in (("max_tokens", 256, 128000), ("timeout", 10, 900)):
        require(type(result[key]) is int and low <= result[key] <= high, f"{key} 超出允许范围 {low}–{high}")
    require(type(result["stream"]) is bool and result["reasoning"] in ("", "low", "medium", "high"), "流式或推理参数无效")
    return result


def bind(c, data, pid=None, *, activate=True):
    old = profile(c, pid) if pid else None
    previous = json.loads(old["snapshot"]) if old else {}
    g = group(c, data.get("group_id", old["group_id"] if old else ""))
    model = data.get("model", old["model"] if old else "")
    require(g["enabled"] and g["revision"] == g["catalog_revision"] and model in available_models(g),
            "请先获取该分组目录再选择模型；服务商不提供目录时，可以手动填写模型 ID 并试调用")
    require(credentials.model_secret(g["secret_ref"]), "该分组尚未设置密钥")
    protocol = data.get("protocol", previous.get("protocol", "openai"))
    require(protocol in transport.PROTOCOLS, "请选择受支持的调用协议")
    name = str(data.get("name") or (old["name"] if old else model)).strip()[:120]
    opts = parameters(data.get("parameters", previous.get("parameters", {})))
    base = g["base_url"]
    # A group uses one explicit API root. Native clients never guess from model names.
    snap = dict(group_id=g["id"], base_url=base, protocol=protocol, model=model, parameters=opts, endpoint_revision=g["endpoint_revision"])
    transport.request_body(snap, [], opts['max_tokens'], opts['temperature'], opts['stream'])
    pid = pid or uuid.uuid4().hex
    revision = old["revision"] + int(snap != {k:v for k,v in previous.items() if k not in ("profile_id", "revision")}) if old else 1
    snap.update(profile_id=pid, revision=revision)
    enabled = data.get("enabled", bool(old["enabled"]) if old else True)
    require(type(enabled) is bool, "启用状态无效")
    c.execute("INSERT INTO model_profiles(id,name,group_id,model,revision,enabled,snapshot,created_at) VALUES(?,?,?,?,?,?,?,?) "
              "ON CONFLICT(id) DO UPDATE SET name=excluded.name,group_id=excluded.group_id,model=excluded.model,revision=excluded.revision,enabled=excluded.enabled,snapshot=excluded.snapshot,tested_at=NULL,test_error=''",
              (pid, name, g["id"], model, revision, int(enabled), encode(snap), db.now()))
    c.execute("INSERT OR IGNORE INTO model_profile_versions VALUES(?,?,?,?)", (pid, revision, encode(snap), db.now()))
    if activate and not db.get_meta(c, "model_routing"):
        db.set_meta(c, "model_routing", encode({"generation": pid, "analysis": "", "improvement": ""}))
    if activate:
        db.set_meta(c, "model_registry_active", "1")
    db.set_meta(c, "requires_models_v2", "1")
    return profile_public(profile(c, pid))


def select_snapshot(c, pid):
    p = profile(c, pid)
    require(p["enabled"], "模型绑定已停用")
    snap = json.loads(p["snapshot"])
    validate_snapshot(c, snap)
    return snap


def validate_snapshot(c, snap):
    g = group(c, snap["group_id"])
    require(g["enabled"], "模型密钥分组已停用")
    p = c.execute('SELECT enabled,deleted_at FROM model_profiles WHERE id=?', (snap.get('profile_id'),)).fetchone()
    require(p and not p['deleted_at'], "模型绑定已移除或不存在")
    require(p['enabled'], "模型绑定已停用")
    require(g["endpoint_revision"] == snap.get("endpoint_revision", 1) and g["base_url"] == snap["base_url"], "分组接口已变更，请创建新的评测方案")
    require(g["revision"] == g["catalog_revision"], "分组凭据已更换，请等待重新获取目录")
    require(snap["model"] in available_models(g), "该模型已不在分组目录中，请选择新的模型方案")
    return g


def default_snapshot(purpose="generation"):
    with db.connect() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='model_profiles'").fetchone():
            return None
        routes = json.loads(db.get_meta(c, "model_routing") or "{}")
        pid = routes.get(purpose) or routes.get("generation")
        require(pid or not db.get_meta(c, "model_registry_active"), "请在模型服务中选择默认生成模型")
        return select_snapshot(c, pid) if pid else None


def resolve(v=None, purpose="generation"):
    v = v or {}
    snap = v.get("model_snapshot")
    if isinstance(snap, str):
        snap = json.loads(snap or "{}")
    snap = snap or getattr(_routing, "snapshot", None)
    # Existing explicitly configured legacy variants retain their identity.
    if not snap and not (v.get("id") or v.get("model") or v.get("base_url")):
        snap = default_snapshot(purpose)
    if not snap:
        return None
    with db.connect() as c:
        g = validate_snapshot(c, snap)
    key = credentials.model_secret(g["secret_ref"])
    require(key, "此模型分组的密钥未设置")
    return {**snap, "key": key}


def routing(c, data):
    require(isinstance(data, dict) and not set(data)-{"generation", "analysis", "improvement", "default_url"}, "用途设置无效")
    routes = json.loads(db.get_meta(c, "model_routing") or "{}")
    for key, value in data.items():
        if key == "default_url":
            transport.normalize_url(value)
            db.set_meta(c, "model_default_url", str(value).strip())
        else:
            if value:
                select_snapshot(c, value)
            routes[key] = value
    db.set_meta(c, "model_routing", encode(routes))
    # Detect intervening edits even if another request changes a route and then restores it.
    db.set_meta(c, "model_routing_revision", str(int(db.get_meta(c, "model_routing_revision") or 0) + 1))
    return routes


STRATEGY_FIELDS = ("system_prompt", "pre_steps", "post_steps", "final_prefix", "workflow")


def strategy_body(v):
    out = {key: v.get(key, "classic" if key == "workflow" else [] if key in ("pre_steps", "post_steps") else "") for key in STRATEGY_FIELDS}
    for key in ("pre_steps", "post_steps"):
        if isinstance(out[key], str):
            out[key] = json.loads(out[key] or "[]")
    return out


def attach_strategy(c, vid, parent_id=None):
    v = dict(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
    if v["kind"] != "prompt":
        return
    parent = c.execute("SELECT strategy_id FROM variants WHERE id=?", (parent_id,)).fetchone() if parent_id else None
    sid = v.get("strategy_id") or (parent[0] if parent else None) or uuid.uuid4().hex
    body = encode(strategy_body(v))
    fingerprint = hashlib.sha256(body.encode()).hexdigest()
    c.execute("INSERT OR IGNORE INTO strategies VALUES(?,?,?)", (sid, v["name"], db.now()))
    c.execute("INSERT OR IGNORE INTO strategy_versions VALUES(?,?,?,?,?)", (uuid.uuid4().hex, sid, fingerprint, body, db.now()))
    version = c.execute("SELECT id FROM strategy_versions WHERE strategy_id=? AND fingerprint=?", (sid, fingerprint)).fetchone()[0]
    c.execute("UPDATE variants SET strategy_id=?,strategy_version_id=? WHERE id=?", (sid, version, vid))


def ensure_schemes(c, variant_ids, profile_ids):
    """Explicit Cartesian preview/creation, no mutable inheritance in generated schemes."""
    schemes = []
    for vid in variant_ids:
        v = c.execute("SELECT * FROM variants WHERE id=? AND kind='prompt' AND status='approved'", (vid,)).fetchone()
        require(v, "只能选择已审核的写法")
        from . import evolution
        require(not evolution.revoked_variant(c, vid), '不能从已回滚写法创建生成方案')
        attach_strategy(c, vid, v["parent_id"])
        v = dict(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
        for pid in profile_ids:
            snap = select_snapshot(c, pid)
            identity = hashlib.sha256(encode([strategy_body(v), snap]).encode()).hexdigest()
            existing = c.execute("SELECT id FROM variants WHERE scheme_key=? AND status='approved'", (identity,)).fetchone()
            if existing:
                schemes.append(existing[0])
                continue
            fields = {k: v[k] for k in ("system_prompt", "pre_steps", "post_steps", "final_prefix", "workflow", "strategy_id", "strategy_version_id")}
            fields.update(kind="prompt", status="approved", name=(v["name"] + " · " + profile(c, pid)["name"])[:120],
                          parent_id=vid, model_profile_id=pid, model_snapshot=encode(snap), scheme_key=identity, created_at=db.now())
            created = c.execute(f"INSERT INTO variants({','.join(fields)}) VALUES({','.join('?' for _ in fields)})", tuple(fields.values())).lastrowid
            schemes.append(created)
    return list(dict.fromkeys(schemes))


def migrate(c):
    """Executed in the authenticated management path; never writes secrets on module import."""
    if db.get_meta(c, "models_migrated_v1"):
        return
    from . import integrations
    values = integrations.settings(c)
    rows = list(c.execute("SELECT * FROM variants WHERE kind='prompt'"))
    configs = [("默认模型", values.get("LLM_BASE_URL", ""), values.get("LLM_MODEL", ""), values.get("LLM_API_KEY", ""), None)]
    configs += [(r["name"], r["base_url"] or values.get("LLM_BASE_URL", ""), r["model"] or values.get("LLM_MODEL", ""),
                 values.get("OTHER_LLM_API_KEY", "") if r["base_url"] else values.get("LLM_API_KEY", ""), r["id"]) for r in rows if r["base_url"] or r["model"]]
    migrated = {}
    for name, base, model, key, vid in configs:
        if not base or not model:
            continue
        signature = (base, model, key)
        if signature not in migrated:
            gid, pid, secret = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
            if key:
                credentials.model_secret(secret, key)
            c.execute("INSERT INTO model_groups(id,name,base_url,protocol,secret_ref,created_at,error) VALUES(?,?,?,'openai',?,?,?)",
                      (gid, "旧配置 · " + name, base.rstrip("/"), secret, db.now(), "旧配置待自动获取目录确认"))
            opts = parameters(dict(temperature=float(values["LLM_TEMPERATURE"]), timeout=int(values["LLM_TIMEOUT"]), stream=values.get("LLM_STREAM", "1") == "1"))
            snap = dict(group_id=gid, base_url=base.rstrip("/"), protocol="openai", model=model, endpoint_revision=1, parameters=opts, profile_id=pid, revision=1)
            c.execute("INSERT INTO model_profiles(id,name,group_id,model,snapshot,created_at) VALUES(?,?,?,?,?,?)", (pid, name, gid, model, encode(snap), db.now()))
            c.execute("INSERT INTO model_profile_versions VALUES(?,1,?,?)", (pid, encode(snap), db.now()))
            migrated[signature] = pid
        # Existing variants keep their legacy fields and generation fingerprints until explicitly rebound.
    for row in rows:
        attach_strategy(c, row["id"], row["parent_id"])
    db.set_meta(c, "models_migrated_v1", "1")


def _group_test_state(g):
    return {key: g[key] for key in ("id", "base_url", "protocol", "revision", "endpoint_revision", "enabled", "deleted_at")}


def _profile_test_state(c, pid):
    snap = select_snapshot(c, pid)
    return dict(snapshot=snap, group=_group_test_state(group(c, snap["group_id"])))


def test_profile(pid, *, expected=None):
    try:
        with db.connect() as c:
            saved = _profile_test_state(c, pid)
    except ValueError:
        if expected is None:
            raise
        return dict(ok=False, stale=True, message="模型或分组配置已变化，请重新测试")
    if expected is not None and saved != expected:
        return dict(ok=False, stale=True, message="模型或分组配置已变化，请重新测试")
    snap = saved["snapshot"]
    from . import llm
    started = time.monotonic()
    try:
        with use(snapshot=snap):
            llm.chat([{"role": "user", "content": "Reply OK."}], max_tokens=snap["parameters"]["max_tokens"], timeout=min(45, snap["parameters"]["timeout"]), attempts=1)
        error = ""
    except (transport.ModelError, ValueError, llm.LLMError, llm.Blocked) as exc:
        error = str(exc)
    with db.write(), db.connect() as c:
        try:
            current = _profile_test_state(c, pid)
        except ValueError:
            current = None
        if current != saved:
            return dict(ok=False, stale=True, message="模型或分组配置在测试期间已变化，测试结果未应用，请重试")
        c.execute("UPDATE model_profiles SET tested_at=?,test_error=?,test_elapsed=? WHERE id=? AND revision=?", (db.now(), error, time.monotonic()-started, pid, snap["revision"]))
    return {"ok": not error, "message": error or "连接成功，测试与生成使用同一配置"}


def probe(g, model, protocol="openai"):
    """用分组的地址和密钥真的调一次这个模型；成功返回耗时，失败抛出带原因的 ValueError。"""
    key = credentials.model_secret(g["secret_ref"])
    require(key, "请先填写该分组的 API Key")
    from . import llm
    ep = dict(base_url=g["base_url"], protocol=protocol, model=model, parameters=parameters({}), key=key)
    started = time.monotonic()
    try:
        llm.chat([{"role": "user", "content": "Reply OK."}], max_tokens=1024, ep=ep, timeout=45, attempts=1)
    except (transport.ModelError, llm.LLMError, llm.Blocked) as exc:
        raise ValueError(f"试调用模型 {model} 失败：{exc}") from None
    return time.monotonic() - started


def add_manual_model(gid, model, protocol="openai"):
    """服务商不提供模型目录（或目录里没有）时，手动填写模型 ID；试调用成功才加入可选模型。"""
    model = str(model or "").strip()
    require(0 < len(model) <= 256 and not any(ord(ch) < 32 for ch in model), "请填写服务商提供的模型 ID")
    require(protocol in transport.PROTOCOLS, "请选择受支持的调用协议")
    with db.connect() as c:
        g = group(c, gid)
    require(g["enabled"], "分组已停用")
    probe(g, model, protocol)
    with db.write(), db.connect() as c:
        current = group(c, gid)
        require(current["revision"] == g["revision"] and current["base_url"] == g["base_url"], "分组配置在试调用期间已变化，请重试")
        manual = sorted(set(json.loads(current["manual_models"] or "[]")) | {model})
        # 试调用成功就证明这把密钥可用，即使目录接口不可用也能继续使用已手动确认的模型
        c.execute("UPDATE model_groups SET manual_models=?,catalog_revision=?,error='' WHERE id=?",
                  (encode(manual), current["revision"], gid))
        return group_public(group(c, gid))


def _quick_group(data):
    """Reuse unchanged credentials; stage changed endpoints/keys without breaking live bindings."""
    gid = data.get("group_id")
    with db.read() as c:
        old = group(c, gid) if gid else None
    protocol = data.get("protocol") or (old["protocol"] if old else "openai")
    require(protocol in ("openai", "anthropic", "gemini"), "请选择有效的接口协议")
    payload = dict(protocol=protocol, name=str(data.get("name") or (old["name"] if old else "快速配置")).strip()[:80] or "快速配置")
    if data.get("base_url"):
        payload["base_url"] = data["base_url"]
    elif old:
        payload["base_url"] = old["base_url"]
    key = data.get("api_key")
    require(key is None or isinstance(key, str), "密钥格式无效")
    if old:
        require(old["enabled"], "分组已停用，请在模型服务中处理")
        same_endpoint = (transport.normalize_url(payload["base_url"], protocol), protocol) == (old["base_url"], old["protocol"])
        old_key = credentials.model_secret(old["secret_ref"])
        if same_endpoint and (not key or key == old_key):
            return old
        # Changing a quick-setup candidate creates a separate group. In particular,
        # never send the saved key to a new endpoint or disable a working binding.
        require(key, "更换接口或凭据时，请填写该接口的 API Key")
    require(key, "请填写 API Key")
    payload["api_key"] = key
    return save_group(payload, discover_catalog=False)


def _routing_test_state(c):
    return (db.get_meta(c, "model_routing"), db.get_meta(c, "model_routing_revision"), db.get_meta(c, "model_registry_active"))


def quick_setup(data):
    """Save a candidate, test it outside the lock, then conditionally promote its routes.

    返回每一步的结果，失败时停在出错的那一步并说明原因。"""
    require(isinstance(data, dict) and not set(data) - {"base_url", "api_key", "model", "protocol", "group_id", "name"}, "快速配置字段不正确")
    model = str(data.get("model") or "").strip()
    with db.read() as c:
        routing_before = _routing_test_state(c)
    steps = []
    def step(name, ok, message):
        steps.append(dict(step=name, ok=ok, message=message))
        return ok
    gid = data.get("group_id") or None
    try:
        g = _quick_group(data)
        gid = g["id"]
        protocol = g["protocol"]
        group_before = _group_test_state(g)
        step("group", True, f"已保存分组「{g['name']}」：{g['base_url']}")
    except (ValueError, Busy) as exc:
        step("group", False, str(exc))
        return dict(ok=False, steps=steps)
    try:
        found = discover(gid)
        require(not found.get("stale") and _group_test_state(found) == group_before, "分组配置在获取目录期间已变化，请重试")
    except ValueError as exc:
        step("catalog", False, str(exc))
        return dict(ok=False, steps=steps, group_id=gid)
    catalog = found.get("catalog") or []
    if found.get("catalog_valid") and catalog:
        step("catalog", True, f"已获取模型目录，共 {len(catalog)} 个模型")
    else:
        step("catalog", True, "服务商没有返回模型目录（" + (found.get("error") or "目录为空") + "），改为按填写的模型 ID 试调用")
    if not model:
        if not catalog:
            step("model", False, "服务商不提供模型目录，请填写要使用的模型 ID")
            return dict(ok=False, steps=steps, group_id=gid)
        return dict(ok=False, steps=steps, group_id=gid, catalog=catalog, needs_model=True)
    if not (found.get("catalog_valid") and model in catalog):
        try:
            add_manual_model(gid, model, protocol)
            step("model", True, f"模型 {model} 试调用成功，已加入可选模型")
        except ValueError as exc:
            step("model", False, str(exc))
            return dict(ok=False, steps=steps, group_id=gid, catalog=catalog)
    else:
        step("model", True, f"模型 {model} 在服务商目录中")
    try:
        with db.write(), db.connect() as c:
            require(_group_test_state(group(c, gid)) == group_before, "分组配置已变化，请重试")
            current_pid = json.loads(db.get_meta(c, "model_routing") or "{}").get("generation", "")
            candidates = c.execute("SELECT * FROM model_profiles WHERE group_id=? AND model=? AND deleted_at='' "
                                   "ORDER BY (id=?) DESC,enabled DESC,created_at DESC,rowid DESC",
                                   (gid, model, current_pid)).fetchall()
            existing = next((dict(p) for p in candidates if json.loads(p["snapshot"])["protocol"] == protocol), None)
            # Reusing a profile must not reset its parameters, revision or enabled state.
            pid = existing["id"] if existing else bind(c, dict(group_id=gid, model=model, protocol=protocol), activate=False)["id"]
            tested = _profile_test_state(c, pid)
    except ValueError as exc:
        step("bind", False, str(exc))
        return dict(ok=False, steps=steps, group_id=gid)
    step("bind", True, "已复用模型绑定，等待测试" if existing else "已保存候选模型，等待测试")
    result = test_profile(pid, expected=tested)
    step("test", result["ok"], result["message"])
    if not result["ok"]:
        return dict(ok=False, steps=steps, group_id=gid, profile_id=pid)
    try:
        with db.write(), db.connect() as c:
            require(_routing_test_state(c) == routing_before, "默认用途在配置期间已被修改，本次未覆盖，请检查后重试")
            require(_profile_test_state(c, pid) == tested, "模型或分组配置已变化，本次未切换默认用途，请重试")
            current = json.loads(db.get_meta(c, "model_routing") or "{}")
            def usable(value):
                try:
                    return bool(value) and select_snapshot(c, value) is not None
                except ValueError:
                    return False
            # 生成默认模型换成这次配置的；素材处理和反馈改进已经指向其他可用模型时保持不变
            change = {"generation": pid, **{k: pid for k in ("analysis", "improvement") if not usable(current.get(k))}}
            routes = routing(c, change)
            db.set_meta(c, "model_registry_active", "1")
    except ValueError as exc:
        step("routing", False, str(exc))
        return dict(ok=False, steps=steps, group_id=gid, profile_id=pid)
    names = {"generation": "生成", "analysis": "素材处理", "improvement": "反馈改进"}
    step("routing", True, "测试通过，已设为" + "、".join(names[k] for k in change) + "的默认模型")
    return dict(ok=True, steps=steps, group_id=gid, profile_id=pid, routing=routes)


def reject_legacy_edits(c, keys):
    if db.get_meta(c, 'model_registry_active') and any(k.upper() in ('LLM_BASE_URL','LLM_MODEL','LLM_API_KEY','OTHER_LLM_API_KEY','LLM_TEMPERATURE','LLM_TIMEOUT','LLM_STREAM') for k in keys):
        raise ValueError('模型配置已迁移，请在系统设置 → 模型服务中管理分组与绑定')
