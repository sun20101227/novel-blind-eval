"""快速配置、手动模型 ID、就绪检查，以及任务“确认并重试”同时确认全站账本。全部用合成凭据和假接口。"""
import json
import unittest
from unittest.mock import patch

import test_cloud
from novel_blind_eval import db, llm, models, model_governance as governance, model_transport, readiness


def no_catalog(*args, **kwargs):
    raise model_transport.ModelError("模型服务 HTTP 404：接口或模型不存在", code=404)


class Setup(unittest.TestCase):
    setUp = test_cloud.CloudTest.setUp
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def setUp(self):
        test_cloud.CloudTest.setUp(self)
        self.attach()
        self.enterContext(patch.object(models, "start_discovery"))
        self.calls = []
        def chat(messages, **kw):
            self.calls.append((kw.get("ep") or {}).get("model"))
            return "OK"
        self.enterContext(patch.object(llm, "chat", side_effect=chat))

    def test_relay_without_catalog_is_configured_by_model_id(self):
        with patch.object(model_transport, "discover", side_effect=no_catalog):
            first = models.quick_setup(dict(base_url="https://relay.invalid", api_key="sk-synthetic"))
            self.assertFalse(first["ok"])
            self.assertIn("模型 ID", first["steps"][-1]["message"])
            out = models.quick_setup(dict(group_id=first["group_id"], model="relay-writer"))
        self.assertTrue(out["ok"], out)
        self.assertEqual([s["step"] for s in out["steps"]], ["group", "catalog", "model", "bind", "test", "routing"])
        with db.connect() as c:
            routes = json.loads(db.get_meta(c, "model_routing"))
            self.assertEqual({routes["generation"], routes["analysis"], routes["improvement"]}, {out["profile_id"]})
            self.assertEqual(models.select_snapshot(c, out["profile_id"])["model"], "relay-writer")
            groups = c.execute("SELECT COUNT(*) FROM model_groups WHERE deleted_at=''").fetchone()[0]
        self.assertEqual(groups, 1, "the second call reuses the group made by the first")
        self.assertNotIn(b"sk-synthetic", self.remote.data)

    def test_failed_probe_does_not_add_the_model(self):
        with patch.object(model_transport, "discover", side_effect=no_catalog):
            gid = models.save_group(dict(name="relay", api_key="sk-synthetic"))["id"]
        with patch.object(llm, "chat", side_effect=llm.LLMError("模型服务拒绝密钥")):
            with self.assertRaises(ValueError) as caught:
                models.add_manual_model(gid, "typo-model")
        self.assertIn("拒绝密钥", str(caught.exception))
        with db.connect() as c:
            self.assertEqual(json.loads(models.group(c, gid)["manual_models"]), [])
            with self.assertRaises(ValueError):
                models.bind(c, dict(group_id=gid, model="typo-model"))

    def test_existing_purpose_routes_are_kept(self):
        with patch.object(model_transport, "discover", return_value=["a", "b"]):
            first = models.quick_setup(dict(base_url="https://one.invalid", api_key="k1", model="a", name="one"))
            with db.write(), db.connect() as c:
                models.routing(c, {"analysis": first["profile_id"]})
            second = models.quick_setup(dict(base_url="https://two.invalid", api_key="k2", model="b", name="two"))
        with db.connect() as c:
            routes = json.loads(db.get_meta(c, "model_routing"))
        self.assertEqual(routes["generation"], second["profile_id"])
        self.assertEqual(routes["analysis"], first["profile_id"], "a working analysis route is not overwritten")

    def test_rediscovery_after_key_change_verifies_manual_model(self):
        with patch.object(model_transport, "discover", side_effect=no_catalog):
            out = models.quick_setup(dict(base_url="https://relay.invalid", api_key="k1", model="relay-writer"))
            models.save_group(dict(api_key="k2"), out["group_id"])
            with db.connect() as c:
                with self.assertRaises(ValueError):
                    models.select_snapshot(c, out["profile_id"])     # new key not yet verified
            models.discover(out["group_id"])
        with db.connect() as c:
            self.assertEqual(models.select_snapshot(c, out["profile_id"])["model"], "relay-writer")

    def test_readiness_names_what_is_missing(self):
        with db.connect() as c:
            features = {f["feature"]: f for f in readiness.check(c)["features"]}
        self.assertFalse(features["model"]["ready"])
        self.assertIn("快速配置", features["model"]["items"][0]["message"])
        with patch.object(model_transport, "discover", return_value=["a"]):
            models.quick_setup(dict(base_url="https://one.invalid", api_key="k1", model="a"))
        with db.connect() as c:
            features = {f["feature"]: f for f in readiness.check(c)["features"]}
        self.assertTrue(features["model"]["ready"], features["model"])
        self.assertTrue(features["automatic"]["ready"])


