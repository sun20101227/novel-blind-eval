"""盲评报告：按生成器（= 模型 + 提示词）比较，告诉你哪版提示词更好、问题出在哪。

  python nbe.py report           # 只看人工盲评结果
  python nbe.py report --llm     # 另外让 LLM 评审跑一遍同样的配对，算它和人工的一致率

报告同时写入 <数据目录>/reports/report_<时间>.md，方便发群里。

指标说明：
  识破率      真人 vs 该生成器时，AI 被认出来的比例。越低越像真人。
  更爱真人    真人 vs 该生成器时，读者更想读真人那篇的比例。越低越好。
  互评胜率    生成器之间直接对比（cross）时的胜率，平局算半场。比较两版提示词最直接的指标。
  禁用词/千字 生成文本里禁用词的密度。
"""
import argparse
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from common import (
    DATA, build_judge_messages, chat, load_config, parse_json_reply, read_jsonl, write_jsonl,
)

ITEMS = DATA / "gen" / "eval.jsonl"
HUMAN = DATA / "eval" / "judgments.jsonl"
LLM = DATA / "eval" / "llm_judgments.jsonl"
MIN_N = 10  # 样本少于这个数的结论不可靠，报告里会标出来


def key(j):
    return (j["item_id"], *sorted((j["a_cid"], j["b_cid"])))


def chosen_source(j, field):
    v = j.get(field)
    return j[f"{v.lower()}_source"] if v in ("A", "B") else None


def run_llm(cfg, workers):
    items = {it["item_id"]: it for it in read_jsonl(ITEMS)}
    done = {key(j) for j in read_jsonl(LLM)}
    todo = {key(j): j for j in read_jsonl(HUMAN) if key(j) not in done and j["item_id"] in items}
    ep = cfg["endpoints"][cfg["judge_model"]]

    def one(j):
        try:
            it = items[j["item_id"]]
            text = {c["cid"]: c for c in it["candidates"]}
            a, b = j["a_cid"], j["b_cid"]
            r = parse_json_reply(chat(ep, build_judge_messages(it["context"], text[a]["text"], text[b]["text"]),
                                      temperature=0.0, max_tokens=1500))
            return {"item_id": j["item_id"], "a_cid": a, "b_cid": b,
                    "a_source": text[a]["source"], "b_source": text[b]["source"],
                    "ai_guess": r.get("ai_guess"), "prefer": r.get("prefer"),
                    "tells": r.get("tells", []), "reason": r.get("reason", "")}
        except Exception as e:
            print(f"[失败] {j['item_id']}: {e}")
            return None

    with ThreadPoolExecutor(workers) as pool:
        results = [r for r in pool.map(one, todo.values()) if r]
    write_jsonl(LLM, read_jsonl(LLM) + results)
    print(f"LLM 评审新增 {len(results)} 条")


def pct(a, n):
    return f"{a / n:.0%}" if n else "-"


def flag(n):
    return "" if n >= MIN_N else " ⚠样本少"


