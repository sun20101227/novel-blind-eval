"""Prompt-only research DSL. Data is never interpreted as executable code."""
from . import blind_protocol

FIELDS = {'name', 'description', 'system_prompt', 'final_prefix', 'pre_steps', 'post_steps', 'workflow'}


def validate(value):
    if not isinstance(value, dict) or set(value) - FIELDS:
        raise ValueError('策略只接受 single-prompt-v1 的提示词字段')
    if value.get('workflow', 'classic') != 'classic' or value.get('pre_steps', []) != [] or value.get('post_steps', []) != []:
        raise ValueError('本轮真人对照只比较单步提示词，不能混入多步或其他执行策略')
    out = dict(workflow='classic', pre_steps=[], post_steps=[])
    for key, limit in [('name', 80), ('description', 300), ('system_prompt', 2500), ('final_prefix', 1000)]:
        text = value.get(key, '')
        if not isinstance(text, str) or len(text) > limit:
            raise ValueError(key + ' 格式或长度不正确')
        out[key] = text.strip()
    if not out['system_prompt']:
        raise ValueError('策略缺少 system_prompt')
    out['name'] = out['name'] or '真人复评候选'
    return out


def descriptor(variant, identity, revision):
    from . import models
    value = validate(models.strategy_body(variant))
    # The source/task is supplied separately and identically to both arms.
    prompt = value['system_prompt'] + ('\n\n' + value['final_prefix'] if value['final_prefix'] else '')
    item = dict(id=str(identity), revision=str(revision), prompt=prompt)
    return {**item, 'fingerprint': blind_protocol.digest(item)}
