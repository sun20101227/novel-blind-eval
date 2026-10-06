"""Version identity across archive installs, web updates, restarts and rollbacks."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("ADMIN_TOKEN", "test-token")
from novel_blind_eval import config, server, updater


class VersionDisplayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        root_patch = patch.object(config, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.sha = "a" * 40

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def test_fresh_archive_uses_manifest_even_with_old_launcher(self):
        self.write(".novel-blind-eval-install.json", dict(sha=self.sha, ref="server-v2.1.3", channel="release"))
        with patch.object(updater, "state", return_value={"sha": "initial"}):
            result = updater.status()
        self.assertEqual((result["version"], result["current"], result["channel"]), ("2.1.3", self.sha, "release"))

    def test_web_source_uses_its_version_and_exact_sha(self):
        self.write(".novel-blind-eval-release.json", dict(protocol=1, version="2.1.4"))
        self.write(".novel-blind-eval-install.json", dict(sha="b" * 40, ref="server-v2.1.3", channel="release"))
        result = updater.version_info(self.sha)
        self.assertEqual(result, dict(version="2.1.4", current=self.sha, short_sha="a" * 8, channel="source"))

    def test_old_source_without_version_keeps_commit_identity(self):
        result = updater.version_info(self.sha)
        self.assertEqual(result["version"], "")
        self.assertEqual(result["current"], self.sha)
        self.assertEqual(updater.version_info()["current"], "initial")

    def test_invalid_metadata_does_not_break_settings(self):
        (self.root / ".novel-blind-eval-release.json").write_text("invalid", encoding="utf-8")
        self.write(".novel-blind-eval-install.json", ["invalid"])
        self.assertEqual(updater.version_info(self.sha)["version"], "")

    def test_pending_restart_reports_running_code_until_target_boots(self):
        state = dict(current=str(self.root / "next"), sha="b" * 40, previous_sha=self.sha, pending=True)
        with patch.object(updater, "state", return_value=state):
            self.assertEqual(updater.status()["current"], self.sha)
            with patch.object(config, "ROOT", self.root / "next"):
                self.assertEqual(updater.status()["current"], "b" * 40)

    def test_rollback_reads_previous_code_version(self):
        self.write(".novel-blind-eval-release.json", dict(version="2.1.3"))
        with patch.object(updater, "state", return_value=dict(current=str(self.root), sha=self.sha, pending=True)):
            self.assertEqual(updater.status()["version"], "2.1.3")

    def test_check_does_not_offer_reinstall_of_fresh_archive(self):
        self.write(".novel-blind-eval-install.json", dict(sha=self.sha, ref="server-v2.1.4", channel="release"))
        with patch.object(updater, "state", return_value={"sha": "initial"}), \
             patch.object(updater.cloud.settings, "read", return_value={"GITHUB_REPOSITORY": "test/repo"}), \
             patch.object(updater, "github", return_value=json.dumps({"sha": self.sha})), \
             patch.object(updater, "_checked", None):
            self.assertFalse(updater.check()["available"])

    def test_asset_urls_change_only_when_their_content_changes(self):
        (self.root / "app.css").write_text("body{color:black}", encoding="utf-8")
        (self.root / "app.js").write_text("header()", encoding="utf-8")
        html = b'<link href="/static/app.css"><script src="/static/app.js"></script><a href="/settings">Settings</a>'
        with patch.object(config, "STATIC_DIR", self.root):
            before = server.version_static_assets(html)
            self.assertEqual(before, server.version_static_assets(html))
            (self.root / "app.css").write_text("body{color:blue}", encoding="utf-8")
            after = server.version_static_assets(html)
        self.assertNotEqual(before.split(b"<script")[0], after.split(b"<script")[0])
        self.assertEqual(before.split(b"<script")[1], after.split(b"<script")[1])
        self.assertIn(b'/static/app.js?v=', before)
        self.assertIn(b'href="/settings"', before)


if __name__ == "__main__":
    unittest.main()
