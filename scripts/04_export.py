"""导出训练数据（TRL 对话格式，unsloth / LLaMA-Factory 都能直接用）。

  python scripts/04_export.py

产出：
  data/train/sft.jsonl   训练书每一章：前文 + 要点 → 真人原文           （学文风）
  data/train/dpo.jsonl   ① 训练书：真人原文(chosen) vs AI 版本(rejected)   （量大，免人工）
                         ② 盲评：AI vs AI 中人工多数票胜出的一方(chosen)    （量小，最值钱）

注意：评测书的真人原文永远不进训练集。②只取“AI vs AI”的配对；用过的评测位置在下一轮
盲评中不要再用来算识破率（02_generate.py 追加新位置即可）。
"""
import argparse
import json
import random
from collections import Counter, defaultdict

from common import DATA, build_write_messages, read_jsonl, tail_chars, trim_to_chars, write_jsonl


def load_cfg_numbers():
    cfg = json.loads((DATA.parent / "config.json").read_text(encoding="utf-8"))
    return cfg["context_chars"], cfg["chapter_max_chars"]


def export_sft(context_chars, max_chars):
    index = json.loads((DATA / "books" / "index.json").read_text(encoding="utf-8"))
    rows = []
    for book, meta in index.items():
        if meta["split"] != "train":
            continue
        chapters = read_jsonl(DATA / "books" / f"{book}.jsonl")
        beats = {r["idx"]: r["beats"] for r in read_jsonl(DATA / "beats" / f"{book}.jsonl")}
        for i in range(3, len(chapters)):
            if i not in beats:
                continue
            prev = "\n".join(c["text"] for c in chapters[i - 2: i])
            target = trim_to_chars(chapters[i]["text"], max_chars)
            msgs = build_write_messages(tail_chars(prev, context_chars), beats[i], len(target))
            # prompt/completion 格式：TRL 默认只在 completion（正文）上算 loss
            rows.append({"prompt": msgs, "completion": [{"role": "assistant", "content": target}]})
    return rows


def dpo_row(item, chosen, rejected, origin):
    msgs = build_write_messages(item["context"], item["beats"], item["target_chars"])
    return {"prompt": msgs,
            "chosen": [{"role": "assistant", "content": chosen}],
            "rejected": [{"role": "assistant", "content": rejected}],
            "origin": origin}


def export_dpo(min_votes):
    rows = []
    # ① 训练书：真人 > AI
    for it in read_jsonl(DATA / "gen" / "train.jsonl"):
        human = next(c for c in it["candidates"] if c["source"] == "human")
        for c in it["candidates"]:
            if c["source"] != "human":
                rows.append(dpo_row(it, human["text"], c["text"], "human_vs_ai"))

    # ② 盲评 AI vs AI：人工多数票
    items = {it["item_id"]: it for it in read_jsonl(DATA / "gen" / "eval.jsonl")}
    votes = defaultdict(Counter)
    for j in read_jsonl(DATA / "eval" / "judgments.jsonl"):
        if "human" in (j["a_source"], j["b_source"]):
            continue
        pair = (j["item_id"], *sorted((j["a_cid"], j["b_cid"])))
        if j["prefer"] in ("A", "B"):
            votes[pair][j[f"{j['prefer'].lower()}_cid"]] += 1
    for (item_id, c1, c2), v in votes.items():
        win, n = v.most_common(1)[0]
        lose = c2 if win == c1 else c1
        if n >= min_votes and n > v[lose]:
            text = {c["cid"]: c["text"] for c in items[item_id]["candidates"]}
            rows.append(dpo_row(items[item_id], text[win], text[lose], "ai_vs_ai_human_pref"))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-votes", type=int, default=2, help="AI vs AI 配对至少几票才算数")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    ctx, mx = load_cfg_numbers()
    sft = export_sft(ctx, mx)
    dpo = export_dpo(args.min_votes)
    random.Random(args.seed).shuffle(sft)
    random.Random(args.seed).shuffle(dpo)
    write_jsonl(DATA / "train" / "sft.jsonl", sft)
    write_jsonl(DATA / "train" / "dpo.jsonl", dpo)
    chars = sum(len(r["completion"][0]["content"]) for r in sft)
    print(f"SFT {len(sft)} 条（目标正文 {chars / 1e4:.0f} 万字）→ data/train/sft.jsonl")
    print(f"DPO {len(dpo)} 条 {dict(Counter(r['origin'] for r in dpo))} → data/train/dpo.jsonl")


if __name__ == "__main__":
    main()
