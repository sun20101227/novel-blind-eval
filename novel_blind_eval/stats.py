"""统计：排行榜、差别可不可信、众人划线的汇总。

计分口径：先对每一篇文章取所有读者的平均分，再对一种写法下的所有文章取平均。
这样被读得多的文章不会压过被读得少的文章。

和真人比有两种算法：
- 配对（优先）：只看真人和这种写法都有文章的情境，逐个情境算“这种写法 − 真人”的差，再平均。
  同一段剧情下比较，情境本身好坏的影响被抵消，同样的数据量下结论更可靠。续写情境天然就是这种结构。
- 不配对：直接拿这种写法的所有文章和真人的所有文章比。配对的情境少于 MIN_PAIRED 个时用它。

范围（大致范围、和真人比的上下限）按读者整体重新抽样；读者不到 ARENA_MIN_READERS 人时不给范围。
"""
import json
import random
import statistics
import threading
from collections import Counter, defaultdict

from . import config, db, textutil

MIN_PAIRED = 5
BOOT_ROUNDS = 200
_cache = {"key": None, "value": None}
_cache_lock = threading.Lock()
_compute_lock = threading.Lock()

# 划线和备注也必须来自有效评价，不能绕过快速评价过滤再进入提示词总结。
COUNTED_HIGHLIGHT = ("((h.judgment_id>0 AND EXISTS(SELECT 1 FROM judgments j WHERE j.id=h.judgment_id AND j.fast=0))"
                     " OR (h.battle_id IS NOT NULL AND EXISTS(SELECT 1 FROM battles b WHERE b.id=h.battle_id AND b.fast=0)))")


def _avg(xs):
    return sum(xs) / len(xs) if xs else None


class _Board:
    """把判断整理成“每位读者打过哪些文章、打了几分”，以及每种写法、每个情境下有哪些文章。
    重新抽样时每一轮只做加法，1 万条判断抽 200 轮约一秒。"""

    def __init__(self, judg, tinfo, human_ids):
        self.readers = sorted(judg)
        pos = {tid: i for i, tid in enumerate(tinfo)}
        self.n = len(pos)
        self.marks = [[(pos[tid], h) for tid, h, _ in judg[rd]] for rd in self.readers]
        self.human = set(human_ids)
        self.texts = defaultdict(list)                          # 写法 -> 文章
        self.by_prem = defaultdict(lambda: defaultdict(list))   # 写法 -> 情境 -> 文章
        self.human_prem = defaultdict(list)                     # 情境 -> 真人的文章（几组真人合在一起）
        for tid, i in pos.items():
            vid, pid = tinfo[tid]
            self.texts[vid].append(i)
            if pid is not None:
                (self.human_prem[pid] if vid in self.human else self.by_prem[vid][pid]).append(i)

    def means(self, weights):
        """每篇文章的平均像人分，weights 是每位读者被算几次；这一轮没人读到的文章为 None。"""
        sh, sn = [0.0] * self.n, [0] * self.n
        for k, rows in zip(weights, self.marks):
            if k:
                for i, h in rows:
                    sh[i] += h * k
                    sn[i] += k
        return [s / k if k else None for s, k in zip(sh, sn)]

    def summary(self, m):
        """文章平均分 m → ({写法: 像人分}, {写法: [逐情境“这种写法 − 真人”]}, {写法: 不配对的差})。
        像人分先按文章平均、再按写法平均，被读得多的文章不会压过被读得少的。"""
        avg = lambda idx: _avg([m[i] for i in idx if m[i] is not None])  # noqa: E731
        score = {v: a for v, idx in self.texts.items() if (a := avg(idx)) is not None}
        human_all = avg([i for v in self.human for i in self.texts.get(v, ())])
        human_prem = {p: a for p, idx in self.human_prem.items() if (a := avg(idx)) is not None}
        paired, unpaired = {}, {}
        for v, a in score.items():
            if v in self.human:
                continue
            paired[v] = [x - human_prem[p] for p, idx in self.by_prem[v].items()
                         if p in human_prem and (x := avg(idx)) is not None]
            unpaired[v] = None if human_all is None else a - human_all
        return score, paired, unpaired

    def bootstrap(self, rounds=BOOT_ROUNDS, seed=11):
        """按读者整体重新抽样：每轮有放回地抽读者，只用抽中读者的打分重算。
        返回 {写法: {"h": [像人分], "paired": [(配对情境数, 平均差)], "unpaired": [差]}}，每项一轮一个数。"""
        out = defaultdict(lambda: {"h": [], "paired": [], "unpaired": []})
        rng, n = random.Random(seed), len(self.readers)
        for _ in range(rounds):
            weights = [0] * n
            for _ in range(n):
                weights[rng.randrange(n)] += 1
            score, paired, unpaired = self.summary(self.means(weights))
            for v, a in score.items():
                out[v]["h"].append(a)
                if paired.get(v):
                    out[v]["paired"].append((len(paired[v]), _avg(paired[v])))
                if unpaired.get(v) is not None:
                    out[v]["unpaired"].append(unpaired[v])
        return out


