"""Authenticated model and generation APIs; network work runs outside DB locks."""
import json
import time

from . import config, db, llm, models, schedules, diagnostics, generation_control as control, runtime, textutil, logs

RESOURCES = {'model-groups', 'model-profiles', 'model-routing', 'strategies', 'jobs', 'generation-schedules', 'workspace'}


def jobs_snapshot(c):
    """Copy only the selected jobs' metadata while the shared connection is locked."""
    rows = llm.job_rows(c, limit=100)
    ids = [r['id'] for r in rows]
    if not ids:
        return rows, [], [], [], []
    marks = ','.join('?' for _ in ids)
    variants = [dict(r) for r in c.execute(f'SELECT id,name,model_snapshot,system_prompt,pre_steps,post_steps,final_prefix FROM variants WHERE id IN '
                                         f'(SELECT variant_id FROM jobs WHERE id IN ({marks}))', ids)]
    for variant in variants:
        variant['binding_diagnostic'] = diagnostics.binding(c, json.loads(variant['model_snapshot'] or '{}'))
    calls = [dict(r) for r in c.execute(f'SELECT job_id,status,metadata,stage,created_at FROM model_calls WHERE job_id IN ({marks}) ORDER BY created_at,id', ids)]
    steps = [dict(r) for r in c.execute('SELECT r.last_job_id,s.stage,s.created_at,r.premise_id,r.status,r.error '
                                      'FROM generation_runs r JOIN generation_steps s ON s.run_id=r.id '
                                      f'WHERE r.last_job_id IN ({marks}) ORDER BY s.created_at', ids)]
    checkpoints = [dict(r) for r in c.execute('SELECT id,last_job_id,variant_id,premise_id,status,snapshot,error,blocked_window,created_at '
                                             'FROM generation_runs WHERE last_job_id IN ({}) ORDER BY created_at,id'.format(marks), ids)]
    return rows, variants, calls, steps, checkpoints


def _checkpoint_audit(run):
    """Return bounded checkpoint metadata without prompt, prose, or credentials."""
    try:
        saved = json.loads(run.get('snapshot') or '{}')
        variant = saved.get('variant') or {}
        premise = saved.get('premise') or {}
    except (TypeError, ValueError):
        saved, variant, premise = {}, {}, {}
    versions = variant.get('_orchestration_versions') or llm.orchestration_versions(variant)
    sections = {}
    for key in ('bible', 'context', 'beats'):
        source = premise.get(key) or ''
        sections[key] = {
            'source_chars': textutil.nchars(source),
            'effective_chars': min(textutil.nchars(source), config.CONTEXT_CHARS),
            'limit_chars': config.CONTEXT_CHARS,
        }
    return {
        'run_id': run['id'], 'status': run.get('status') or 'pending',
        'created_at': run.get('created_at'), 'model_version': versions.get('model_version', 'legacy'),
        'prompt_version': versions.get('prompt_version', ''), 'context': sections,
        'has_snapshot': bool(saved), 'error': bool(run.get('error')), 'blocked_window': bool(run.get('blocked_window')),
    }


def _job_message_diagnostic(row):
    message = str(row.get('message') or '')
    if not message or row.get('status') in ('finished', 'running'):
        return None
    category = diagnostics.category(message)
    return diagnostics.detail(category, job_id=row['id'], variant_id=row.get('variant_id'), stage='orchestration')


