"""Bounded independent research plans; production promotion remains manual."""
import json
import re
import threading
import time
import uuid

from . import db, evolution, evolution_runtime as evaluation, evolution_strategy as dsl
from . import evolution_worker, generation_control as control, llm, models, runtime, schedules

SCHEMA = """
CREATE TABLE IF NOT EXISTS evolution_plans(
 id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, creation TEXT NOT NULL,
 name TEXT NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 spec TEXT NOT NULL, incumbent TEXT NOT NULL, lineage TEXT NOT NULL DEFAULT '[]',
 current_cycle INTEGER, status TEXT NOT NULL DEFAULT 'waiting', error TEXT DEFAULT '',
 next_due REAL NOT NULL DEFAULT 0, last_served REAL NOT NULL DEFAULT 0,
 failures INTEGER NOT NULL DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS evolution_plan_cycles(
 id INTEGER PRIMARY KEY, plan_id TEXT NOT NULL, number INTEGER NOT NULL, revision INTEGER NOT NULL,
 candidate_id INTEGER UNIQUE, evaluation_run_id INTEGER UNIQUE,
 spec TEXT NOT NULL, source_cases TEXT NOT NULL, lineage TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'proposing', verdict TEXT NOT NULL DEFAULT '{}',
 created_at TEXT, finished_at TEXT, UNIQUE(plan_id,number));
CREATE TABLE IF NOT EXISTS evolution_reader_links(
 review_id TEXT PRIMARY KEY, cycle_id INTEGER NOT NULL, candidate_id INTEGER NOT NULL,
 case_id INTEGER NOT NULL, comparison_id TEXT UNIQUE NOT NULL,
 baseline_run INTEGER UNIQUE NOT NULL, candidate_run INTEGER UNIQUE NOT NULL,
 manifest TEXT NOT NULL, verdict TEXT NOT NULL DEFAULT '{}', UNIQUE(cycle_id,case_id));
"""
DEFAULTS = dict(development_dataset_id=0, max_cases=1, reader_cases=1, turns=2,
    context_strategy='rolling_summary', context_limit=8000, output_tokens=2000,
    min_readers=3, min_human_delta=.05, min_model_delta=.01, max_calls=100,
    max_tokens=1000000, daily_calls=100, daily_tokens=2000000,
    max_cycles=3, max_pending=3, interval_seconds=3600, schedule=None)
_lock = threading.Lock()
_active = set()
TERMINAL = ('selected', 'rejected')


def decode(value):
    return json.loads(value or '{}')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def limits(c, body=None):
    value = dict(daily_calls=200, daily_tokens=4000000)
    value.update(decode(db.get_meta(c, 'evolution_plan_limits')))
    if body is not None:
        require(isinstance(body, dict) and not set(body) - set(value), '共享预算字段不正确')
        value.update(body)
        for key, high in [('daily_calls', 10000), ('daily_tokens', 20000000)]:
            require(type(value[key]) is int and 1 <= value[key] <= high, key + ' 超出范围')
        db.set_meta(c, 'evolution_plan_limits', models.encode(value))
    return value


def frozen_cases(c, did, count, holdout=True):
    ds = c.execute('SELECT * FROM evolution_datasets WHERE id=?', (did,)).fetchone()
    require(ds and ds['status'] == 'approved' and (ds['source'] == 'holdout') == holdout, '请选择正确用途的已批准数据集')
    rows = [dict(r) for r in c.execute('SELECT * FROM evolution_cases WHERE dataset_id=? ORDER BY id LIMIT ?', (did, count))]
    require(len(rows) == count, '数据集案例数不足')
    for row in rows:
        if holdout:
            p = c.execute('SELECT * FROM premises WHERE id=?', (row['premise_id'],)).fetchone()
            require(p and llm.task_message(dict(p)) == row['input_text'], '封存案例已经改变')
    return rows


