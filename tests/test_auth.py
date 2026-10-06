import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from renwei import auth, config, db, server


class Client:
    def __init__(self, base):
        self.base, self.cookie, self.csrf = base, "", ""

    def call(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "Cookie": self.cookie, "X-CSRF-Token": self.csrf, **(headers or {})})
        try:
            r = urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            if r.headers.get("Set-Cookie"):
                self.cookie = r.headers["Set-Cookie"].split(";")[0]
            data = r.read()
            result = json.loads(data) if "application/json" in r.headers.get("Content-Type", "") else data.decode()
            if isinstance(result, dict) and "csrf" in result:
                self.csrf = result["csrf"]
            return r.status, result

    def login(self, name="admin", password="admin"):
        return self.call("POST", "/api/auth/login", {"username": name, "password": password})


class AccountTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, val in {"DB_PATH": Path(tmp.name) / "accounts.db", "BACKUP_DIR": Path(tmp.name) / "backups", "PRIVATE": False, "RATE_LIMIT_PER_MIN": 100000}.items():
            p = patch.object(config, key, val); p.start(); self.addCleanup(p.stop)
        env = patch.dict(os.environ, SMTP_HOST="smtp.example.com", SMTP_FROM="admin@example.com")
        env.start(); self.addCleanup(env.stop)
        self.mail = []
        mail = patch.object(auth, "send_mail", side_effect=lambda c, address, subject, content: self.mail.append((address, content)))
        mail.start(); self.addCleanup(mail.stop)
        db.init()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True); self.thread.start()
        self.addCleanup(self.http.server_close); self.addCleanup(self.http.shutdown)
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        self.client = Client(self.base)

    def register(self, name="reader"):
        status, data = self.client.call("POST", "/api/auth/register", {"username": name, "email": name + "@example.com", "password": "reader-password"})
        self.assertEqual(status, 200, data)
        return re.search(r"\d{6}", self.mail[-1][1])[0]

    def test_register_verify_login_and_same_identity_across_devices(self):
        self.assertEqual(self.client.call("GET", "/api/battle")[0], 401)
        self.assertEqual(self.client.call("GET", "/api/export")[0], 401)
        status, html = self.client.call("GET", "/static/arena.html")
        self.assertEqual(status, 200); self.assertIn('id="authForm"', html)
        code = self.register()
        self.assertEqual(self.client.login("reader", "reader-password")[0], 403)
        self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})[0], 200)
        self.assertEqual(self.client.login("reader", "reader-password")[0], 200)
        self.assertEqual(self.client.call("GET", "/api/me")[0], 200)
        other = Client(self.base); self.assertEqual(other.login("reader@example.com", "reader-password")[0], 200)
        with db.connect() as c:
            a = auth.session(c, self.client.cookie.split("=", 1)[1]); b = auth.session(c, other.cookie.split("=", 1)[1])
            self.assertEqual(a["participant_id"], b["participant_id"])
            self.assertNotEqual(a["password_hash"], "reader-password")
        self.assertEqual(self.client.call("POST", "/api/auth/logout")[0], 200)
        self.assertEqual(self.client.call("GET", "/api/battle")[0], 401)

    def test_admin_permissions_csrf_password_and_bootstrap_persistence(self):
        self.assertEqual(self.client.login()[0], 200)
        self.assertEqual(self.client.call("GET", "/api/admin/overview")[0], 200)
        self.assertEqual(self.client.call("PUT", "/api/admin/settings", {}, {"X-CSRF-Token": ""})[0], 403)
        self.assertEqual(self.client.call("PUT", "/api/admin/settings", {}, {"Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.client.call("POST", "/api/auth/password", {"current": "admin", "password": "new-password"})[0], 200)
        self.assertEqual(self.client.call("GET", "/api/admin/overview")[0], 401)
        db.init()
        self.assertEqual(self.client.login()[0], 401)
        self.assertEqual(self.client.login(password="new-password")[0], 200)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0], 1)

    def test_verification_expiry_attempt_limit_and_single_use(self):
        code = self.register()
        wrong = "111111" if code != "111111" else "222222"
        for _ in range(5):
            self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": wrong})[0], 400)
        self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})[0], 400)
        self.assertEqual(self.client.call("POST", "/api/auth/resend", {"email": "reader@example.com"})[0], 429)
        with db.connect() as c:
            c.execute("UPDATE email_codes SET sent_at=0")
        self.assertEqual(self.client.call("POST", "/api/auth/resend", {"email": "reader@example.com"})[0], 200)
        code = re.search(r"\d{6}", self.mail[-1][1])[0]
        with db.connect() as c:
            c.execute("UPDATE email_codes SET expires=0")
        self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})[0], 400)
        with db.connect() as c:
            c.execute("UPDATE email_codes SET expires=?", (time.time()+60,))
        self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})[0], 200)
        self.assertEqual(self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})[0], 400)

    def test_reader_cannot_admin_or_change_role_and_disabled_user_loses_sessions(self):
        code = self.register()
        self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})
        status, user = self.client.login("reader", "reader-password"); self.assertEqual(status, 200)
        for method, path in [("GET", "/api/admin/settings"), ("GET", "/api/admin/users"), ("POST", "/api/admin/update/apply")]:
            self.assertEqual(self.client.call(method, path, {} if method == "POST" else None)[0], 403)
        self.assertEqual(self.client.call("GET", "/admin")[0], 403)
        admin = Client(self.base); admin.login()
        self.assertEqual(admin.call("PUT", f"/api/admin/users/{user['user']['id']}", {"disabled": True})[0], 200)
        self.assertEqual(self.client.call("GET", "/api/me")[0], 401)
        self.assertEqual(self.client.login("reader", "reader-password")[0], 401)
        self.assertEqual(admin.call("PUT", "/api/admin/users/1", {"disabled": True})[0], 400)

    def test_email_setup_failure_and_no_secrets_returned(self):
        self.client.login()
        result = self.client.call("PUT", "/api/admin/settings", {"SMTP_PASSWORD": "secret-password", "DRIVE_REFRESH_TOKEN": "refresh-secret"})
        self.assertEqual(result[0], 200)
        self.assertNotIn("secret-password", json.dumps(result)); self.assertNotIn("refresh-secret", json.dumps(result))
        backup = db.backup("account-test")
        if os.name != "nt":
            self.assertEqual(config.DB_PATH.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.client.call("PUT", "/api/admin/settings", {"SMTP_PASSWORD": ""})
        with db.connect() as c:
            from renwei.integrations import settings
            self.assertEqual(settings(c)["SMTP_PASSWORD"], "secret-password")
        self.client.call("PUT", "/api/admin/settings", {"SMTP_HOST": ""})
        visitor = Client(self.base)
        self.assertEqual(visitor.call("POST", "/api/auth/register", {"username": "xuser", "email": "x@example.com", "password": "password123"})[0], 503)

    def test_drive_oauth_setup_stays_in_web_flow(self):
        self.client.login()
        self.assertEqual(self.client.call("PUT", "/api/admin/settings", {
            "DRIVE_CLIENT_ID": "client.apps.googleusercontent.com", "DRIVE_CLIENT_SECRET": "secret"})[0], 200)
        status, settings = self.client.call("GET", "/api/admin/settings")
        self.assertEqual(status, 200)
        self.assertTrue(settings["drive_redirect_uri"].endswith("/api/admin/settings/drive/callback"))
        status, started = self.client.call("POST", "/api/admin/settings/drive/start", {})
        self.assertEqual(status, 200)
        self.assertIn("accounts.google.com/o/oauth2", started["url"])

    def test_drive_callback_returns_to_settings(self):
        self.client.login()
        with patch("renwei.drive_oauth.finish", return_value={"ok": True}) as finish:
            status, html = self.client.call("GET", "/api/admin/settings/drive/callback?state=test&code=test")
        self.assertEqual(status, 200)
        self.assertIn('id="settingsForm"', html)
        finish.assert_called_once()

    def test_duplicate_account_and_login_throttling(self):
        self.register()
        self.assertEqual(self.client.call("POST", "/api/auth/register", {"username": "Reader", "email": "other@example.com", "password": "new-password"})[0], 409)
        for _ in range(10):
            self.assertEqual(self.client.login("missing", "bad")[0], 401)
        self.assertEqual(self.client.login("missing", "bad")[0], 429)

    def test_growth_belongs_to_account_across_sessions(self):
        from renwei import growth
        for path in ("/api/growth", "/api/trials/unknown"):
            self.assertEqual(self.client.call("GET", path, headers={"Cookie": "rw_pid=" + "a" * 32})[0], 401)
        code = self.register()
        self.client.call("POST", "/api/auth/verify", {"email": "reader@example.com", "code": code})
        self.assertEqual(self.client.login("reader", "reader-password")[0], 200)
        source = "她放下杯子，抬头看了看窗外。\n\n" * 50
        with patch.object(server.llm, "enabled", return_value=True), \
             patch.object(growth, "transform", return_value=source), \
             patch.object(config, "TRIAL_RATE_PER_MIN", 100000):
            status, trial = self.client.call("POST", "/api/trial", {"source": source})
        self.assertEqual(status, 200, trial)
        self.assertEqual(self.client.call("GET", "/api/trials/" + trial["id"])[0], 403)
        status, uploaded = self.client.call("POST", "/api/contributions", {"content": source, "rights_confirmed": True})
        self.assertEqual(status, 200, uploaded)
        other = Client(self.base)
        self.assertEqual(other.login("reader@example.com", "reader-password")[0], 200)
        status, state = other.call("GET", "/api/growth")
        self.assertEqual(status, 200)
        self.assertTrue(state["reward"]["unlocked"])
        self.assertEqual(state["reward"]["trial_count_today"], 1)
        self.assertEqual(state["latest_trial"]["id"], trial["id"])
        self.assertEqual(other.call("GET", "/api/trials/" + trial["id"])[0], 200)
        stranger = Client(self.base)
        stranger.login()
        self.assertEqual(stranger.call("GET", "/api/trials/" + trial["id"])[0], 404)
        self.client.call("POST", "/api/auth/logout")
        self.assertEqual(self.client.call("GET", "/api/growth")[0], 401)
        self.assertEqual(self.client.login("reader", "reader-password")[0], 200)
        self.assertEqual(self.client.call("GET", "/api/growth")[1]["reward"]["trial_count_today"], 1)


if __name__ == "__main__":
    unittest.main()
