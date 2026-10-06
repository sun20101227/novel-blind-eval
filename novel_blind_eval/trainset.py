"""导出训练数据。前期只做提示词优化，这一步可以先不跑；攒够数据、准备训练模型时再用。训练方法见 docs/TRAINING.md。

  python run.py export-train [训练用的书.txt ...] [--max-chapters 200] [--no-beats]

不写文件名时，用 <数据目录>/raw/ 下的所有 txt。导出到 <数据目录>/train/<时间>/：
  sft.jsonl      监督微调，三种来源（origin 字段）：
                   book    训练书的每一章：前文 + 本章剧情要点 → 真人原文（学真人的文笔）
                   distill 擂台上读者打分高的 AI 文章：不带写法的提示词，只给写作任务 → 这篇文章
                           （把优化出来的提示词“蒸馏”进模型，以后不加提示词也能这么写）
  dpo.jsonl      偏好训练（学读者的选择）：同一情境下读者综合分高的一篇做 chosen、低的做 rejected
  manifest.json  这次导出的设置和条数，用到了哪些书和情境（这些情境以后不能再拿来评测训练出的模型）

提问方式和擂台上完全一样（llm.task_message），不带任何写法的提示词。所以训练好的模型可以直接上擂台：
在管理页面新建一种什么都不加的写法、填上模型地址，和其他写法一起盲测。
训练书的一章也和导入续写情境时一样截取：超长的只取前面 CONT_MAX_CHARS 字，剧情要点、字数要求、标准答案都出自这同一段。
每条都带 group（来源组：训练书是书名，擂台文章是它情境出自的书）：train/train_sft.py 按组切验证集，同一本书不会一半训练一半验证。
"""
import hashlib
import json
import random
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, db, llm, novel, textutil, experiments


def _row(prompt, **kw):
    return dict(prompt=[{"role": "user", "content": prompt}], **kw)


def _say(text):
    return [{"role": "assistant", "content": text}]


def _round(n):
    return max(100, round(n, -2))


# 概括剧情要点的规则版本：改了 llm.extract_beats 的提示词就加一，缓存里按旧规则概括的要点自动作废
BEATS_RULE = 1


def chapter_body(chapter):
    """训练用的这一章：和导入续写情境时一样，超长的只取前面 CONT_MAX_CHARS 字。
    剧情要点从这一段概括、字数要求按这一段算、标准答案也是这一段，三者才对得上
    （要点从整章概括、答案却截短了，模型会学到“要求写的事可以不写”）。"""
    return textutil.cut(chapter, config.CONT_MAX_CHARS)


def _beats_key(body):
    return hashlib.sha1(f"{BEATS_RULE}\n{body}".encode("utf-8")).hexdigest()[:16]


def load_beats(book, chs, bodies, log):
    """bodies：{章号: 训练用的正文}。每章的剧情要点让模型从这段正文概括（和导入续写情境时一样）。
    缓存在 train/beats/<书名>.json，按正文内容和概括规则的指纹认：书改过、截取或概括的规则变了，都会重新概括。"""
    f = config.TRAIN_DIR / "beats" / f"{book}.json"
    cache = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    key = {i: _beats_key(b) for i, b in bodies.items()}
    ok = lambda i: (cache.get(str(i)) or {}).get("key") == key[i]   # noqa: E731
    todo = [i for i in bodies if not ok(i)]
    if todo:
        if not llm.enabled():
            raise SystemExit("概括每章的剧情要点需要大模型，请先在 .env 里配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，"
                             "或者加 --no-beats（只给前文，不给剧情要点）")
        log(f"  {book}：让模型概括 {len(todo)} 章的剧情要点（已缓存 {len(bodies) - len(todo)} 章）……")

        def one(i):
            try:
                return i, llm.extract_beats(bodies[i])
            except Exception:  # noqa: BLE001  个别章节失败就跳过
                return i, None
        f.parent.mkdir(parents=True, exist_ok=True)
        try:
            with ThreadPoolExecutor(max(1, config.LLM_CONCURRENCY)) as ex:
                for i, b in ex.map(one, todo):
                    if b:
                        cache[str(i)] = dict(title=chs[i][0], key=key[i], beats=b)
        finally:                                       # 中途按了 Ctrl+C，已经概括好的也存下来
            f.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    return {i: cache[str(i)]["beats"] for i in bodies if ok(i)}


