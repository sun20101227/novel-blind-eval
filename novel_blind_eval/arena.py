"""擂台：两两对战的配对和排名。

和 Chatbot Arena 一样是“两篇并排盲读、选更好的一篇”，针对小说盲测做了这些改动：
- 同情境配对：两篇永远来自同一个情境（续写情境就是同一段前文、同一段剧情），只比文笔。
- 真人锚定：用 Bradley-Terry 模型算分（和顺序无关，比在线 Elo 稳），真人作者固定在 1000 分，
  每种写法都能换算成“对真人的预测胜率”，50% 就是和真人打平。
- 主动配对：优先发“两边分数接近、这对写法对战还少、这两篇还没比过”的组合，同样的票数信息量更大。
- 揭晓不污染：投票后揭晓两边是谁，但揭晓过的文章不会再发给这位读者。
- 质量控制：读得太快的票不计分；统计左边胜率，检查有没有“总选左边”的位置偏差。
- 范围按读者抽样：同一个读者的票彼此相关，分数范围按读者整体重新抽样来估计；读者不到 ARENA_MIN_READERS 人不给范围。
"""
import math
import random
import threading
from collections import Counter, defaultdict

from . import config, db

BASE = 1000.0
BOOT_ROUNDS = 200
# 跳过一场的原因。后两种说明读者不想要这个情境本身，以后整个情境都不再发给他；前两种只是这一对不再发
SKIP_REASONS = ("没读完", "其他", "不喜欢这个题材", "情境看不懂")
SKIP_WHOLE_PREMISE = ("不喜欢这个题材", "情境看不懂")
_cache = {}
_cache_lock = threading.Lock()
_compute_lock = threading.Lock()


# ------------------------------------------------------------------ 评分

def tally(games, table=None):
    """对局 [(i, j, s)] → 汇总表 {(i, j): [i 的得分, 场数]}，i < j。s 是 i 的得分（1 胜 / 0.5 平 / 0 负）。"""
    t = defaultdict(lambda: [0.0, 0]) if table is None else table
    for i, j, s in games:
        if i == j:
            continue
        if j < i:
            i, j, s = j, i, 1 - s
        cell = t.setdefault((i, j), [0.0, 0])
        cell[0] += s
        cell[1] += 1
    return t


def fit_bt(table, players, iters=300, tol=1e-7, start=None):
    """Bradley-Terry（MM 算法）。table 是 tally() 汇总后的对局表，按写法对算，不用遍历每一张原始票。
    每对交过手的写法之间加一场虚拟平局做平滑，避免全胜/全负时分数发散。返回 {写法: 强度}。
    players 应当是一个连通组（见 main_group）；start 是初始强度，重新抽样时从全量结果出发，几步就收敛。"""
    if not hasattr(table, "items"):
        table = tally(table)
    players = set(players)
    wins = defaultdict(float)
    opp = defaultdict(list)
    for (i, j), (w, m) in table.items():
        if not m or i not in players or j not in players or i == j:
            continue
        wins[i] += w + 0.5
        wins[j] += m - w + 0.5
        opp[i].append((j, m + 1.0))
        opp[j].append((i, m + 1.0))
    p = {x: (start or {}).get(x, 1.0) for x in sorted(players) if x in opp}
    for _ in range(iters):
        new = {}
        for i in p:
            den = sum(m / (p[i] + p[j]) for j, m in opp[i])
            new[i] = wins[i] / den if den else p[i]
        g = math.exp(sum(math.log(v) for v in new.values()) / len(new)) if new else 1.0
        new = {k: v / g for k, v in new.items()}
        done = all(abs(new[k] - p[k]) < tol for k in p)
        p = new
        if done:
            break
    return p


def merge(tables, weights=None):
    """把多张汇总表加在一起；weights 是每张表的倍数（重新抽样时一个读者可能被抽中好几次）。"""
    out = defaultdict(lambda: [0.0, 0])
    for t, k in zip(tables, weights or [1] * len(tables)):
        if k:
            for key, (w, m) in t.items():
                cell = out[key]
                cell[0] += w * k
                cell[1] += m * k
    return out


