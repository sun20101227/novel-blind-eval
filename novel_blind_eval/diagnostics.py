"""Payload-free diagnostics shared by job history, recovery and runtime logs."""
import json
import re

from . import credentials, db

# Messages are application-owned. Never echo provider bodies or exception text.
CATALOG = {
    'ok': ('检查通过', '可继续处理。'),
    'profile_removed': ('模型绑定已移除或不存在', '选择当前有效模型，创建保留旧结果的新方案；不要重新启用已删除绑定。'),
    'profile_disabled': ('模型绑定已停用', '检查模型服务配置，或明确选择新模型创建方案。'),
    'group_removed': ('模型服务分组已删除或不存在', '选择有效分组中的模型创建新方案。'),
    'group_disabled': ('模型服务分组已停用', '在模型服务中检查分组启用状态。'),
    'secret_missing': ('模型服务尚未设置密钥', '在该模型分组设置 API Key，再刷新目录并测试连接。'),
    'catalog_stale': ('模型目录尚未确认当前配置', '在模型服务刷新该分组目录，再测试连接。'),
    'model_removed': ('模型已不在当前目录中', '刷新目录并选择有效模型创建新方案。'),
    'configuration_changed': ('配置与历史结果不一致', '创建新的评测方案；保留原方案的文章和检查点。'),
    'auth': ('模型服务拒绝认证', '核对该模型分组的 API Key、服务地址及密钥有效性；修正后重新测试。'),
    'permission': ('模型服务拒绝访问', '检查密钥对该模型的调用权限、额度和服务商限制。'),
    'rate_limit': ('模型服务限流', '稍后测试连接，或降低生成并发。'),
    'upstream': ('模型上游服务暂不可用', '等待服务商恢复后重新测试；也可明确选择其他模型创建新方案。'),
    'uncertain': ('上游结果未确认', '检查服务商记录；只有明确接受可能再次计费后才重试。'),
    'stream': ('模型服务返回流式错误', '完整结果及计费未确认；已保存章节保留，请核对服务商记录并明确接受可能再次计费后重试。'),
    'truncated': ('输出达到上限', '检查输出长度和模型参数；参数改变时创建新方案。'),
    'blocked': ('模型拦截了输出', '检查模型内容限制和生成设置。'),
    'empty': ('模型未返回正文', '测试模型连接并检查协议与输出参数。'),
    'failed': ('请求失败', '查看错误编号和阶段，检查服务状态后再处理。'),
    'cancelled': ('任务已取消', '保留取消状态；如需继续，请在任务页明确恢复。'),
    'running': ('同一方案仍有任务执行', '等待当前任务结束；不会重复排队。'),
    'finished': ('任务已完成', '已有结果已保留，无需恢复。'),
    'duplicate': ('重复或已被后续任务接续', '查看较新的任务；同一方案每批只处理一个请求。'),
    'manual': ('此任务需要手动处理', '导入、追加生成及定时任务请使用原任务入口，检查窗口与调用额度。'),
    'storage': ('云盘连接或确认失败', '等待后台请求结束后重连；如仍失败，请在系统设置检查 Drive 授权。'),
    'draining': ('服务正在更新或维护', '等待服务启动检查通过后再恢复。'),
    'dispatch_unknown': ('上次恢复启动结果待核对', '查看后续任务与服务商记录；不会自动重复发起。'),
    'binding_required': ('旧任务缺少可验证的模型绑定', '在模型服务选择有效模型，并创建新的评测方案。'),
    'budget': ('任务预算已用尽', '调整 token 或运行窗口预算后，从已保存步骤恢复；已完成步骤不会重复调用。'),
    'paused': ('后台任务已暂停', '管理员恢复运行后，可从已保存步骤继续；当前未启动的模型请求不会计费。'),
}


def identifier(value, length=120):
    value = str(value or '')
    return value if len(value) <= length and re.fullmatch(r'[a-zA-Z0-9_.:/-]*', value) else ''


def status_code(value):
    return value if type(value) is int and 100 <= value <= 599 else None


def category(error=None, *, code=None, uncertain=False):
    code = status_code(code if code is not None else getattr(error, 'code', None))
    if uncertain or getattr(error, 'uncertain', False):
        return 'uncertain'
    if code == 401:
        return 'auth'
    if code == 403:
        return 'permission'
    if code == 429:
        return 'rate_limit'
    if code and code >= 500:
        return 'upstream'
    message = str(error or '')
    for token, name in (('预算', 'budget'), ('token 预算', 'budget'), ('管理员已暂停', 'paused'),
                        ('服务重启', 'paused'), ('已保存步骤', 'paused'),
                        ('取消', 'cancelled'), ('更新程序', 'draining'),
                        ('流式', 'stream'), ('上限', 'truncated'), ('拦截', 'blocked'), ('未返回正文', 'empty')):
        if token in message:
            return name
    return 'failed'


def detail(kind, **fields):
    kind = kind if kind in CATALOG else 'failed'
    title, action = CATALOG[kind]
    result = dict(category=kind, summary=title, action=action)
    for key in ('job_id', 'variant_id', 'elapsed_ms'):
        if type(fields.get(key)) is int and fields[key] >= 0:
            result[key] = fields[key]
    for key in ('model', 'profile_id', 'error_id', 'stage'):
        if fields.get(key):
            result[key] = identifier(fields[key])
    result['http_status'] = status_code(fields.get('http_status'))
    stamp = fields.get('timestamp')
    if isinstance(stamp, str) and re.fullmatch(r'[0-9T:.+Z-]{10,40}', stamp):
        result['timestamp'] = stamp
    return result


def binding(c, snap):
    if not snap or not snap.get('profile_id'):
        return detail('binding_required')
    fields = dict(profile_id=snap['profile_id'], model=snap.get('model'))
    p = c.execute('SELECT enabled,deleted_at FROM model_profiles WHERE id=?', (snap['profile_id'],)).fetchone()
    if not p or p['deleted_at']:
        return detail('profile_removed', **fields)
    if not p['enabled']:
        return detail('profile_disabled', **fields)
    g = c.execute('SELECT * FROM model_groups WHERE id=?', (snap.get('group_id'),)).fetchone()
    if not g or g['deleted_at']:
        return detail('group_removed', **fields)
    if not g['enabled']:
        return detail('group_disabled', **fields)
    if g['endpoint_revision'] != snap.get('endpoint_revision', 1) or g['base_url'] != snap.get('base_url'):
        return detail('configuration_changed', **fields)
    if not credentials.model_secret(g['secret_ref']):
        return detail('secret_missing', **fields)
    if g['revision'] != g['catalog_revision']:
        return detail('catalog_stale', **fields)
    if snap.get('model') not in json.loads(g['catalog']):
        return detail('model_removed', **fields)
    return detail('ok', **fields)


def failure(call, **fields):
    meta = json.loads(call.get('metadata') or '{}')
    code = status_code(meta.get('code', meta.get('http_status')))
    uncertain = call.get('status') in ('sending', 'uncertain')
    kind = category(code=code, uncertain=uncertain)
    if kind == 'failed' and meta.get('category') in CATALOG:
        kind = meta['category']
    return detail(kind, **fields, http_status=code, error_id=meta.get('error_id'),
                  stage=call.get('stage'), timestamp=call.get('created_at'), elapsed_ms=meta.get('elapsed_ms'))