def sft_from_books(files, eval_books, max_chapters, beats, log):
    """训练书的每一章（从第 3 章起，保证有前文）：前文 + 剧情要点 → 本章真人原文。"""
    rows, used = [], []
    for f in files:
        book = f.stem
        if experiments.book_key(book) in {experiments.book_key(x) for x in eval_books}:
            log(f"[跳过] {book}：这本书有章节导入成了擂台上的续写情境（评测书），不能再拿来训练")
            continue
        chs = novel.chapters(novel.decode(f.read_bytes()))
        idx = list(range(2, len(chs)))
        if max_chapters and len(idx) > max_chapters:
            idx = sorted(random.Random(0).sample(idx, max_chapters))
        bodies = {i: chapter_body(chs[i][1]) for i in idx}
        bt = load_beats(book, chs, bodies, log) if beats else {}
        with db.write(), db.connect() as c:
            c.execute("INSERT OR IGNORE INTO book_usage VALUES(?,?,?)", (experiments.book_key(book), "training", db.now()))
        n = 0
        for i in idx:
            if beats and i not in bt:
                continue
            body = bodies[i]
            premise = dict(context=novel.context_before(chs, i), beats=bt.get(i, ""), target_chars=textutil.nchars(body),
                           bible=novel.cached_bible(chs, i) if beats else "")
            rows.append(_row(llm.task_message(premise), completion=_say(body), origin="book", source=f"{book}#{i}", group=book))
            n += 1
        log(f"  {book}：{n} 章")
        used.append(book)
    return rows, used


def premise_group(p):
    """情境的来源组：导入的续写情境是它出自的书（同一本书的情境、前文和据此写出的文章算一组），其他情境各自一组。"""
    return p["source"].rsplit("#", 1)[0] if p.get("source") else f"情境#{p['id']}"


@db.analytical("training")
def text_scores(c, min_judges):
    """被读过至少 min_judges 次的文章，带上读者的平均分。读者综合分 = 像人分（-2…+2）+ 想读分（-1…+1）。"""
    return [dict(r, score=r["human"] + r["read"]) for r in c.execute(
        "SELECT t.id, t.premise_id, t.content, t.full_content, v.kind, v.name, "
        "AVG(j.human) AS human, AVG(j.read) AS read, COUNT(*) AS n "
        "FROM judgments j JOIN texts t ON t.id=j.text_id JOIN variants v ON v.id=t.variant_id "
        "WHERE t.premise_id IS NOT NULL AND t.archived=0 AND j.fast=0 GROUP BY t.id HAVING COUNT(*) >= ?", (min_judges,))]


def sft_distill(texts, premises, min_human):
    """读者觉得像人（平均像人分 ≥ min_human）的 AI 文章：只给写作任务 → 这篇文章的完整正文。"""
    rows = []
    for t in texts:
        if t["kind"] == "prompt" and t["human"] >= min_human and t["premise_id"] in premises:
            body = t["full_content"] or t["content"]
            rows.append(_row(llm.task_text(premises[t["premise_id"]], _round(textutil.nchars(body))), completion=_say(body),
                             origin="distill", source=f"文章#{t['id']}（{t['name']}，像人分 {t['human']:+.2f}）",
                             group=premise_group(premises[t["premise_id"]]), _premise=t["premise_id"]))
    return rows