def bootstrap_by_reader(by_reader, players, anchor, rounds=BOOT_ROUNDS, seed=7):
    """按读者整体重新抽样：每轮有放回地抽读者，把抽中读者的全部票汇总后拟合。
    同一个读者口味很一致，他的 30 票不是 30 份独立证据；按票抽样会让范围偏窄、过早“分出高下”。
    每轮只拟合和真人连通的那组写法（还没有真人参与的对战时取最大的一组）：某种写法这一轮没抽到它的读者，
    只是这一轮没有它的分数，不连累别的写法。by_reader: {读者: 汇总表}。返回 ({写法: [各轮分数]}, {写法: [各轮名次]})。"""
    boots, ranks = defaultdict(list), defaultdict(list)
    readers = sorted(rd for rd, table in by_reader.items() if table)
    if not readers:
        return boots, ranks
    tables = [by_reader[rd] for rd in readers]
    full = merge(tables)
    players = main_group(full, players, anchor)
    ref = fit_bt(full, players)
    anchored = anchor in ref
    ref_r = to_rating(ref, anchor)
    rng = random.Random(seed)
    for _ in range(rounds):
        weights = [0] * len(readers)
        for _ in readers:
            weights[rng.randrange(len(readers))] += 1
        merged = merge(tables, weights)
        group = main_group(merged, players, anchor)
        if len(group) < 2 or (anchored and anchor not in group):
            continue                       # 这一轮没抽到真人参与的对战，分数没法和真人对齐
        p = fit_bt(merged, group, iters=120, tol=1e-5, start=ref)
        if anchored:
            rb = to_rating(p, anchor)
        else:                              # 没有真人时，按这一轮和全量都有的写法对齐到全量的尺度
            raw = {k: 400 * math.log10(v) for k, v in p.items()}
            shift = sum(ref_r[k] - v for k, v in raw.items()) / len(raw)
            rb = {k: v + shift for k, v in raw.items()}
        order = sorted((round(v, 4) for v in rb.values()), reverse=True)
        for k, v in rb.items():
            boots[k].append(v)
            ranks[k].append(order.index(round(v, 4)) + 1)
    return boots, ranks


def components(table, players):
    """对战图里的连通组。不同组之间没有直接或间接交过手，相对实力估计不出来。"""
    edges = defaultdict(set)
    for (a, b), (_, n) in table.items():
        if n and a in players and b in players and a != b:
            edges[a].add(b)
            edges[b].add(a)
    seen, out = set(), []
    for v in sorted(edges):
        if v in seen:
            continue
        comp, todo = set(), [v]
        while todo:
            x = todo.pop()
            if x not in comp:
                comp.add(x)
                todo.extend(edges[x] - comp)
        seen |= comp
        out.append(comp)
    return out


def main_group(table, players, anchor):
    """参与排名的那组写法：和真人（anchor）连通的；还没有真人参与的对战时，取最大的一组。"""
    comps = components(table, set(players))
    return next((g for g in comps if anchor in g), None) or max(comps, key=len, default=set())


def to_rating(p, anchor):
    """强度 → Elo 式分数。有真人时真人 = 1000，否则平均 = 1000。"""
    r = {k: 400 * math.log10(v) for k, v in p.items()}
    shift = BASE - (r[anchor] if anchor in r else (sum(r.values()) / len(r) if r else 0))
    return {k: v + shift for k, v in r.items()}


def win_prob(ra, rb):
    return 1 / (1 + 10 ** ((rb - ra) / 400))


def _games(rows):
    """对战记录 → BT 的对局。“两篇都不行”按平局算（和 Arena 一样），另外单独统计。"""
    return [(r["va"], r["vb"], {"a": 1.0, "b": 0.0}.get(r["winner"], 0.5)) for r in rows if r["va"] != r["vb"]]


