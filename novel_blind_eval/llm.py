"""调用大模型生成文章。兼容 OpenAI 格式的接口（各家中转服务基本都支持）。

每一篇都是一次全新的对话：只包含这种写法的设定、前置步骤和情境，彼此看不到，不会互相影响。

一种写法 = 身份（system_prompt）+ 前置步骤（pre_steps）+ 写正文前的话（final_prefix）
          + 写完后的修改步骤（post_steps，可选，比如去 AI 味润色）。
提示词里可用的占位符：{premise} 情境、{banned_words} 禁用词表；修改步骤里另有 {draft} 初稿。
"""
import hashlib
import json
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config, db, textutil

TASK = ("情境：{premise}\n\n请根据这个情境，写这个故事的第一章，约{n}字。"
        "只输出小说正文：不要标题，不要章节号，不要在正文前后加任何说明。")
# 续写情境：给前文和这一章要发生的事，接着写下一章
TASK_CONT = ("{premise}\n\n请接着上面的前文，写下一章，约{n}字。"
             "只输出小说正文：不要标题，不要章节号，不要在正文前后加任何说明。")


class Blocked(Exception):
    """模型回了空内容，多半是被内容审核拦下了。"""


class LLMError(Exception):
    pass


def enabled():
    return bool(config.LLM_BASE_URL and config.LLM_API_KEY and config.LLM_MODEL)