def jobs_response(snapshot):
    rows, variants, calls, steps, checkpoints = snapshot
    variants = {v['id']: v for v in variants}
    by_id = {r['id']: r for r in rows}
    recent_events = logs.recent(100)
    events_by_job = {}
    for event in recent_events:
        if event.get('job_id') is not None:
            events_by_job.setdefault(event['job_id'], []).append(event)
    for row in rows:
        variant = variants.get(row['variant_id'])
        binding = json.loads(variant['model_snapshot'] or '{}') if variant else {}
        versions = llm.orchestration_versions(variant) if variant else {
            'model_version': 'legacy', 'prompt_version': ''}
        row.update(scheme_name=variant['name'] if variant else '小说导入', model=binding.get('model', ''),
                   model_version=versions['model_version'], prompt_version=versions['prompt_version'],
                   usage_unknown=False, uncertain=False, failures={}, steps=[], checkpoints=[],
                   events=events_by_job.get(row['id'], []), live=control.live(row['id']))
        row['diagnostics'] = []
        if variant and variant['binding_diagnostic']['category'] != 'ok':
            row['diagnostics'].append({**variant['binding_diagnostic'], 'job_id': row['id'], 'variant_id': row['variant_id'], 'stage': 'binding'})
    for call in calls:
        row = by_id[call['job_id']]
        metadata = json.loads(call['metadata'])
        row['usage_unknown'] |= call['status'] == 'succeeded' and 'total_tokens' not in (metadata.get('usage') or {})
        row['uncertain'] |= call['status'] in ('sending', 'uncertain')
        category = metadata.get('category')
        if category:
            row['failures'][category] = row['failures'].get(category, 0) + 1
        if call['status'] in ('failed', 'uncertain', 'sending'):
            row['_last_failure'] = diagnostics.failure(call, job_id=row['id'], variant_id=row['variant_id'], model=row['model'])
    for row in rows:
        if row.get('_last_failure'):
            row['diagnostics'].append(row.pop('_last_failure'))
        message_diagnostic = _job_message_diagnostic(row)
        if message_diagnostic and not any(d.get('category') == message_diagnostic['category'] for d in row['diagnostics']):
            row['diagnostics'].append(message_diagnostic)
    for step in steps:
        by_id[step.pop('last_job_id')]['steps'].append(step)
    for run in checkpoints:
        row = by_id.get(run.pop('last_job_id'))
        if row:
            row['checkpoints'].append(_checkpoint_audit(run))
    pool = runtime.background()
    return {'jobs': rows, 'limits': {
        'background_max_jobs': config.BACKGROUND_MAX_JOBS,
        'background_queue_limit': config.BACKGROUND_QUEUE_LIMIT,
        'llm_concurrency': config.LLM_CONCURRENCY,
        'background_max_tokens': config.BACKGROUND_MAX_TOKENS,
        'paused': runtime.paused(),
        'draining': runtime.draining(),
        'background': pool.snapshot(),
        'events': {'source': 'runtime-logs', 'retention': 2000},
    }}


def handle(c, method, parts, body, *, reader=None):
    from .server import Deferred, ApiError
    def checked(fn):
        try:
            return fn()
        except ValueError as exc:
            # This service raises sanitised validation/model errors, never provider bodies.
            raise ApiError(400, str(exc)) from None
    result = checked(lambda: _handle(c, method, parts, body, reader=reader))
    if isinstance(result, Deferred):
        # The inner action owns any cloud reservation. A wrapper must not
        # acquire the writer lock again for detached CPU-only responses.
        return Deferred(lambda: checked(result.run), track=False, cleanup=result.close)
    return result


