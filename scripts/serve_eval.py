"""盲评服务器（纯标准库）。群友用浏览器打开即可评，结果写入 data/eval/judgments.jsonl。

  python scripts/serve_eval.py --port 8765
  本机打开 http://localhost:8765 ；局域网内其他人用 http://<本机IP>:8765
  外网的群友需要用内网穿透工具把端口映射出去。

配对策略：每个位置里抽两篇候选；约一半是“真人 vs AI”（测识破率），
一半是“AI vs AI”（最有价值的 DPO 数据）。优先发评得少的配对，同一个人不会重复评同一对。
"""
import argparse
import json
import random
import threading
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from pathlib import Path

from common import DATA, ROOT, append_jsonl, read_jsonl

ITEMS_PATH = DATA / "gen" / "eval.jsonl"
JUDG_PATH = DATA / "eval" / "judgments.jsonl"
PAGE = ROOT / "web" / "index.html"
TARGET_PER_PAIR = 3  # 每对最多需要几个人评

lock = threading.Lock()
items = {}
pairs = []          # (item_id, cid1, cid2, kind)
pair_count = Counter()
rater_seen = defaultdict(set)


def pair_key(item_id, c1, c2):
    return (item_id, *sorted((c1, c2)))


def load():
    for it in read_jsonl(ITEMS_PATH):
        items[it["item_id"]] = it
        by_cid = {c["cid"]: c for c in it["candidates"]}
        for c1, c2 in combinations(by_cid, 2):
            human = "human" in (by_cid[c1]["source"], by_cid[c2]["source"])
            pairs.append((it["item_id"], c1, c2, "human_vs_ai" if human else "ai_vs_ai"))
    for j in read_jsonl(JUDG_PATH):
        k = pair_key(j["item_id"], j["a_cid"], j["b_cid"])
        pair_count[k] += 1
        rater_seen[j["rater"]].add(k)


def next_task(rater):
    with lock:
        avail = [p for p in pairs
                 if pair_key(*p[:3]) not in rater_seen[rater] and pair_count[pair_key(*p[:3])] < TARGET_PER_PAIR]
        if not avail:
            return None
        kind = random.choice(["human_vs_ai", "ai_vs_ai"])
        pool = [p for p in avail if p[3] == kind] or avail
        low = min(pair_count[pair_key(*p[:3])] for p in pool)
        item_id, c1, c2, _ = random.choice([p for p in pool if pair_count[pair_key(*p[:3])] == low])
    it = items[item_id]
    a, b = random.sample([c1, c2], 2)
    text = {c["cid"]: c["text"] for c in it["candidates"]}
    return {"item_id": item_id, "context": it["context"],
            "a": {"cid": a, "text": text[a]}, "b": {"cid": b, "text": text[b]}}


def record(j):
    it = items[j["item_id"]]
    src = {c["cid"]: c["source"] for c in it["candidates"]}
    j["a_source"], j["b_source"] = src[j["a_cid"]], src[j["b_cid"]]
    k = pair_key(j["item_id"], j["a_cid"], j["b_cid"])
    with lock:
        if k in rater_seen[j["rater"]]:
            return
        rater_seen[j["rater"]].add(k)
        pair_count[k] += 1
        append_jsonl(JUDG_PATH, j)


def stats():
    js = read_jsonl(JUDG_PATH)
    hva = [j for j in js if "human" in (j["a_source"], j["b_source"])]
    caught = sum(1 for j in hva
                 if j["ai_guess"] in ("A", "B") and j[f"{j['ai_guess'].lower()}_source"] != "human")
    prefer_human = sum(1 for j in hva
                       if j["prefer"] in ("A", "B") and j[f"{j['prefer'].lower()}_source"] == "human")
    return {
        "judgments": len(js),
        "raters": dict(Counter(j["rater"] for j in js)),
        "human_vs_ai": len(hva),
        "detect_rate": round(caught / len(hva), 3) if hva else None,
        "prefer_human_rate": round(prefer_human / len(hva), 3) if hva else None,
        "pairs_total": len(pairs),
        "pairs_done": sum(1 for p in pairs if pair_count[pair_key(*p[:3])] >= TARGET_PER_PAIR),
    }


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        if path == "/":
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/task":
            from urllib.parse import unquote
            rater = unquote(params.get("rater", "")).strip()
            if not rater:
                return self._send(400, {"error": "缺少评审人"})
            self._send(200, next_task(rater) or {"done": True})
        elif path == "/api/stats":
            self._send(200, stats())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/judge":
            return self._send(404, {"error": "not found"})
        j = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        required = {"rater", "item_id", "a_cid", "b_cid", "ai_guess", "prefer"}
        if not required <= j.keys() or j["item_id"] not in items:
            return self._send(400, {"error": "字段不全"})
        record(j)
        self._send(200, {"ok": True})

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    if not ITEMS_PATH.exists():
        raise SystemExit("没有评测集，先跑 02_generate.py --split eval")
    load()
    print(f"{len(items)} 个位置, {len(pairs)} 个配对 → http://localhost:{args.port}")
    ThreadingHTTPServer((args.host, args.port), H).serve_forever()


if __name__ == "__main__":
    main()
