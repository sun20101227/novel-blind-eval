"""Synthetic HTTP benchmark: in-memory Drive substitute, never production data.

python deploy/benchmark-pilot.py --upload-delay-ms 100
The delay is a simulation parameter; these results do not measure Google Drive.
"""
import argparse
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("ADMIN_TOKEN", "benchmark-only")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from novel_blind_eval import auth, cloud, config, credentials, db, server


class SimulatedDrive:
    def __init__(self, delay):
        self.data = None
        self.delay = delay
        self.uploads = 0

    def save_primary(self, data):
        time.sleep(self.delay)
        self.data = data
        self.uploads += 1

    def open(self):
        return self.data


def run(mib, delay, rounds):
    with tempfile.TemporaryDirectory() as temp:
        remote, store = SimulatedDrive(0), cloud.Store()
        with patch.dict(config.__dict__, STORAGE_BACKEND="drive", PRIVATE=True, ACCESS_TOKEN="benchmark-invite",
                        ADMIN_TOKEN="benchmark-admin", RATE_LIMIT_PER_MIN=100000), \
                patch.object(cloud, "store", store), patch.object(credentials, "path", return_value=Path(temp) / "secrets.json"):
            store.attach(remote)
            config.PRIVATE, config.ACCESS_TOKEN = True, "benchmark-invite"
            sessions, tids = [], []
            with db.connect() as c:
                vid = db.human_variant_id(c)
                for i in range(10):
                    uid = auth.create_user(c, f"reader{i}", f"reader{i}@example.invalid", "benchmark-password", verified=True)
                    pid = c.execute("SELECT participant_id FROM users WHERE id=?", (uid,)).fetchone()[0]
                    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                    c.execute("INSERT INTO sessions VALUES(?,?,?,?)", (auth.digest(token), uid, csrf, time.time() + 3600))
                    sessions.append((token, csrf, pid))
                for i in range(rounds):
                    tids.append(c.execute("INSERT INTO texts(variant_id,content) VALUES(?,?)", (vid, "仅供模拟的小说片段。" * 100)).lastrowid)
                for _, _, pid in sessions:
                    for tid in tids:
                        db.issue(c, pid, "judge", tid)
                c.execute("UPDATE issues SET issued_at=issued_at-60")
                c.execute("CREATE TABLE benchmark_padding(payload BLOB)")
                padding = max(0, mib * 1024 * 1024 - len(c.serialize()))
                c.execute("INSERT INTO benchmark_padding VALUES(zeroblob(?))", (padding,))
            remote.delay = delay
            before = remote.uploads
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            stop, health = threading.Event(), []
            def health_probe():
                while not stop.wait(.05):
                    began = time.perf_counter()
                    try:
                        response = opener.open(base + "/api/health", timeout=2)
                    except urllib.error.HTTPError as exc:
                        response = exc
                    with response:
                        assert response.status in (200, 503)
                        response.read()
                    health.append(time.perf_counter() - began)
            probe = threading.Thread(target=health_probe, daemon=True)
            probe.start()
            def vote(item):
                (token, csrf, _), tid = item
                request = urllib.request.Request(base + "/api/judge", data=json.dumps(dict(text_id=tid, human=1, read=1, seconds=30)).encode(),
                                                 headers={"Content-Type": "application/json", "Cookie": "rw_session=" + token,
                                                          "X-CSRF-Token": csrf, "X-Access-Token": "benchmark-invite"})
                began = time.perf_counter()
                with opener.open(request, timeout=30) as response:
                    assert json.load(response)["counted"]
                return time.perf_counter() - began
            work = [(session, tid) for tid in tids for session in sessions]
            try:
                with ThreadPoolExecutor(max_workers=3) as ex:
                    latencies = list(ex.map(vote, work))
                    # Same requests retried: must not upload or count them twice.
                    list(ex.map(vote, work))
                durable = cloud.Store.database(remote.data)
                try:
                    count = durable.execute("SELECT COUNT(*) FROM judgments").fetchone()[0]
                    assert count == len(work)
                finally:
                    durable.close()
            finally:
                stop.set()
                probe.join(3)
                httpd.shutdown()
                httpd.server_close()
                store.memory.close()
            latencies.sort()
            return dict(simulation=True, database_bytes=len(remote.data), sessions=10, concurrent_votes=3,
                        votes=count, duplicate_retries=len(work), uploads=remote.uploads - before,
                        simulated_upload_delay_ms=round(delay * 1000), p95_seconds=latencies[int(.95 * (len(latencies) - 1))],
                        max_health_seconds=max(health, default=0), lost_or_duplicate_records=0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--upload-delay-ms", type=float, default=100)
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()
    assert 0 <= args.upload_delay_ms <= 5000 and 1 <= args.rounds <= 20
    print(json.dumps([run(size, args.upload_delay_ms / 1000, args.rounds) for size in (1, 10)], ensure_ascii=False, indent=2))