def _pct(values):
    values = sorted(values)
    return values[int(0.025 * len(values))], values[min(len(values) - 1, int(0.975 * len(values)))]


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


def leaderboard(c):
    """单篇打分排行榜。数据有变动才重算；同一时间只算一份，其他请求等着拿结果。"""
    words = c.words if isinstance(c, db.Snapshot) else textutil.load_banned(config.BANNED_WORDS_FILE)
    key = db.ranking_key(c) + (tuple(words), config.ARENA_MIN_READERS)
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["value"]
    with _compute_lock:
        with _cache_lock:
            if _cache["key"] == key:
                return _cache["value"]
        value = _leaderboard(c, words)
        with _cache_lock:
            _cache.update(key=key, value=value)
    return value


def _leaderboard(c, words):
    vs = {r["id"]: dict(r) for r in c.execute(
        "SELECT id,kind,name,description,author,parent_id FROM variants v WHERE COALESCE(v.internal,0)=0 AND " + db.pool(c))}
    judg = defaultdict(list)
    tinfo, readers_by_variant = {}, defaultdict(set)
    quality = Counter()
    for r in c.execute("SELECT j.participant_id, j.text_id, j.human, j.read, j.quality_source, t.variant_id, t.premise_id "
                       "FROM judgments j JOIN texts t ON t.id=j.text_id JOIN variants v ON v.id=t.variant_id "
                       "LEFT JOIN premises p ON p.id=t.premise_id "
                       "WHERE j.fast=0 AND t.archived=0 AND COALESCE(v.internal,0)=0 "
                       "AND COALESCE(p.mode,'standard')='standard' AND " + db.pool(c)):
        judg[r["participant_id"]].append((r["text_id"], r["human"], r["read"]))
        tinfo[r["text_id"]] = (r["variant_id"], r["premise_id"])
        readers_by_variant[r["variant_id"]].add(r["participant_id"])
        quality[r["quality_source"]] += 1
    banned, n_texts = defaultdict(lambda: [0, 0]), Counter()
    for r in c.execute("SELECT t.variant_id, t.content, t.full_content FROM texts t "
                       "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
                       "WHERE t.archived=0 AND COALESCE(v.internal,0)=0 AND COALESCE(p.mode,'standard')='standard'"):
        n_texts[r["variant_id"]] += 1
        body = r["full_content"] or r["content"]
        banned[r["variant_id"]][0] += textutil.banned_hits(body, words)
        banned[r["variant_id"]][1] += textutil.nchars(body)
    human_ids = [i for i, v in vs.items() if v["kind"] == "human"]
    human_readers = set().union(*(readers_by_variant[i] for i in human_ids))
    # 想读分和判断数只要点估计；像人分和“和真人比”还要估计范围，交给 _Board
    per_text = defaultdict(lambda: [0, 0])
    for rows in judg.values():
        for tid, _, r in rows:
            per_text[tid][0] += r
            per_text[tid][1] += 1
    read_by, n_by = defaultdict(list), Counter()
    for tid, (rs, n) in per_text.items():
        read_by[tinfo[tid][0]].append(rs / n)
        n_by[tinfo[tid][0]] += n
    human_judged = sum(len(read_by[i]) for i in human_ids)
    board = _Board(judg, tinfo, human_ids)
    score, paired, unpaired = board.summary(board.means([1] * len(board.readers)))
    # 范围按读者整体重新抽样。同一个读者口味很一致，他打的 30 次分不是 30 份独立证据，按文章或情境抽样会让范围偏窄
    boot = board.bootstrap() if len(board.readers) >= config.ARENA_MIN_READERS else {}

    out = []
    for vid, v in vs.items():
        hits, chars = banned[vid]
        judged = len(read_by[vid])
        item = dict(id=vid, kind=v["kind"], name=v["name"], description=v["description"], author=v["author"],
                    parent_id=v["parent_id"], texts=n_texts.get(vid, 0), judged_texts=judged, judgments=n_by[vid],
                    human=score.get(vid), read=_avg(read_by[vid]), readers=len(readers_by_variant[vid]),
                    banned_per_k=round(hits / chars * 1000, 2) if chars else None)
        bt = boot.get(vid) or {"h": [], "paired": [], "unpaired": []}
        enough_readers = item["readers"] >= config.ARENA_MIN_READERS
        if enough_readers and judged >= 2 and len(bt["h"]) >= BOOT_ROUNDS * 0.9:
            item["ci"] = _pct(bt["h"])
        if v["kind"] != "human" and vid in score:
            ds = paired.get(vid) or []
            is_paired = len(ds) >= MIN_PAIRED
            if is_paired or (judged >= 2 and human_judged >= 2):
                diff = _avg(ds) if is_paired else unpaired[vid]
                n = len(ds) if is_paired else judged
                # 配对：只用抽中读者里情境数仍够 MIN_PAIRED 的那几轮
                xs = [m for k, m in bt["paired"] if k >= MIN_PAIRED] if is_paired else bt["unpaired"]
                related_v, related_h = set(), set()
                shared = set(board.by_prem[vid]) & set(board.human_prem)
                for reader, marks in judg.items():
                    for tid, _, _ in marks:
                        mark_v, mark_p = tinfo[tid]
                        if not is_paired or mark_p in shared:
                            if mark_v == vid:
                                related_v.add(reader)
                            if mark_v in human_ids:
                                related_h.add(reader)
                enough_comparison = min(len(related_v), len(related_h)) >= config.ARENA_MIN_READERS
                if enough_comparison and len(xs) >= BOOT_ROUNDS * 0.9:
                    lo, hi = _pct(xs)
                    item["vs_human"] = dict(diff=diff, lo=lo, hi=hi, verdict=verdict_vs_human(diff, lo, hi), paired=is_paired, n=n)
                else:
                    item["vs_human"] = dict(diff=diff, lo=None, hi=None, paired=is_paired, n=n,
                                            verdict=(f"还说不准（任一方读者不到 {config.ARENA_MIN_READERS} 人）"
                                                     if not enough_comparison else "还说不准（可比较的样本不足）"))
        item["incomparable_reason"] = "" if item.get("ci") else "相关有效读者或文章不足"
        out.append(item)
    out.sort(key=lambda x: (x["kind"] != "human", -(x["human"] if x["human"] is not None else -9)))
    totals = dict(
        participants=len(board.readers), min_readers=config.ARENA_MIN_READERS,
        judgments=sum(len(values) for values in judg.values()),
        quality_sources=dict(quality),
        texts=c.execute("SELECT COUNT(*) n FROM texts t JOIN variants v ON v.id=t.variant_id "
                        "LEFT JOIN premises p ON p.id=t.premise_id "
                        "WHERE t.active=1 AND t.archived=0 AND COALESCE(v.internal,0)=0 "
                        "AND COALESCE(p.mode,'standard')='standard' AND " + db.pool(c)).fetchone()["n"],
    )
    dec = c.execute("SELECT j.human, v.kind FROM judgments j JOIN texts t ON t.id=j.text_id "
                    "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
                    "WHERE j.fast=0 AND j.human != 0 AND t.archived=0 AND COALESCE(v.internal,0)=0 "
                    "AND COALESCE(p.mode,'standard')='standard' AND " + db.pool(c)).fetchall()
    if dec:
        totals["crowd_accuracy"] = sum(1 for r in dec if (r["human"] > 0) == (r["kind"] == "human")) / len(dec)
    return dict(variants=out, totals=totals)


