"""Authenticated model and generation APIs; network work runs outside DB locks."""
import json
import time

from . import db, llm, models, schedules, generation_control as control

RESOURCES = {'model-groups', 'model-profiles', 'model-routing', 'strategies', 'jobs', 'generation-schedules', 'workspace'}


def handle(c, method, parts, body):
    from .server import Deferred, ApiError
    def checked(fn):
        try:
            return fn()
        except ValueError as exc:
            # This service raises sanitised validation/model errors, never provider bodies.
            raise ApiError(400, str(exc)) from None
    result = checked(lambda: _handle(c, method, parts, body))
    if isinstance(result, Deferred):
        return Deferred(lambda: checked(result.run))
    return result


def _handle(c, method, parts, body):
    from .server import Deferred, need, variant_fields, insert_variant
    root = parts[0]
    identifier = parts[1] if len(parts) > 1 else None
    action = parts[2] if len(parts) > 2 else None
    if root in ('model-groups', 'model-profiles', 'model-routing'):
        models.migrate(c)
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
                c.execute('UPDATE model_profiles SET enabled=0 WHERE id=?', (identifier,))
                return {'ok': True}
            return models.bind(c, body, identifier)
    if root == 'strategies':
        if method == 'GET':
            return {'strategies': db.rows(c.execute("SELECT * FROM variants WHERE kind='prompt' ORDER BY id DESC"))}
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
            rows = llm.job_rows(c, limit=100)
            for row in rows:
                variant = c.execute('SELECT name,model_snapshot FROM variants WHERE id=?', (row['variant_id'],)).fetchone()
                binding = json.loads(variant['model_snapshot'] or '{}') if variant else {}
                row['scheme_name'] = variant['name'] if variant else '小说导入'
                row['model'] = binding.get('model', '')
                calls = [dict(r) for r in c.execute('SELECT status,metadata FROM model_calls WHERE job_id=?', (row['id'],))]
                row['usage_unknown'] = any(r['status']=='succeeded' and 'total_tokens' not in json.loads(r['metadata']).get('usage', {}) for r in calls)
                failures = {}
                for call in calls:
                    category = json.loads(call['metadata']).get('category')
                    if category:
                        failures[category] = failures.get(category, 0)+1
                row['failures'] = failures
                row['live'] = control.live(row['id'])
                row['steps'] = db.rows(c.execute('SELECT s.stage,s.created_at,r.premise_id,r.status,r.error FROM generation_steps s JOIN generation_runs r ON r.id=s.run_id WHERE r.last_job_id=? ORDER BY s.created_at', (row['id'],)))
                row['uncertain'] = bool(c.execute("SELECT 1 FROM model_calls WHERE job_id=? AND status IN ('sending','uncertain')", (row['id'],)).fetchone())
            return {'jobs': rows}
        if action == 'resume' and method == 'POST':
            need(body.get('confirm_retry') is True, '请明确确认重试；上游未确认的请求可能再次计费')
            return Deferred(lambda: {'job_id': control.retry(int(identifier))})
        if action == 'cancel' and method == 'POST':
            return Deferred(lambda: (control.cancel(int(identifier)) or {'ok': True}))
    if root == 'workspace' and method == 'GET':
        return {'configured': llm.enabled(), 'models': c.execute('SELECT COUNT(*) FROM model_profiles WHERE enabled=1').fetchone()[0],
                'premises': c.execute('SELECT COUNT(*) FROM premises WHERE active=1').fetchone()[0],
                'texts': c.execute('SELECT COUNT(*) FROM texts WHERE active=1 AND archived=0').fetchone()[0],
                'jobs': llm.job_rows(c, limit=8), 'schedules': schedules.listing(c),
                'experiments': db.rows(c.execute('SELECT id,name,status,experiment_type FROM batches ORDER BY id DESC LIMIT 8'))}
    need(False, '没有这个管理接口', 404)