def standings(c, genre=""):
    """擂台排行榜。数据有变动（db.ranking_key）才重算；同一时间只算一份，其他请求等着拿结果。"""
    key = (genre, config.ARENA_MIN_READERS, config.ARENA_MIN_SECONDS) + db.ranking_key(c)
    with _cache_lock:
        if _cache.get(genre, (None,))[0] == key:
            return _cache[genre][1]
    with _compute_lock:
        with _cache_lock:
            if _cache.get(genre, (None,))[0] == key:
                return _cache[genre][1]
        value = _standings(c, genre)
        with _cache_lock:
            _cache[genre] = (key, value)
    return value


def _battle_rows(c, genre=""):
    q = ("SELECT b.*, ta.variant_id AS va, tb.variant_id AS vb, va_.kind AS ka, vb_.kind AS kb "
         "FROM battles b JOIN texts ta ON ta.id=b.text_a JOIN texts tb ON tb.id=b.text_b "
         "JOIN variants va_ ON va_.id=ta.variant_id JOIN variants vb_ ON vb_.id=tb.variant_id "
         "LEFT JOIN premises p ON p.id=b.premise_id "
         "WHERE COALESCE(p.mode,'standard')='standard' AND " + db.pool(c, "va_") + " AND " + db.pool(c, "vb_") + " AND ta.archived=0 AND tb.archived=0"
         + (" AND p.genre=?" if genre else ""))
    return [dict(r) for r in c.execute(q, (genre,) if genre else ())]