def build_report(with_llm):
    human = read_jsonl(HUMAN)
    items = read_jsonl(ITEMS)
    L = []
    L.append(f"# 盲评报告 {time.strftime('%Y-%m-%d %H:%M')}\n")
    L.append(f"人工评审 {len(human)} 条；评审人：{dict(Counter(j['rater'] for j in human))}\n")

    # ---- 真人 vs 生成器 ----
    det = defaultdict(Counter)
    for j in human:
        if j.get("kind", "human_vs_ai" if "human" in (j["a_source"], j["b_source"]) else "") != "human_vs_ai":
            continue
        gen = j["b_source"] if j["a_source"] == "human" else j["a_source"]
        c = det[gen]
        c["n"] += 1
        g = chosen_source(j, "ai_guess")
        c["caught"] += g is not None and g != "human"
        c["prefer_human"] += chosen_source(j, "prefer") == "human"

    # ---- 生成器互评 ----
    wins = defaultdict(lambda: defaultdict(float))
    games = defaultdict(lambda: defaultdict(int))
    for j in human:
        s1, s2 = j["a_source"], j["b_source"]
        if "human" in (s1, s2) or s1 == s2:
            continue
        w = chosen_source(j, "prefer")
        for x, y in ((s1, s2), (s2, s1)):
            games[x][y] += 1
            wins[x][y] += 1.0 if w == x else 0.5 if w is None else 0.0

    # ---- 禁用词密度 ----
    banned = defaultdict(lambda: [0, 0])  # source -> [hits, chars]
    for it in items:
        for c in it["candidates"]:
            banned[c["source"]][0] += sum(c.get("banned_hits", {}).values())
            banned[c["source"]][1] += len(c["text"])

    gens = sorted(set(det) | set(games) | {s for s in banned if s != "human"})
    L.append("## 各生成器总览\n")
    L.append("| 生成器 | 真人对比样本 | 识破率 ↓ | 更爱真人 ↓ | 互评胜率 ↑ | 禁用词/千字 ↓ |")
    L.append("|---|---|---|---|---|---|")
    for g in gens:
        c = det[g]
        tw, tg = sum(wins[g].values()), sum(games[g].values())
        h, ch = banned[g]
        L.append(f"| {g} | {c['n']}{flag(c['n'])} | {pct(c['caught'], c['n'])} | {pct(c['prefer_human'], c['n'])} "
                 f"| {pct(tw, tg)}（{tg} 场） | {h / ch * 1000:.2f} |" if ch else
                 f"| {g} | {c['n']} | - | - | - | - |")
    h, ch = banned["human"]
    if ch:
        L.append(f"| *真人原文（参照）* | | | | | {h / ch * 1000:.2f} |")

    if any(games.values()):
        L.append("\n## 互评对阵（行 vs 列，行的胜率）\n")
        L.append("| | " + " | ".join(gens) + " |")
        L.append("|---" * (len(gens) + 1) + "|")
        for x in gens:
            row = [f"{pct(wins[x][y], games[x][y])}（{games[x][y]}）" if games[x][y] else "-" for y in gens]
            L.append(f"| {x} | " + " | ".join(row) + " |")

    # ---- 每个生成器被标记的问题 ----
    L.append("\n## 各生成器被标记的问题（人工划出的露馅句）\n")
    tells_by = defaultdict(list)
    for j in human:
        for t in j.get("tells", []):
            src = j.get(f"{t.get('side', '').lower()}_source")
            if src and src != "human":
                tells_by[src].append(t)
        if j.get("comment"):
            for s in {j["a_source"], j["b_source"]} - {"human"}:
                tells_by[s].append({"quote": "", "comment": j["comment"]})
    for g in gens:
        ts = tells_by.get(g, [])
        L.append(f"### {g}（{len(ts)} 条）\n")
        quotes = Counter(t["quote"].strip() for t in ts if 2 <= len(t.get("quote", "").strip()) <= 20)
        if quotes:
            L.append("高频短片段（禁用词候选）：" + "、".join(f"{q}×{n}" for q, n in quotes.most_common(15)) + "\n")
        for t in ts[-10:]:
            q = t.get("quote", "")[:50]
            L.append(f"- {'“' + q + '” ' if q else ''}{t.get('comment', '')}")
        L.append("")

    # ---- LLM 评审一致率 ----
    if with_llm:
        llm = {key(j): j for j in read_jsonl(LLM)}
        votes = defaultdict(Counter)
        for j in human:
            w = j.get(f"{j['prefer'].lower()}_cid") if j["prefer"] in ("A", "B") else None
            if w:
                votes[key(j)][w] += 1
        agree = total = 0
        disagreements = []
        for k, v in votes.items():
            if k not in llm:
                continue
            ranked = v.most_common()
            if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
                continue
            lj = llm[k]
            lw = lj.get(f"{lj['prefer'].lower()}_cid") if lj.get("prefer") in ("A", "B") else None
            total += 1
            if lw == ranked[0][0]:
                agree += 1
            else:
                disagreements.append({**lj, "human_winner": ranked[0][0], "human_votes": dict(v)})
        write_jsonl(DATA / "eval" / "disagreements.jsonl", disagreements)
        L.append(f"## LLM 评审与人工一致率：{agree}/{total} = {pct(agree, total)}\n")
        L.append("达到 75% 以上才建议用 LLM 评审代替人工筛选；分歧样本见 eval/disagreements.jsonl。\n")

    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="同时运行 LLM 评审")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if args.llm:
        run_llm(load_config(), args.workers)
    md = build_report(args.llm)
    out = DATA / "reports" / f"report_{time.strftime('%Y%m%d_%H%M%S')}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n报告已保存: {out}")


if __name__ == "__main__":
    main()
