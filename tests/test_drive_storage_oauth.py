"""Google protocol responses and safe, actionable diagnostics (no real account)."""
import io
import json
import os
import unittest
import urllib.error
import urllib.parse
from unittest.mock import patch

os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("ADMIN_TOKEN", "test-token")
from novel_blind_eval import drive


class DriveOAuthTest(unittest.TestCase):
    def test_google_http_errors_are_actionable_without_provider_text(self):
        cases = [
            (403, {"errors": [{"reason": "accessNotConfigured"}]}, "启用 Google Drive API"),
            (403, {"details": [{"reason": "SERVICE_DISABLED"}]}, "启用 Google Drive API"),
            (401, "invalid_client", "Client ID 和 Client Secret"),
            (400, "invalid_grant", "授权码或刷新令牌已失效"),
            (400, "redirect_uri_mismatch", "回调地址不匹配"),
            (403, {"errors": [{"reason": "insufficientPermissions"}]}, "云盘文件权限"),
            (403, {"errors": [{"reason": "storageQuotaExceeded"}]}, "存储空间不足"),
            (403, {"errors": [{"reason": "userRateLimitExceeded"}]}, "请求额度"),
            (429, {}, "请求额度"), (401, {}, "HTTP 401"), (403, {}, "HTTP 403"),
            (404, {}, "文件不存在"), (500, {}, "HTTP 500"), (412, {}, "其他实例"),
        ]
        for status, error, expected in cases:
            with self.subTest(status=status, error=error):
                if isinstance(error, dict):
                    error["message"] = "private-token <script>secret</script>"
                payload = json.dumps(dict(error=error, error_description="private-token"))
                response = urllib.error.HTTPError("https://www.googleapis.com/drive/v3/files", status,
                                                  "private-token", {}, io.BytesIO(payload.encode()))
                with patch.object(drive.urllib.request, "urlopen", side_effect=response):
                    with self.assertRaises(drive.DriveError) as caught:
                        drive.request("https://www.googleapis.com/drive/v3/files")
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn("private-token", str(caught.exception))
                self.assertNotIn("<script>", str(caught.exception))
                self.assertEqual(isinstance(caught.exception, drive.Conflict), status == 412)

    def test_malformed_google_error_is_not_reflected(self):
        for body in (b"<html>private-token</html>", b'null', b'{"error":{"errors":null}}',
                     b'{"error":{"errors":[{"reason":{}}]}}'):
            self.assertIn("HTTP 403", str(drive.http_error(403, body)))
            self.assertNotIn("private-token", str(drive.http_error(403, body)))

    @staticmethod
    def start():
        oauth = drive.OAuth()
        url, browser = oauth.start("test.apps.googleusercontent.com", "test-secret", "https://site.test/api/oauth/callback")
        return oauth, urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0], browser

    def test_scope_can_be_omitted_when_unchanged(self):
        oauth, state, browser = self.start()
        with patch.object(drive, "token_exchange", return_value=dict(access_token="access", refresh_token="refresh")):
            self.assertEqual(oauth.finish(state, "code", browser)["google_refresh_token"], "refresh")

    def test_explicitly_insufficient_scopes_and_missing_refresh_are_rejected(self):
        for result in (dict(access_token="access", refresh_token="refresh", scope="email"),
                       dict(access_token="access", refresh_token="refresh", scope=""),
                       dict(access_token="access", scope=drive.SCOPE)):
            oauth, state, browser = self.start()
            with patch.object(drive, "token_exchange", return_value=result), self.assertRaises(drive.DriveError):
                oauth.finish(state, "code", browser)

    def test_denied_and_incomplete_callbacks_never_exchange_tokens(self):
        for code, error in (("", "access_denied"), ("", ""), ("code", "private-token")):
            oauth, state, browser = self.start()
            with patch.object(drive, "token_exchange") as exchange, self.assertRaises(drive.DriveError) as caught:
                oauth.finish(state, code, browser, error=error)
            exchange.assert_not_called()
            self.assertNotIn("private-token", str(caught.exception))

    def test_missing_credentials_never_contact_google(self):
        with patch.object(drive.credentials, "read", return_value={}), patch.object(drive, "token_exchange") as exchange:
            with self.assertRaisesRegex(drive.DriveError, "尚未保存完整"):
                drive.Client().open()
            exchange.assert_not_called()

    def test_expired_and_missing_cookie_callbacks_never_exchange_tokens(self):
        for mode in ("expired", "missing-cookie", "missing-state"):
            oauth, state, browser = self.start()
            if mode == "expired":
                oauth.pending[state]["expires"] = 0
            with patch.object(drive, "token_exchange") as exchange, self.assertRaises(drive.DriveError):
                oauth.finish("" if mode == "missing-state" else state, "code", "" if mode == "missing-cookie" else browser)
            exchange.assert_not_called()
