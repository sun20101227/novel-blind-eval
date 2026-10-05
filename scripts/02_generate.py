"""抽样章节位置 → 反推本章要点 → 各生成器写 AI 版本，和真人原文放在一起。

  # 评测集（盲评用的考卷）：从 eval 书里抽 100 个位置
  python scripts/02_generate.py --split eval --n 100
  # 训练用对照组（真人 vs AI，用于 DPO）：从 train 书里抽
  python scripts/02_generate.py --split train --n 2000
  # 只给训练书的每一章反推要点（SFT 数据用，不生成正文）
  python scripts/02_generate.py --split train --beats-only

输出：data/gen/<split>.jsonl，每行一个位置：
  {item_id, book, idx, context, beats, target_chars,
   candidates: [{cid, source: "human" | "<生成器名>", text}]}
支持断点续跑：已存在的 item_id 会跳过。
"""
import argparse
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import (
    DATA, append_jsonl, build_beats_messages, build_write_messages, chat, load_config,
    normalize_text, read_jsonl, tail_chars, trim_to_chars,
)

_lock = threading.Lock()


def load_books(split):
    index = json.loads((DATA / "books" / "index.json").read_text(encoding="utf-8"))
    return {
        name: read_jsonl(DATA / "books" / f"{name}.jsonl")
        for name, meta in index.items() if meta["split"] == split
    }


def beats_cache(book):
    return {r["idx"]: r["beats"] for r in read_jsonl(DATA / "beats" / f"{book}.jsonl")}


def get_beats(cfg, cache, book, ch):
    if ch["idx"] in cache:
        return cache[ch["idx"]]
    ep = cfg["endpoints"][cfg["beats_model"]]
    beats = chat(ep, build_beats_messages(ch["text"][:8000]), temperature=0.2, max_tokens=600)
    with _lock:
        cache[ch["idx"]] = beats
        append_jsonl(DATA / "beats" / f"{book}.jsonl", {"idx": ch["idx"], "beats": beats})
    return beats


def build_item(cfg, book, chapters, idx, cache):
    ch = chapters[idx]
    prev = "\n".join(c["text"] for c in chapters[max(0, idx - 2): idx])
    context = tail_chars(prev, cfg["context_chars"])
    human = trim_to_chars(ch["text"], cfg["chapter_max_chars"])
    target = len(human)
    beats = get_beats(cfg, cache, book, ch)

    cands = [{"source": "human", "text": human}]
    for g in cfg["generators"]:
        ep = cfg["endpoints"][g["endpoint"]]
        for _ in range(g.get("versions", 1)):
            text = chat(ep, build_write_messages(context, beats, target),
                        temperature=g.get("temperature", 0.9), max_tokens=int(target * 2.5))
            text = trim_to_chars(normalize_text(text), int(target * 1.1))
            cands.append({"source": g["name"], "text": text})

    random.shuffle(cands)  # 候选顺序打乱，cid 不泄露来源
    for i, c in enumerate(cands):
        c["cid"] = f"{book}#{idx}#{i}"
    return {
        "item_id": f"{book}#{idx}", "book": book, "idx": idx,
        "context": context, "beats": beats, "target_chars": target, "candidates": cands,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["train", "eval"], required=True)
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--beats-only", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    cfg = load_config()
    books = load_books(args.split)
    if not books:
        raise SystemExit(f"没有 {args.split} 书目，先跑 01_prepare.py")
    caches = {b: beats_cache(b) for b in books}

    with ThreadPoolExecutor(args.workers) as pool:
        if args.beats_only:
            futs = [pool.submit(get_beats, cfg, caches[b], b, ch)
                    for b, chs in books.items() for ch in chs]
            for i, f in enumerate(as_completed(futs), 1):
                f.result()
                if i % 50 == 0:
                    print(f"要点 {i}/{len(futs)}")
            return

        # 跳过开头 3 章（前文不足），按书均匀抽样
        rng = random.Random(args.seed)
        positions = [(b, i) for b, chs in books.items() for i in range(3, len(chs))]
        rng.shuffle(positions)
        out = DATA / "gen" / f"{args.split}.jsonl"
        done = {r["item_id"] for r in read_jsonl(out)}
        todo = [(b, i) for b, i in positions if f"{b}#{i}" not in done][: max(0, args.n - len(done))]
        print(f"已有 {len(done)}，本次生成 {len(todo)}")

        futs = {pool.submit(build_item, cfg, b, books[b], i, caches[b]): (b, i) for b, i in todo}
        for k, f in enumerate(as_completed(futs), 1):
            try:
                item = f.result()
            except Exception as e:  # 单条失败不影响整体
                print(f"[失败] {futs[f]}: {e}")
                continue
            with _lock:
                append_jsonl(out, item)
            print(f"{k}/{len(todo)} {item['item_id']}")


if __name__ == "__main__":
    main()
