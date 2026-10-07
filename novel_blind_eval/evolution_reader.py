"""Evolution-owned adapter for fresh arena reviews, restored from the review stash."""
import hashlib
import json

from . import db, evolution, evolution_runtime as evaluation, evolution_strategy as dsl
from . import blind_protocol, models, llm


def backend():
    from . import long_context_supply
    for name in ('request_review','evidence','action','evolution_adapter'):
        if not callable(getattr(long_context_supply,name,None)):
            raise ImportError('候选真人复评桥接尚未就绪')
    return long_context_supply


def create(c, cycle, case):
    provider=backend()
    row,state=evaluation.load(c,cycle['evaluation_run_id'])
    candidate=c.execute('SELECT * FROM evolution_candidates WHERE id=?',(cycle['candidate_id'],)).fetchone()
    if row['status']!='succeeded' or not state.get('assessment',{}).get('eligible') or state['strategy_hash']!=hashlib.sha256(candidate['strategy_json'].encode()).hexdigest():
        raise ValueError('候选评测尚未通过或策略已经改变')
    from . import evolution_plans as plans
    plans.check(c,cycle['id'])
    spec=cycle['spec']
    baseline=dsl.descriptor(state['baseline'],'candidate:'+str(cycle['lineage'][-1]) if cycle['lineage'] else 'variant:'+str(spec['base_variant_id']),blind_protocol.digest(models.strategy_body(state['baseline'])))
    proposed=dsl.descriptor(state['variant'],'candidate:'+str(candidate['id']),state['strategy_hash'])
    if baseline['prompt']==proposed['prompt']:
        raise ValueError('候选提示词未改变，不能当成新方法复评')
    snapshots=[blind_protocol.snapshot(llm.endpoint(state[k])) for k in ('baseline','variant')]
    if snapshots[0]!=snapshots[1]:
        raise ValueError('双方模型快照不同，不能作为提示词对照')
    payload=dict(request_key=f"evolution:{cycle['id']}:{case['id']}",baseline=baseline,candidate=proposed,
        source=case['input_text'],source_evidence={},source_authorized=True,
        task='接着前文写下一章，保持人物、时间线和伏笔一致，只输出正文。',
        split='evaluation',model_snapshot=snapshots[0],strategy=spec['context_strategy'],turns=spec['turns'],
        context_limit=spec['context_limit'],output_tokens=spec['output_tokens'],max_calls=min(32,spec['max_calls']),
        max_tokens=min(2000000,spec['max_tokens']),review_scope='chapter',minimum_readers=spec['min_readers'],axis='prompt')
    result=provider.request_review(c,payload)
    ids=result['run_ids']
    if not isinstance(ids,list) or len(ids)!=2 or len(set(ids))!=2:
        raise ValueError('复评桥接未返回两条独立运行')
    manifest=dict(payload=payload,baseline_fingerprint=baseline['fingerprint'],candidate_fingerprint=proposed['fingerprint'],manifest_fingerprint=result['manifest_fingerprint'],requests={})
    for rid in ids:
        run=c.execute('SELECT request FROM long_context_runs WHERE id=?',(rid,)).fetchone()
        if not run:raise ValueError('复评运行不存在')
        manifest['requests'][str(rid)]=blind_protocol.digest(json.loads(run['request']))
    c.execute('INSERT INTO evolution_reader_links(review_id,cycle_id,candidate_id,case_id,comparison_id,baseline_run,candidate_run,manifest) VALUES(?,?,?,?,?,?,?,?)',
        (result['review_id'],cycle['id'],cycle['candidate_id'],case['id'],result['comparison_id'],*ids,models.encode(manifest)))
    evolution._audit(c,{'username':'evolution-plan:'+cycle['plan_id']},'candidate.reader_review',candidate_id=cycle['candidate_id'],run_id=row['id'],details='review='+result['review_id'])
    return result


