"""Optional, versioned plan → scenes → review → one revision workflow.

Only public task context enters model prompts. Successful stages are checkpointed
in the business database; in Drive mode this is the in-memory/cloud database.
"""
import json
import re

from . import config, db, textutil

VERSION = 'reviewed-v1'


class Rejected(ValueError):
    """A finished manuscript did not pass the finite review cycle."""


def _json(text):
    return json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip()))


def generate(v, p):
    from . import llm
    run_id, job_id = v.get('_run_id'), v.get('_job_id')
    opts = dict(ep=v.get('_endpoint') or llm.endpoint(v), temperature=v.get('temperature'),
                stream=v.get('_stream', config.LLM_STREAM))
    ph = dict(premise=llm.premise_block(p), book_bible=p.get('bible') or '',
              banned_words='、'.join(v.get('_banned', [])))
    system = llm._fill(v.get('system_prompt') or '', **ph)
    task = llm._fill(v.get('final_prefix') or '', **ph) + llm.task_text(p)
    n = llm.target_chars(p)
    mt = min(16000, max(2000, int(n * 2) + 1000))

    def prose(raw):
        cleaned = textutil.clean(raw)
        if not cleaned.strip():
            raise ValueError('写作阶段没有返回有效正文')
        return cleaned

    def step(stage, prompt, validate=lambda s: s, temperature=None):
        if run_id:
            with db.write(), db.connect() as c:
                row = c.execute('SELECT output FROM generation_steps WHERE run_id=? AND stage=?', (run_id, stage)).fetchone()
            if row:
                return validate(row['output'])
        messages = ([dict(role='system', content=system)] if system else []) + [dict(role='user', content=prompt)]
        options = dict(opts)
        if temperature is not None:
            options['temperature'] = temperature
        raw = llm.chat(messages, max_tokens=mt, **options)
        result = validate(raw)  # Never persist an invalid stage as complete.
        if run_id:
            with db.write(), db.connect() as c:
                c.execute('INSERT INTO generation_steps(run_id,stage,output,calls,tokens,created_at) VALUES(?,?,?,?,?,?)',
                          (run_id, stage, raw, llm._usage.calls, llm._usage.tokens, db.now()))
                c.execute('UPDATE jobs SET calls=calls+?,tokens=tokens+?,message=?,updated_at=? WHERE id=?',
                          (llm._usage.calls, llm._usage.tokens, '已保存阶段：' + stage, db.now(), job_id))
            llm._usage.calls = llm._usage.tokens = 0
        return result

    def outline(raw):
        data = _json(raw)
        scenes = data.get('scenes') if isinstance(data, dict) else None
        if not isinstance(scenes, list) or not 2 <= len(scenes) <= 4 or any(not isinstance(s, str) or not s.strip() or len(s) > 2000 for s in scenes):
            raise ValueError('场景规划格式无效')
        return scenes

    def review(raw):
        data = _json(raw)
        if not isinstance(data, dict) or type(data.get('passed')) is not bool or not isinstance(data.get('issues'), list):
            raise ValueError('审稿格式无效')
        if any(not isinstance(s, str) or len(s) > 2000 for s in data['issues']) or len(data['issues']) > 12:
            raise ValueError('审稿问题格式无效')
        if data['passed'] and data['issues'] or not data['passed'] and not data['issues']:
            raise ValueError('审稿结论与问题不一致')
        return data

    notes = []
    for i, prompt in enumerate(v.get('pre_steps') or []):
        notes.append(step(f'prepare-{i+1}', llm._fill(prompt, **ph) + '\n\n' + '\n'.join(notes)))
    brief = task + ('\n\n【写作准备】\n' + '\n'.join(notes) if notes else '')
    scenes = step('outline', brief + '\n\n现在只规划，不写正文。拆成 2–4 个连续场景，每个写清行动、冲突与结果；不得超出给定剧情。只返回 JSON：{"scenes":["场景说明", "场景说明"]}。', outline, .3)
    parts = []
    for i, scene in enumerate(scenes):
        remaining = max(100, n - textutil.nchars('\n\n'.join(parts)))
        budget = max(100, round(remaining / (len(scenes) - i)))
        prompt = (brief + '\n\n【完整场景规划】\n' + '\n'.join(scenes) + '\n\n【本章已写正文】\n' + '\n\n'.join(parts) +
                  f'\n\n现在只续写第 {i+1}/{len(scenes)} 个场景：{scene}。约 {budget} 字；全章剩余约 {remaining} 字。不要重复已写内容，不要提前写后续场景。只输出本场景正文。')
        parts.append(step(f'scene-{i+1}', prompt, prose))
    draft = '\n\n'.join(parts)
    for i, prompt in enumerate(v.get('post_steps') or []):
        draft = step(f'polish-{i+1}', llm._fill(prompt, draft=draft, **ph), prose, .5)
    instruction = ('\n\n独立审稿：只根据给定情境、设定卡、剧情和正文，检查人物/时间/因果矛盾、缺失剧情、场景重复及未完成结尾。'
                   '不凭空增加设定，不用自己的文风偏好否决文章。只返回 JSON：{"passed":true,"issues":[]}；有明确问题时 passed=false 并列出具体问题。')
    checked = step('review', task + '\n\n【正文】\n' + draft + instruction, review, .2)
    if not checked['passed'] or textutil.nchars(draft) < n * llm.SHORT_RATIO:
        draft = step('revision', brief + '\n\n【原稿】\n' + draft + '\n\n【审稿问题】\n' + '\n'.join(checked['issues']) +
                     f'\n仅做一次完整修订，解决这些问题并保证约 {n} 字，不加入规划外剧情。只输出修订后的完整正文。', prose, .5)
    final = step('final-check', task + '\n\n【正文】\n' + draft + instruction, review, .2)
    if not final['passed'] or textutil.nchars(draft) < max(n * llm.SHORT_RATIO, config.EXCERPT_CHARS):
        raise Rejected('有限修订后仍有剧情问题或篇幅不足，结果未进入阅读池')
    return textutil.excerpt(draft, config.EXCERPT_CHARS), draft, False
