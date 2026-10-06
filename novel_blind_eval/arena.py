"""擂台：两两对战的配对和排名。

和 Chatbot Arena 一样是“两篇并排盲读、选更好的一篇”，针对小说盲测做了这些改动：
- 同情境配对：两篇永远来自同一个情境（续写情境就是同一段前文、同一段剧情），只比文笔。
- 真人锚定：用 Bradley-Terry 模型算分（和顺序无关，比在线 Elo 稳），真人作者固定在 1000 分，
  每种写法都能换算成“对真人的预测胜率”，50% 就是和真人打平。
- 主动配对：优先发“两边分数接近、这对写法对战还少、这两篇还没比过”的组合，同样的票数信息量更大。
- 揭晓不污染：投票后揭晓两边是谁，但揭晓过的文章不会再发给这位读者。
- 质量控制：读得太快的票不计分；统计左边胜率，检查有没有“总选左边”的位置偏差。
"""
import math
import random
import threading
from collections import Counter, defaultdict

from . import config, db

BASE = 1000.0
_cache = {}
_cache_lock = threading.Lock()


# ------------------------------------------------------------------ 评分

def fit_bt(games, players, iters=300, tol=1e-7):
    """Bradley-Terry（MM 算法）。games: [(i, j, s)]，s 是 i 的得分（1 胜 / 0.5 平 / 0 负）。
    每对交过手的写法之间加半场虚拟平局做平滑，避免全胜/全负时分数发散。返回 {写法: 强度}。"""
    wins = defaultdict(float)
    n = defaultdict(float)                       # (i, j) 对局数，i < j
    for i, j, s in games:
        wins[i] += s
        wins[j] += 1 - s
        n[(min(i, j), max(i, j))] += 1
    for k in list(n):
        n[k] += 1.0
        wins[k[0]] += 0.5
        wins[k[1]] += 0.5
    opp = defaultdict(list)
    for (i, j), m in n.items():
        opp[i].append((j, m))
        opp[j].append((i, m))
    p = {x: 1.0 for x in players if x in opp}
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


def to_rating(p, anchor):
    """强度 → Elo 式分数。有真人时真人 = 1000，否则平均 = 1000。"""
    r = {k: 400 * math.log10(v) for k, v in p.items()}
    shift = BASE - (r[anchor] if anchor in r else (sum(r.values()) / len(r) if r else 0))
    return {k: v + shift for k, v in r.items()}


def win_prob(ra, rb):
    return 1 / (1 + 10 ** ((rb - ra) / 400))


def _games(rows):
    """对战记录 → BT 的对局。“两篇都不行”按平局算（和 Arena 一样），另外单独统计。"""
    out = []
    for r in rows:
        va, vb = r["va"], r["vb"]
        if va == vb:
            continue
        s = {"a": 1.0, "b": 0.0}.get(r["winner"], 0.5)
        out.append((va, vb, s))
    return out


def standings(c, genre=""):
    """擂台排行榜。按 (对战数, 最后一场, 写法状态, 题材) 缓存，bootstrap 只在有新票时重算。"""
    key = (genre,) + tuple(c.execute(
        "SELECT (SELECT COUNT(*) FROM battles), (SELECT MAX(id) FROM battles), "
        "(SELECT group_concat(id || status || name, '|') FROM variants)").fetchone())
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
         "WHERE " + db.pool(c, "va_") + " AND " + db.pool(c, "vb_") + " AND ta.archived=0 AND tb.archived=0"
         + (" AND p.genre=?" if genre else ""))
    return [dict(r) for r in c.execute(q, (genre,) if genre else ())]