def _standings(c, genre):
    vs = {r["id"]: dict(r) for r in c.execute(
        "SELECT id, kind, name, description, author FROM variants v WHERE COALESCE(v.internal,0)=0 AND " + db.pool(c))}
    rows = _battle_rows(c, genre)
    rows = [r for r in rows if r["va"] != r["vb"]]
    counted = [r for r in rows if not r["fast"]]
    human = next((i for i, v in vs.items() if v["kind"] == "human"), None)
    table = tally(_games(counted))
    # 只给和真人连通的那组写法打分；和这组从没直接或间接交过手的写法，分数没有可比的基准
    main = main_group(table, set(vs), human)
    rating = to_rating(fit_bt(table, main), human)

    # 按读者重新抽样，估计每种写法分数和名次的大致范围。读者太少时范围本身就不可靠，干脆不给
    by_reader = defaultdict(dict)
    readers_by_variant = defaultdict(set)
    for r in counted:
        tally(_games([r]), by_reader[r["participant_id"]])
        readers_by_variant[r["va"]].add(r["participant_id"])
        readers_by_variant[r["vb"]].add(r["participant_id"])
    boots, ranks = {}, {}
    if len(rating) >= 2 and len(by_reader) >= config.ARENA_MIN_READERS and len(counted) >= 10:
        boots, ranks = bootstrap_by_reader(by_reader, main, human)

    st = defaultdict(Counter)
    pair = defaultdict(Counter)                          # (i, j) -> {i 赢, 平, 场}
    for r in counted:
        va, vb = r["va"], r["vb"]
        if va == vb:
            continue
        for me, other, side in ((va, vb, "a"), (vb, va, "b")):
            s = st[me]
            s["battles"] += 1
            s["win"] += r["winner"] == side
            s["tie"] += r["winner"] == "tie"
            s["bad"] += r["winner"] == "bad"
            pr = pair[(me, other)]
            pr["n"] += 1
            pr["w"] += 1.0 if r["winner"] == side else 0.5 if r["winner"] in ("tie", "bad") else 0.0
        # 识破率：真人 vs 某写法时，读者猜“哪篇像 AI”猜中 AI 那篇的比例
        if r["ai_guess"] in ("a", "b") and "human" in (r["ka"], r["kb"]) and r["ka"] != r["kb"]:
            ai_side = "a" if r["kb"] == "human" else "b"
            ai_v = va if ai_side == "a" else vb
            st[ai_v]["guessed"] += 1
            st[ai_v]["caught"] += r["ai_guess"] == ai_side

    out = []
    for vid, v in vs.items():
        if vid not in rating:
            # isolated：有计分的对战，但还没和参与排名的写法直接或间接交过手
            out.append(dict(id=vid, name=v["name"], kind=v["kind"], description=v["description"], rating=None,
                            battles=st[vid]["battles"], readers=len(readers_by_variant[vid]), isolated=st[vid]["battles"] > 0, incomparable_reason="对战图未连通" if st[vid]["battles"] else "暂无有效对战"))
            continue
        s = st[vid]
        item = dict(id=vid, name=v["name"], kind=v["kind"], description=v["description"], author=v["author"],
                    rating=round(rating[vid], 1), battles=s["battles"], readers=len(readers_by_variant[vid]),
                    win_rate=(s["win"] + 0.5 * (s["tie"] + s["bad"])) / s["battles"] if s["battles"] else None,
                    bad_rate=s["bad"] / s["battles"] if s["battles"] else None,
                    detect_rate=s["caught"] / s["guessed"] if s["guessed"] else None, detect_n=s["guessed"])
        if min(len(readers_by_variant[vid]), len(readers_by_variant[human]) if human in rating else len(readers_by_variant[vid])) >= config.ARENA_MIN_READERS and len(boots.get(vid, [])) >= BOOT_ROUNDS * 0.9:
            b = sorted(boots[vid])
            rk = sorted(ranks[vid])
            item["ci"] = [round(b[int(0.025 * len(b))], 1), round(b[int(0.975 * len(b)) - 1], 1)]
            item["rank_range"] = [rk[int(0.025 * len(rk))], rk[int(0.975 * len(rk)) - 1]]
        if human in rating and vid != human:
            item["p_beat_human"] = win_prob(rating[vid], rating[human])
        item["incomparable_reason"] = "" if item.get("ci") else "相关有效读者或对战不足"
        out.append(item)
    out.sort(key=lambda x: -(x["rating"] if x["rating"] is not None else -1e9))

    decisive = [r for r in counted if r["winner"] in ("a", "b")]
    names = {i: vs[i]["name"] for i in vs}
    top = [x["id"] for x in out if x["rating"] is not None][:12]
    matrix = [dict(id=i, name=names[i], cells=[
        (round(pair[(i, j)]["w"] / pair[(i, j)]["n"], 3), pair[(i, j)]["n"]) if pair[(i, j)]["n"] else None
        for j in top]) for i in top]
    genres = [r["genre"] for r in c.execute(
        "SELECT DISTINCT p.genre FROM battles b JOIN premises p ON p.id=b.premise_id WHERE p.genre != '' ORDER BY p.genre")]
    return dict(variants=out, matrix=matrix, genres=genres, genre=genre, totals=dict(
        battles=len(rows), counted=len(counted), fast=len(rows) - len(counted),
        quality_sources=dict(Counter(r.get("quality_source") or "legacy" for r in counted)),
        participants=len({r["participant_id"] for r in rows}),
        readers=len(by_reader), min_readers=config.ARENA_MIN_READERS,   # 计分票的读者不到 min_readers 人时不给范围
        anchored=human in rating,                   # False：还没有真人参与的对战，暂时以平均分为 1000
        left_win_rate=sum(r["winner"] == "a" for r in decisive) / len(decisive) if decisive else None,
        min_seconds=config.ARENA_MIN_SECONDS))


# ------------------------------------------------------------------ 配对

def quick_ratings(c):
    """配对用的分数：只拟合一次、不做 bootstrap，按对战数缓存。"""
    key = ("quick",) + db.ranking_key(c)
    with _cache_lock:
        if _cache.get("\0quick", (None,))[0] == key:
            return _cache["\0quick"][1]
    vs = {r["id"]: r["kind"] for r in c.execute("SELECT id, kind FROM variants v WHERE COALESCE(v.internal,0)=0 AND " + db.pool(c))}
    human = next((i for i, k in vs.items() if k == "human"), None)
    table = tally(_games([r for r in _battle_rows(c) if not r["fast"]]))
    value = to_rating(fit_bt(table, main_group(table, set(vs), human)), human)
    with _cache_lock:
        _cache["\0quick"] = (key, value)
    return value


