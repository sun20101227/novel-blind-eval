"""统计：排行榜、差别可不可信、众人划线的汇总。

计分口径：先对每一篇文章取所有读者的平均分，再对一种写法下的所有文章取平均。
这样被读得多的文章不会压过被读得少的文章。

和真人比有两种算法：
- 配对（优先）：只看真人和这种写法都有文章的情境，逐个情境算“这种写法 − 真人”的差，再平均。
  同一段剧情下比较，情境本身好坏的影响被抵消，同样的数据量下结论更可靠。续写情境天然就是这种结构。
- 不配对：直接拿这种写法的所有文章和真人的所有文章比。配对的情境少于 MIN_PAIRED 个时用它。
"""
import json
import random
import statistics
import threading
from collections import Counter, defaultdict

from . import config, db, textutil

MIN_PAIRED = 5
_cache = {"key": None, "value": None}
_cache_lock = threading.Lock()


def boot_ci(values, iters=2000, seed=11):
    rng = random.Random(seed)
    n = len(values)
    means = sorted(statistics.mean(rng.choice(values) for _ in range(n)) for _ in range(iters))
    return means[int(0.025 * iters)], means[int(0.975 * iters)]


def boot_diff(a, b, iters=2000, seed=13):
    rng = random.Random(seed)
    d = sorted(statistics.mean(rng.choice(a) for _ in a) - statistics.mean(rng.choice(b) for _ in b) for _ in range(iters))
    return statistics.mean(a) - statistics.mean(b), d[int(0.025 * iters)], d[int(0.975 * iters)]


NEAR_HUMAN = 0.5    # 像人分差在这个范围以内，算“和真人很接近”


def verdict_vs_human(d, lo, hi):
    if hi < 0:
        return "和真人还有差距"
    if lo > 0:
        return "比真人还像人"
    # 整个范围都落在 ±NEAR_HUMAN 以内才算很接近（等效检验）。只看差值的话，范围的下限可能还差得远；
    # 范围跨过 0 只说明没检出差距，不等于没有差距
    if -NEAR_HUMAN <= lo and hi <= NEAR_HUMAN:
        return "已经和真人很接近"
    return "还说不准（读的人或篇数还不够）"


def leaderboard(c, public=True):
    # 有新判断或新文章才重算（bootstrap 比较慢）
    key = tuple(c.execute("SELECT (SELECT COUNT(*) FROM judgments), (SELECT MAX(id) FROM judgments), "
                          "(SELECT COUNT(*) FROM texts), (SELECT SUM(active) FROM texts), "
                          "(SELECT group_concat(id || status || name || description, '|') FROM variants)").fetchone())
    words = textutil.load_banned(config.BANNED_WORDS_FILE)
    key += (tuple(words),)
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["value"]
    value = _leaderboard(c, words)
    with _cache_lock:
        _cache.update(key=key, value=value)
    return value