def dpo_pairs(texts, premises, margin, per_premise=6):
    """同一情境下两两配对，读者综合分差 ≥ margin 的才要，每个情境最多 per_premise 对（分差大的优先）。
    读者只读了片段，所以 chosen / rejected 用的是读者读到的片段，任务里的字数也按片段长度写。"""
    by = defaultdict(list)
    for t in texts:
        if t["premise_id"] in premises:
            by[t["premise_id"]].append(t)
    rows = []
    for pid, ts in sorted(by.items()):
        pairs = [(a, b) for a in ts for b in ts if a["score"] - b["score"] >= margin]
        pairs.sort(key=lambda p: p[1]["score"] - p[0]["score"])
        for a, b in pairs[:per_premise]:
            kind = lambda t: "真人" if t["kind"] == "human" else t["name"]  # noqa: E731
            rows.append(_row(llm.task_text(premises[pid], config.EXCERPT_CHARS), chosen=_say(a["content"]),
                             rejected=_say(b["content"]), origin=f"{kind(a)} > {kind(b)}",
                             margin=round(a["score"] - b["score"], 2), premise_id=pid, group=premise_group(premises[pid])))
    return rows


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:          # 下划线开头的字段只在导出时内部用，不写进文件
            f.write(json.dumps({k: v for k, v in r.items() if not k.startswith("_")}, ensure_ascii=False) + "\n")


def run(paths=(), max_chapters=0, beats=True, min_judges=2, margin=0.5, min_human=0.5, log=print):
    if config.STORAGE_BACKEND != "local":
        raise ValueError("本地训练导出仅限显式本地模式；云盘数据请从系统设置导出")
    db.init()
    files = [Path(p) for p in paths] or sorted(config.RAW_DIR.glob("*.txt"))
    with db.connect() as c:
        # Reader-submitted human-vs-AI snippets are private, on-demand samples;
        # they are not evaluation books and must not affect the training split.
        eval_books = {r["source"].rsplit("#", 1)[0] for r in c.execute(
            "SELECT source FROM premises WHERE source != '' AND COALESCE(mode,'standard')='standard'")}
        eval_books |= experiments.heldout_books(c)
        premises = {r["id"]: dict(r) for r in c.execute(
            "SELECT * FROM premises WHERE COALESCE(mode,'standard')='standard'")}
        snap = db.snapshot(c)
    try:
        db.prepare_snapshot(snap, "training")
        texts = text_scores(snap, min_judges)
    finally:
        snap.close()
    log(f"训练书：{len(files)} 本（导入过擂台的评测书会跳过）")
    book_rows, books = sft_from_books(files, eval_books, max_chapters, beats, log)
    distill = sft_distill(texts, premises, min_human)
    dpo = dpo_pairs(texts, premises, margin)
    if not (book_rows or distill or dpo):
        raise SystemExit("没有可导出的数据：把用来训练的小说 txt 放进 raw/（不要和导入擂台的书重复），"
                         f"或者等擂台上的文章被读得多一些（每篇至少 {min_judges} 次）。")
    out = config.TRAIN_DIR / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out / "sft.jsonl", book_rows + distill)
    _write_jsonl(out / "dpo.jsonl", dpo)
    used_premises = sorted({r["_premise"] for r in distill} | {r["premise_id"] for r in dpo})
    manifest = dict(
        created_at=db.now(), model_for_beats=config.LLM_MODEL if beats else "",
        settings=dict(max_chapters=max_chapters, beats=beats, min_judges=min_judges, margin=margin, min_human=min_human,
                      cont_max_chars=config.CONT_MAX_CHARS, beats_rule=BEATS_RULE,
                      context_chars=config.CONTEXT_CHARS, excerpt_chars=config.EXCERPT_CHARS),
        counts=dict(sft_book=len(book_rows), sft_distill=len(distill), dpo=len(dpo)),
        sft_groups=dict(Counter(r["group"] for r in book_rows + distill)),   # 每个来源组几条：训练脚本按组切验证集
        books=books, eval_books=sorted(eval_books),
        used_premises=used_premises,    # 训练用到了这些情境：评测训练出的模型时要换新的情境
    )
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"\n已导出到 {out}")
    log(f"  sft.jsonl：真人章节 {len(book_rows)} 条 + 高分 AI 文章 {len(distill)} 条")
    log(f"  dpo.jsonl：读者偏好 {len(dpo)} 对")
    if used_premises:
        log(f"  用到了 {len(used_premises)} 个情境（见 manifest.json 的 used_premises）："
            "评测训练出的模型时，请导入新的章节做情境，并在管理页面停用这些旧情境。")
    log("下一步怎么训练，见 docs/TRAINING.md。")
    return out