def _key(x, y):
    return (x, y) if x < y else (y, x)


def pick(c, pid, last_premise=None, rng=random, allowed=None):
    """给这位读者挑下一场对战。返回 (premise_id, text_x, text_y) 或 None。"""
    texts = c.execute(
        "SELECT t.id, t.premise_id, t.variant_id FROM texts t JOIN variants v ON v.id=t.variant_id "
        "JOIN premises p ON p.id=t.premise_id "
        "WHERE t.active=1 AND t.archived=0 AND COALESCE(p.mode,'standard')='standard' AND COALESCE(v.internal,0)=0 AND " + db.pool(c) + " AND t.premise_id IS NOT NULL").fetchall()
    if allowed is not None:
        texts = [t for t in texts if t["id"] in allowed]
    mine = c.execute("SELECT text_a, text_b FROM battles WHERE participant_id=?", (pid,)).fetchall()
    skipped = c.execute("SELECT text_a, text_b, premise_id, reason FROM skips WHERE participant_id=?", (pid,)).fetchall()
    # 跳过的这一对不再发；跳过的文章没揭晓，还能和别的文章配对，只是尽量先发新的
    seen = {x for r in [*mine, *skipped] for x in (r["text_a"], r["text_b"])}
    voted = {_key(r["text_a"], r["text_b"]) for r in [*mine, *skipped]}
    avoid = {r["premise_id"] for r in skipped if r["reason"] in SKIP_WHOLE_PREMISE}
    revealed = db.revealed_texts(c, pid)                       # 擂台和单篇打分里揭晓过的，都不再给他看
    by_prem = defaultdict(list)
    for t in texts:
        if t["id"] not in revealed and t["premise_id"] not in avoid:
            by_prem[t["premise_id"]].append((t["id"], t["variant_id"]))

    # 这两篇、这两种写法各比过几场（计分的）。在 SQL 里汇总，不用把每一场都读出来
    pair_votes = {(r[0], r[1]): r[2] for r in c.execute(
        "SELECT MIN(text_a, text_b), MAX(text_a, text_b), COUNT(*) FROM battles WHERE fast=0 GROUP BY 1, 2")}
    vpair_votes = {(r[0], r[1]): r[2] for r in c.execute(
        "SELECT MIN(ta.variant_id, tb.variant_id), MAX(ta.variant_id, tb.variant_id), COUNT(*) FROM battles b "
        "JOIN texts ta ON ta.id=b.text_a JOIN texts tb ON tb.id=b.text_b WHERE b.fast=0 GROUP BY 1, 2")}
    rmap = quick_ratings(c)
    vscore = {}

    def vpair(va, vb):
        """写法这一对的分：比得越少、两边分数越接近（4p(1-p)，0~1），越值得再比。每对只算一次。"""
        k = _key(va, vb)
        if k not in vscore:
            p = win_prob(rmap.get(va, BASE), rmap.get(vb, BASE))
            vscore[k] = 1.5 / (1 + vpair_votes.get(k, 0) / 5) + 4 * p * (1 - p)
        return vscore[k]

    cands = []
    for prem, ts in by_prem.items():
        for x, (a, va) in enumerate(ts):
            for b, vb in ts[x + 1:]:
                k = _key(a, b)
                if va == vb or k in voted:
                    continue
                score = 1.0 / (1 + pair_votes.get(k, 0)) + vpair(va, vb) - 0.8 * ((a in seen) + (b in seen))
                cands.append((score, prem, a, b))
    # 避免连续两场同一个情境；但只有上一个情境还剩能比的，就还发它，不能误报“已经比完了”
    cands = [x for x in cands if x[1] != last_premise] or cands
    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    _, prem, x, y = rng.choice(cands[:8])                     # 在最好的几组里随机挑，避免大家都读同一对
    return prem, x, y