def _standings(c, genre):
    vs = {r["id"]: dict(r) for r in c.execute(
        "SELECT id, kind, name, description, author FROM variants v WHERE " + db.pool(c))}
    rows = _battle_rows(c, genre)
    counted = [r for r in rows if not r["fast"]]
    games = _games(counted)
    players = set(vs)
    human = next((i for i, v in vs.items() if v["kind"] == "human"), None)
    p = fit_bt(games, players)
    rating = to_rating(p, human)

    # bootstrap：重新抽样对战，估计每种写法分数和名次的大致范围
    boots = defaultdict(list)
    ranks = defaultdict(list)
    if len(games) >= 10:
        rng = random.Random(7)
        for _ in range(120):
            sample = [games[rng.randrange(len(games))] for _ in games]
            rb = to_rating(fit_bt(sample, players, iters=120, tol=1e-5), human)
            order = sorted(rb, key=lambda k: -rb[k])
            for k, v in rb.items():
                boots[k].append(v)
                ranks[k].append(order.index(k) + 1)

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
            out.append(dict(id=vid, name=v["name"], kind=v["kind"], description=v["description"], rating=None, battles=0))
            continue
        s = st[vid]
        item = dict(id=vid, name=v["name"], kind=v["kind"], description=v["description"], author=v["author"],
                    rating=round(rating[vid], 1), battles=s["battles"],
                    win_rate=(s["win"] + 0.5 * s["tie"]) / s["battles"] if s["battles"] else None,
                    bad_rate=s["bad"] / s["battles"] if s["battles"] else None,
                    detect_rate=s["caught"] / s["guessed"] if s["guessed"] else None, detect_n=s["guessed"])
        if boots.get(vid):
            b = sorted(boots[vid])
            rk = sorted(ranks[vid])
            item["ci"] = [round(b[int(0.025 * len(b))], 1), round(b[int(0.975 * len(b)) - 1], 1)]
            item["rank_range"] = [rk[int(0.025 * len(rk))], rk[int(0.975 * len(rk)) - 1]]
        if human in rating and vid != human:
            item["p_beat_human"] = win_prob(rating[vid], rating[human])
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
        participants=len({r["participant_id"] for r in rows}),
        anchored=human in rating,                   # False：还没有真人参与的对战，暂时以平均分为 1000
        left_win_rate=sum(r["winner"] == "a" for r in decisive) / len(decisive) if decisive else None,
        min_seconds=config.ARENA_MIN_SECONDS))


# ------------------------------------------------------------------ 配对

def quick_ratings(c):
    """配对用的分数：只拟合一次、不做 bootstrap，按对战数缓存。"""
    key = ("quick",) + tuple(c.execute("SELECT COUNT(*), MAX(id) FROM battles").fetchone())
    with _cache_lock:
        if _cache.get("\0quick", (None,))[0] == key:
            return _cache["\0quick"][1]
    vs = {r["id"]: r["kind"] for r in c.execute("SELECT id, kind FROM variants v WHERE " + db.pool(c))}
    human = next((i for i, k in vs.items() if k == "human"), None)
    value = to_rating(fit_bt(_games([r for r in _battle_rows(c) if not r["fast"]]), set(vs)), human)
    with _cache_lock:
        _cache["\0quick"] = (key, value)
    return value


def pick(c, pid, last_premise=None, rng=random):
    """给这位读者挑下一场对战。返回 (premise_id, text_x, text_y) 或 None。"""
    texts = [dict(r) for r in c.execute(
        "SELECT t.id, t.premise_id, t.variant_id FROM texts t JOIN variants v ON v.id=t.variant_id "
        "WHERE t.active=1 AND " + db.pool(c) + " AND t.premise_id IS NOT NULL")]
    mine = c.execute("SELECT text_a, text_b FROM battles WHERE participant_id=?", (pid,)).fetchall()
    seen = {x for r in mine for x in (r["text_a"], r["text_b"])}
    revealed = db.revealed_texts(c, pid)                       # 擂台和单篇打分里揭晓过的，都不再给他看
    texts = [t for t in texts if t["id"] not in revealed]
    by_prem = defaultdict(list)
    for t in texts:
        by_prem[t["premise_id"]].append(t)

    pair_votes = Counter()
    vpair_votes = Counter()
    for r in c.execute("SELECT b.text_a, b.text_b, ta.variant_id va, tb.variant_id vb FROM battles b "
                       "JOIN texts ta ON ta.id=b.text_a JOIN texts tb ON tb.id=b.text_b WHERE b.fast=0"):
        pair_votes[frozenset((r["text_a"], r["text_b"]))] += 1
        vpair_votes[frozenset((r["va"], r["vb"]))] += 1
    rmap = quick_ratings(c)
    voted = {frozenset((r["text_a"], r["text_b"])) for r in mine}

    cands = []
    for prem, ts in by_prem.items():
        if prem == last_premise and len(by_prem) > 1:
            continue                                         # 避免连续两场同一个情境
        for x in range(len(ts)):
            for y in range(x + 1, len(ts)):
                a, b = ts[x], ts[y]
                if a["variant_id"] == b["variant_id"] or frozenset((a["id"], b["id"])) in voted:
                    continue
                vp = frozenset((a["variant_id"], b["variant_id"]))
                ra, rb = rmap.get(a["variant_id"], BASE), rmap.get(b["variant_id"], BASE)
                close = 4 * win_prob(ra, rb) * (1 - win_prob(ra, rb))          # 0~1，越接近越有信息量
                score = (1.0 / (1 + pair_votes[frozenset((a["id"], b["id"]))])
                         + 1.5 / (1 + vpair_votes[vp] / 5)
                         + 1.0 * close
                         - 0.8 * ((a["id"] in seen) + (b["id"] in seen)))
                cands.append((score, prem, a["id"], b["id"]))
    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    _, prem, x, y = rng.choice(cands[:8])                     # 在最好的几组里随机挑，避免大家都读同一对
    return prem, x, y
