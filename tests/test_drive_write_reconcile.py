"""云盘写入没收到回复时：先核对云端，已写入就算成功，确定没写入才带 If-Match 重发。"""
import hashlib
import json
import unittest
from unittest.mock import patch

from novel_blind_eval import drive


def lost(category="network"):
    return drive.DriveError("无法连接 Google", category=category, retryable=True, uncertain=True)


class FakeGoogle:
    """只模拟主库文件的 etag / md5 和新建文件的 appProperties 查询。"""
    def __init__(self, script):
        self.script = list(script)     # 每次 PUT/POST 的结果：'ok'、'lost-applied'、'lost'、'error'
        self.etag, self.md5, self.version = "e0", "", 0
        self.files, self.calls = [], []

    def call(self, path, *, method="GET", data=None, headers=None):
        self.calls.append((method, path.split("?")[0]))
        if method == "PUT":
            if headers["If-Match"] != self.etag:
                raise drive.Conflict("changed")
            action = self.script.pop(0)
            if action in ("ok", "lost-applied"):
                self.version += 1
                self.etag, self.md5 = f"e{self.version}", hashlib.md5(data).hexdigest()
            if action == "ok":
                return json.dumps(dict(id="db", etag=self.etag)).encode(), {}
            if action == "error":
                raise drive.DriveError("permission", category="permission")
            raise lost()
        if method == "POST":
            action = self.script.pop(0)
            meta = json.loads(data.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])
            if action in ("ok", "lost-applied"):
                self.files.append(dict(id=f"f{len(self.files)}", name=meta["name"], appProperties=meta["appProperties"]))
            if action == "ok":
                return json.dumps(dict(id=self.files[-1]["id"], name=meta["name"])).encode(), {}
            raise lost()
        if "/drive/v2/files/" in path:
            return json.dumps(dict(id="db", etag=self.etag, md5Checksum=self.md5)).encode(), {}
        if path.startswith("/files"):       # find()
            upload_id = path.split("value%3D%27")[-1].split("%27")[0] if "upload_id" in path else None
            return json.dumps(dict(files=[f for f in self.files if f["appProperties"].get("upload_id") == upload_id])).encode(), {}
        raise AssertionError(path)


class WriteReconcileTest(unittest.TestCase):
    def client(self, script):
        google = FakeGoogle(script)
        client = drive.Client(auth={})
        client.file_id, client.etag, client.folder = "db", "e0", "folder"
        self.enterContext(patch.object(client, "call", side_effect=google.call))
        self.enterContext(patch.object(client, "_backoff"))
        return client, google

    def test_lost_reply_after_applied_write_is_success_without_resend(self):
        client, google = self.client(["lost-applied"])
        client.save_primary(b"new database")
        self.assertEqual(client.etag, "e1")
        self.assertEqual([m for m, _ in google.calls].count("PUT"), 1)

    def test_lost_write_that_did_not_apply_is_resent_once(self):
        client, google = self.client(["lost", "ok"])
        client.save_primary(b"new database")
        self.assertEqual(client.etag, "e1")
        self.assertEqual(google.md5, hashlib.md5(b"new database").hexdigest())
        self.assertEqual([m for m, _ in google.calls].count("PUT"), 2)

    def test_gives_up_after_bounded_attempts(self):
        client, google = self.client(["lost"] * drive.WRITE_ATTEMPTS)
        with self.assertRaises(drive.DriveError) as caught:
            client.save_primary(b"new database")
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual([m for m, _ in google.calls].count("PUT"), drive.WRITE_ATTEMPTS)

    def test_definite_errors_are_not_retried(self):
        client, google = self.client(["error"])
        with self.assertRaises(drive.DriveError):
            client.save_primary(b"new database")
        self.assertEqual([m for m, _ in google.calls].count("PUT"), 1)

    def test_another_writer_is_a_conflict_not_an_overwrite(self):
        client, google = self.client(["lost"])
        google.etag = "someone-else"
        with self.assertRaises(drive.Conflict):
            # 第一次 PUT 的 If-Match 已经对不上，直接 412
            client.save_primary(b"new database")
        self.assertEqual(google.md5, "")

    def test_create_finds_file_made_by_lost_request_instead_of_duplicating(self):
        client, google = self.client(["lost-applied"])
        made = client.create("book.txt", b"text", "raw")
        self.assertEqual(made["id"], "f0")
        self.assertEqual(len(google.files), 1)

    def test_create_retries_when_nothing_was_made(self):
        client, google = self.client(["lost", "ok"])
        made = client.create("book.txt", b"text", "raw")
        self.assertEqual(len(google.files), 1)
        self.assertEqual(made["id"], google.files[0]["id"])


if __name__ == "__main__":
    unittest.main()
