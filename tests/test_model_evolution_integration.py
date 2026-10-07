import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_auth
import test_cloud
from novel_blind_eval import admin_keys, auth, cloud, config, credentials, db, server


class EvolutionApiContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patches = [
            patch.multiple(config, STORAGE_BACKEND="local", DB_PATH=Path(self.tmp.name) / "arena.db",
                            BACKUP_DIR=Path(self.tmp.name) / "backups", PRIVATE=False,
                            RATE_LIMIT_PER_MIN=100000, ADMIN_TOKEN="test-token"),
            patch.object(credentials, "path", return_value=Path(self.tmp.name) / "secrets" / "credentials.json"),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        db.init()
        with db.connect() as c:
            self.base = c.execute("INSERT INTO variants(kind,name,status,system_prompt) VALUES('prompt','生产写法','approved','生产提示')").lastrowid
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.base_url = f"http://127.0.0.1:{self.http.server_port}"
        self.admin = test_auth.Client(self.base_url)
        self.assertEqual(self.admin.login()[0], 200)

    def payload(self):
        return {"base_variant_id": self.base, "prompt_version": "evo-v1", "context_strategy": "offline-frozen",
                "model_snapshot": {"model": "offline-model", "revision": 1},
                "human_feedback": {"human_score": 4, "sample_count": 10},
                "plot_logic": {"causality": 4, "motivation": 3, "foreshadowing": 4, "timeline": 3},
                "cost_cap": {"calls": 4, "tokens": 1000},
                "candidates": [{"name": "候选策略", "strategy": {"system_prompt": "减少套话"},
                                "estimated_calls": 2, "estimated_tokens": 500}]}

    def test_session_admin_contract_approves_but_has_no_publish_route(self):
        status, run = self.admin.call("POST", "/api/admin/self-evolution/runs", self.payload())
        self.assertEqual(status, 200, run)
        candidate = run["candidates"][0]["id"]
        status, approved = self.admin.call("POST", f"/api/admin/self-evolution/runs/{run['id']}/approve/{candidate}", {})
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved["approved_candidate_id"], candidate)
        self.assertEqual(self.admin.call("POST", f"/api/admin/self-evolution/runs/{run['id']}/publish/{candidate}", {})[0], 404)
        with db.connect() as c:
            row = c.execute("SELECT system_prompt,status FROM variants WHERE id=?", (self.base,)).fetchone()
            self.assertEqual(tuple(row), ("生产提示", "approved"))

    def test_reader_token_and_api_key_cannot_publish_or_approve_without_admin_scope(self):
        with db.write(), db.connect() as c:
            uid = auth.create_user(c, "reader", "reader@example.com", "reader-pass", verified=True)
        reader = test_auth.Client(self.base_url)
        self.assertEqual(reader.login("reader", "reader-pass")[0], 200)
        self.assertEqual(reader.call("GET", "/api/admin/self-evolution")[0], 403)
        self.assertEqual(reader.call("POST", "/api/admin/self-evolution/runs", self.payload())[0], 403)
        token = test_auth.Client(self.base_url)
        status, run = token.call("POST", "/api/admin/self-evolution/runs", self.payload(), {"X-Admin-Token": "test-token"})
        self.assertEqual(status, 200, run)
        key = admin_keys.regenerate()["key"]
        api = test_auth.Client(self.base_url)
        status, run = api.call("POST", "/api/admin/self-evolution/runs", self.payload(), {"X-API-Key": key})
        self.assertEqual(status, 200, run)
        self.assertEqual(api.call("POST", f"/api/admin/self-evolution/runs/{run['id']}/publish/{run['candidates'][0]['id']}", {}, {"X-API-Key": key})[0], 404)


class EvolutionDriveOutageContract(unittest.TestCase):
    def setUp(self):
        self.fx = test_cloud.CloudTest()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.fx.attach()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.client = test_auth.Client(f"http://127.0.0.1:{self.http.server_port}")

    def test_drive_outage_blocks_create_without_remote_mutation(self):
        before = self.fx.remote.data
        self.fx.store.error = "Google Drive 暂时不可用"
        body = {"base_variant_id": 1, "prompt_version": "evo-v1", "context_strategy": "offline",
                "model_snapshot": {"model": "offline"}, "human_feedback": {"human_score": 4},
                "plot_logic": {"causality": 4, "motivation": 4, "foreshadowing": 4, "timeline": 4},
                "cost_cap": {"calls": 1, "tokens": 100}, "candidates": [{"strategy": {"system_prompt": "x"}}]}
        status, result = self.client.call("POST", "/api/admin/self-evolution/runs", body,
                                          {"X-Admin-Token": "test-token"})
        self.assertEqual(status, 503, result)
        self.assertEqual(self.fx.remote.data, before)


if __name__ == "__main__":
    unittest.main()
