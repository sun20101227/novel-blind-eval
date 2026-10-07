import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from novel_blind_eval import config, db, drive_oauth, integrations


class DriveOAuthTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.multiple(config, STORAGE_BACKEND="local", DB_PATH=Path(tmp.name) / "oauth.db")
        p.start()
        self.addCleanup(p.stop)
        db.init()
        self.values = {"DRIVE_CLIENT_ID": "client.apps.googleusercontent.com", "DRIVE_CLIENT_SECRET": "secret"}
        with db.connect() as c:
            integrations.set_values(c, self.values)
        self.redirect = "https://example.test/api/admin/settings/drive/callback"

    def test_begin_stores_state_and_builds_pkce_url(self):
        with db.connect() as c:
            result = drive_oauth.begin(c, integrations.settings(c), self.redirect)
            saved = integrations.settings(c)
        query = parse_qs(urlparse(result["url"]).query)
        self.assertEqual(query["redirect_uri"], [self.redirect])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertTrue(query["state"][0])
        self.assertTrue(saved["DRIVE_OAUTH_STATE"])
        self.assertTrue(saved["DRIVE_OAUTH_VERIFIER"])

    def test_callback_saves_refresh_token_account_and_folder(self):
        with db.connect() as c:
            started = drive_oauth.begin(c, integrations.settings(c), self.redirect)
            raw_state = parse_qs(urlparse(started["url"]).query)["state"][0]
            values = integrations.settings(c)
            params = {"state": [raw_state], "code": ["one-time-code"]}

            def fake_json(url, **kwargs):
                if "/about?" in url:
                    return {"user": {"emailAddress": "owner@example.com"}}
                if kwargs.get("method") == "POST":
                    return {"id": "folder-id", "name": drive_oauth.FOLDER_NAME}
                return {"files": []}

            with patch.object(drive_oauth, "_token", return_value={"access_token": "access", "refresh_token": "refresh"}), \
                 patch.object(drive_oauth, "_json_request", side_effect=fake_json):
                result = drive_oauth.finish(c, values, params, self.redirect)
            saved = integrations.settings(c)

        self.assertEqual(result["email"], "owner@example.com")
        self.assertEqual(saved["DRIVE_REFRESH_TOKEN"], "refresh")
        self.assertEqual(saved["DRIVE_FOLDER_ID"], "folder-id")
        self.assertEqual(saved["DRIVE_ACCOUNT_EMAIL"], "owner@example.com")
        self.assertFalse(saved["DRIVE_OAUTH_STATE"])

    def test_callback_rejects_wrong_state_before_token_exchange(self):
        with db.connect() as c:
            drive_oauth.begin(c, integrations.settings(c), self.redirect)
            with patch.object(drive_oauth, "_token") as exchange:
                with self.assertRaises(drive_oauth.OAuthError):
                    drive_oauth.finish(c, integrations.settings(c), {"state": ["wrong"], "code": ["code"]}, self.redirect)
                exchange.assert_not_called()


if __name__ == "__main__":
    unittest.main()