def _handle(c, method, parts, body, *, reader=None):
    from .server import Deferred, need, variant_fields, insert_variant
    root = parts[0]
    identifier = parts[1] if len(parts) > 1 else None
    action = parts[2] if len(parts) > 2 else None
    if root in ('model-groups', 'model-profiles', 'model-routing'):
        if method == 'GET' and not db.get_meta(c, 'models_migrated_v1'):
            def migrate_and_read():
                with db.write(), db.connect() as target:
                    models.migrate(target)
                    return _handle(target, method, parts, body)
            # Migration needs the writer only after leaving the read scope.
            return Deferred(migrate_and_read, track=False)
        models.migrate(c)
    if root in ('model-groups', 'model-profiles') and identifier:
        kind = 'group' if root == 'model-groups' else 'profile'
        if method == 'GET' and action == 'deletion':
            return models.deletion_preview(c, kind, identifier)
        if method == 'DELETE' and not action:
            return Deferred(lambda: models.remove(kind, identifier, body.get('confirmation')))
    if root == 'model-groups':
        if method == 'GET' and not identifier:
            return models.settings(c)
        if method in ('POST', 'PUT') and not action:
            return Deferred(lambda: models.save_group(body, identifier))
        if action == 'discover' and method == 'POST':
            return Deferred(lambda: models.discover(identifier))
    if root == 'model-routing':
        if method == 'GET':
            return models.settings(c)['routing']
        if method == 'PUT':
            return models.routing(c, body)
    if root == 'model-profiles':
        if method == 'GET':
            return {'profiles': models.settings(c)['profiles']}
        if action == 'test' and method == 'POST':
            return Deferred(lambda: models.test_profile(identifier))
        if method in ('POST', 'PUT') and not action:
            if identifier and set(body) == {'enabled'} and body['enabled'] is False:
                models.profile(c, identifier)
                c.execute('UPDATE model_profiles SET enabled=0 WHERE id=?', (identifier,))
                return {'ok': True}
            return models.bind(c, body, identifier)
    if root == 'strategies':
        if method == 'GET':
            return {'strategies': db.rows(c.execute("SELECT * FROM variants WHERE kind='prompt' AND COALESCE(internal,0)=0 ORDER BY id DESC"))}
        if method == 'POST' and identifier == 'schemes':
            return {'variant_ids': models.ensure_schemes(c, body.get('variant_ids', []), body.get('profile_ids', []))}
        if method == 'POST' and not identifier:
            fields = variant_fields(body)
            vid = insert_variant(c, fields, kind='prompt', status='approved', parent_id=body.get('parent_id'))
            return {'id': vid}
    if root == 'generation-schedules':
        if method == 'GET':
            return schedules.listing(c)
        if identifier == 'preview' and method == 'POST':
            return schedules.preview(c, body)
        if identifier == 'run' and method == 'POST':
            result = schedules.run_once(c, body)
            return result
        if action == 'cancel' and method == 'POST':
            c.execute("UPDATE schedule_runs SET status='cancelled',message='本轮已取消' WHERE id=?", (identifier,))
            c.execute("UPDATE jobs SET cancelled=1 WHERE schedule_run_id=? AND status='running'", (identifier,))
            return {'ok': True}
        if method in ('POST', 'PUT') and not action:
            return schedules.save(c, body, identifier)
    if root == 'jobs':
        if method == 'GET':
            snapshot = jobs_snapshot(c)
            return Deferred(lambda: jobs_response(snapshot), track=False)
        if action == 'resume' and method == 'POST':
            need(body.get('confirm_retry') is True, '请明确确认重试；上游未确认的请求可能再次计费')
            return Deferred(lambda: {'job_id': control.retry(int(identifier))})
        if action == 'cancel' and method == 'POST':
            return Deferred(lambda: (control.cancel(int(identifier)) or {'ok': True}))
    if root == 'workspace' and method == 'GET':
        if parts == ['workspace', 'inventory']:
            from . import workspace_inventory
            saved = workspace_inventory.snapshot(c, reader['participant_id'] if reader else None)
            return Deferred(lambda: workspace_inventory.response(saved), track=False)
        need(parts == ['workspace'], '没有这个管理接口', 404)
        return {'configured': llm.enabled(), 'models': c.execute('SELECT COUNT(*) FROM model_profiles WHERE enabled=1').fetchone()[0],
                'premises': c.execute('SELECT COUNT(*) FROM premises WHERE active=1').fetchone()[0],
                'texts': c.execute('SELECT COUNT(*) FROM texts WHERE active=1 AND archived=0').fetchone()[0],
                'jobs': llm.job_rows(c, limit=8), 'schedules': schedules.listing(c),
                'experiments': db.rows(c.execute('SELECT id,name,status,experiment_type FROM batches ORDER BY id DESC LIMIT 8'))}
    need(False, '没有这个管理接口', 404)