@db.analytical("feedback")
def highlights(c, variant_id, only_retired=True, limit=30):
    """某种写法的文章里，读者最常划出来的句子。公开页面只显示已经下线的文章，避免泄露正在测的答案。"""
    q = ("SELECT h.quote, h.kind, h.tags, h.comment, h.participant_id FROM highlights h JOIN texts t ON t.id=h.text_id "
         "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
         "WHERE t.variant_id=? AND t.archived=0 AND COALESCE(v.internal,0)=0 "
         "AND COALESCE(p.mode,'standard')='standard' AND " + COUNTED_HIGHLIGHT + (" AND t.active=0" if only_retired else ""))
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


@db.analytical("feedback")
def feedback(c, variant_id):
    """给“AI 起草改进版”用的反馈汇总：像人分、划线、整篇标签、备注。包括还在测的文章（只给管理员用）。"""
    hs = highlights(c, variant_id, only_retired=False, limit=200)
    bad_tags, comments, scores = Counter(), [], []
    for r in c.execute("SELECT j.human, j.tags, j.comment FROM judgments j JOIN texts t ON t.id=j.text_id "
                       "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
                       "WHERE t.variant_id=? AND t.archived=0 AND j.fast=0 AND COALESCE(v.internal,0)=0 "
                       "AND COALESCE(p.mode,'standard')='standard'", (variant_id,)):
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
                       "JOIN variants va ON va.id=ta.variant_id JOIN variants vb ON vb.id=tb.variant_id "
                       "LEFT JOIN premises p ON p.id=b.premise_id "
                       "WHERE b.fast=0 AND ta.archived=0 AND tb.archived=0 "
                       "AND COALESCE(va.internal,0)=0 AND COALESCE(vb.internal,0)=0 "
                       "AND COALESCE(p.mode,'standard')='standard' "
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


