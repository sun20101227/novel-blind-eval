"""盲评服务器（纯标准库，Windows / Linux 通用）。结果写入 <数据目录>/eval/judgments.jsonl。

  python nbe.py serve --port 8765 --token 口令
  本机打开 http://localhost:8765 ；其他人用 http://<服务器IP>:8765
  设置了 --token（或 config 的 "eval_token"）时，评审人第一次打开要输入口令。

配对策略（三类）：
  human_vs_ai  真人 vs 某个生成器   → 测识破率
  cross        生成器 A vs 生成器 B → 直接比较两版提示词谁好（提示词优化的主力数据）
  same         同一生成器的两个版本  → 只有前两类发完才发
优先发评得少的配对；同一个人不会重复评同一对。生成新数据后不用重启，服务器会自动重新加载。
"""
import argparse
import json
import random
import threading
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from urllib.parse import parse_qs, urlparse

from common import DATA, ROOT, append_jsonl, load_config, read_jsonl

ITEMS_PATH = DATA / "gen" / "eval.jsonl"
JUDG_PATH = DATA / "eval" / "judgments.jsonl"
PAGE = ROOT / "web" / "index.html"
TARGET_PER_PAIR = 3  # 每对最多需要几个人评

lock = threading.Lock()
state = {"mtime": None, "items": {}, "pairs": []}  # pairs: (item_id, cid1, cid2, kind)
pair_count = Counter()
rater_seen = defaultdict(set)
TOKEN = ""


def pair_key(item_id, c1, c2):
    return (item_id, *sorted((c1, c2)))


def pair_kind(s1, s2):
    if "human" in (s1, s2):
        return "human_vs_ai"
    return "same" if s1 == s2 else "cross"


def reload_items():
    """评测集文件变了就重新加载（生成新提示词版本后无需重启）。"""
    if not ITEMS_PATH.exists():
        return
    mtime = ITEMS_PATH.stat().st_mtime
    if mtime == state["mtime"]:
        return
    items, pairs = {}, []
    for it in read_jsonl(ITEMS_PATH):
        items[it["item_id"]] = it
        src = {c["cid"]: c["source"] for c in it["candidates"]}
        for c1, c2 in combinations(src, 2):
            pairs.append((it["item_id"], c1, c2, pair_kind(src[c1], src[c2])))
    state.update(mtime=mtime, items=items, pairs=pairs)
    print(f"加载评测集: {len(items)} 个位置, {len(pairs)} 个配对")


def load_judgments():
    for j in read_jsonl(JUDG_PATH):
        k = pair_key(j["item_id"], j["a_cid"], j["b_cid"])
        pair_count[k] += 1
        rater_seen[j["rater"]].add(k)


def next_task(rater):
    with lock:
        reload_items()
        avail = [p for p in state["pairs"]
                 if pair_key(*p[:3]) not in rater_seen[rater] and pair_count[pair_key(*p[:3])] < TARGET_PER_PAIR]
        if not avail:
            return None
        main = [p for p in avail if p[3] != "same"]
        if main:
            kinds = sorted({p[3] for p in main})
            kind = random.choice(kinds)
            pool = [p for p in main if p[3] == kind]
        else:
            pool = avail
        low = min(pair_count[pair_key(*p[:3])] for p in pool)
        item_id, c1, c2, _ = random.choice([p for p in pool if pair_count[pair_key(*p[:3])] == low])
        it = state["items"][item_id]
    a, b = random.sample([c1, c2], 2)
    text = {c["cid"]: c["text"] for c in it["candidates"]}
    return {"item_id": item_id, "context": it["context"],
            "a": {"cid": a, "text": text[a]}, "b": {"cid": b, "text": text[b]}}


def record(j):
    with lock:
        it = state["items"].get(j["item_id"])
        if not it:
            return False
        src = {c["cid"]: c["source"] for c in it["candidates"]}
        if j["a_cid"] not in src or j["b_cid"] not in src:
            return False
        j["a_source"], j["b_source"] = src[j["a_cid"]], src[j["b_cid"]]
        j["kind"] = pair_kind(j["a_source"], j["b_source"])
        k = pair_key(j["item_id"], j["a_cid"], j["b_cid"])
        if k in rater_seen[j["rater"]]:
            return True
        rater_seen[j["rater"]].add(k)
        pair_count[k] += 1
        append_jsonl(JUDG_PATH, j)
        return True


def stats():
    js = read_jsonl(JUDG_PATH)
    hva = [j for j in js if "human" in (j["a_source"], j["b_source"])]
    side = lambda j, f: j[f] in ("A", "B") and j[f"{j[f].lower()}_source"]
    caught = sum(1 for j in hva if side(j, "ai_guess") not in (False, "human"))
    prefer_human = sum(1 for j in hva if side(j, "prefer") == "human")
    with lock:
        reload_items()
        pairs = state["pairs"]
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

    def _authed(self):
        if TOKEN and self.headers.get("X-Token", "") != TOKEN:
            self._send(401, {"error": "口令错误"})
            return False
        return True

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if not self._authed():
            return
        if url.path == "/api/task":
            rater = parse_qs(url.query).get("rater", [""])[0].strip()
            if not rater:
                return self._send(400, {"error": "缺少评审人"})
            self._send(200, next_task(rater) or {"done": True})
        elif url.path == "/api/stats":
            self._send(200, stats())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/judge":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return
        try:
            j = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"error": "请求格式错误"})
        required = {"rater", "item_id", "a_cid", "b_cid", "ai_guess", "prefer"}
        if not required <= j.keys() or not record(j):
            return self._send(400, {"error": "字段不全或配对不存在"})
        self._send(200, {"ok": True})

    def log_message(self, *a):
        pass


def main():
    global TOKEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--token", default=None, help="访问口令；不填则读 config 的 eval_token，都没有就不设口令")
    args = ap.parse_args()
    TOKEN = args.token if args.token is not None else (
        load_config().get("eval_token", "") if (ROOT / "config.json").exists() else "")
    print(f"数据目录: {DATA}")
    if not ITEMS_PATH.exists():
        raise SystemExit(f"没有评测集 {ITEMS_PATH}，先跑 generate --split eval")
    reload_items()
    load_judgments()
    print(f"口令: {'已设置' if TOKEN else '未设置（任何能访问的人都能评）'}")
    print(f"http://localhost:{args.port}")
    ThreadingHTTPServer((args.host, args.port), H).serve_forever()


if __name__ == "__main__":
    main()