def _leaderboard(c, words):
    vs = {r["id"]: dict(r) for r in c.execute(
        "SELECT id,kind,name,description,system_prompt,pre_steps,final_prefix,author,parent_id FROM variants v WHERE " + db.pool(c))}
    per_text = defaultdict(lambda: {"h": [], "r": []})
    tinfo = {}
    for r in c.execute("SELECT j.text_id, j.human, j.read, t.variant_id, t.premise_id FROM judgments j JOIN texts t ON t.id=j.text_id "
                       "WHERE t.archived=0"):
        per_text[r["text_id"]]["h"].append(r["human"])
        per_text[r["text_id"]]["r"].append(r["read"])
        tinfo[r["text_id"]] = (r["variant_id"], r["premise_id"])

    # 禁用词密度：按完整正文算（没有完整正文时用片段）
    banned = defaultdict(lambda: [0, 0])
    n_texts = Counter()
    for r in c.execute("SELECT variant_id, content, full_content FROM texts WHERE archived=0"):
        n_texts[r["variant_id"]] += 1
        body = r["full_content"] or r["content"]
        banned[r["variant_id"]][0] += textutil.banned_hits(body, words)
        banned[r["variant_id"]][1] += textutil.nchars(body)

    by = defaultdict(lambda: {"h": [], "r": [], "n": 0})
    by_prem = defaultdict(lambda: defaultdict(list))        # variant -> premise -> [每篇文章的平均分]
    for tid, d in per_text.items():
        vid, pid = tinfo[tid]
        b = by[vid]
        b["h"].append(statistics.mean(d["h"]))
        b["r"].append(statistics.mean(d["r"]))
        b["n"] += len(d["h"])
        if pid is not None:
            by_prem[vid][pid].append(statistics.mean(d["h"]))

    human_ids = [i for i, v in vs.items() if v["kind"] == "human"]
    human_scores = [x for i in human_ids for x in by[i]["h"]]
    human_prem = defaultdict(list)
    for i in human_ids:
        for pid, xs in by_prem[i].items():
            human_prem[pid].extend(xs)

    out = []
    for vid, v in vs.items():
        b = by.get(vid, {"h": [], "r": [], "n": 0})
        hits, chars = banned[vid]
        item = dict(id=vid, kind=v["kind"], name=v["name"], description=v["description"], author=v["author"],
                    parent_id=v["parent_id"], texts=n_texts.get(vid, 0), judged_texts=len(b["h"]), judgments=b["n"],
                    human=statistics.mean(b["h"]) if b["h"] else None,
                    read=statistics.mean(b["r"]) if b["r"] else None,
                    banned_per_k=round(hits / chars * 1000, 2) if chars else None)
        if len(b["h"]) >= 2:
            item["ci"] = boot_ci(b["h"])
        if v["kind"] != "human":
            diffs = [statistics.mean(xs) - statistics.mean(human_prem[pid])
                     for pid, xs in by_prem[vid].items() if human_prem.get(pid)]
            if len(diffs) >= MIN_PAIRED:
                d, lo, hi = boot_diff(diffs, [0.0])
                item["vs_human"] = dict(diff=d, lo=lo, hi=hi, verdict=verdict_vs_human(d, lo, hi),
                                        paired=True, n=len(diffs))
            elif len(b["h"]) >= 2 and len(human_scores) >= 2:
                d, lo, hi = boot_diff(b["h"], human_scores)
                item["vs_human"] = dict(diff=d, lo=lo, hi=hi, verdict=verdict_vs_human(d, lo, hi),
                                        paired=False, n=len(b["h"]))
        out.append(item)
    out.sort(key=lambda x: (x["kind"] != "human", -(x["human"] if x["human"] is not None else -9)))
    totals = dict(
        participants=c.execute("SELECT COUNT(DISTINCT j.participant_id) n FROM judgments j JOIN texts t ON t.id=j.text_id "
                               "WHERE t.archived=0").fetchone()["n"],
        judgments=c.execute("SELECT COUNT(*) n FROM judgments j JOIN texts t ON t.id=j.text_id WHERE t.archived=0").fetchone()["n"],
        texts=c.execute("SELECT COUNT(*) n FROM texts WHERE active=1").fetchone()["n"],
    )
    dec = c.execute("SELECT j.human, v.kind FROM judgments j JOIN texts t ON t.id=j.text_id "
                    "JOIN variants v ON v.id=t.variant_id WHERE j.human != 0 AND t.archived=0").fetchall()
    if dec:
        totals["crowd_accuracy"] = sum(1 for r in dec if (r["human"] > 0) == (r["kind"] == "human")) / len(dec)
    return dict(variants=out, totals=totals)


def highlights(c, variant_id, only_retired=True, limit=30):
    """某种写法的文章里，读者最常划出来的句子。公开页面只显示已经下线的文章，避免泄露正在测的答案。"""
    q = ("SELECT h.quote, h.kind, h.tags, h.comment, h.participant_id FROM highlights h JOIN texts t ON t.id=h.text_id "
         "WHERE t.variant_id=? AND t.archived=0" + (" AND t.active=0" if only_retired else ""))
    return _agg_highlights(c.execute(q, (variant_id,)), limit)


def _agg_highlights(rs, limit):
    """同一句话被几个人划过、最常贴的标签，按人数从多到少。"""
    agg = {}
    for r in rs:
        a = agg.setdefault((r["kind"], r["quote"]), {"who": set(), "tags": Counter(), "comments": []})
        a["who"].add(r["participant_id"])
        try:
            a["tags"].update(json.loads(r["tags"] or "[]"))
        except ValueError:
            pass
        if r["comment"]:
            a["comments"].append(r["comment"])
    items = [dict(kind=k, quote=q_, count=len(v["who"]), tags=[t for t, _ in v["tags"].most_common(3)],
                  comments=v["comments"][:3]) for (k, q_), v in agg.items()]
    items.sort(key=lambda x: -x["count"])
    return items[:limit]


