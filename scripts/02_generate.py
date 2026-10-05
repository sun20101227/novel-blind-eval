"""抽样章节位置 → 反推本章要点 → 每个生成器（模型 + 提示词）各写一篇，和真人原文放在一起。

  # 评测集：从 eval 书里抽 100 个位置，每个生成器各写一篇
  python scripts/02_generate.py --split eval --n 100
  # 新写了一版提示词、加进 config 的 generators 后再跑一次：
  # 已有位置会自动补上新生成器的版本，不用重新抽样
  python scripts/02_generate.py --split eval --n 100

输出：<数据目录>/gen/<split>.jsonl，每行一个位置：
  {item_id, book, idx, context, beats, target_chars,
   candidates: [{cid, source: "human" | "<生成器名>", text, banned_hits}]}

config 里一个生成器：
  {"name": "ds-v2", "endpoint": "deepseek", "prompt": "v2_continuation",
   "polish_prompt": "p1_deai",      # 可选：写完再用润色提示词改一遍
   "max_banned": 3,                  # 可选：禁用词命中超过这个数就重写（最多 2 次）
   "temperature": 0.9, "versions": 1}
"""
import argparse
import json
import random
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import (
    DATA, DEFAULT_WRITE_PROMPT, append_jsonl, banned_hits, build_beats_messages,
    build_polish_messages, build_write_messages, chat, load_banned_words, load_config,
    normalize_text, read_jsonl, tail_chars, trim_to_chars, write_jsonl,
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


def new_cid(item_id):
    # 随机 cid：评审人从 cid 看不出哪篇是真人、哪篇是后加的
    return f"{item_id}#{secrets.token_hex(3)}"


def generate_one(cfg, g, context, beats, target, words):
    ep = cfg["endpoints"][g["endpoint"]]
    best = None
    for _ in range(3 if g.get("max_banned") is not None else 1):
        text = chat(ep, build_write_messages(context, beats, target, g.get("prompt", DEFAULT_WRITE_PROMPT)),
                    temperature=g.get("temperature", 0.9), max_tokens=int(target * 2.5))
        if g.get("polish_prompt"):
            text = chat(ep, build_polish_messages(context, text, g["polish_prompt"]),
                        temperature=0.5, max_tokens=int(target * 2.5))
        text = trim_to_chars(normalize_text(text), int(target * 1.1))
        hits = banned_hits(text, words)
        if best is None or sum(hits.values()) < sum(best[1].values()):
            best = (text, hits)
        if g.get("max_banned") is None or sum(hits.values()) <= g["max_banned"]:
            break
    return best


def fill_item(cfg, item, words):
    """给已有位置补齐缺少的生成器版本。"""
    before = len(item["candidates"])
    for g in cfg["generators"]:
        for _ in range(g.get("versions", 1) - sum(c["source"] == g["name"] for c in item["candidates"])):
            text, hits = generate_one(cfg, g, item["context"], item["beats"], item["target_chars"], words)
            item["candidates"].append({"cid": new_cid(item["item_id"]), "source": g["name"],
                                       "text": text, "banned_hits": hits})
    return len(item["candidates"]) != before


def build_item(cfg, book, chapters, idx, cache, words):
    ch = chapters[idx]
    prev = "\n".join(c["text"] for c in chapters[max(0, idx - 2): idx])
    human = trim_to_chars(ch["text"], cfg["chapter_max_chars"])
    item_id = f"{book}#{idx}"
    item = {
        "item_id": item_id, "book": book, "idx": idx,
        "context": tail_chars(prev, cfg["context_chars"]),
        "beats": get_beats(cfg, cache, book, ch),
        "target_chars": len(human),
        "candidates": [{"cid": new_cid(item_id), "source": "human", "text": human,
                        "banned_hits": banned_hits(human, words)}],
    }
    fill_item(cfg, item, words)
    return item


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["train", "eval"], required=True)
    ap.add_argument("--n", type=int, default=100, help="位置总数（已有的也算）")
    ap.add_argument("--beats-only", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    cfg = load_config()
    words = load_banned_words()
    books = load_books(args.split)
    if not books:
        raise SystemExit(f"没有 {args.split} 书目，先跑 prepare")
    caches = {b: beats_cache(b) for b in books}
    out = DATA / "gen" / f"{args.split}.jsonl"
    print(f"数据目录: {DATA}")

    with ThreadPoolExecutor(args.workers) as pool:
        if args.beats_only:
            futs = [pool.submit(get_beats, cfg, caches[b], b, ch)
                    for b, chs in books.items() for ch in chs]
            for i, f in enumerate(as_completed(futs), 1):
                f.result()
                if i % 50 == 0:
                    print(f"要点 {i}/{len(futs)}")
            return

        # 1) 已有位置：补上新加入的生成器
        items = read_jsonl(out)
        futs = {pool.submit(fill_item, cfg, it, words): it for it in items}
        changed = 0
        for f in as_completed(futs):
            try:
                changed += f.result()
            except Exception as e:
                print(f"[补齐失败] {futs[f]['item_id']}: {e}")
        if changed:
            write_jsonl(out, items)
            print(f"已有位置补齐新生成器: {changed} 个")

        # 2) 新位置：跳过开头 3 章（前文不足）
        rng = random.Random(args.seed)
        positions = [(b, i) for b, chs in books.items() for i in range(3, len(chs))]
        rng.shuffle(positions)
        done = {it["item_id"] for it in items}
        todo = [(b, i) for b, i in positions if f"{b}#{i}" not in done][: max(0, args.n - len(done))]
        print(f"已有 {len(done)} 个位置，本次新增 {len(todo)}")

        futs = {pool.submit(build_item, cfg, b, books[b], i, caches[b], words): (b, i) for b, i in todo}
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
