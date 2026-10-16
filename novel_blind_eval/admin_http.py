"""管理接口 /api/admin/*：按业务分组的路由。

Handler.admin 依次调用 BEFORE_DRIVE_GUARD 和 GROUPS 里的分组，第一个处理了请求的分组返回结果；
分组不认识这个路径时返回 UNHANDLED，交给下一组。顺序和拆分前的 if 链保持一致：
前几组在“云盘模式禁止本地运维”检查之前，其余在它之后，并共用一次解析好的请求体 b。
h 是当前请求的 Handler，权限判断、请求体和会话都从它取。
"""
import json
import re
import uuid

from . import auth, config, db, integrations, llm, logs, stats, textutil
from .server import MIN_SUMMARY, ApiError, Deferred, clip, insert_variant, need, save_export, variant_fields

UNHANDLED = object()


def model_governance(h, c, method, parts, q, b):
    """全站资源治理。"""
    if parts and parts[0] == 'model-governance':
        from . import model_governance as governance
        if method == 'GET' and len(parts) == 1:
            return {**governance.status(c), 'can_manage': h.is_super_admin(c)}
        try:
            with db.tx(c):
                need(h.is_super_admin(c), '全站资源治理需要主管理员会话', 403)
                if method == 'PUT' and len(parts) == 1:
                    return governance.configure(c, h.body())
                if method == 'POST' and len(parts) == 3 and parts[2] == 'acknowledge':
                    return governance.acknowledge(c, parts[1], h.actor()['id'], h.body().get('acknowledge_uncertain'))
                raise ApiError(404, '没有这个资源治理接口')
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
    return UNHANDLED


def evolution(h, c, method, parts, q, b):
    """提示词演进：写操作只给主管理员。"""
    if parts and parts[0] == 'evolution':
        from . import evolution
        body = h.body() if method in ('POST', 'PUT', 'DELETE') else {}
        try:
            if method != 'GET':
                with db.write():
                    need(h.is_super_admin(c), '只有已登录的主管理员 admin 可以执行提示词演进操作', 403)
                    return evolution.handle(c, method, parts[1:], dict(h.actor()), body, Deferred)
            need(h.is_admin(), '需要管理员账号', 403 if h._user else 401)
            return evolution.handle(c, method, parts[1:], dict(h.actor()) if h.actor() else None, body, Deferred)
        except (ValueError, RuntimeError) as e:
            raise ApiError(409 if isinstance(e, RuntimeError) else 400, str(e)) from None
    return UNHANDLED


def resources(h, c, method, parts, q, b):
    """management.RESOURCES 里登记的通用资源。"""
    from . import management
    if parts and parts[0] in management.RESOURCES:
        body = h.body() if method in ('POST', 'PUT', 'DELETE') else {}
        if method == 'POST' and parts[0] == 'jobs' and len(parts) >= 3 and parts[2] == 'resume' and body.get('confirm_retry') is True:
            need(h.is_super_admin(c), '未知结果确认需要主管理员或管理员 API 密钥', 403)
        return management.handle(c, method, parts, body, reader=h._user)
    return UNHANDLED


def model_diagnostics(h, c, method, parts, q, b):
    """模型连通测试、模型目录、运行日志。"""
    from . import model_diagnostics
    if parts == ['settings', 'model-test'] and method == 'GET':
        return model_diagnostics.get(q.get('task_id', [''])[0])
    if parts == ['settings', 'models'] and method == 'GET':
        endpoint = llm.endpoint()
        need(endpoint['base_url'] and endpoint['key'], '请先保存模型地址和密钥')
        return Deferred(lambda: {'models': h._ask(model_diagnostics.models, endpoint)})
    if parts == ["logs"] and method == "GET":
        return {"lines": logs.tail()}
    if parts in (["settings", "model-test"], ["ops", "model-test"]) and method == "POST":
        h.body()
        need(llm.enabled(), "请先在当前页保存模型地址、名称和密钥")
        endpoint = llm.endpoint()
        if h.body().get('background'):
            return Deferred(lambda: model_diagnostics.start(endpoint))
        def test_model():
            h._ask(llm.chat, [{"role": "user", "content": "Reply OK."}], max_tokens=1024, ep=endpoint, timeout=45, attempts=1)
            return {"ok": True}
        return Deferred(test_model)
    return UNHANDLED