def identity(c, link):
    manifest=json.loads(link['manifest'])
    row,state=evaluation.load(c,c.execute('SELECT evaluation_run_id FROM evolution_plan_cycles WHERE id=?',(link['cycle_id'],)).fetchone()[0])
    cand=c.execute('SELECT strategy_json FROM evolution_candidates WHERE id=?',(link['candidate_id'],)).fetchone()
    if not cand or state['strategy_hash']!=hashlib.sha256(cand[0].encode()).hexdigest():
        raise ValueError('候选策略与复评快照不一致')
    for rid in (link['baseline_run'],link['candidate_run']):
        req=c.execute('SELECT request FROM long_context_runs WHERE id=?',(rid,)).fetchone()
        if not req or manifest['requests'][str(rid)]!=blind_protocol.digest(json.loads(req[0])):
            raise ValueError('复评运行关联已改变')
    return manifest


def check_request(c, review_id, *, sending=True):
    """Read-only gate; see docs/EVOLUTION_HUMAN_LOOP.md for the arena contract."""
    link=c.execute('SELECT * FROM evolution_reader_links WHERE review_id=?',(review_id,)).fetchone()
    if not link:
        row=c.execute('SELECT request_key FROM long_context_reviews WHERE id=?',(review_id,)).fetchone()
        if row and row[0].startswith('evolution:'):
            from .generation_control import Paused
            raise Paused('候选复评关联尚未确认，禁止发送')
        return
    from . import evolution_plans as plans
    item=plans.check(c,link['cycle_id'],sending=sending)
    identity(c,link)
    return item


def reserve_check(c, review_id, tokens):
    """Check one pending call before arena inserts its ledger row; never charge here."""
    item=check_request(c,review_id)
    if item:
        from . import evolution_plans as plans
        plans.reserve_check(c,item['id'],tokens)


def _paired(c, link, turns):
    """Full chapter cohorts, ballot/ledger agreement, one vote per real account."""
    out={}
    for issue in c.execute("SELECT * FROM long_context_review_issues WHERE comparison_id=? AND ballot!='' AND voted_at IS NOT NULL AND turn>=0 ORDER BY voted_at,id",(link['comparison_id'],)):
        if {issue['run_a'],issue['run_b']}!={link['baseline_run'],link['candidate_run']} or not 0<=issue['turn']<turns:continue
        if not c.execute('SELECT 1 FROM users WHERE participant_id=?',(issue['participant'],)).fetchone():continue
        ballot=json.loads(issue['ballot'])
        if ballot.get('id')!=issue['id']:continue
        values={}
        for side in ('a','b'):
            rid=issue['run_'+side]
            score=c.execute('SELECT * FROM long_context_reader_scores WHERE issue_id=? AND run_id=? AND turn=?',(issue['id'],rid,issue['turn'])).fetchone()
            dims=('causality','motivation','foreshadowing','timeline')
            if not score or not isinstance(ballot.get(side),dict) or set(ballot[side])!=set(dims):break
            if any(type(ballot[side][d]) is not int or not 0<=ballot[side][d]<=5 or score[d]!=ballot[side][d] for d in dims):break
            if not c.execute("SELECT 1 FROM long_context_steps WHERE run_id=? AND turn=? AND status='succeeded'",(rid,issue['turn'])).fetchone():break
            mean=sum(score[d] for d in dims)/4
            if score['total']!=mean:break
            values[rid]=mean
        if len(values)==2:
            out.setdefault(issue['participant'],{})[issue['turn']]=dict(issue_id=issue['id'],delta=(values[link['candidate_run']]-values[link['baseline_run']])/5,at=issue['voted_at'])
    result=[]
    for participant,chapters in out.items():
        if set(chapters)==set(range(turns)):
            ordered=[chapters[i] for i in range(turns)]
            result.append(dict(participant_hash=hashlib.sha256(participant.encode()).hexdigest(),issue_ids=[x['issue_id'] for x in ordered],delta=sum(x['delta'] for x in ordered)/turns,completed_at=max(x['at'] for x in ordered)))
    return sorted(result,key=lambda v:(v['completed_at'],v['issue_ids']))


