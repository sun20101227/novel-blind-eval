"""Drive durability, OAuth boundaries and update package validation; no real cloud account used."""
import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

# Importing tests must not create real credentials or user data.
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("ADMIN_TOKEN", "test-token")
from novel_blind_eval import auth, cloud, config, credentials, db, drive, integrations, server, textutil, updater
import launcher


class Remote:
    def __init__(self):
        self.data = None
        self.version = 0
        self.files = {}
        self.fail = False
        self.ambiguous = False


class FakeDrive:
    def __init__(self, remote):
        self.remote = remote
        self.version = 0
        self.folder = "fake-folder"
        self.file_id = "fake-database"

    def open(self):
        self.version = self.remote.version
        return self.remote.data

    def save_primary(self, data):
        if self.remote.fail:
            raise drive.DriveError("offline")
        if self.version != self.remote.version:
            raise drive.Conflict("changed")
        self.remote.data = data
        self.remote.version += 1
        self.version = self.remote.version
        if self.remote.ambiguous:
            raise drive.DriveError("reply lost")

    def create(self, name, data, kind, properties=None):
        fid = "file" + str(len(self.remote.files) + 1)
        item = dict(id=fid, name=name, kind=kind, data=data, appProperties={**(properties or {}), "kind": kind})
        self.remote.files[fid] = item
        return {k: v for k, v in item.items() if k != "data"}

    def files(self, kind):
        return [{k: v for k, v in x.items() if k != "data"} for x in reversed(list(self.remote.files.values())) if x["kind"] == kind]

    def raw_by_hash(self, digest):
        return [x for x in self.files('raw') if x['appProperties'].get('sha256') == digest]

    def books_page(self, page='', *, owner=None, shared=False):
        books = [x for x in self.files('raw') if owner is None or x['appProperties'].get('uploader_id') == owner]
        start = int(page or 0)
        return dict(files=books[start:start+50], nextPageToken=str(start+50) if start+50 < len(books) else '')

    def file_info(self, fid, kinds):
        self.read_file(fid, kinds)
        value = self.remote.files[fid]
        return {k:v for k,v in value.items() if k != 'data'}

    def trash(self, fid):
        del self.remote.files[fid]

    def read_file(self, fid, kinds):
        value = self.remote.files[fid]
        if value["kind"] not in kinds:
            raise drive.DriveError("wrong type")
        return value["data"]


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = Remote()
        self.store = cloud.Store()
        store = self.store
        def close_connection(name):
            connection = getattr(store, name)
            if connection is not None:
                try:
                    connection.close()
                finally:
                    setattr(store, name, None)
        self.addCleanup(close_connection, 'memory')
        self.addCleanup(close_connection, 'read_memory')
        self.patches = [patch.dict(config.__dict__, STORAGE_BACKEND="drive", ADMIN_TOKEN="test-token", PUBLIC_URL="http://localhost:8000",
                                    DATA_DIR=self.root / "never-created", DB_PATH=self.root / "never-created" / "database.db", PRIVATE=False),
                        patch.object(cloud, "store", self.store), patch.object(credentials, "path", return_value=self.root / "secrets" / "credentials.json"),
                        # Each synthetic site owns a fresh HTTP quota. Preserve
                        # the real limiter and restore the caller's map on exit.
                        patch.object(server, "_rate", defaultdict(list)),
                        patch.object(updater, "directory", return_value=self.root / "code-updates")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        # Older composed fixtures call tearDown directly; drain the same stack
        # once so unittest's subsequent doCleanups cannot close resources twice.
        self.doCleanups()

    def attach(self):
        self.store.attach(FakeDrive(self.remote))

    def assert_no_business_files(self):
        # Host credentials are intentionally allowed; business data stays in Drive.
        local = [p for p in self.root.rglob("*") if "secrets" not in p.relative_to(self.root).parts]
        self.assertEqual(local, [])

    def test_round_trip_without_business_files(self):
        self.attach()
        with db.connect() as c:
            db.set_meta(c, "business-marker", "persist on Drive")
        self.assertTrue(self.remote.data.startswith(b"SQLite format 3"))
        self.store.memory.close()
        self.store.memory = None
        self.attach()
        with db.connect() as c:
            self.assertEqual(db.get_meta(c, "business-marker"), "persist on Drive")
        self.assert_no_business_files()

    def test_read_only_requests_do_not_upload(self):
        self.attach()
        version = self.remote.version
        for _ in range(3):
            with db.connect() as c:
                c.execute("SELECT * FROM variants").fetchall()
        self.assertEqual(version, self.remote.version)

    def test_failed_upload_blocks_and_reverts_memory(self):
        self.attach()
        before = self.remote.data
        self.remote.fail = True
        with self.assertRaises(cloud.Unavailable):
            with db.connect() as c:
                db.set_meta(c, "must-not-save", "x")
        self.assertEqual(before, self.remote.data)
        with self.assertRaises(cloud.Unavailable):
            db.connect()
        self.remote.fail = False
        self.attach()
        with db.connect() as c:
            self.assertIsNone(db.get_meta(c, "must-not-save"))

    def test_ambiguous_upload_reconciles_from_remote(self):
        self.attach()
        self.remote.ambiguous = True
        with self.assertRaises(cloud.Unavailable):
            with db.connect() as c:
                db.set_meta(c, "unknown-outcome", "saved-remotely")
        self.remote.ambiguous = False
        self.attach()
        with db.connect() as c:
            self.assertEqual(db.get_meta(c, "unknown-outcome"), "saved-remotely")

    def test_stale_instance_cannot_overwrite_remote(self):
        self.attach()
        saved = self.remote.data
        self.remote.version += 1
        with self.assertRaises(cloud.Unavailable):
            with db.connect() as c:
                db.set_meta(c, "stale", "no")
        self.assertEqual(saved, self.remote.data)

    def test_multiple_threads_keep_all_commits(self):
        self.attach()
        errors = []
        def write(i):
            try:
                with db.write(), db.connect() as c:
                    db.set_meta(c, "thread-" + str(i), i)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=write, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertFalse(errors)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM meta WHERE key LIKE 'thread-%'").fetchone()[0], 12)

    def test_banned_words_settings_backup_export_stay_in_drive(self):
        self.attach()
        with db.connect() as c:
            db.set_meta(c, "banned_words", "test-word\n")
            url = server.save_export(c)
        cloud.settings.update({"SITE_NAME": "cloud site", "LLM_MODEL": "model", "ACCESS_TOKEN": "reader"})
        self.assertEqual(textutil.load_banned(config.BANNED_WORDS_FILE), ["test-word"])
        item = self.store.backup()
        self.assertIn(item["id"], self.remote.files)
        self.assertIn("drive.google.com", url)
        self.attach()
        self.assertEqual(config.SITE_NAME, "cloud site")
        self.assertTrue(config.PRIVATE)
        self.assert_no_business_files()

    def test_restore_validates_before_overwriting(self):
        self.attach()
        before = self.remote.data
        with self.assertRaises(cloud.Unavailable):
            self.store.restore(b"not a database")
        self.assertEqual(before, self.remote.data)
        with db.connect() as c:
            db.set_meta(c, "later-change", "yes")
        self.store.restore(before)
        with db.connect() as c:
            self.assertIsNone(db.get_meta(c, "later-change"))
        self.assertTrue(any(f["name"].endswith("before-restore.sqlite") for f in self.remote.files.values()))

    def test_corrupt_main_database_can_be_restored_without_disk(self):
        self.attach()
        good = self.remote.data
        self.remote.data = b"corrupt remote database"
        with self.assertRaises(cloud.Unavailable):
            self.attach()
        self.assertTrue(self.store.status()["recovery_available"])
        self.assertFalse(self.store.status()["ready"])
        self.store.restore(good)
        self.assertTrue(self.store.status()["ready"])
        self.assertTrue(self.remote.data.startswith(b"SQLite format 3"))
        self.assert_no_business_files()

    def test_reconnect_and_restore_wait_for_active_workers_even_after_failure(self):
        self.attach()
        self.store.begin_task()
        self.store.error = "offline"
        with self.assertRaises(cloud.Unavailable):
            self.attach()
        with self.assertRaises(cloud.Unavailable):
            self.store.restore(self.remote.data)
        self.store.end_task()
        self.attach()
        self.assertTrue(self.store.status()["ready"])

    def test_restore_marks_orphaned_jobs_interrupted(self):
        self.attach()
        with db.connect() as c:
            c.execute("INSERT INTO jobs(status) VALUES('running')")
        snapshot = self.remote.data
        with db.connect() as c:
            c.execute("UPDATE jobs SET status='finished'")
        self.store.restore(snapshot)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT status FROM jobs").fetchone()[0], "interrupted")

    def test_credentials_allow_only_secrets(self):
        credentials.save({"google_refresh_token": "refresh", "github_token": "github"})
        self.assertEqual(credentials.get("github_token"), "github")
        with self.assertRaises(ValueError):
            credentials.save({"novel": "business content"})
        self.assertEqual(set(credentials.read()), {"google_refresh_token", "github_token"})

    def test_drive_schedule_is_not_enabled_through_web_settings(self):
        self.attach()
        before = self.remote.data
        with self.assertRaises(ValueError):
            cloud.settings.update({"BACKUP_EVERY_HOURS": 1})
        self.assertEqual(self.remote.data, before)
        self.assertNotIn("BACKUP_EVERY_HOURS", cloud.settings.read())

    def test_oauth_pkce_cookie_and_single_use(self):
        oauth = drive.OAuth()
        url, browser = oauth.start("client.apps.googleusercontent.com", "secret", "https://example.com/api/oauth/callback")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertNotIn("secret", url)
        result = dict(access_token="access", refresh_token="refresh", scope=drive.SCOPE)
        with patch.object(drive, "token_exchange", return_value=result) as exchange:
            auth = oauth.finish(query["state"][0], "code", browser)
            self.assertEqual(auth["google_refresh_token"], "refresh")
            self.assertTrue(exchange.call_args.args[0]["code_verifier"])
            with self.assertRaises(drive.DriveError):
                oauth.finish(query["state"][0], "code", browser)

    def test_oauth_rejects_wrong_browser_before_exchange(self):
        oauth = drive.OAuth()
        url, _ = oauth.start("client.apps.googleusercontent.com", "secret", "https://example.com/api/oauth/callback")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        with patch.object(drive, "token_exchange") as exchange:
            with self.assertRaises(drive.DriveError):
                oauth.finish(state, "code", "different-browser")
            exchange.assert_not_called()

    def test_conditional_drive_upload_sends_etag(self):
        client = drive.Client({})
        client.file_id, client.etag = "file1", '"revision1"'
        with patch.object(client, "call", return_value=(b'{"id":"file1","etag":"revision2"}', {})) as call:
            client.save_primary(b"database")
            self.assertEqual(call.call_args.kwargs["headers"]["If-Match"], '"revision1"')
            self.assertEqual(client.etag, "revision2")

    def test_callback_retains_authorization_when_drive_api_is_disabled_and_reconnects(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        oauth = drive.OAuth()
        def call(path, body=None, cookie=""):
            req = urllib.request.Request(base + path, headers={"Content-Type": "application/json",
                                         "X-Admin-Token": "test-token", "Cookie": cookie},
                                         data=json.dumps(body).encode() if body is not None else None)
            try:
                response = urllib.request.urlopen(req)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                return response.status, response.read().decode(), response.headers
        disabled = drive.http_error(403, b'{"error":{"errors":[{"reason":"accessNotConfigured"}],"message":"secret"}}')
        try:
            with patch.object(drive, "oauth", oauth), patch.object(drive, "token_exchange", return_value={
                    "access_token": "secret-access", "refresh_token": "secret-refresh", "scope": drive.SCOPE}):
                code, raw, headers = call("/api/admin/system/oauth/start", {
                    "client_id": "client.apps.googleusercontent.com", "client_secret": "secret-client"})
                self.assertEqual(code, 200)
                state = urllib.parse.parse_qs(urllib.parse.urlsplit(json.loads(raw)["url"]).query)["state"][0]
                callback = "/api/oauth/callback?" + urllib.parse.urlencode({"code": "secret-code", "state": state})
                with patch.object(drive.Client, "open", side_effect=disabled):
                    code, raw, headers = call(callback, cookie=headers["Set-Cookie"].split(";")[0])
                self.assertEqual(code, 503)
                self.assertIn("授权已保存，云盘连接未完成", raw)
                self.assertIn("启用 Google Drive API", raw)
                self.assertNotIn("secret", raw)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                self.assertIn("Max-Age=0", headers["Set-Cookie"])
                self.assertEqual(credentials.get("google_refresh_token"), "secret-refresh")
                code, raw, _ = call("/api/admin/system")
                status = json.loads(raw)["storage"]
                self.assertTrue(status["authorized"])
                self.assertFalse(status["ready"])
                self.assertIn("Google Drive API", status["error"])
                with patch.object(drive, "Client", return_value=FakeDrive(self.remote)):
                    self.assertEqual(call("/api/admin/system/reconnect", {})[0], 200)
                self.assertTrue(self.store.status()["ready"])
                self.assertFalse(config.DATA_DIR.exists())
                # Replaying the callback must not exchange or overwrite credentials.
                code, raw, _ = call(callback)
                self.assertEqual(code, 400)
                self.assertIn("授权会话已过期", raw)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_first_upload_error_survives_initialization_and_restart(self):
        error = drive.http_error(403, b'{"error":{"errors":[{"reason":"storageQuotaExceeded"}]}}')
        with patch.object(FakeDrive, "save_primary", side_effect=error):
            with self.assertRaisesRegex(cloud.Unavailable, "存储空间不足"):
                self.attach()
        self.assertFalse(self.store.status()["ready"])
        self.assertIn("存储空间不足", self.store.status()["error"])
        credentials.save({"google_refresh_token": "test-refresh"})
        with patch.object(drive, "Client", return_value=FakeDrive(self.remote)), patch.object(FakeDrive, "open", side_effect=error):
            cloud.bootstrap()
        self.assertIn("存储空间不足", self.store.status()["error"])
        self.assertFalse(config.DATA_DIR.exists())

    def test_callback_credential_save_error_is_distinct_and_redacted(self):
        handler = object.__new__(server.Handler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        with patch.object(handler, "send_response") as response, patch.object(handler, "send_header"), \
                patch.object(handler, "end_headers"), patch.object(drive.oauth, "finish", return_value={"google_refresh_token": "secret"}), \
                patch.object(credentials, "save", side_effect=PermissionError("private-directory/secret")), \
                patch.object(self.store, "attach") as attach:
            handler.oauth_callback({})
        response.assert_called_once_with(503)
        attach.assert_not_called()
        page = handler.wfile.getvalue().decode()
        self.assertIn("授权凭据未能保存", page)
        self.assertIn("写入权限", page)
        self.assertNotIn("secret", page)
        self.assertNotIn("private-directory", page)

    def test_rename_reuses_existing_drive_workspace(self):
        for marker in ("renwei", "novel-blind-eval"):
            with self.subTest(marker=marker):
                client = drive.Client({})

                def find(query):
                    if "mimeType=" in query:
                        return [{"id": "existing-folder"}] if f"key='{marker}'" in query else []
                    self.assertIn("'existing-folder' in parents", query)
                    return [{"id": "existing-database"}]

                with patch.object(client, "find", side_effect=find), patch.object(client, "json", return_value={
                        'id': 'existing-folder', 'etag': 'folder-etag', 'properties': []}) as metadata, \
                        patch.object(client, "read_primary", return_value=b"existing-data"):
                    self.assertEqual(client.open(), b"existing-data")
                    self.assertEqual(client.file_id, "existing-database")
                    metadata.assert_called_once_with('https://www.googleapis.com/drive/v2/files/existing-folder?fields=id,etag,properties')

    def test_rename_rejects_duplicate_drive_workspaces(self):
        client = drive.Client({})
        with patch.object(client, "find", return_value=[{"id": "old"}, {"id": "new"}]), \
                patch.object(client, "json") as create:
            with self.assertRaises(drive.DriveError):
                client.open()
            create.assert_not_called()

    def test_sessions_preserve_identity_and_anonymous_cookie_cannot_vote(self):
        self.attach()
        handler = object.__new__(server.Handler)
        handler._user = None
        handler.headers = {"Cookie": "rw_pid=" + "a" * 32}
        with db.connect() as c:
            with self.assertRaises(server.ApiError):
                handler.participant(c)
            result, raw = auth.route(c, "login", {"username": "admin", "password": "test-token"}, "127.0.0.1", None, "")
            user = auth.session(c, raw)
            for key in ("rw_session", "novel-blind-eval_session"):
                handler.headers = {"Cookie": key + "=" + raw}
                handler._user = auth.session(c, handler.read_session_token())
                self.assertEqual(handler.participant(c), user["participant_id"])
            self.assertFalse(auth.check_password("admin", user["password_hash"]))

    def test_mail_credentials_and_settings_survive_without_local_business_data(self):
        self.attach()
        with db.connect() as c:
            integrations.save(c, {"SMTP_HOST": "smtp.example.test", "SMTP_PASSWORD": "mail-test-secret", "LLM_MODEL": "test-model", "LLM_API_KEY": "llm-test-secret"})
            self.assertEqual(integrations.public(c)["SMTP_PASSWORD"], True)
            self.assertFalse(c.execute("SELECT 1 FROM integration_settings WHERE key='SMTP_PASSWORD'").fetchone())
            self.assertNotIn(b"mail-test-secret", self.remote.data)
            with self.assertRaises(auth.AuthError):
                integrations.save(c, {"BACKUP_EVERY_HOURS": "1"})
        self.assertEqual(credentials.get("smtp_password"), "mail-test-secret")
        self.attach()
        with db.connect() as c:
            self.assertEqual(integrations.settings(c)["SMTP_HOST"], "smtp.example.test")
            self.assertEqual(integrations.settings(c)["SMTP_PASSWORD"], "mail-test-secret")
        self.assertEqual(config.LLM_MODEL, "test-model")
        self.assertEqual(config.LLM_API_KEY, "llm-test-secret")
        self.assertFalse(config.DATA_DIR.exists())

    def test_account_admin_cloud_http_and_disk_operations_blocked(self):
        self.attach()
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        cookie, csrf = "", ""
        def call(path, method="GET", body=None, include_csrf=True):
            headers = {"Content-Type": "application/json", "Cookie": cookie}
            if include_csrf:
                headers["X-CSRF-Token"] = csrf
            request = urllib.request.Request(base+path, data=json.dumps(body).encode() if body is not None else None, headers=headers, method=method)
            try:
                response = urllib.request.urlopen(request)
            except urllib.error.HTTPError as e:
                response = e
            with response:
                return response.status, json.load(response), response.headers.get("Set-Cookie", "").split(";")[0]
        try:
            status, _, cookie = call('/api/auth/login', 'POST', {"username": "admin", "password": "test-token"})
            self.assertEqual(status, 200)
            status, value, _ = call('/api/auth/me')
            csrf = value['csrf']
            self.assertEqual(call('/api/admin/system')[0], 200)
            self.assertEqual(call('/api/admin/system/settings','PUT',{"SITE_NAME":"Cloud account"},False)[0],403)
            self.assertEqual(call('/api/admin/system/settings','PUT',{"SITE_NAME":"Cloud account"})[0],200)
            # The browser sends numeric controls as canonical strings; the
            # same payload must be accepted even when values are unchanged.
            status, saved, _ = call('/api/admin/system/settings','PUT',{
                "SITE_NAME":"Cloud account", "LLM_CONCURRENCY":3,
                "CHAPTER_CHARS":2500, "ARENA_REVEAL":False, "REVEAL_DETAIL":"kind"})
            self.assertEqual(status, 200, saved)
            _, current_settings, _ = call('/api/admin/system')
            self.assertFalse(current_settings['settings']['values']['ARENA_REVEAL'])
            self.assertEqual(call('/api/admin/system/settings','PUT',{
                "SITE_NAME":"Cloud account", "ARENA_REVEAL":"0"})[0], 400)
            self.assertEqual(call('/api/admin/settings','PUT',{"SMTP_HOST":"smtp.test"})[0],200)
            self.assertEqual(call('/api/admin/ops/status')[0],409)
            self.assertEqual(call('/api/admin/update/status')[0],409)
            self.assertFalse(config.DATA_DIR.exists())
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_pre_authorization_routes_and_permissions(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        def call(path, admin=False):
            req = urllib.request.Request(base + path, headers={"X-Admin-Token": "test-token"} if admin else {})
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.load(e)
        try:
            self.assertEqual(call("/api/config")[0], 200)
            self.assertEqual(call("/api/admin/system")[0], 401)
            code, value = call("/api/admin/system", True)
            self.assertEqual(code, 200)
            self.assertFalse(value["storage"]["ready"])
            self.assertEqual(call("/api/next")[0], 503)
            self.assertEqual(call("/api/health")[0], 503)
        finally:
            httpd.shutdown()
            httpd.server_close()

    @staticmethod
    def archive(files):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as out:
            for path, text in files.items():
                out.writestr(path, text)
        return stream.getvalue()

    def test_update_rejects_traversal_before_extraction(self):
        data = self.archive({"repo/../../escape.py": "malicious"})
        with self.assertRaises(ValueError):
            updater.unpack(data, self.root / "release")
        self.assertFalse((self.root / "release").exists())

    def test_update_validates_protocol_and_skips_credentials(self):
        data = self.archive({"repo/run.py": "print('ok')", "repo/novel_blind_eval/server.py": "pass", "repo/.novel-blind-eval-release.json": '{"protocol":1}',
                             "repo/.env": "SECRET=wrong", "repo/.secrets/credentials.json": "{}", "repo/data/novel.txt": "private"})
        updater.unpack(data, self.root / "release")
        self.assertTrue((self.root / "release" / "run.py").exists())
        self.assertFalse((self.root / "release" / ".env").exists())
        self.assertFalse((self.root / "release" / ".secrets").exists())
        self.assertFalse((self.root / "release" / "data").exists())

    def test_redirect_does_not_forward_github_token(self):
        req = urllib.request.Request("https://api.github.com/repos/a/b/zipball/a", headers={"Authorization": "Bearer secret"})
        target = updater.GithubRedirect().redirect_request(req, None, 302, "", {}, "https://codeload.github.com/a/b/zip/a")
        self.assertFalse(target.has_header("Authorization"))
        with self.assertRaises(ValueError):
            updater.GithubRedirect().redirect_request(req, None, 302, "", {}, "https://example.com/steal")

    def test_supervisor_failed_release_rolls_back_with_cloud_recovery_id(self):
        stable = self.root / "stable"
        stable.mkdir()
        release = updater.directory() / "releases" / "bad-release"
        release.mkdir(parents=True)
        updater.save_state(dict(current=str(release), sha="bad", previous=str(stable), previous_sha="old",
                                pending=True, backup_id="cloud-snapshot"))
        launches = []

        class Process:
            def __init__(self, args, **kwargs):
                self.bad = "bad-release" in args[2]
                launches.append((args, kwargs))
            def poll(self):
                return 1 if self.bad else None
            def wait(self, **kwargs):
                return 0

        def health(*args, **kwargs):
            return io.BytesIO(json.dumps(dict(ok=True, instance=launches[-1][1]["env"]["NOVEL_BLIND_EVAL_BOOT_ID"])).encode())

        with patch.object(launcher, "__file__", str(stable / "launcher.py")), patch.object(config, "ROOT", stable), \
             patch.object(config, "ADMIN_TOKEN_GENERATED", False), patch.object(sys, "argv", ["launcher.py"]), \
             patch.dict(os.environ, {}, clear=False), patch.object(launcher.subprocess, "Popen", Process), \
             patch.object(launcher.urllib.request, "urlopen", side_effect=health), patch.object(launcher.time, "sleep"):
            launcher.main()
        self.assertEqual(len(launches), 2)
        self.assertEqual(launches[1][1]["env"]["NOVEL_BLIND_EVAL_RECOVER_BACKUP"], "cloud-snapshot")
        result = updater.state()
        self.assertEqual(result["current"], str(stable))
        self.assertNotIn("recover_backup", result)
        self.assertIn("已恢复", result["result"])

    def test_bootstrap_restores_cloud_snapshot_before_loading(self):
        self.attach()
        backup = self.store.backup("before-update")
        with db.connect() as c:
            db.set_meta(c, "new-version-change", "bad migration")
        credentials.save({"google_refresh_token": "test-refresh"})
        self.store.memory.close()
        self.store.memory = None
        with patch.dict(os.environ, NOVEL_BLIND_EVAL_RECOVER_BACKUP=backup["id"]), patch.object(drive, "Client", return_value=FakeDrive(self.remote)):
            cloud.bootstrap()
        self.assertTrue(self.store.status()["ready"])
        with db.connect() as c:
            self.assertIsNone(db.get_meta(c, "new-version-change"))


if __name__ == "__main__":
    unittest.main()
