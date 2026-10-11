"""系统健康总览：存储、写入耗时、正在运行的任务、今天的模型预算和最近的错误编号。

只读内存里的诊断和最近一次确认的业务快照；业务库读不到时（云盘忙或暂停）照样返回其余部分，
维护页面不会因此卡住。
"""
import sqlite3
import time

from . import db, logs

ERROR_WINDOW = 3600         # 统计最近一小时的错误


def recent_errors(window=ERROR_WINDOW, limit=5, now=None):
    now = time.time() if now is None else now
    errors = [e for e in logs.recent(500) if e.get("level") == "error" and now - e["time"] <= window]
    latest = [{k: e.get(k) for k in ("timestamp", "operation", "error_id", "category", "summary")}
              for e in reversed(errors[-limit:])]
    return dict(count=len(errors), window_seconds=window, latest=latest)


def business(c):
    """需要读业务库的部分：正在运行的生成任务和今天的全站模型预算。"""
    from . import llm, model_governance
    running = c.execute("SELECT COUNT(*) FROM jobs WHERE status='running' AND updated_at>=?",
                        (llm._ago(llm.JOB_STALE),)).fetchone()[0]
    day = db.now()[:10]
    limits = model_governance.settings(c)
    used = model_governance.totals(c, day)
    return dict(running_jobs=running, budget=dict(day=day, used=used, paused=bool(limits.get("paused")),
                                                  daily_calls=limits.get("daily_calls"), daily_tokens=limits.get("daily_tokens")))


def summary(storage, read=None):
    """storage 是存储状态；read 返回一个可读连接的上下文管理器，读不到时抛异常。"""
    out = dict(storage=dict(ready=storage.get("ready"), backend=storage.get("backend"),
                            capacity=storage.get("capacity"), commits=storage.get("commits"),
                            active_tasks=storage.get("active_tasks", 0)),
               errors=recent_errors(), business=None, business_error="")
    if read is not None and storage.get("ready"):
        from .cloud import Unavailable
        try:
            with read() as c:
                out["business"] = business(c)
        except Unavailable as exc:          # 云盘正忙或暂停：只是少了这部分，不影响其余诊断
            out["business_error"] = str(exc)
        except sqlite3.Error as exc:
            out["business_error"] = "业务数据读取失败（错误编号 " + logs.event("health.business", error=exc) + "）"
    return out