def human_ai(h, c, method, parts, q, b):
    """人工片段与 AI 对照：库存与计划。"""
    if parts == ['human-ai', 'inventory']:
        from . import human_ai_inventory
        if method == 'GET':
            return dict(human_ai_inventory.status(c), can_edit=h.is_super_admin(c))
        if method == 'PUT':
            need(h.is_super_admin(c), '库存计划配置需要主管理员会话', 403)
            return dict(human_ai_inventory.save(c, b, require_revision=True), can_edit=True)
    if parts[:2] == ['human-ai', 'plans']:
        from . import human_ai_plans
        if parts == ['human-ai','plans','capabilities'] and method == 'GET':
            from . import inventory_preflight
            return dict(inventory_preflight.capabilities(c),can_edit=h.is_super_admin(c))
        if parts == ['human-ai','plans','preflight'] and method == 'POST':
            need(h.is_super_admin(c), '计划预检需要主管理员会话', 403)
            from . import inventory_preflight
            return inventory_preflight.report(c,b)
        if method == 'GET' and len(parts) in (2, 3):
            out = human_ai_plans.listing(c) if len(parts) == 2 else human_ai_plans.status(c, parts[2])
            return dict(out, can_edit=h.is_super_admin(c))
        need(h.is_super_admin(c), '库存计划配置需要主管理员会话', 403)
        if method == 'POST' and len(parts) == 2:
            return dict(human_ai_plans.create(c, b), can_edit=True)
        if len(parts) == 3 and method in ('PUT', 'DELETE'):
            return dict(human_ai_plans.save(c, h.body() if method == 'DELETE' else b, parts[2], require_revision=True, archive=method == 'DELETE'), can_edit=True)
        if len(parts) == 6 and parts[3] == 'tasks' and parts[5] in ('retry', 'cancel') and method == 'POST':
            need(isinstance(b, dict) and set(b) <= {'acknowledge_uncertain'} and type(b.get('acknowledge_uncertain', False)) is bool, '任务操作字段不正确')
            need(c.execute('SELECT 1 FROM human_ai_plan_tasks WHERE plan_id=? AND task_id=?', (parts[2], parts[4])).fetchone(), '此任务不属于该计划', 404)
            from . import human_ai_tasks
            if parts[5] == 'retry':
                human_ai_plans.check(c, human_ai_tasks.get(c, '', parts[4], admin=True))
            return Deferred(lambda: human_ai_tasks.control('', parts[4], parts[5], acknowledge=b.get('acknowledge_uncertain', False), admin=True), track=False)
    if len(parts) == 4 and parts[:2] == ['human-ai', 'tasks'] and parts[3] == 'retry' and method == 'POST':
        need(h.is_super_admin(c), '未知结果恢复需要主管理员会话', 403)
        need(set(b) <= {'acknowledge_uncertain'} and b.get('acknowledge_uncertain') is True, '请明确确认可能重复计费')
        from . import human_ai_tasks
        return Deferred(lambda: human_ai_tasks.control('', parts[2], 'retry', acknowledge=True, admin=True), track=False)
    return UNHANDLED


def long_context(h, c, method, parts, q, b):
    """长上下文研究：运行、对照、复评、具名自动任务。"""
    if parts and parts[0] == 'long-context':
        from . import long_context_arena
        # Runs, named tasks and reviews all acknowledge the same site ledger.
        if method == 'POST' and b.get('acknowledge_uncertain'):
            need(h.is_super_admin(c), '未知结果确认需要主管理员或管理员 API 密钥', 403)
        if len(parts) > 1 and parts[1] == 'reviews':
            from . import long_context_supply
            if parts == ['long-context', 'reviews']:
                if method == 'POST':
                    from . import blind_protocol
                    payload = dict(b)
                    payload['model_snapshot'] = blind_protocol.snapshot(llm.endpoint())
                    return Deferred(lambda: long_context_supply.request_external(payload), track=False)
                if method == 'GET':
                    return dict(reviews=[long_context_supply.evidence(c, r[0]) for r in c.execute('SELECT id FROM long_context_reviews ORDER BY created_at DESC LIMIT 100')])
            if len(parts) == 3 and method == 'GET':
                return long_context_supply.evidence(c, parts[2])
            if len(parts) == 4 and method == 'POST':
                need(isinstance(b, dict) and not set(b) - {'acknowledge_uncertain'}, '复评操作字段不正确')
                return long_context_supply.action(c, parts[2], parts[3], b.get('acknowledge_uncertain') is True)
            raise ApiError(404, '复评接口不存在')
        if len(parts) > 1 and parts[1] in ('tasks', 'task-limits'):
            from . import long_context_tasks
            try:
                return long_context_tasks.handle(c, method, parts[1:], b)
            except long_context_tasks.Error as exc:
                raise ApiError(exc.status, str(exc)) from None
        if len(parts) == 4 and parts[1] == 'comparisons' and parts[3] == 'publish' and method == 'POST':
            from . import long_context_review
            return long_context_review.publish(c, parts[2])
        if parts == ['long-context', 'dashboard'] and method == 'GET':
            return long_context_arena.dashboard(c, q.get("run_id", [None])[0])
        if len(parts) == 4 and parts[1] == 'runs' and parts[3] == 'dashboard' and method == 'GET':
            return long_context_arena.dashboard(c, int(parts[2]))
        if len(parts) == 6 and parts[1] == 'runs' and parts[3] == 'steps' and parts[5] == 'score' and method == 'POST':
            return long_context_arena.score(c, int(parts[2]), int(parts[4]), b,
                                            scorer=h.actor()['username'] if h.actor() else 'admin-token')
        if len(parts) == 6 and parts[1] == 'runs' and parts[3] == 'steps' and parts[5] == 'memory' and method == 'GET':
            from . import long_context_memory
            return long_context_memory.evidence(c, int(parts[2]), int(parts[4]))
        if parts == ['long-context'] and method == 'GET':
            return long_context_arena.listing(c)
        if parts in (['long-context', 'runs'], ['long-context', 'comparisons']) and method == 'POST':
            from . import blind_protocol
            payload = dict(b, model_snapshot=blind_protocol.profile_snapshot(c, b['profile_id']) if b.get('profile_id') else blind_protocol.snapshot(llm.endpoint()))
            if parts[-1] == 'comparisons':
                result = long_context_arena.create_comparison(c, payload)
                return result
            result = long_context_arena.create(c, payload)
            return Deferred(lambda: long_context_arena.start(result['id']))
        if len(parts) == 3 and parts[1] == 'runs':
            run_id = int(parts[2])
            if method == 'GET':
                return long_context_arena.dashboard(c, run_id)
        if len(parts) == 4 and parts[1] == 'runs' and method == 'POST':
            run_id = int(parts[2])
            need(not c.execute('SELECT 1 FROM long_context_task_runs WHERE run_id=?', (run_id,)).fetchone(), '此运行由具名自动任务管理，请在自动任务上启停或重试', 409)
            from . import long_context_supply
            need(not long_context_supply.owner(c, run_id), '此运行由复评管理，请在复评上启停或重试', 409)
            if parts[3] == 'pause':
                return long_context_arena.pause(c, run_id)
            if parts[3] in ('retry', 'resume'):
                long_context_arena.retry(c, run_id, b.get('acknowledge_uncertain') is True)
                return Deferred(lambda: long_context_arena.start(run_id))
        raise ApiError(404, '长上下文研究接口不存在')
    return UNHANDLED


