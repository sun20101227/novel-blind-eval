"""就绪检查：人工 vs AI、长篇、自动任务各自还差什么，一项一项说清楚、给出去哪里处理。

只读业务库和内存状态；公共书库要列云盘文件，只在显式请求检查时才做（library=True）。
"""
import json

from . import config, db, models, runtime

FIX = {
    "model": "/settings#model",
    "storage": "/settings#storage",
    "budget": "/settings#model",
    "library": "/uploads",
    "jobs": "/jobs",
    "long": "/long-context",
}


def item(key, ok, message, fix=None, level=None):
    return dict(key=key, ok=bool(ok), level=level or ("ok" if ok else "error"), message=message, fix=FIX.get(fix or key, ""))


def _route(c, purpose):
    routes = json.loads(db.get_meta(c, "model_routing") or "{}")
    pid = routes.get(purpose) or routes.get("generation")
    if not pid:
        return None, "还没有设置默认生成模型：在「模型服务 → 快速配置」填地址和 API Key 即可"
    try:
        snap = models.select_snapshot(c, pid)
    except ValueError as exc:
        return None, f"默认模型不可用：{exc}"
    row = c.execute("SELECT name,tested_at,test_error FROM model_profiles WHERE id=?", (pid,)).fetchone()
    return dict(row, model=snap["model"]), ""


def model_items(c):
    out = []
    has_table = c.execute("SELECT 1 FROM sqlite_master WHERE name='model_profiles'").fetchone()
    generation, error = _route(c, "generation") if has_table else (None, "还没有配置模型服务")
    if not generation:
        from . import llm
        if llm.enabled():       # 旧版 .env 配置
            out.append(item("model", True, "使用旧版环境变量里的模型配置；建议迁移到「模型服务」", level="warning"))
        else:
            out.append(item("model", False, error))
        return out, bool(llm.enabled())
    if generation["test_error"]:
        out.append(item("model", False, f"默认生成模型「{generation['name']}」上次测试失败：{generation['test_error']}"))
    elif not generation["tested_at"]:
        out.append(item("model", True, f"默认生成模型「{generation['name']}」还没测试过，建议点「测试」确认能调用", level="warning"))
    else:
        out.append(item("model", True, f"默认生成模型「{generation['name']}」（{generation['model']}）测试通过"))
    analysis, error = _route(c, "analysis")
    out.append(item("analysis", bool(analysis), f"素材处理模型：{analysis['name']}" if analysis else error, fix="model"))
    return out, True


def budget_items(c):
    from . import model_governance
    limits = model_governance.settings(c)
    used = model_governance.totals(c, db.now()[:10])
    out = []
    if limits.get("paused"):
        out.append(item("budget", False, "全站模型调用已暂停：在「模型服务 → 全站预算」恢复"))
    elif used["calls"] >= limits["daily_calls"] or used["tokens"] >= limits["daily_tokens"]:
        out.append(item("budget", False, f"今天的全站模型预算已用完（调用 {used['calls']}/{limits['daily_calls']}，令牌 {used['tokens']}/{limits['daily_tokens']}），明天 UTC 0 点恢复或调高上限"))
    else:
        out.append(item("budget", True, f"今日全站预算：调用 {used['calls']}/{limits['daily_calls']}"))
    unknown = c.execute("SELECT COUNT(*) FROM site_model_calls WHERE status IN ('sending','uncertain')").fetchone()[0]
    if unknown:
        out.append(item("ledger", True, f"全站账本有 {unknown} 次模型请求结果未确认：对应步骤重发前需要确认可能重复计费。"
                        "在任务上点「确认并重试」会一并确认；旧版本留下的记录请到「模型服务 → 未确认的模型请求」确认",
                        fix="budget", level="warning"))
    if runtime.paused():
        out.append(item("background", False, "后台任务已被救援入口暂停，恢复后才会继续生成", fix="jobs"))
    return out