class LedgerAcknowledgement(unittest.TestCase):
    setUp = test_cloud.CloudTest.setUp
    tearDown = test_cloud.CloudTest.tearDown
    attach = test_cloud.CloudTest.attach

    def test_task_retry_clears_only_its_own_unknown_ledger_entries(self):
        self.attach()
        scope = lambda task: dict(subsystem="long_context", task_id=task, operation_id=f"{task}:1:prose", owner_id="")
        mine, _ = governance.begin(scope("7"), "fp", 10)
        other, _ = governance.begin(scope("8"), "fp", 10)
        governance.finish(mine, uncertain=True)
        governance.finish(other, uncertain=True)
        with db.write(), db.connect() as c:
            self.assertEqual(governance.acknowledge_task(c, "long_context", ["7"], "test"), 1)
        with db.connect() as c:
            status = dict(c.execute("SELECT id,status FROM site_model_calls").fetchall())
        self.assertEqual(status[mine], "acknowledged")
        self.assertEqual(status[other], "uncertain")
        # The acknowledged step may be sent again; the other task stays blocked.
        self.assertIsNone(governance.previous(scope("7"), "fp"))
        with self.assertRaises(governance.Uncertain):
            governance.previous(scope("8"), "fp")

    def test_request_still_in_flight_is_never_acknowledged(self):
        self.attach()
        cid, _ = governance.begin(dict(subsystem="human_ai", task_id="t", operation_id="x", owner_id=""), "fp", 10)
        with governance._active_lock:
            governance._active.add(cid)
        self.addCleanup(governance._active.discard, cid)
        with db.write(), db.connect() as c:
            self.assertEqual(governance.acknowledge_task(c, "human_ai", ["t"], "test"), 0)


class ContinueWriting(unittest.TestCase):
    def reply(self, *parts):
        replies = list(parts)
        def chat(messages, **kw):
            text, finish = replies.pop(0)
            llm._usage.last_result = dict(finish_reason=finish)
            self.seen.append(messages)
            return text
        self.seen = []
        return patch.object(llm, "chat", side_effect=chat)

    def test_truncated_draft_is_continued_not_rewritten(self):
        with self.reply(("他推开门，屋里很" * 10, "length"), ("暗。窗外的雨还没停。" * 10, "stop")):
            text = llm.write_to_length([{"role": "user", "content": "写"}], 300, 100)
        self.assertIn("屋里很暗。", text, "a cut mid-sentence is joined without a paragraph break")
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.seen[1][-2]["role"], "assistant")
        self.assertIn("继续往下写", self.seen[1][-1]["content"])

    def test_only_finished_drafts_are_accepted_even_when_long_enough(self):
        with self.reply(("短短一段。", "stop")):
            llm.write_to_length([{"role": "user", "content": "写"}], 300, 100)
        self.assertEqual(len(self.seen), 1)
        with self.reply(("够长了。" * 80, "length"), ("故事终于结束。", "stop")):
            llm.write_to_length([{"role": "user", "content": "写"}], 300, 100)
        self.assertEqual(len(self.seen), 2)

    def test_unclosed_reasoning_is_not_kept_as_prose(self):
        from novel_blind_eval import textutil
        self.assertEqual(textutil.clean("<think>还在想要写什么"), "")
        self.assertEqual(textutil.clean("<think>想好了</think>\n正文开始了。"), "正文开始了。")


if __name__ == "__main__":
    unittest.main()