def self_evolution(h, c, method, parts, q, b):
    """离线策略评测。"""
    if parts and parts[0] == "self-evolution":
        from . import self_evolution
        actor = h.actor()["username"] if h.actor() else "admin"
        if parts == ["self-evolution"] and method == "GET":
            return self_evolution.list_runs(c)
        if parts == ["self-evolution", "runs"] and method == "POST":
            return self_evolution.create(c, b, actor=actor)
        if len(parts) == 3 and parts[1] == "runs" and method == "GET":
            return self_evolution.get(c, parts[2], detail=True)
        if len(parts) == 5 and parts[1] == "runs" and parts[3] in ("approve", "rollback") and method == "POST":
            return self_evolution.transition(c, parts[2], parts[4], parts[3], actor=actor)
        raise ApiError(404, "离线策略评测接口不存在")
    return UNHANDLED


def plot_logic(h, c, method, parts, q, b):
    """剧情逻辑榜单。"""
    if parts and parts[0] == "plot-logic":
        from . import blind_protocol, plot_logic
        if parts == ["plot-logic"] and method == "GET":
            return plot_logic.leaderboard(c, (q.get("candidate", [""])[0] or "").strip())
        if parts == ["plot-logic", "runs"] and method == "POST":
            need(isinstance(b, dict), "剧情逻辑评测参数不正确")
            need(set(b) <= {"name", "request_key", "profile_id", "candidates"}, "剧情逻辑评测不接受来源文本或隐藏提示")
            need(isinstance(b.get("candidates"), list) and 1 <= len(b["candidates"]) <= 30, "请选择候选")
            need(all(isinstance(x, dict) and set(x) <= {"key", "name"} for x in b["candidates"]), "公共盲测不接受预写正文")
            if h.admin_api_key():
                from . import accounts, account_management
                credential = account_management.ApiKey(h.headers.get('X-API-Key'))
                if config.STORAGE_BACKEND == 'drive':
                    with accounts.connect() as identity:
                        operator = account_management.actor(identity, credential)
                    accounts.participant(c, operator)
                else:
                    operator = account_management.actor(c, credential)
                pid = operator['participant_id']
            else:
                pid = h.participant(c)
            key = str(b.get("request_key") or uuid.uuid4().hex)
            need(len(key) <= 120 and re.fullmatch(r"[A-Za-z0-9._:-]+", key), "request_key格式不正确")
            snapshot = blind_protocol.profile_snapshot(c, b['profile_id']) if b.get('profile_id') else blind_protocol.snapshot(llm.endpoint())
            return Deferred(lambda: plot_logic.public_request(pid, key, b, snapshot))
        if len(parts) == 3 and parts[1] == "runs" and method == "GET":
            return plot_logic.get(int(parts[2]), expose_context=False)
        if len(parts) == 6 and parts[1] == "runs" and parts[3] == "samples" and parts[5] == "score" and method == "POST":
            return plot_logic.score(c, int(parts[2]), int(parts[4]), b, scorer="admin")
        raise ApiError(404, "剧情逻辑榜单接口不存在")
    return UNHANDLED


def batches(h, c, method, parts, q, b):
    """实验批次：候选、冻结、留出报告。"""
    from . import experiments
    if parts and parts[0] == "batches":
        if len(parts) == 1 and method == "GET":
            return {"batches": db.rows(c.execute("SELECT * FROM batches ORDER BY id DESC"))}
        if len(parts) == 1 and method == "POST":
            with db.tx(c):
                return experiments.create(c, b)
        need(len(parts) in (2, 3), "批次接口不存在", 404)
        bid = int(parts[1])
        batch = experiments.get(c, bid)
        if len(parts) == 2 and method == "GET":
            return dict(batch=batch, premises=db.rows(c.execute("SELECT * FROM batch_premises WHERE batch_id=?", (bid,))),
                        readers=db.rows(c.execute("SELECT mode,COUNT(*) count FROM batch_readers WHERE batch_id=? GROUP BY mode", (bid,))))
        if parts[-1] == "candidate" and method == "POST":
            with db.tx(c):
                return experiments.add_candidate(c, bid, b.get("variant_id"))
        if parts[-1] == "freeze" and method == "POST":
            with db.tx(c):
                return experiments.freeze(c, bid, b.get("candidate_id"))
        if parts[-1] == "report" and method in ("GET", "POST"):
            if batch["report"]:
                return json.loads(batch["report"])
            if method == "GET" and batch["status"] != "revealed":
                return {"status": batch["status"], "message": "留出成绩在结束并揭晓后提供；揭晓后不能继续收票或将本批留出书籍作为未见验证集。"}
            need(batch["status"] in ("holdout", "revealed"), "请先冻结候选并完成留出评价")
            with db.tx(c):
                c.execute("UPDATE batches SET status='revealed',revealed_at=COALESCE(revealed_at,?) WHERE id=?", (db.now(), bid))
            snap = db.snapshot(c)
            def report():
                try:
                    db.prepare_snapshot(snap, "ranking", bid, "holdout")
                    result = experiments.dual_report(snap, bid)
                finally:
                    snap.close()
                with db.write(), db.connect() as target:
                    target.execute("UPDATE batches SET report=? WHERE id=?", (json.dumps(result, ensure_ascii=False), bid))
                return result
            return Deferred(report)
        raise ApiError(404, "批次接口不存在")
    return UNHANDLED