@db.analytical("feedback")
def preferences(c, limit=20):
    """把全体读者的选择汇总成“读者在意什么”：各写法得分、整篇标签、被划的句子、备注。
    给管理页面的「读者偏好」和“总结成新写法”用，包括还在测的文章（只给管理员看）。"""
    kinds = {r["id"]: r["kind"] for r in c.execute("SELECT id, kind FROM variants")}
    tags = defaultdict(list)                 # (good/bad, 标签) -> 贴了这个标签的判断的像人分
    comments, n, n_ai = [], 0, 0
    for r in c.execute("SELECT j.human, j.tags, j.comment, t.variant_id FROM judgments j JOIN texts t ON t.id=j.text_id "
                       "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
                       "WHERE j.fast=0 AND t.archived=0 AND COALESCE(v.internal,0)=0 "
                       "AND COALESCE(p.mode,'standard')='standard' ORDER BY j.id"):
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
             "JOIN variants v ON v.id=t.variant_id LEFT JOIN premises p ON p.id=t.premise_id "
             "WHERE h.kind=? AND t.archived=0 AND COALESCE(v.internal,0)=0 "
             "AND COALESCE(p.mode,'standard')='standard' AND " + COUNTED_HIGHLIGHT +
             " AND v.kind" + ("!='human'" if on_ai else "='human'"))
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


@db.analytical("feedback")
def banned_candidates(c, words, limit=40):
    """读者划成“像 AI”的短句里，出现在多篇文章、还不在禁用词表里的，作为禁用词候选。"""
    seen = defaultdict(set)
    for r in c.execute("SELECT h.quote, h.text_id FROM highlights h JOIN texts t ON t.id=h.text_id "
                       "WHERE h.kind='ai' AND t.archived=0 AND " + COUNTED_HIGHLIGHT):
        q = r["quote"].strip()
        if 2 <= len(q) <= 16 and q not in words:
            seen[q].add(r["text_id"])
    items = [dict(quote=q, texts=len(t)) for q, t in seen.items() if len(t) >= 2]
    items.sort(key=lambda x: -x["texts"])
    return items[:limit]