def assess(c, cycle, *, freeze=True):
    provider=backend(); groups=[]
    for link in c.execute('SELECT * FROM evolution_reader_links WHERE cycle_id=? ORDER BY case_id',(cycle['id'],)):
        identity(c,link)
        external=provider.evidence(c,link['review_id'])
        manifest=json.loads(link['manifest'])
        if any(external.get(k)!=manifest[k] for k in ('manifest_fingerprint','baseline_fingerprint','candidate_fingerprint')) or external.get('split')!='evaluation' or external.get('run_ids')!=[link['baseline_run'],link['candidate_run']]:
            raise ValueError('桥接返回的复评指纹或用途不匹配')
        saved=json.loads(link['verdict']); cohort=_paired(c,link,cycle['spec']['turns'])
        if saved:
            chosen={tuple(x['issue_ids']):x for x in cohort}
            if any(chosen.get(tuple(x['issue_ids']))!=x for x in saved['cohort']):raise ValueError('已冻结真人票据发生变化')
            verdict=saved
        elif external['status'] in ('awaiting_reviews','closed') and len(cohort)>=cycle['spec']['min_readers']:
            chosen=cohort[:cycle['spec']['min_readers']]; delta=sum(x['delta'] for x in chosen)/len(chosen)
            verdict=dict(ready=True,eligible=delta>=cycle['spec']['min_human_delta'],paired_delta=delta,independent_readers=len(chosen),cohort=chosen,threshold=cycle['spec']['min_human_delta'])
            if freeze:
                c.execute('UPDATE evolution_reader_links SET verdict=? WHERE review_id=?',(models.encode(verdict),link['review_id']))
        else:
            if external['status'] in ('needs_review','cancelled'):raise ValueError('真人复评执行中断，需明确核对恢复')
            verdict=dict(ready=False,eligible=False,independent_readers=len(cohort),waiting_reason='fresh_readers' if external['status']=='awaiting_reviews' else 'generation')
        groups.append(dict(review_id=link['review_id'],comparison_id=link['comparison_id'],case_id=link['case_id'],**verdict))
    ready=len(groups)==cycle['spec']['reader_cases'] and all(g['ready'] for g in groups)
    return dict(ready=ready,eligible=ready and all(g['eligible'] for g in groups),groups=groups,source='fresh-candidate-paired-human-v1',split='evaluation',quality_proven=False,production_auto_apply=False)


def evidence(c,candidate_id):
    from . import evolution_plans as plans
    row=c.execute('SELECT id FROM evolution_plan_cycles WHERE candidate_id=?',(candidate_id,)).fetchone()
    if not row:return dict(candidate_id=candidate_id,ready=False,eligible=False,groups=[],quality_proven=False)
    item=plans.cycle(c,row['id'])
    result=assess(c,item,freeze=False)
    return dict(candidate_id=candidate_id,cycle_id=item['id'],status=item['status'],**result)


def require_eligible(c,candidate_id):
    from . import evolution_plans as plans
    row=c.execute('SELECT id FROM evolution_plan_cycles WHERE candidate_id=?',(candidate_id,)).fetchone()
    if not row:return
    item=plans.check(c,row['id'],sending=False)
    if item['status']!='selected' or not item['verdict'].get('eligible'):raise ValueError('候选尚未通过自己新生成正文的真人成对复评')
    if not assess(c,item)['eligible']:raise ValueError('候选真人复评证据失效')


def retry(c,cycle,confirm=False):
    provider=backend()
    for link in c.execute('SELECT review_id FROM evolution_reader_links WHERE cycle_id=?',(cycle['id'],)):
        state=provider.evidence(c,link[0])
        if state['status'] in ('paused','needs_review'):provider.action(c,link[0],'resume',confirm)