def training_export(h, c, method, parts, q, b):
    """训练数据导出。"""
    if parts == ["training-export"] and method == "GET":
        from . import trainset
        def training(snap):
            premises = {r["id"]: dict(r) for r in snap.execute("SELECT * FROM premises")}
            texts = trainset.text_scores(snap, 2)
            return {"sft": trainset.sft_distill(texts, premises, .5), "dpo": trainset.dpo_pairs(texts, premises, .5),
                    "policy": "排除留出书籍、快速票及过期文章；按来源书分组"}
        return h.analysis(c, training, purpose="training", batch_id=h._batch_id)
    return UNHANDLED


def settings(h, c, method, parts, q, b):
    """站点设置、Google 授权、邮件模板与测试。"""
    if parts == ["settings"]:
        if method == "GET":
            out = integrations.public(c)
            out["drive_redirect_uri"] = h.drive_redirect_uri()
            out["storage_backend"] = config.STORAGE_BACKEND
            return out
        if method == "PUT":
            from . import operations
            if config.STORAGE_BACKEND == "local":
                operations.require_idle()
            return integrations.save(c, b)
    if parts == ["settings", "drive", "start"] and method == "POST":
        from . import drive_oauth
        try:
            return drive_oauth.begin(c, integrations.settings(c), h.drive_redirect_uri())
        except drive_oauth.OAuthError as e:
            raise ApiError(400, str(e)) from e
    if parts == ["settings", "drive", "callback"] and method == "GET":
        from . import drive_oauth
        try:
            return drive_oauth.finish(c, integrations.settings(c), q, h.drive_redirect_uri())
        except drive_oauth.OAuthError as e:
            raise ApiError(400, str(e)) from e
    if parts == ["settings", "drive", "disconnect"] and method == "POST":
        from . import drive_oauth
        return drive_oauth.disconnect(c)
    if parts == ["settings", "mail-preview"] and method == "POST":
        from .mail_templates import render
        mail_settings = integrations.settings(c)
        mail_settings.update(integrations.validate_patch(c, b))
        subject, content = render(mail_settings, "示例读者", "123456", "注册验证")
        return dict(subject=subject, body=content, format=mail_settings["EMAIL_TEMPLATE_FORMAT"])
    if parts == ["settings", "mail-test"] and method == "POST":
        email = str(b.get("email", "")).strip()
        need(len(email) <= 254 and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email), "请输入有效邮箱")
        mail_settings = integrations.settings(c)
        from .mail_templates import render
        subject, content = render(mail_settings, "示例读者", "123456", "邮件测试（示例验证码，不可用于登录）")
        def deliver():
            auth.send_mail(mail_settings, email, subject, content)
            return {"ok": True}
        return Deferred(deliver)
    if parts == ["settings", "drive-test"] and method == "POST":
        from .drive_backup import DriveClient, DriveError
        try:
            return DriveClient(integrations.settings(c)).check_folder()
        except DriveError as e:
            raise ApiError(400, str(e)) from e
    return UNHANDLED


def ops(h, c, method, parts, q, b):
    """本地模式运维：文件、任务、恢复与重启。"""
    if parts and parts[0] == 'ops':
        from . import operations, update
        if parts == ['ops', 'status'] and method == 'GET':
            return operations.status()
        if parts == ['ops', 'files'] and method == 'GET':
            return {'files': operations.files(q.get('kind', ['backups'])[0])}
        if parts == ['ops', 'jobs'] and method == 'POST':
            return operations.start_job(b)
        if parts == ['ops', 'cancel'] and method == 'POST':
            return operations.cancel(b.get('id'))
        if parts == ['ops', 'delete'] and method == 'POST':
            operations.require_idle()
            need(b.get('kind') in ('books', 'backups', 'train'), '这个文件分类不支持删除')
            operations.file_path(b['kind'], b.get('name')).unlink()
            return {'ok': True}
        if parts in (['ops', 'restore'], ['ops', 'restart']) and method == 'POST':
            need(h.admin_api_key() or h._user and auth.check_password(str(b.get('password', ''))[:129], h._user['password_hash']), '请输入当前管理员密码')
            operations.require_idle()
            if parts[-1] == 'restore':
                return operations.schedule_restore(b.get('name'))
            need(update.supervised(), '当前部署未配置自动重启，需要首次安装时配置进程守护', 409)
            update._restart_soon()
            return {'ok': True}
        raise ApiError(404, '没有这个运维接口')
    return UNHANDLED