def storage_items():
    if config.STORAGE_BACKEND != "drive":
        return [item("storage", False, "本地演示模式没有云盘：人工 vs AI 和长篇自动取材需要连接个人 Google Drive")]
    from . import cloud
    status = cloud.store.status()
    return [item("storage", status["ready"], "云盘已连接" if status["ready"] else "云盘未连接：" + (status["error"] or "请先授权并连接"))]


def library_items():
    """列公共书库，数一数能用于盲测的 TXT。要访问云盘，所以只在显式检查时调用。"""
    if config.STORAGE_BACKEND != "drive":
        return [item("library", False, "本地演示模式没有公共书库")]
    from . import cloud, cloud_books, drive
    try:
        cloud.store.require()
        page, total, eligible = "", 0, 0
        for _ in range(20):
            result = cloud.store.client.books_page(page, shared=True)
            files = result.get("files", [])
            total += len(files)
            eligible += sum(1 for f in files if cloud_books.shared_allowed(f))
            page = result.get("nextPageToken", "")
            if not page:
                break
    except (cloud.Unavailable, drive.DriveError) as exc:
        return [item("library", False, f"读不到公共书库：{exc}", fix="storage")]
    if not eligible:
        reason = (f"云盘里有 {total} 个原文件，但都不能用于盲测（留出书、非真人来源或私有文件不会进入公共池）"
                  if total else "公共书库还没有小说")
        return [item("library", False, reason + "：到「我的上传」上传真人小说 TXT")]
    return [item("library", True, f"公共书库有 {eligible} 本可用于盲测的小说")]


def task_items(c):
    out = []
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "generation_schedules" in tables:
        rows = c.execute("SELECT name,enabled,error FROM generation_schedules").fetchall()
        enabled = [r for r in rows if r["enabled"]]
        failed = [r for r in rows if r["error"]]
        if not rows:
            out.append(item("schedules", True, "还没有普通供稿计划：到「任务」页新增", fix="jobs", level="warning"))
        else:
            out.append(item("schedules", bool(enabled), f"普通供稿计划 {len(enabled)}/{len(rows)} 个已启用" +
                            (f"；「{failed[0]['name']}」最近出错：{failed[0]['error']}" if failed else ""),
                            fix="jobs", level=None if enabled else "warning"))
    if "long_context_tasks" in tables:
        rows = c.execute("SELECT name,enabled,status,error FROM long_context_tasks").fetchall()
        enabled = [r for r in rows if r["enabled"]]
        failed = [r for r in rows if r["error"]]
        if not rows:
            out.append(item("long_tasks", True, "还没有长篇自动任务：到「长篇」页新增", fix="long", level="warning"))
        else:
            out.append(item("long_tasks", bool(enabled), f"长篇自动任务 {len(enabled)}/{len(rows)} 个已启用" +
                            (f"；「{failed[0]['name']}」最近出错：{failed[0]['error']}" if failed else ""),
                            fix="long", level=None if enabled else "warning"))
    return out


def check(c, *, library=False):
    """返回每个功能的检查清单。ready 只看 error 级别的项。"""
    models_list, model_ok = model_items(c)
    budget = budget_items(c)
    storage = storage_items()
    shelf = library_items() if library else [item("library", True, "点击「检查书库」核对公共书库里能用于盲测的小说", level="warning")]
    tasks = task_items(c)
    def feature(name, title, items):
        return dict(feature=name, title=title, ready=all(i["ok"] or i["level"] != "error" for i in items), items=items)
    return dict(features=[
        feature("model", "模型服务", models_list + budget),
        feature("human_ai", "人工 vs AI", models_list[:1] + budget + storage + shelf),
        # 长篇也可以手动粘贴前文，所以云盘和书库对它只是提醒
        feature("long", "长篇小说", models_list + budget + [dict(i, level="warning") if not i["ok"] else i for i in storage + shelf]),
        feature("automatic", "自动生成任务", models_list + budget + tasks),
    ], model_configured=model_ok)
