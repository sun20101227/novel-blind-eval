"""清洗 + 切章 + 划分训练/评测书目。

输入：data/raw/*.txt（一本书一个文件，文件名即书名，UTF-8 或 GBK 均可）
输出：data/books/<书名>.jsonl   每行一章 {book, idx, title, text, chars}
      data/books/index.json      {书名: {split, chapters, chars}}

划分规则：整本书为单位划分，评测书绝不进训练集（防止模型背原文导致识破率虚低）。
  python scripts/01_prepare.py --eval-books 书A 书B
  python scripts/01_prepare.py --eval-ratio 0.2
"""
import argparse
import json
import random
import re

from common import DATA, normalize_text, write_jsonl

CHAPTER_RE = re.compile(
    r"^\s*(第[0-9零一二三四五六七八九十百千万两]+[章节回卷][^\n]{0,40}|Chapter\s*\d+[^\n]{0,40})\s*$",
    re.M,
)
MIN_CHAPTER_CHARS = 800  # 太短的多半是请假条/感言


def decode(raw: bytes):
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def split_chapters(text):
    marks = list(CHAPTER_RE.finditer(text))
    chapters = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = normalize_text(text[m.end():end])
        if len(body) >= MIN_CHAPTER_CHARS:
            chapters.append((m.group(1).strip(), body))
    return chapters


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-books", nargs="*", default=[])
    ap.add_argument("--eval-ratio", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    raw_dir = DATA / "raw"
    files = sorted(raw_dir.glob("*.txt"))
    if not files:
        raise SystemExit(f"{raw_dir} 下没有 txt 文件")

    books = {}
    for f in files:
        chapters = split_chapters(decode(f.read_bytes()))
        if len(chapters) < 10:
            print(f"[跳过] {f.stem}: 只切出 {len(chapters)} 章，检查章节标题格式")
            continue
        rows = [
            {"book": f.stem, "idx": i, "title": t, "text": body, "chars": len(body)}
            for i, (t, body) in enumerate(chapters)
        ]
        write_jsonl(DATA / "books" / f"{f.stem}.jsonl", rows)
        books[f.stem] = {"chapters": len(rows), "chars": sum(r["chars"] for r in rows)}
        print(f"{f.stem}: {len(rows)} 章, {books[f.stem]['chars'] / 1e4:.1f} 万字")

    names = sorted(books)
    if args.eval_books:
        missing = set(args.eval_books) - set(names)
        if missing:
            raise SystemExit(f"找不到评测书: {missing}")
        eval_set = set(args.eval_books)
    else:
        random.Random(args.seed).shuffle(names)
        eval_set = set(names[: max(1, round(len(names) * args.eval_ratio))])
    for name in books:
        books[name]["split"] = "eval" if name in eval_set else "train"

    (DATA / "books" / "index.json").write_text(
        json.dumps(books, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for split in ("train", "eval"):
        sel = [n for n in books if books[n]["split"] == split]
        total = sum(books[n]["chars"] for n in sel)
        print(f"[{split}] {len(sel)} 本, {total / 1e4:.1f} 万字: {', '.join(sel)}")


if __name__ == "__main__":
    main()