def chat(messages, temperature=None, max_tokens=8000, model=None):
    """model：写法指定的模型（多模型路由由 models.py 接管前先忽略，用默认模型）。"""
    body = json.dumps({"model": config.LLM_MODEL, "messages": messages,
                       "temperature": config.LLM_TEMPERATURE if temperature is None else temperature,
                       "max_tokens": max_tokens}).encode()
    req = urllib.request.Request(config.LLM_BASE_URL.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {config.LLM_API_KEY}"})
    empty = 0
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(req, timeout=config.LLM_TIMEOUT) as r:
                data = json.loads(r.read())
            ch = (data.get("choices") or [{}])[0]
            text = re.sub(r"<think>.*?</think>", "", (ch.get("message") or {}).get("content") or "", flags=re.S).strip()
            if text:
                return text
            empty += 1
            if empty >= 2:
                raise Blocked(str(ch.get("finish_reason") or "empty"))
        except Blocked:
            raise
        except Exception as e:  # noqa: BLE001  网络错误、限流等：等一会儿重试
            code = getattr(e, "code", None)
            if code in (401, 403):
                raise LLMError("API key 无效或没有权限") from e
            if attempt == 4:
                raise LLMError(str(e)) from e
        time.sleep(4 * attempt)
    raise Blocked("empty")


def premise_block(p):
    """情境在提示词里的样子。续写情境 = 前文 + 这一章要发生的事。"""
    if p.get("context"):
        out = f"这是一部正在连载的小说。\n\n【前文（节选）】\n{p['context']}"
        if p.get("beats"):
            out += f"\n\n【下一章要发生的事（按顺序自然写出来，不要逐条复述）】\n{p['beats']}"
        return out
    return p["text"]


def _fill(tpl, **kw):
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


def target_chars(p):
    """这个情境要 AI 写多少字：续写情境和真人这一章一样长（导入时已按 CONT_MAX_CHARS 截过），普通情境用 CHAPTER_CHARS。
    续写时要点是从真人整章提炼的，字数不对等的话，AI 要把同样多的剧情塞进更短的篇幅，开头那段读起来就会偏赶。"""
    if p.get("context") and p.get("target_chars"):
        return int(p["target_chars"])
    return config.CHAPTER_CHARS


def task_message(p):
    """统一的写作任务（不含写法自己的提示词）。所有写法共用，保证比较公平。"""
    return _fill(TASK_CONT if p.get("context") else TASK, premise=premise_block(p), n=target_chars(p))


def spec(p):
    """出题指纹：情境、前文、要点、设定卡、目标字数、任务措辞，任何一项变了指纹就变，旧文章算过期。"""
    return hashlib.sha1(task_message(p).encode("utf-8")).hexdigest()[:12]


SHORT_RATIO = 0.7     # 写不到目标字数的 70% 算写短了


def generate(variant, premise):
    """premise 是情境的一行（dict）。返回 (读者看到的片段, 完整正文, 是否写短了)。"""
    banned = "、".join(textutil.load_banned(config.BANNED_WORDS_FILE))
    block = premise_block(premise)
    n = target_chars(premise)
    mt = min(8000, int(n * 1.5) + 500)
    opts = dict(temperature=variant.get("temperature"), model=variant.get("model") or None)
    msgs = []
    if variant.get("system_prompt"):
        msgs.append({"role": "system", "content": _fill(variant["system_prompt"], banned_words=banned)})
    for step in variant.get("pre_steps") or []:
        msgs.append({"role": "user", "content": _fill(step, premise=block, banned_words=banned)})
        msgs.append({"role": "assistant", "content": chat(msgs, **opts)})
    msgs.append({"role": "user", "content": _fill(variant.get("final_prefix") or "", banned_words=banned) + task_message(premise)})
    best = ""
    for attempt in range(3):
        full = textutil.clean(chat(msgs, max_tokens=mt, **opts))
        if textutil.nchars(full) > textutil.nchars(best):
            best = full
        if textutil.nchars(best) >= config.EXCERPT_CHARS * 1.05 and (
                textutil.nchars(best) >= n * SHORT_RATIO or attempt >= 1):   # 字数不够只多重写一次
            break
    full = best
    # 写完后的修改步骤：每一步都是独立的新对话，只看得到情境和上一步的稿子
    for step in variant.get("post_steps") or []:
        revised = textutil.clean(chat([{"role": "user", "content": _fill(
            step, premise=block, draft=full, banned_words=banned)}], temperature=0.5, max_tokens=mt, model=opts["model"]))
        if textutil.nchars(revised) >= textutil.nchars(full) * 0.6:   # 改得太短多半是出错了，保留原稿
            full = revised
    return textutil.excerpt(full, config.EXCERPT_CHARS), full, textutil.nchars(full) < n * SHORT_RATIO


def health(c):
    """AI 文章的生成质量概况：每种写法有几篇过期、几篇写短、平均写到目标字数的几成；每个情境有几篇过期。"""
    prem = {r["id"]: dict(r) for r in c.execute("SELECT * FROM premises")}
    specs = {pid: spec(p) for pid, p in prem.items()}
    by_v, by_p = {}, {}
    for r in c.execute("SELECT t.variant_id, t.premise_id, t.spec, t.chars, t.short FROM texts t "
                       "JOIN variants v ON v.id=t.variant_id WHERE v.kind='prompt' AND t.archived=0"):
        p = prem.get(r["premise_id"])
        if not p:
            continue
        h = by_v.setdefault(r["variant_id"], {"n_stale": 0, "n_short": 0, "ratios": []})
        if r["spec"] != specs[p["id"]]:
            h["n_stale"] += 1
            by_p[p["id"]] = by_p.get(p["id"], 0) + 1
        h["n_short"] += r["short"]
        if p["context"] and p["target_chars"]:
            h["ratios"].append(r["chars"] / p["target_chars"])
    for h in by_v.values():
        rs = h.pop("ratios")
        h["len_ratio"] = round(sum(rs) / len(rs), 2) if rs else None
    return dict(variants=by_v, premises=by_p, specs=specs)


def start_job(variant_id, premise_ids, samples=1):
    """后台生成：这种写法 × 每个情境 × samples 篇。"""
    with db.write(), db.connect() as c:
        v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (variant_id,)).fetchone())
        prem = db.rows(c.execute(f"SELECT * FROM premises WHERE id IN ({','.join('?' * len(premise_ids))})", premise_ids).fetchall()) if premise_ids else []
        jobs = [(p, k) for p in prem for k in range(samples)]
        cur = c.execute("INSERT INTO jobs(variant_id,status,total,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (variant_id, "running", len(jobs), db.now(), db.now()))
        job_id = cur.lastrowid

    def one(item):
        p, _ = item
        try:
            ex, full, short = generate(v, p)
            with db.write(), db.connect() as c:
                c.execute("INSERT INTO texts(premise_id,variant_id,content,full_content,model,chars,short,spec,created_at) "
                          "VALUES(?,?,?,?,?,?,?,?,?)",
                          (p["id"], variant_id, ex, full, config.LLM_MODEL, textutil.nchars(full), int(short), spec(p), db.now()))
                c.execute("UPDATE jobs SET done=done+1, updated_at=? WHERE id=?", (db.now(), job_id))
        except Exception as e:  # noqa: BLE001
            with db.write(), db.connect() as c:
                msg = "被内容审核拦下" if isinstance(e, Blocked) else str(e)[:200]
                c.execute("UPDATE jobs SET failed=failed+1, message=?, updated_at=? WHERE id=?", (msg, db.now(), job_id))

    def run():
        try:
            with ThreadPoolExecutor(max_workers=max(1, config.LLM_CONCURRENCY)) as ex:
                list(ex.map(one, jobs))
            with db.write(), db.connect() as c:
                c.execute("UPDATE jobs SET status='finished', updated_at=? WHERE id=?", (db.now(), job_id))
        finally:
            if config.STORAGE_BACKEND == "drive":
                from .cloud import store
                store.end_task()

    if config.STORAGE_BACKEND == "drive":
        from .cloud import store
        store.begin_task()
    threading.Thread(target=run, daemon=True).start()
    return job_id


def extract_premise(text):
    prompt = ("下面是一段小说。请用两三句话概括这段的情境：主要人物是谁、处在什么处境、这段里发生了什么。"
              "开头先注明题材和第几人称（第一人称要写出“我”是谁）。只写情境，不评价文风，不引用原文的句子，"
              "不超过120字。只输出概括本身。\n\n" + text)
    return chat([{"role": "user", "content": prompt}], temperature=0.3).replace("\n", "")


def extract_beats(chapter):
    """续写情境用：把真人原文这一章概括成 3-5 条剧情要点，只写发生了什么，不涉及文风。"""
    prompt = ("下面是一部小说的某一章。请用 3-5 条简短要点概括本章发生了什么（谁、做了什么、结果），"
              "按发生顺序写，只写剧情事实，不写文风、不写评价、不引用原文句子，每条不超过 30 字。"
              "只输出要点列表，每行以“- ”开头。\n\n【章节】\n" + chapter[:8000])
    return chat([{"role": "user", "content": prompt}], temperature=0.2).strip()


DRAFT = """你是提示词工程师。下面是一种“让 AI 写小说”的写法（提示词），以及真人读者盲读它写出的文章后给的反馈。
请根据反馈修改这种写法，让它写出的文章更难被认出是 AI、读者更想读下去。

【当前写法】
身份 / 系统提示词：
{system_prompt}

写正文前的话：
{final_prefix}

【读者反馈】
像人分（-2 肯定是AI … +2 肯定是人）：{score}
擂台对战战绩（和其他写法、真人作者两两比较）：{arena}
读者最常划出来、觉得像 AI 的句子（括号里是划的人数和标签）：
{ai_quotes}
读者觉得像人写的句子：
{human_quotes}
读者给整篇贴的问题标签（次数）：{bad_tags}
读者备注：
{comments}

修改要求：
- 针对反复出现的问题做具体修改；不要堆砌“文笔优美”“生动形象”这类空话。
- 不要写死任何具体情节，所有情境都要用这同一种写法。
- 可以使用占位符 {{banned_words}}（会被替换成禁用词表）。
- 总长度不超过当前写法的 1.5 倍（当前写法很短时可以写到 300 字左右）。

只输出 JSON，不要任何别的内容：
{{"name": "新写法的名字（20 字以内）", "description": "一句话说明改了什么", "system_prompt": "...", "final_prefix": "..."}}"""


def draft_improvement(variant, feedback):
    """根据读者反馈让模型起草改进版写法。feedback 来自 stats.feedback()。返回 dict。"""
    def lines(items):
        return "\n".join(f"- {x['quote']}（{x['count']} 人{('，' + '、'.join(x['tags'])) if x['tags'] else ''}）"
                         for x in items) or "（暂无）"
    prompt = DRAFT.format(
        system_prompt=variant.get("system_prompt") or "（空）",
        final_prefix=variant.get("final_prefix") or "（空）",
        score="—" if feedback["score"] is None else f"{feedback['score']:+.2f}",
        arena=feedback.get("arena", "（暂无）"),
        ai_quotes=lines(feedback["ai"]), human_quotes=lines(feedback["human"]),
        bad_tags="、".join(f"{t}×{n}" for t, n in feedback["bad_tags"]) or "（暂无）",
        comments="\n".join(f"- {c}" for c in feedback["comments"]) or "（暂无）")
    reply = chat([{"role": "user", "content": prompt}], temperature=0.4)
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        raise LLMError("模型没有按格式回复，请重试")
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise LLMError("模型回复的格式不对，请重试") from e
    return {k: str(d.get(k) or "").strip() for k in ("name", "description", "system_prompt", "final_prefix")}
