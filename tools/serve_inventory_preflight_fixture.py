"""Loopback-only synthetic UI fixture, not a backend acceptance test.

Open /__fixture to select normal/error/readonly/legacy/public scenarios.
No database, model, credentials, external HTTP or task scheduler is used.
"""
import copy
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
MODE = 'normal'
CAPS = dict(version=1, preflight=True, quotas=True, fragments=True, max_quota_rows=16,
            unknown_genre='__unknown__', quota_model='plan_snapshot', genres=['悬疑', '都市', '__unknown__'], can_edit=True)
PLANS = [dict(scope='server_public', target_mode='global_shared', capabilities_version=1, plan_mode='multiple',
    capacity=dict(plan_max=12, all_human_ai_max=24), accounts=[], usage=dict(calls=3, reserved_tokens=8000),
    inventory=[], tasks=[], conflicts=[], service_state='budget_wait', stop_reason='今日预算暂不足；合法配置仍可保存',
    public_inventory=dict(scope='server_public', generated=4, available=None, generating=2, failed=1, pending_validation=4, uncertain=1, budget_wait=0, healthy_reserved=6),
    plan=dict(id=pid, name=name, revision=1, enabled=False, archived=False, owners=['legacy'], target_inventory=20,
        max_pending=3, interval_seconds=30, daily_calls=40, daily_tokens=200000, profile_id='fixture', extraction_profile_id='fixture',
        model_snapshot=dict(model='合成模型'), extraction_snapshot=dict(model='合成模型'), schedule=None,
        quotas=[dict(genre='悬疑', target=5), dict(genre='非常长的自定义题材名称用于验证换行与移动端显示', target=4)]))
    for pid, name in [('default', '公共库存计划'), ('second', '同模型的第二个公共计划：长名称不会挤压布局')]]


def report(draft, pid):
    base = next((p['plan'] for p in PLANS if p['plan']['id'] == pid), {})
    value = dict(base, **draft)
    quotas = value.get('quotas', [])
    valid = sum(q['target'] for q in quotas) <= value.get('target_inventory', 20)
    groups = [dict(group_key='opaque-group-' + str(i), model_key='opaque-model', model='合成模型', plan_ids=[pid] if pid else [],
                   genre=q['genre'], target=q['target'], prepared=1, reserved=0, deficit=max(0, q['target']-1)) for i, q in enumerate(quotas)]
    return dict(version=1, can_save=valid, can_run=False, plan_revision=base.get('revision'), draft_fingerprint='0'*64,
        summary=dict(target=value.get('target_inventory', 20), prepared=4, reserved=2, deficit=14, quota_mode=bool(quotas)), groups=groups,
        sources=dict(available=None, known_candidates=7, legacy_book_lock=2, eligibility='unknown', reason='remote_not_scanned'),
        calls=dict(min=28, max=56, basis='new_items_only', conditional=True), cost=None,
        next_run=dict(epoch=1792166400, utc_offset=480, window_start=None, window_end=None),
        issues=[dict(severity='warning' if valid else 'error', code='budget_wait' if valid else 'quota_sum',
                     message='今日预算暂不足，草稿仍可保存；来源资格待发送前核验。' if valid else '本计划配额合计不能超过全站目标。',
                     field=None if valid else 'quotas', group_key=None)])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data, status=200, content_type='application/json; charset=utf-8'):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global MODE
        url = urlsplit(self.path)
        p = url.path
        if p == '/__fixture':
            MODE = parse_qs(url.query).get('mode', [MODE])[0]
            return self.send(('<h1>仅本机合成预检测试：' + MODE + '</h1>' + ''.join('<p><a href="/__fixture?mode='+s+'">'+s+'</a></p>' for s in ('normal','error','readonly','legacy','public')) + '<a href="/human-ai-inventory">打开库存配置</a>').encode(), content_type='text/html; charset=utf-8')
        if p.startswith('/static/') or p in ('/human-ai-inventory', '/long-context'):
            path = (ROOT / (p.lstrip('/') if p.startswith('/static/') else 'static' + p + '.html')).resolve()
            if ROOT not in path.parents or not path.is_file():
                return self.send({}, 404)
            return self.send(path.read_bytes(), content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
        if p == '/api/auth/me':
            return self.send(dict(user=dict(username='本机测试管理员', role='admin'), csrf='fixture', can_manage_accounts=True))
        if p == '/api/config':
            return self.send(dict(site_name='本机合成预检', storage_backend='drive', preview=True, llm=False))
        if p.endswith('/capabilities'):
            return self.send(dict(error='not found'), 404) if MODE in ('legacy', 'public') else self.send(dict(CAPS, can_edit=MODE!='readonly'))
        if p == '/api/admin/model-groups':
            return self.send(dict(profiles=[dict(id='fixture', name='合成模型（不会调用）', available=True)]))
        if p == '/api/admin/human-ai/plans':
            rows = copy.deepcopy(PLANS)
            for row in rows:
                row['quota_summary'] = report({}, row['plan']['id'])
                if MODE in ('legacy', 'public'):
                    row.pop('capabilities_version'); row['plan'].pop('quotas')
                if MODE == 'legacy':
                    row['scope'] = 'human_ai_inventory_only'; row['plan'].pop('target_inventory')
            return self.send(dict(plans=rows, default_plan_id='default', can_edit=MODE!='readonly'))
        return self.send({})

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        if MODE == 'readonly':
            return self.send(dict(error='没有配置权限'), 403)
        if self.path.endswith('/preflight'):
            return self.send(dict(error='模拟预检网络失败'), 503) if MODE == 'error' else self.send(report(value['draft'], value['plan_id']))
        return self.send(dict(error='合成站点只演示既有计划保存'), 409)

    def do_PUT(self):
        value = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        row = next(p for p in PLANS if p['plan']['id'] == self.path.rsplit('/', 1)[-1])
        if MODE == 'readonly':
            return self.send(dict(error='没有配置权限'), 403)
        if value['revision'] != row['plan']['revision']:
            return self.send(dict(error='修订冲突'), 409)
        row['plan'].update(value); row['plan']['revision'] += 1
        return self.send(dict(row, can_edit=True))


if __name__ == '__main__':
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    print('http://127.0.0.1:' + str(http.server_port), flush=True)
    http.serve_forever()