def validate(c, body):
    require(isinstance(body, dict) and not set(body) - (set(DEFAULTS) | {'base_variant_id', 'holdout_dataset_id', 'reader_dataset_id'}), '计划字段不正确')
    value = {**DEFAULTS, **body}
    for key in ('base_variant_id', 'holdout_dataset_id', 'reader_dataset_id', 'development_dataset_id'):
        require(type(value.get(key)) is int and value[key] >= (0 if key == 'development_dataset_id' else 1), key + ' 不正确')
    ranges = [('max_cases',1,10),('reader_cases',1,3),('turns',1,8),('context_limit',200,8000),('output_tokens',100,4000),
              ('min_readers',3,100),('max_calls',8,1000),('max_tokens',1000,10000000),('daily_calls',1,10000),
              ('daily_tokens',1000,20000000),('max_cycles',1,100),('max_pending',1,10),('interval_seconds',1,604800)]
    for key, low, high in ranges:
        require(type(value[key]) is int and low <= value[key] <= high, key + ' 超出范围')
    for key in ('min_human_delta', 'min_model_delta'):
        require(type(value[key]) in (int,float) and 0 < value[key] <= 1, key + ' 必须大于 0 且不超过 1')
    require(value['context_strategy'] in ('tail','rolling_summary','hierarchical','character_memory','event_memory','retrieval'), '上下文策略不正确')
    schedule = value['schedule']
    if schedule is not None:
        require(isinstance(schedule,dict) and set(schedule)=={'utc_offset','weekdays','start','end'}, '时段字段不正确')
        require(type(schedule['utc_offset']) is int and -720 <= schedule['utc_offset'] <= 840, '时区不正确')
        require(isinstance(schedule['weekdays'],list) and 0 < len(schedule['weekdays']) <= 7 and all(type(x) is int and 0<=x<=6 for x in schedule['weekdays']), '星期不正确')
        require(all(isinstance(schedule[k],str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',schedule[k]) for k in ('start','end')) and schedule['start']!=schedule['end'], '时段不正确')
    base = db.row(c.execute("SELECT * FROM variants WHERE id=? AND kind='prompt' AND status='approved' AND internal=0", (value['base_variant_id'],)).fetchone())
    require(base and not evolution.revoked_variant(c, base['id']), '基础写法未批准或已回滚')
    dsl.validate(models.strategy_body(base))
    a = frozen_cases(c, value['holdout_dataset_id'], value['max_cases'])
    b = frozen_cases(c, value['reader_dataset_id'], value['reader_cases'])
    from . import experiments
    def books(rows):
        return {experiments.book_key(c.execute('SELECT source FROM premises WHERE id=?',(r['premise_id'],)).fetchone()[0]) for r in rows}
    require(value['holdout_dataset_id'] != value['reader_dataset_id'] and not books(a) & books(b), '模型与真人留出集必须按整书独立')
    if value['development_dataset_id']:
        frozen_cases(c, value['development_dataset_id'], 1, False)
    require(value['max_calls'] >= 1 + 3 * value['max_cases'] + 2 * value['reader_cases'] * value['turns'], '本轮调用预算不足以完成提议和两类评测')
    return value, evolution.frozen_variant(base)


def get(c, pid):
    row = c.execute('SELECT * FROM evolution_plans WHERE id=?', (pid,)).fetchone()
    require(row, '演进计划不存在')
    out = dict(row)
    out.pop('creation')
    out['enabled'] = bool(out['enabled'])
    for key in ('spec','incumbent','lineage'):
        out[key] = decode(out[key])
    out['cycles'] = []
    for r in c.execute('SELECT id,number,candidate_id,evaluation_run_id,status,verdict,created_at,finished_at FROM evolution_plan_cycles WHERE plan_id=? ORDER BY number', (pid,)):
        out['cycles'].append({**dict(r), 'verdict': decode(r['verdict']), 'reviews': [dict(x) for x in c.execute('SELECT review_id,comparison_id,baseline_run,candidate_run FROM evolution_reader_links WHERE cycle_id=?', (r['id'],))]})
    out['usage'] = usage(c, plan_id=pid)
    out['production_auto_apply'] = False
    return out


def save(c, user, body, pid=None):
    require(isinstance(body,dict) and not set(body)-{'request_key','name','enabled','spec'}, '计划字段不正确')
    with db.tx(c):
        old = get(c,pid) if pid else None
        require(not old or old['status']!='archived', '计划已归档')
        if not old:
            key=body.get('request_key')
            require(isinstance(key,str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,100}',key), 'request_key 必填')
            row=c.execute('SELECT id,creation FROM evolution_plans WHERE request_key=?',(key,)).fetchone()
            if row:
                if row['creation']!=models.encode(body):
                    raise RuntimeError('同一请求键的计划配置不同')
                return get(c,row['id'])
            require(c.execute("SELECT COUNT(*) FROM evolution_plans WHERE status!='archived'").fetchone()[0]<30,'最多保存 30 个演进计划')
        name=body.get('name',old['name'] if old else '')
        enabled=body.get('enabled',old['enabled'] if old else False)
        require(isinstance(name,str) and 0<len(name.strip())<=100 and type(enabled) is bool,'名称或启用值不正确')
        if old and 'spec' in body:
            require(pid not in _active and all(x['status'] in TERMINAL for x in old['cycles']),'有未结束轮次，只能改名或启停')
        spec, incumbent = validate(c,body['spec']) if 'spec' in body else (old['spec'],old['incumbent']) if old else validate(c,{})
        pid=pid or uuid.uuid4().hex
        if old:
            state = ('waiting' if old['status']=='paused' else old['status']) if enabled else 'paused'
            c.execute('UPDATE evolution_plans SET name=?,enabled=?,spec=?,incumbent=?,revision=revision+?,status=?,updated_at=? WHERE id=?',
                      (name.strip(),int(enabled),models.encode(spec),models.encode(incumbent),int('spec' in body),state,db.now(),pid))
        else:
            c.execute('INSERT INTO evolution_plans(id,request_key,creation,name,enabled,spec,incumbent,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                      (pid,key,models.encode(body),name.strip(),int(enabled),models.encode(spec),models.encode(incumbent),'waiting' if enabled else 'paused',db.now(),db.now()))
        evolution._audit(c,user,'plan.configure',details='plan='+pid)
    evolution_worker._wake.set()
    return get(c,pid)


def cycle(c, cid):
    row=c.execute('SELECT * FROM evolution_plan_cycles WHERE id=?',(cid,)).fetchone()
    require(row,'演进轮次不存在')
    out=dict(row)
    for key in ('spec','source_cases','lineage','verdict'):
        out[key]=decode(out[key])
    return out


def check(c, cid, *, sending=True):
    item=cycle(c,cid)
    row=c.execute('SELECT * FROM evolution_plans WHERE id=?',(item['plan_id'],)).fetchone()
    if not row or row['status']=='archived':
        raise evolution.Revoked('演进计划已归档')
    if (row['revision']!=item['revision'] and (sending or item['status'] not in TERMINAL)) or sending and (not row['enabled'] or row['status'] in ('needs_review','circuit_open')):
        raise control.Paused('演进计划已暂停或配置改变')
    spec=item['spec']
    if sending and spec['schedule'] and not schedules.current_window(spec['schedule']):
        raise control.Paused('当前不在计划运行时段')
    evolution.require_live_candidate(c,item['candidate_id'],spec['base_variant_id'])
    for ancestor in item['lineage']:
        status=c.execute('SELECT status FROM evolution_candidates WHERE id=?',(ancestor,)).fetchone()
        if not status or status[0]=='rolled_back':
            raise evolution.Revoked('研究基线的祖先候选已回滚')
    require(frozen_cases(c,spec['reader_dataset_id'],spec['reader_cases'])==item['source_cases'],'真人留出快照已改变')
    return item


def usage(c, *, plan_id=None, cycle_id=None, day=None):
    where, args = [], []
    if plan_id:
        where.append('plan_id=?'); args.append(plan_id)
    if cycle_id:
        where.append('id=?'); args.append(cycle_id)
    cycles=[dict(r) for r in c.execute('SELECT id,evaluation_run_id FROM evolution_plan_cycles'+(' WHERE '+' AND '.join(where) if where else ''),args)]
    calls=tokens=0
    for item in cycles:
        sql='SELECT metadata FROM model_calls WHERE run_id=?'+(' AND created_at>=?' if day else '')
        records=list(c.execute(sql,('evolution:'+str(item['evaluation_run_id']),day) if day else ('evolution:'+str(item['evaluation_run_id']),)))
        calls+=len(records); tokens+=sum(int(decode(r[0]).get('reserved_tokens',0)) for r in records)
        for link in c.execute('SELECT baseline_run,candidate_run FROM evolution_reader_links WHERE cycle_id=?',(item['id'],)):
            params=(*link,day) if day else tuple(link)
            count,used=c.execute('SELECT COUNT(*),COALESCE(SUM(reserved_tokens),0) FROM long_context_calls WHERE run_id IN (?,?)'+(' AND created_at>=?' if day else ''),params).fetchone()
            calls+=count; tokens+=used
    return dict(calls=calls,reserved_tokens=tokens)


def reserve_check(c, cid, tokens):
    require(type(tokens) is int and tokens > 0, '预留 token 必须是正整数')
    item=check(c,cid)
    spec=item['spec']; day=db.now()[:10]
    for spent, cap, daily in [(usage(c,cycle_id=cid),spec,False),(usage(c,plan_id=item['plan_id'],day=day),spec,True),(usage(c,day=day),limits(c),True)]:
        call_cap=cap['daily_calls'] if daily else cap['max_calls']
        token_cap=cap['daily_tokens'] if daily else cap['max_tokens']
        if spent['calls']>=call_cap or spent['reserved_tokens']+tokens>token_cap:
            error=evaluation.Budget('演进计划每日预算不足' if daily else '演进计划单轮预算不足')
            error.daily=daily
            raise error


def enqueue(c, pid):
    plan=get(c,pid); spec=plan['spec']
    if len(plan['cycles'])>=spec['max_cycles']:
        c.execute("UPDATE evolution_plans SET status='completed' WHERE id=?",(pid,)); return None
    pending=c.execute("SELECT COUNT(*) FROM evolution_plan_cycles r JOIN evolution_candidates e ON e.id=r.candidate_id WHERE r.plan_id=? AND r.status='selected' AND e.status IN ('draft','approved')",(pid,)).fetchone()[0]
    if pending>=spec['max_pending']:
        c.execute("UPDATE evolution_plans SET status='awaiting_approval' WHERE id=?",(pid,)); return None
    actor={'username':'evolution-plan:'+pid}
    did=spec['development_dataset_id']
    if not did:
        feedback=evolution.dataset_from_feedback(c,actor,{'max_cases':20},preview=True)
        if not feedback:
            c.execute("UPDATE evolution_plans SET status='waiting',next_due=? WHERE id=?",(time.time()+spec['interval_seconds'],pid)); return None
        did=evolution.dataset_from_feedback(c,actor,{'max_cases':20},commit=False)['dataset']['id']
        evolution.approve_dataset(c,actor,did,commit=False)
    dev=frozen_cases(c,did,min(20,c.execute('SELECT COUNT(*) FROM evolution_cases WHERE dataset_id=?',(did,)).fetchone()[0]),False)
    from . import evolution_feedback
    proposal=[dict(task=r['input_text'],comment=r['target_notes']) for r in dev]
    require(proposal and not evolution_feedback.intersects_holdout(evolution_feedback.holdout_material(c),'',models.encode(proposal)),'开发反馈与留出重合或为空')
    incumbent=plan['incumbent']
    require(control.models_identity(llm.endpoint(incumbent))==incumbent['_wire_identity'],'研究基线模型已改变')
    candidate=evolution.create_candidate(c,actor,dict(dataset_id=did,parent_variant_id=spec['base_variant_id'],strategy=dsl.validate(models.strategy_body(incumbent))),commit=False)
    cid=c.execute('INSERT INTO evolution_plan_cycles(plan_id,number,revision,candidate_id,spec,source_cases,lineage,created_at) VALUES(?,?,?,?,?,?,?,?)',
                  (pid,len(plan['cycles'])+1,plan['revision'],candidate['id'],models.encode(spec),models.encode(frozen_cases(c,spec['reader_dataset_id'],spec['reader_cases'])),models.encode(plan['lineage']),db.now())).lastrowid
    rid=evolution.start_evaluation(c,actor,candidate['id'],dict(max_cases=spec['max_cases'],max_calls=min(100,spec['max_calls']),max_tokens=min(2000000,spec['max_tokens']),
         output_tokens=spec['output_tokens'],daily_calls=min(1000,spec['daily_calls']),min_delta=spec['min_model_delta'],holdout_dataset_id=spec['holdout_dataset_id']),
         commit=False,research_baseline=incumbent,plan_cycle_id=cid)
    _, state=evaluation.load(c,rid)
    state.update(plan_id=pid,plan_cycle_id=cid,proposal_feedback=proposal,plan_lineage=plan['lineage'])
    evaluation.save(c,rid,state)
    c.execute('UPDATE evolution_plan_cycles SET evaluation_run_id=? WHERE id=?',(rid,cid))
    c.execute("UPDATE evolution_plans SET current_cycle=?,status='proposing',error='' WHERE id=?",(cid,pid))
    return cid


def finish(c, item, selected, verdict):
    from . import evolution_reader
    for link in c.execute('SELECT review_id FROM evolution_reader_links WHERE cycle_id=?',(item['id'],)).fetchall():
        evolution_reader.backend().action(c,link[0],'close')
    state='selected' if selected else 'rejected'
    c.execute('UPDATE evolution_plan_cycles SET status=?,verdict=?,finished_at=? WHERE id=?',(state,models.encode(verdict),db.now(),item['id']))
    if selected:
        _,saved=evaluation.load(c,item['evaluation_run_id'])
        c.execute('UPDATE evolution_plans SET incumbent=?,lineage=? WHERE id=?',(models.encode(saved['variant']),models.encode(item['lineage']+[item['candidate_id']]),item['plan_id']))
    else:
        c.execute("UPDATE evolution_candidates SET status='rejected' WHERE id=? AND status NOT IN ('published','rolled_back')",(item['candidate_id'],))
    c.execute("UPDATE evolution_plans SET status='waiting',error='',failures=0,next_due=? WHERE id=? AND enabled=1 AND status!='archived'",(time.time()+item['spec']['interval_seconds'],item['plan_id']))


def advance(pid):
    from . import evolution_reader
    with db.write(),db.connect() as c:
        plan=get(c,pid)
        require(plan['enabled'] and plan['status']!='archived','计划已暂停')
        current=cycle(c,plan['current_cycle']) if plan['current_cycle'] else None
        if not current or current['status'] in TERMINAL:
            # Do not spend on a proposal if the required review backend is absent.
            evolution_reader.backend()
            cid=enqueue(c,pid)
            if not cid:return
            current=cycle(c,cid)
        current=check(c,current['id'])
        rid=current['evaluation_run_id']
        row,state=evaluation.load(c,rid)
    if row['status']=='failed':
        if state.get('daily_budget_day') == db.now()[:10]:
            error=evaluation.Budget('每日预算等待 UTC 次日'); error.daily=True
            raise error
        if state.get('failure')=='paused' or state.get('retryable') and plan['failures']<3 or state.get('daily_budget_day') and state['daily_budget_day']!=db.now()[:10]:
            with db.write(),db.connect() as c:evaluation.retry(c,rid)
        else:
            raise ValueError('评测等待明确核对恢复')
    if not state.get('proposed'):
        try:
            evolution_worker.propose(rid)
        except Exception as exc:
            evaluation.fail(rid,exc)
            raise
        with db.write(),db.connect() as c:
            c.execute("UPDATE evolution_plan_cycles SET status='evaluating' WHERE id=?",(current['id'],))
            c.execute("UPDATE evolution_plans SET status='evaluating' WHERE id=? AND enabled=1",(pid,))
        return
    if row['status']!='succeeded':
        evaluation.process(rid,case_limit=1)
        with db.read() as c:
            row,state=evaluation.load(c,rid)
        if row['status']=='failed':
            error=RuntimeError('评测失败：'+str(state.get('failure'))); error.evaluation_state=state
            raise error
        if row['status']!='succeeded':return
    with db.write(),db.connect() as c:
        check(c,current['id'])
        if not state.get('assessment',{}).get('eligible'):
            finish(c,current,False,dict(reason='model_gate',quality_proven=False)); return
        links=list(c.execute('SELECT case_id FROM evolution_reader_links WHERE cycle_id=?',(current['id'],)))
        missing=[r for r in current['source_cases'] if r['id'] not in {x[0] for x in links}]
        if missing:
            evolution_reader.create(c,current,missing[0])
            c.execute("UPDATE evolution_plan_cycles SET status='generating_reviews' WHERE id=?",(current['id'],))
            c.execute("UPDATE evolution_plans SET status='generating_reviews' WHERE id=? AND enabled=1",(pid,))
            return
        evidence=evolution_reader.assess(c,current)
        if evidence['ready']:
            finish(c,current,evidence['eligible'],evidence)
        else:
            c.execute("UPDATE evolution_plan_cycles SET status='awaiting_readers' WHERE id=?",(current['id'],))
            c.execute("UPDATE evolution_plans SET status='awaiting_readers',next_due=? WHERE id=? AND enabled=1",(time.time()+5,pid))


def fail(pid, exc):
    from . import logs
    number=logs.event('evolution.plan',error=exc)
    with db.write(),db.connect() as c:
        plan=get(c,pid); state=getattr(exc,'evaluation_state',{})
        if isinstance(exc,evolution.Revoked) or state.get('failure')=='revoked':
            status='circuit_open'
        elif isinstance(exc,evaluation.Budget) and getattr(exc,'daily',False) or state.get('daily_budget_day'):
            status='budget_wait'
        elif isinstance(exc,control.Paused) or state.get('failure')=='paused':status='waiting'
        elif isinstance(exc,ImportError):status='waiting_dependency'
        else:
            code=getattr(exc,'code',None)
            retryable=state.get('retryable') or isinstance(exc,runtime.Busy) or code==429 or isinstance(code,int) and 500<=code<600
            status=('retry_wait' if plan['failures']<2 else 'circuit_open') if retryable else 'needs_review'
        failures=plan['failures']+int(status in ('retry_wait','circuit_open','needs_review'))
        delay=30*2**min(failures,6) if status=='retry_wait' else 30
        c.execute("UPDATE evolution_plans SET status=?,error=?,failures=?,next_due=? WHERE id=? AND enabled=1 AND status!='archived'",(status,'研究暂停：'+status+'；编号 '+number,failures,time.time()+delay,pid))


def unit(pid):
    with evolution_worker.task():
        try:advance(pid)
        except Exception as exc:fail(pid,exc)


@runtime.periodic
def tick():
    if not _lock.acquire(blocking=False):return False
    try:
        control.guard()
        with db.read() as c:
            rows=c.execute("SELECT id,spec FROM evolution_plans WHERE enabled=1 AND status NOT IN ('archived','completed','paused','needs_review','circuit_open') AND next_due<=? ORDER BY last_served,id",(time.time(),)).fetchall()
        pid=next((r['id'] for r in rows if not decode(r['spec'])['schedule'] or schedules.current_window(decode(r['spec'])['schedule'])),None)
        if not pid:return False
        pool=runtime.background(); lease=pool.reserve()
        try:
            with db.write(),db.connect() as c:c.execute('UPDATE evolution_plans SET last_served=? WHERE id=?',(time.time(),pid))
            _active.add(pid)
            pool.run(lease,unit,pid).result()
        finally:
            _active.discard(pid); lease.close()
        return True
    finally:_lock.release()


def handle(c,method,parts,user,body):
    if parts==['plan-limits'] and method in ('GET','PUT'):
        if method=='GET':return limits(c)
        with db.tx(c):return limits(c,body)
    if parts==['plans']:
        if method=='GET':return dict(plans=[get(c,r[0]) for r in c.execute("SELECT id FROM evolution_plans WHERE status!='archived' ORDER BY created_at,id")],limits=limits(c),production_auto_apply=False)
        if method=='POST':return save(c,user,body)
    if len(parts)>=2 and parts[0]=='plans':
        pid=parts[1]; plan=get(c,pid)
        if len(parts)==2:
            if method=='GET':return plan
            if method=='PUT':return save(c,user,body,pid)
            if method=='DELETE':
                with db.tx(c):c.execute("UPDATE evolution_plans SET enabled=0,status='archived' WHERE id=?",(pid,))
                return get(c,pid)
        if parts[2:]==['retry'] and method=='POST':
            require(pid not in _active and plan['status']!='archived','计划正在运行或已归档')
            require(isinstance(body,dict) and not set(body)-{'confirm_retry'},'重试字段不正确')
            with db.tx(c):
                if plan['current_cycle']:
                    item=check(c,plan['current_cycle'],sending=False)
                    row,_=evaluation.load(c,item['evaluation_run_id'])
                    if row['status']=='failed':evaluation.retry(c,row['id'],confirm=body.get('confirm_retry') is True)
                    from . import evolution_reader
                    evolution_reader.retry(c,item,body.get('confirm_retry') is True)
                c.execute("UPDATE evolution_plans SET status=?,error='',next_due=0,failures=0 WHERE id=?",('waiting' if plan['enabled'] else 'paused',pid))
                evolution._audit(c,user,'plan.retry',details='plan='+pid)
            return get(c,pid)
    raise ValueError('没有这个演进计划接口')
