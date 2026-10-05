"""用 LLM 评审跑同样的配对，和人工盲评对比，算一致率；并输出各生成器的识破率报告。

  python scripts/03_judge.py            # 评审所有已被人评过的配对 + 打印报告
  python scripts/03_judge.py --report   # 只打印报告

一致率（评审选的“更想读” == 人工多数票）到 75% 以上，评审才可以用来做“生成 N 选 1”和
给 DPO 自动造配对；不够就看 data/eval/disagreements.jsonl，据此改 common.py 里的 JUDGE_PROMPT。
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from common import (
    DATA, build_judge_messages, chat, load_config, parse_json_reply, read_jsonl, write_jsonl,
)

ITEMS = DATA / "gen" / "eval.jsonl"
HUMAN = DATA / "eval" / "judgments.jsonl"
LLM = DATA / "eval" / "llm_judgments.jsonl"


def key(j):
    return (j["item_id"], *sorted((j["a_cid"], j["b_cid"])))


def winner_cid(j, field):
    v = j[field]
    return j[f"{v.lower()}_cid"] if v in ("A", "B") else None


def run_llm(cfg, workers):
    items = {it["item_id"]: it for it in read_jsonl(ITEMS)}
    done = {key(j) for j in read_jsonl(LLM)}
    todo = {key(j): j for j in read_jsonl(HUMAN) if key(j) not in done}
    ep = cfg["endpoints"][cfg["judge_model"]]

    def one(j):
        it = items[j["item_id"]]
        text = {c["cid"]: c for c in it["candidates"]}
        a, b = j["a_cid"], j["b_cid"]
        r = parse_json_reply(chat(ep, build_judge_messages(it["context"], text[a]["text"], text[b]["text"]),
                                  temperature=0.0, max_tokens=1500))
        return {"item_id": j["item_id"], "a_cid": a, "b_cid": b,
                "a_source": text[a]["source"], "b_source": text[b]["source"],
                "ai_guess": r.get("ai_guess"), "prefer": r.get("prefer"),
                "tells": r.get("tells", []), "reason": r.get("reason", "")}

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(lambda j: _safe(one, j), todo.values()))
    write_jsonl(LLM, read_jsonl(LLM) + [r for r in results if r])
    print(f"LLM 评审新增 {sum(1 for r in results if r)} 条")


def _safe(fn, x):
    try:
        return fn(x)
    except Exception as e:
        print(f"[失败] {x['item_id']}: {e}")
        return None


def detect_stats(js):
    """按生成器统计：真人 vs AI 配对中，AI 被识破的比例、读者更爱真人的比例。"""
    by_gen = defaultdict(Counter)
    for j in js:
        srcs = {"A": j["a_source"], "B": j["b_source"]}
        if "human" not in srcs.values() or srcs["A"] == srcs["B"]:
            continue
        gen = srcs["A"] if srcs["B"] == "human" else srcs["B"]
        c = by_gen[gen]
        c["n"] += 1
        c["caught"] += j["ai_guess"] in srcs and srcs[j["ai_guess"]] != "human"
        c["prefer_human"] += j["prefer"] in srcs and srcs[j["prefer"]] == "human"
    return by_gen


def report():
    human = read_jsonl(HUMAN)
    llm = {key(j): j for j in read_jsonl(LLM)}
    print(f"\n人工评审 {len(human)} 条，评审人: {dict(Counter(j['rater'] for j in human))}")

    print("\n== 识破率（人工，越低说明 AI 越像真人）==")
    for gen, c in detect_stats(human).items():
        print(f"  {gen:20s} n={c['n']:4d}  识破 {c['caught'] / c['n']:.0%}  更爱真人 {c['prefer_human'] / c['n']:.0%}")

    # 人工多数票 vs LLM
    votes = defaultdict(Counter)
    for j in human:
        w = winner_cid(j, "prefer")
        if w:
            votes[key(j)][w] += 1
    agree = total = 0
    disagreements = []
    for k, v in votes.items():
        if k not in llm:
            continue
        (top, n), *rest = v.most_common() + [(None, 0)]
        if rest and rest[0][1] == n:
            continue  # 人自己平票，跳过
        lw = winner_cid(llm[k], "prefer")
        total += 1
        if lw == top:
            agree += 1
        else:
            disagreements.append({**llm[k], "human_winner": top, "human_votes": dict(v)})
    if total:
        print(f"\n== LLM 评审与人工一致率: {agree}/{total} = {agree / total:.0%} ==")
        write_jsonl(DATA / "eval" / "disagreements.jsonl", disagreements)
        print("  分歧样本已写入 data/eval/disagreements.jsonl")

    # 高频露馅片段 → 禁用词候选
    quotes = Counter()
    for j in human:
        for t in j.get("tells", []):
            q = t["quote"].strip()
            if 2 <= len(q) <= 20:
                quotes[q] += 1
    if quotes:
        print("\n== 被标记最多的短片段（禁用词候选）==")
        for q, n in quotes.most_common(30):
            print(f"  {n:3d}  {q}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if not args.report:
        run_llm(load_config(), args.workers)
    report()


if __name__ == "__main__":
    main()
