"""Read-only draft checks. No reservations, paid requests, or remote source reads."""
import time
from datetime import datetime, timezone

from . import auth, blind_protocol as blind, cloud, config, db, runtime, schedules
from . import human_ai_plans as plans, human_ai_tasks as tasks, inventory_quotas as quotas
from . import public_fragments as fragments, public_inventory as stock, model_governance


def capabilities(c):
    genres = {fragments.UNKNOWN}
    genres.update(fragments.genre(r[0]) for r in c.execute("SELECT DISTINCT genre FROM premises WHERE genre!='' LIMIT 200"))
    return dict(version=1, preflight=True, quotas=True, fragments=True, max_quota_rows=quotas.MAX_ROWS,
                unknown_genre=fragments.UNKNOWN, quota_model='plan_snapshot', genres=sorted(genres))


def report(c, body):
    plans.require(isinstance(body,dict) and set(body) == {'plan_id','draft'}, '预检需要 plan_id 与 draft')
    pid, draft = body['plan_id'], body['draft']
    plans.require(pid is None or isinstance(pid,str) and 0 < len(pid) <= 100, 'plan_id 不正确')
    plans.require(isinstance(draft,dict), 'draft 必须为计划配置对象')
    result = dict(version=1, can_save=True, can_run=True, plan_revision=None,
                  draft_fingerprint=blind.digest(body), summary=None, groups=[], sources=fragments.metadata(c),
                  calls=None, cost=None, next_run=None, issues=[])

    def issue(code, message, *, error=False, field=None, group=None, stop=True):
        result['issues'].append(dict(severity='error' if error else 'warning', code=code,
                                    message=message, field=field, group_key=group))
        if error:
            result['can_save'] = False
        if error or stop:
            result['can_run'] = False

    try:
        previous = plans.settings(c,pid) if pid else plans.DEFAULT
        if pid:
            result['plan_revision'] = previous['revision']
            plans.require(type(draft.get('revision')) is int and draft['revision'] == previous['revision'],
                          '计划已更新，请重新读取后核对再保存',409)
            plans.require(not previous['archived'], '计划已归档',409)
        else:
            plans.require('revision' not in draft, '新计划不接受 revision')
        name, value = plans.validate(c,draft,previous)
        value.update(id=pid or '__draft__',name=name,archived=False)
        quotas.validate_global(c,value)
    except (auth.AuthError, ValueError) as exc:
        issue('invalid_draft',str(exc),error=True,field='draft')
        return result
    view = quotas.summary(c,value)
    result.update(view)
    summary = view['summary']
    result['calls'] = dict(min=summary['deficit']*2, max=summary['deficit']*4,
                           basis='new_items_only', conditional=True)
    sources = result['sources']
    if sources['legacy_book_lock']:
        issue('legacy_book_lock',f"{sources['legacy_book_lock']} 本历史书源缺少可靠坐标，保守锁定整书；原未知调用不改写",stop=False)
    if sources['available'] is None:
        issue('source_unknown','来源资格与可用片段数需在执行时验证；预检未扫描全文或远端')
    elif sources['available'] == 0:
        issue('source_unavailable','没有可确认的本地来源候选')
    if not value['enabled']:
        issue('disabled','计划未启用',field='enabled')
    if not plans.model_allowed(value):
        issue('model_unavailable','冻结模型绑定当前不可用，请核对模型配置',field='profile_id')
    if runtime.paused():
        issue('paused','后台任务已暂停')
    if config.STORAGE_BACKEND == 'drive' and not cloud.store.ready():
        issue('storage_wait','等待存储恢复')
    if not tasks._thread or not tasks._thread.is_alive():
        issue('worker_stopped','库存工作线程尚未运行')
    now = time.time()
    due = max(now,float(previous.get('next_due',0)))
    window = value['schedule']
    next_window = schedules.next_window(window,datetime.fromtimestamp(due,timezone.utc)) if window else None
    if window and not schedules.current_window(window):
        issue('schedule_wait','当前不在计划运行时段',field='schedule')
    if next_window:
        due = max(due,datetime.fromisoformat(next_window['start']).timestamp())
    result['next_run'] = dict(epoch=due,utc_offset=window['utc_offset'] if window else 0,
                             window_start=next_window['start'] if next_window else None,
                             window_end=next_window['end'] if next_window else None)
    used = plans.usage(c,pid) if pid else dict(calls=0,reserved_tokens=0)
    site = model_governance.settings(c)
    site_used = model_governance.totals(c,db.now()[:10])
    task_used = c.execute('SELECT COUNT(*),COALESCE(SUM(length(CAST(b.messages AS BLOB))+b.max_tokens),0) '
                         'FROM blind_calls b JOIN human_ai_tasks t ON t.case_id=b.case_id WHERE b.created_at>=?',(db.now()[:10],)).fetchone()
    remaining = min(value['daily_calls']-used['calls'],site['daily_calls']-site_used['calls'],tasks.DAILY_CALLS-task_used[0])
    if (remaining <= 0 or used['reserved_tokens'] >= value['daily_tokens'] or site['paused']
            or site_used['tokens'] >= site['daily_tokens'] or task_used[1] >= tasks.DAILY_TOKENS):
        issue('budget_wait','计划或全站当日预算不足/已暂停，调用前会重新检查',field='daily_calls')
    elif remaining < result['calls']['min']:
        issue('budget_shortfall','当前调用额度不足以一次补齐所有缺口，可跨日继续',field='daily_calls',stop=False)
    if summary['over_target'] or summary['quota_conflict']:
        issue('quota_capacity','已有库存/在途或分组目标超过当前总目标，暂停新增并保留成品',field='target_inventory')
    elif not summary['deficit']:
        issue('target_reached','公共库存及预留已达到总目标')
    if sum(g['deficit'] for g in view['groups']) > summary['deficit']:
        issue('quota_shortfall','现有库存占用容量，剩余空间不足以补齐全部题材配额',field='quotas')
    if config.STORAGE_BACKEND != 'drive':
        locks, heldout = fragments.legacy_books(c), fragments.experiments.heldout_books(c)
        known = {fragments.genre(r['genre']) for r in c.execute("SELECT p.genre,p.source FROM texts t JOIN premises p ON p.id=t.premise_id "
                "JOIN variants v ON v.id=t.variant_id WHERE t.active=1 AND t.archived=0 AND p.active=1 AND p.mode='standard' "
                "AND v.kind='human' AND v.status='approved'") if r['source'] and fragments.book(r['source']) not in locks
                 and fragments.experiments.book_key(r['source']) not in heldout}
        for group in view['groups']:
            if group['deficit'] and group['genre'] not in known:
                issue('group_source_unavailable','本地元数据中没有此题材的来源候选',field='quotas',group=group['group_key'])
    guard = stock.admission(c,pid)
    if guard['reason']:
        issue(guard['reason'],'补库尝试上限或失败退避尚未恢复')
    return result