def legacy_aliases(h, c, method, parts, q, b):
    """旧账户别名和 GitHub 更新。"""
    if parts and parts[0] == "users":
        # Account aliases are handled before business dispatch. Never allow
        # another call site to bypass the revision/session-only contract.
        raise ApiError(404, "请使用账户管理接口")
    if parts and parts[0] == "update":                 # 从 GitHub 更新，见 novel_blind_eval/update.py
        from . import update
        if method == 'POST' and parts[-1] in ('apply', 'rollback'):
            from . import operations
            operations.require_idle()
        try:
            return update.admin(method, parts[1:], b)
        except update.UpdateError as e:
            raise ApiError(e.status, str(e)) from e
    return UNHANDLED


def catalog(h, c, method, parts, q, b):
    """写法与文章目录：概览、文章、写法的增改和状态。"""
    if method == "GET" and parts == ["overview"]:
        vs = db.rows(c.execute(
            "SELECT v.*, (SELECT username FROM users WHERE participant_id=v.participant_id) AS submitted_by_username, "
            "(SELECT id FROM users WHERE participant_id=v.participant_id) AS submitted_by_user_id, "
            "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.archived=0) AS n_texts, "
            "(SELECT COUNT(*) FROM texts t WHERE t.variant_id=v.id AND t.active=1) AS n_active FROM variants v WHERE COALESCE(v.internal,0)=0 ORDER BY v.id").fetchall())
        # 前文只带最后 600 字给页面看，免得情境一多，概览数据大得拖慢页面
        prem = db.rows(c.execute("SELECT p.id, p.text, p.genre, substr(p.context, -600) AS context, p.beats, p.source, "
                                 "p.target_chars, p.bible, p.active, p.created_at, p.source_file_id, p.uploaded_by, "
                                 "(SELECT COUNT(*) FROM texts t WHERE t.premise_id=p.id AND t.archived=0) AS n_texts "
                                 "FROM premises p WHERE COALESCE(p.mode,'standard')='standard' ORDER BY p.id").fetchall())
        h = llm.health(c)
        for v in vs:
            v.update(h["variants"].get(v["id"], {}))
        for p in prem:
            p["n_stale"] = h["premises"].get(p["id"], 0)
            p['uploaded_by'] = json.loads(p['uploaded_by'] or '{}')
        jobs = llm.job_rows(c)
        return dict(variants=vs, premises=prem, jobs=jobs, llm=llm.enabled(), model=config.LLM_MODEL, storage=config.STORAGE_BACKEND)
    if method == "GET" and parts == ["texts"]:
        vid = int((q.get("variant_id") or ["0"])[0])
        rs = db.rows(c.execute(
            "SELECT t.id, t.premise_id, t.content, t.source_note, t.model, t.active, t.archived, t.chars, t.short, t.spec, "
            "t.created_at, p.target_chars, p.context != '' AS cont, "
            "(SELECT COUNT(*) FROM judgments j WHERE j.text_id=t.id) AS n, "
            "(SELECT COUNT(*) FROM battles b WHERE b.text_a=t.id OR b.text_b=t.id) AS n_battles, "
            "(SELECT AVG(human) FROM judgments j WHERE j.text_id=t.id) AS human "
            "FROM texts t LEFT JOIN premises p ON p.id=t.premise_id WHERE t.variant_id=? ORDER BY t.archived, t.id DESC",
            (vid,)).fetchall())
        kind = (c.execute("SELECT kind FROM variants WHERE id=?", (vid,)).fetchone() or {"kind": ""})["kind"]
        specs = llm.health(c)["specs"] if kind == "prompt" else {}
        for t in rs:
            t["stale"] = bool(specs) and not t["archived"] and t["spec"] != specs.get(t["premise_id"])
            t.pop("spec")
        return dict(texts=rs, highlights=stats.highlights(c, vid, only_retired=False))
    if method == "POST" and len(parts) == 3 and parts[0] == "variants" and parts[2] == "status":
        need(b.get("status") in ("approved", "rejected", "pending"), "状态不对")
        with db.tx(c):
            from . import evolution
            need(b['status'] == 'rejected' or not evolution.revoked_variant(c, int(parts[1])), '已回滚写法不能通过通用管理接口重新启用', 403)
            c.execute("UPDATE variants SET status=? WHERE id=? AND kind!='human'", (b["status"], int(parts[1])))
        return {"ok": True}
    if method == "PUT" and len(parts) == 2 and parts[0] == "variants":
        fields = variant_fields(b)
        need(config.STORAGE_BACKEND != "drive" or not (fields.get("model") or fields.get("base_url")), "新模型须从系统设置 → 模型服务的分组目录选择")
        if b.get('model_profile_id'):
            from . import models
            snapshot = models.select_snapshot(c, b['model_profile_id'])
            fields.update(model_profile_id=b['model_profile_id'], model_snapshot=models.encode(snapshot), model='', base_url='')
        if "name" in fields:
            fields["name"] = fields["name"] or "未命名"
        old = db.row(c.execute("SELECT * FROM variants WHERE id=?", (int(parts[1]),)).fetchone())
        need(old and old["kind"] != "human", "写法不存在或不能修改")
        from . import evolution
        need(not evolution.revoked_variant(c, old['id']), '已回滚写法不能通过通用管理接口修改', 403)
        if fields and (c.execute("SELECT 1 FROM texts WHERE variant_id=?", (old["id"],)).fetchone()
                       or c.execute("SELECT 1 FROM jobs WHERE variant_id=? AND status='running'", (old["id"],)).fetchone()
                       or c.execute("SELECT 1 FROM batch_variants WHERE variant_id=?", (old["id"],)).fetchone()):
            merged = variant_fields(old)
            merged.update({k: old[k] for k in ("model_profile_id", "model_snapshot", "strategy_id", "strategy_version_id")})
            merged.update(fields)
            return {"ok": True, "versioned": True, "id": insert_variant(c, merged, kind=old["kind"], status=old["status"], parent_id=old["id"])}
        if fields:
            with db.tx(c):
                c.execute(f"UPDATE variants SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), int(parts[1])))
                from . import models
                models.attach_strategy(c, int(parts[1]), old['parent_id'])
        return {"ok": True}
    if method == "POST" and parts == ["variants"]:
        # 管理员直接新建（或复制出）一种写法，不用审核
        need(b.get("kind") in ("external", "prompt"), "类型不对")
        fields = variant_fields(b)
        need(config.STORAGE_BACKEND != "drive" or not (fields.get("model") or fields.get("base_url")), "新模型须从系统设置 → 模型服务的分组目录选择")
        if b.get('model_profile_id'):
            from . import models
            snapshot = models.select_snapshot(c, b['model_profile_id'])
            fields.update(model_profile_id=b['model_profile_id'], model_snapshot=models.encode(snapshot), model='', base_url='')
        fields["name"] = fields.get("name") or "未命名"
        parent = b.get("parent_id")
        return {"ok": True, "id": insert_variant(c, fields, kind=b["kind"], status="approved",
                                                 parent_id=int(parent) if str(parent or "").isdigit() else None)}
    return UNHANDLED


def generation(h, c, method, parts, q, b):
    """生成计划、批量生成、设定卡、情境与文章录入。"""
    from . import experiments
    if method == "GET" and parts == ["generation"]:
        vids = [int(q["variant_id"][0])] if q.get("variant_id") else [r[0] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved' AND COALESCE(internal,0)=0 AND id NOT IN (SELECT variant_id FROM automation_rounds WHERE variant_id IS NOT NULL)")]
        if q.get('variant_id'):
            need(not c.execute('SELECT 1 FROM automation_rounds WHERE variant_id=?', (vids[0],)).fetchone(), '此写法由自动导入任务管理，请到自动导入与迭代页续跑；用于其他情境时请先复制写法', 409)
        if h._batch_id and not q.get("variant_id"):
            batch = experiments.get(c, h._batch_id)
            vids = [batch["baseline_id"], *(batch["candidate_ids"] if batch["status"] == "development" else [batch["frozen_candidate"]])]
        mode, samples = q.get("mode", ["fill"])[0], int(q.get("samples", [1])[0])
        ids = [int(x) for x in q["premise_ids"][0].split(",")] if q.get("premise_ids") else None
        vids, ids = experiments.generation_request(c, h._batch_id, vids, ids)
        return {"plans": [llm.generation_plan(c, vid, ids, samples, mode) for vid in vids]}
    if method == "POST" and (parts == ["generate-all"] or (len(parts) == 3 and parts[0] == "variants" and parts[2] == "generate")):
        vids = [r[0] for r in c.execute("SELECT id FROM variants WHERE kind='prompt' AND status='approved' AND COALESCE(internal,0)=0 AND id NOT IN (SELECT variant_id FROM automation_rounds WHERE variant_id IS NOT NULL)")] if parts == ["generate-all"] else [int(parts[1])]
        ids = [int(x) for x in b["premise_ids"]] if b.get("premise_ids") is not None else None
        if h._batch_id and parts == ["generate-all"]:
            batch = experiments.get(c, h._batch_id)
            vids = [batch["baseline_id"], *(batch["candidate_ids"] if batch["status"] == "development" else [batch["frozen_candidate"]])]
        vids, ids = experiments.generation_request(c, h._batch_id, vids, ids)
        samples, mode = int(b.get("samples", 1)), b.get("mode", "fill")
        need(parts != ["generate-all"] or mode == "fill", "批量生成仅支持补缺")
        # Validate the whole request before starting any paid work.
        plans = [llm.generation_plan(c, vid, ids, samples, mode) for vid in vids]
        if any(p["total"] and p["configuration_changed"] for p in plans):
            raise llm.ConfigurationChanged("生成参数已改变，请先复制为新写法")
        need(all(not p["total"] or p["configured"] for p in plans), "请先配置模型服务")
        def generate():
            try:
                jobs = [llm.start_job(vid, ids, samples, mode, batch_id=h._batch_id) for vid in vids]
                return {"ok": True, "job_ids": jobs, "job_id": jobs[0] if len(jobs) == 1 else None}
            except llm.JobRunning as e:
                raise ApiError(409, str(e)) from None
        return Deferred(generate)
    if method == "POST" and len(parts) == 3 and parts[0] == "premises" and parts[2] == "bible":
        p = db.row(c.execute("SELECT * FROM premises WHERE id=?", (int(parts[1]),)).fetchone())
        need(p and p["context"], "仅续写情境可生成设定卡")
        need(llm.enabled(), "请先配置模型")
        def card():
            from . import novel
            value = novel.cached_bible([("前文", p["context"]), (p["text"], "")], 1)
            with db.write(), db.connect() as target:
                current = target.execute("SELECT context FROM premises WHERE id=?", (p["id"],)).fetchone()
                need(current and current[0] == p["context"], "生成期间情境已改变，请重试", 409)
                target.execute("UPDATE premises SET bible=? WHERE id=?", (value, p["id"]))
                db.archive_stale(target)
            return {"ok": True}
        return Deferred(card)
    if method == "POST" and parts == ["premises"]:
        text = clip(b.get("text"), 1000)
        need(text, "情境不能为空")
        with db.tx(c):
            pid = c.execute("INSERT INTO premises(text,genre,created_at) VALUES(?,?,?)", (text, clip(b.get("genre"), 20), db.now())).lastrowid
        return {"ok": True, "id": pid}
    if method == "POST" and len(parts) == 3 and parts[0] in ("premises", "texts") and parts[2] == "active":
        with db.tx(c):
            c.execute(f"UPDATE {parts[0]} SET active=? WHERE id=?", (1 if b.get("active") else 0, int(parts[1])))
        return {"ok": True}
    if method == "POST" and parts == ["texts"]:
        content = textutil.normalize(textutil.clean(b.get("content") or ""))
        need(textutil.nchars(content) >= 200, "文章太短了（至少 200 字）")
        vid = int(b.get("variant_id") or db.human_variant_id(c))
        v = c.execute("SELECT kind FROM variants WHERE id=?", (vid,)).fetchone()
        need(v and v["kind"] in ("human", "external"), "只能往「真人作者」或「外部 AI 作品」这类组里添加文章")
        if b.get("excerpt", True):
            content = textutil.excerpt(content, config.EXCERPT_CHARS)
        prem = int(b["premise_id"]) if str(b.get("premise_id") or "").isdigit() else None
        if not prem and clip(b.get("premise_text"), 1000):
            with db.tx(c):
                prem = c.execute("INSERT INTO premises(text,genre,active,created_at) VALUES(?,?,?,?)",
                                 (clip(b["premise_text"], 1000), clip(b.get("genre"), 20), 1 if b.get("premise_active") else 0, db.now())).lastrowid
        with db.tx(c):
            tid = c.execute("INSERT INTO texts(premise_id,variant_id,content,source_note,chars,created_at) VALUES(?,?,?,?,?,?)",
                            (prem, vid, content, clip(b.get("source_note"), 300), textutil.nchars(content), db.now())).lastrowid
        return {"ok": True, "id": tid, "chars": textutil.nchars(content)}
    if method == "POST" and parts == ["premise_from_text"]:
        need(llm.enabled(), "还没有配置大模型，没法自动提炼，请手动填写情境")
        text = textutil.excerpt(textutil.clean(b.get("content") or ""), config.EXCERPT_CHARS)
        def extract():
            try:
                return {"premise": llm.extract_premise(text)}
            except llm.Blocked:
                raise ApiError(422, "这段文字被模型的内容审核拦下了，请手动填写情境")
        return Deferred(extract)
    return UNHANDLED


def data(h, c, method, parts, q, b):
    """导出、备份、禁用词。"""
    if method == "GET" and parts == ["export"]:
        return h._dataset(c, only_retired=False)
    if method == "POST" and parts == ["export_save"]:
        return {"ok": True, "path": str(save_export(c))}
    if method == "POST" and parts == ["backup"]:
        return {"ok": True, "path": str(db.backup("manual"))}
    if method == "GET" and parts == ["banned"]:
        words = textutil.load_banned(config.BANNED_WORDS_FILE)
        if config.STORAGE_BACKEND == "drive":
            text = db.get_meta(c, "banned_words")
            return dict(text=textutil.DEFAULT_BANNED if text is None else text, words=words, candidates=stats.banned_candidates(c, words))
        try:
            text = config.BANNED_WORDS_FILE.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = textutil.DEFAULT_BANNED
        return dict(text=text, words=words, candidates=stats.banned_candidates(c, words))
    if method == "PUT" and parts == ["banned"]:
        if config.STORAGE_BACKEND == "drive":
            with db.tx(c):
                db.set_meta(c, "banned_words", str(b.get("text") or "")[:20000])
            return {"ok": True, "words": len(textutil.load_banned(config.BANNED_WORDS_FILE))}
        config.BANNED_WORDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.BANNED_WORDS_FILE.write_text(str(b.get("text") or "")[:20000], encoding="utf-8")
        return {"ok": True, "words": len(textutil.load_banned(config.BANNED_WORDS_FILE))}
    return UNHANDLED


def feedback(h, c, method, parts, q, b):
    """根据读者反馈起草改进版、偏好汇总。"""
    if method == "POST" and len(parts) == 3 and parts[0] == "variants" and parts[2] == "draft":
        # 根据读者反馈让模型起草改进版，存成一条待审核的新写法（parent 指向原写法）
        need(llm.enabled(), "还没有配置大模型，没法起草")
        v = db.row(c.execute("SELECT * FROM variants WHERE id=? AND kind='prompt'", (int(parts[1]),)).fetchone())
        need(v, "只有提示词写法才能起草改进版")
        snap = db.snapshot(c)
        def draft():
            try:
                db.prepare_snapshot(snap, "feedback", h._batch_id)
                fb = stats.feedback(snap, v["id"])
                need(fb["n"] >= 3, "这种写法的文章还没被读几次（至少 3 次），反馈太少，起草不出东西")
                # 目前得分最高的另一种写法，给模型参考
                board = [x for x in stats.leaderboard(snap)["variants"] if x["kind"] == "prompt" and x["human"] is not None]
                mine = next((x["human"] for x in board if x["id"] == v["id"]), None)
                best = max((x for x in board if x["id"] != v["id"]), key=lambda x: x["human"], default=None)
                rival = None
                if best and (mine is None or best["human"] > mine):
                    rival = dict(db.row(snap.execute("SELECT * FROM variants WHERE id=?", (best["id"],)).fetchone()), human=best["human"])
            finally:
                snap.close()
            d = h._ask(llm.draft_improvement, v, fb, rival)
            d = {"pre_steps": v.get("pre_steps") or [], "post_steps": v.get("post_steps") or [], **d}   # 没给就沿用原来的
            d.update(name=d["name"] or v["name"] + "（AI改）", author="AI 根据读者反馈起草", model=v["model"], base_url=v["base_url"])
            with db.write(), db.connect() as target:
                return {"ok": True, "id": insert_variant(target, variant_fields(d), kind="prompt", status="pending", parent_id=v["id"])}
        return Deferred(draft)
    if method == "GET" and parts == ["preferences"]:
        sums = db.rows(c.execute("SELECT s.*, v.name AS variant_name, v.status AS variant_status FROM summaries s "
                                 "LEFT JOIN variants v ON v.id=s.variant_id ORDER BY s.id DESC LIMIT 20").fetchall())
        return h.analysis(c, lambda snap: dict(prefs=stats.preferences(snap), summaries=sums, min_judgments=MIN_SUMMARY), purpose="feedback", batch_id=h._batch_id)
    if method == "POST" and parts == ["summarize"]:
        # 根据全体读者的选择总结出读者偏好，再据此起草一种新写法（待审核，parent 指向目前得分最高的写法）
        need(llm.enabled(), "还没有配置大模型，没法总结")
        snap = db.snapshot(c)
        def summarize():
            try:
                db.prepare_snapshot(snap, "feedback", h._batch_id)
                prefs = stats.preferences(snap)
                need(prefs["n_ai_judgments"] >= MIN_SUMMARY,
                     f"AI 写的文章一共才被读了 {prefs['n_ai_judgments']} 次，至少要 {MIN_SUMMARY} 次才总结得出东西")
                score = {x["id"]: x["human"] for x in prefs["ranking"]}
                full = {r["id"]: db.row(r) for r in snap.execute(
                    f"SELECT * FROM variants WHERE id IN ({','.join('?' * len(score))})", tuple(score))} if score else {}
                ranked = [dict(full[i], human=score[i]) for i in score if i in full]
                top, bottom = ranked[:3], ranked[3:][-2:]
            finally:
                snap.close()
            d = h._ask(llm.summarize, prefs, top, bottom)
            d.update(name=d["name"] or "读者偏好总结版", author="AI 根据全体读者的选择总结")
            with db.write(), db.connect() as target:
                vid = insert_variant(target, variant_fields(d), kind="prompt", status="pending", parent_id=top[0]["id"] if top else None)
                with db.tx(target):
                    sid = target.execute("INSERT INTO summaries(findings,rules,n_judgments,variant_id,created_at) VALUES(?,?,?,?,?)",
                                    (json.dumps(d["findings"], ensure_ascii=False), json.dumps(d["rules"], ensure_ascii=False),
                                     prefs["n_judgments"], vid, db.now())).lastrowid
                return {"ok": True, "id": vid, "summary_id": sid, "findings": d["findings"], "rules": d["rules"]}
        return Deferred(summarize)
    return UNHANDLED


def setup(h, c, method, parts, q, b):
    """快速配置和就绪检查：一步配好模型，并说清楚人工 vs AI、长篇、自动任务还差什么。"""
    if not (parts and parts[0] == 'setup'):
        return UNHANDLED
    from . import models, readiness
    if parts == ['setup', 'readiness'] and method == 'GET':
        if q.get('library', [''])[0] == '1':
            # 列云盘书库是网络操作，放到数据库锁外面做
            def check():
                with db.read() as target:
                    return readiness.check(target, library=True)
            return Deferred(check, track=False)
        return readiness.check(c)
    def explained(action):
        def run():
            try:
                return action()
            except ValueError as exc:       # 配置问题要原样告诉管理员，不能变成笼统的“格式不正确”
                raise ApiError(400, str(exc)) from None
        return run
    if parts == ['setup', 'quick'] and method == 'POST':
        return Deferred(explained(lambda: models.quick_setup(b)))
    if parts == ['setup', 'manual-model'] and method == 'POST':
        need(isinstance(b, dict) and set(b) <= {'group_id', 'model', 'protocol'} and b.get('group_id'), '请选择分组并填写模型 ID')
        return Deferred(explained(lambda: models.add_manual_model(b['group_id'], b.get('model'), b.get('protocol') or 'openai')))
    raise ApiError(404, '没有这个配置接口')


BEFORE_DRIVE_GUARD = (model_governance, evolution, resources, model_diagnostics)
GROUPS = (setup, human_ai, long_context, self_evolution, plot_logic, batches, training_export, settings, ops, legacy_aliases, catalog, generation, data, feedback)