def feedback(c, variant_id):
    """给“AI 起草改进版”用的反馈汇总：像人分、划线、整篇标签、备注。包括还在测的文章（只给管理员用）。"""
    hs = highlights(c, variant_id, only_retired=False, limit=200)
    bad_tags, comments, scores = Counter(), [], []
    for r in c.execute("SELECT j.human, j.tags, j.comment FROM judgments j JOIN texts t ON t.id=j.text_id "
                       "WHERE t.variant_id=? AND t.archived=0", (variant_id,)):
        scores.append(r["human"])
        try:
            bad_tags.update(json.loads(r["tags"] or "{}").get("bad", []))
        except (ValueError, AttributeError):
            pass
        if r["comment"]:
            comments.append(r["comment"][:200])
    # 擂台战绩，以及这种写法输掉的对局里读者写的备注（最能说明它差在哪）
    rec = Counter()
    for r in c.execute("SELECT b.winner, b.comment, ta.variant_id va, tb.variant_id vb FROM battles b "
                       "JOIN texts ta ON ta.id=b.text_a JOIN texts tb ON tb.id=b.text_b "
                       "WHERE b.fast=0 AND ta.archived=0 AND tb.archived=0 "
                       "AND (ta.variant_id=? OR tb.variant_id=?) AND ta.variant_id != tb.variant_id",
                       (variant_id, variant_id)):
        side = "a" if r["va"] == variant_id else "b"
        res = "胜" if r["winner"] == side else "平" if r["winner"] == "tie" else "都不行" if r["winner"] == "bad" else "负"
        rec[res] += 1
        if res in ("负", "都不行") and r["comment"]:
            comments.append(f"（擂台{res}）{r['comment'][:200]}")
    return dict(score=statistics.mean(scores) if scores else None, n=len(scores) + sum(rec.values()),
                arena="、".join(f"{k}{rec[k]}" for k in ("胜", "负", "平", "都不行") if rec[k]) or "（暂无）",
                ai=[h for h in hs if h["kind"] == "ai"][:25],
                human=[h for h in hs if h["kind"] == "human"][:10],
                bad_tags=bad_tags.most_common(8), comments=comments[-20:])


def preferences(c, limit=20):
    """把全体读者的选择汇总成“读者在意什么”：各写法得分、整篇标签、被划的句子、备注。
    给管理页面的「读者偏好」和“总结成新写法”用，包括还在测的文章（只给管理员看）。"""
    kinds = {r["id"]: r["kind"] for r in c.execute("SELECT id, kind FROM variants")}
    tags = defaultdict(list)                 # (good/bad, 标签) -> 贴了这个标签的判断的像人分
    comments, n, n_ai = [], 0, 0
    for r in c.execute("SELECT j.human, j.tags, j.comment, t.variant_id FROM judgments j JOIN texts t ON t.id=j.text_id WHERE t.archived=0 ORDER BY j.id"):
        n += 1
        try:
            tg = json.loads(r["tags"] or "{}")
        except ValueError:
            tg = {}
        for kind in ("good", "bad"):
            for t in (tg.get(kind) or []) if isinstance(tg, dict) else []:
                tags[(kind, t)].append(r["human"])
        if kinds.get(r["variant_id"]) != "human":
            n_ai += 1
            if r["comment"]:
                comments.append(r["comment"][:200])

    def hl(kind, on_ai):
        q = ("SELECT h.quote, h.kind, h.tags, h.comment, h.participant_id FROM highlights h JOIN texts t ON t.id=h.text_id "
             "JOIN variants v ON v.id=t.variant_id WHERE h.kind=? AND t.archived=0 AND v.kind" + ("!='human'" if on_ai else "='human'"))
        return _agg_highlights(c.execute(q, (kind,)), limit)

    board = leaderboard(c)["variants"]
    ranking = sorted((dict(id=v["id"], name=v["name"], human=v["human"], read=v["read"], judgments=v["judgments"],
                           verdict=(v.get("vs_human") or {}).get("verdict", ""))
                      for v in board if v["kind"] == "prompt" and v["human"] is not None), key=lambda x: -x["human"])
    return dict(n_judgments=n, n_ai_judgments=n_ai,
                human_score=next((v["human"] for v in board if v["kind"] == "human"), None),
                ranking=ranking,
                tags=sorted((dict(kind=k, tag=t, n=len(xs), human=statistics.mean(xs)) for (k, t), xs in tags.items()),
                            key=lambda x: -x["n"]),
                ai_tells=hl("ai", True),                 # AI 文章里被划成“像 AI”的句子：露馅的地方
                ai_good=hl("human", True),               # AI 文章里被划成“像人”的句子：写对了的地方
                human_suspected=hl("ai", False),         # 真人文章里被当成 AI 的句子：读者的误判
                comments=comments[-30:])


def banned_candidates(c, words, limit=40):
    """读者划成“像 AI”的短句里，出现在多篇文章、还不在禁用词表里的，作为禁用词候选。"""
    seen = defaultdict(set)
    for r in c.execute("SELECT h.quote, h.text_id FROM highlights h JOIN texts t ON t.id=h.text_id "
                       "WHERE h.kind='ai' AND t.archived=0"):
        q = r["quote"].strip()
        if 2 <= len(q) <= 16 and q not in words:
            seen[q].add(r["text_id"])
    items = [dict(quote=q, texts=len(t)) for q, t in seen.items() if len(t) >= 2]
    items.sort(key=lambda x: -x["texts"])
    return items[:limit]
