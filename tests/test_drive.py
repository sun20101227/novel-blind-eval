import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config
from novel_blind_eval.drive_backup import ArtifactStore, DriveClient, DriveError, checksum


VALUES = dict(DRIVE_CLIENT_ID="test-id", DRIVE_CLIENT_SECRET="test-secret", DRIVE_REFRESH_TOKEN="test-refresh", DRIVE_FOLDER_ID="parent")


class MemoryDrive:
    values = VALUES
    verified = staticmethod(DriveClient.verified)

    def __init__(self):
        self.counter, self.uploaded, self.folders = 0, {}, {}
        self.fail, self.corrupt, self.mutate = "", False, False

    def new_id(self):
        self.counter += 1
        return "id" + str(self.counter)

    def folder(self, fid, name, parent):
        self.folders[fid] = (name, parent)

    def upload(self, path, parent, state, save):
        if path.name == self.fail:
            raise DriveError("simulated network failure")
        if not state:
            state.update(id=self.new_id(), size=path.stat().st_size, md5=checksum(path))
            save()
        remote = dict(id=state["id"], size=state["size"], md5Checksum=state["md5"])
        self.uploaded[state["id"]] = path.read_bytes()
        if self.corrupt:
            remote["md5Checksum"] = "incorrect"
        if self.mutate:
            path.write_bytes(b"changed")
        return remote


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "STORAGE_BACKEND", "local"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = MemoryDrive()

    def test_verified_files_cleaned_and_receipt_kept(self):
        out = self.root / "lora"; out.mkdir()
        (out / "adapter.safetensors").write_bytes(b"weights")
        (out / "tokenizer.json").write_text("{}")
        store = ArtifactStore(self.root, self.client)
        link = store.publish(out)
        self.assertFalse(out.exists())
        self.assertEqual(len(self.client.uploaded), 2)
        receipt = json.loads(store.receipt.read_text())
        self.assertEqual(len(receipt["files"]), 2)
        self.assertTrue(all(x["verified"] for x in receipt["files"].values()))
        self.assertTrue(link.startswith("https://drive.google.com/"))

    def test_partial_failure_keeps_unverified_file_and_resumes(self):
        (self.root / "a.bin").write_bytes(b"a")
        (self.root / "b.bin").write_bytes(b"b")
        store = ArtifactStore(self.root, self.client)
        self.client.fail = "b.bin"
        with self.assertRaises(DriveError): store.publish(self.root)
        self.assertFalse((self.root / "a.bin").exists())
        self.assertEqual((self.root / "b.bin").read_bytes(), b"b")
        self.client.fail = ""
        resumed = ArtifactStore(self.root, self.client)
        resumed.publish(self.root)
        self.assertEqual(len(self.client.uploaded), 2)
        self.assertFalse((self.root / "b.bin").exists())

    def test_checksum_mismatch_or_change_never_deletes(self):
        for kind in ("corrupt", "mutate"):
            with self.subTest(kind=kind):
                path = self.root / kind; path.mkdir()
                file = path / "weights.bin"; file.write_bytes(b"weights")
                client = MemoryDrive(); setattr(client, kind, True)
                with self.assertRaises(DriveError): ArtifactStore(path, client).publish(path)
                self.assertTrue(file.exists())

    def test_outside_directory_and_changed_destination_rejected(self):
        store = ArtifactStore(self.root, self.client)
        with self.assertRaises(DriveError): store.publish(self.root.parent)
        other = MemoryDrive(); other.values = {**VALUES, "DRIVE_FOLDER_ID": "different"}
        with self.assertRaises(DriveError): ArtifactStore(self.root, other)

    def test_resumable_protocol_survives_interruption_and_reuses_id(self):
        file = self.root / "weights.bin"; file.write_bytes(b"1234567890")
        client = DriveClient(VALUES)
        state, stored = {}, []
        remote = dict(id="file-id", size="10", md5Checksum=checksum(file))
        received = bytearray()
        interrupted = False
        sessions = []

        def request(method, url, data=None, headers=None, accepted=()):
            nonlocal interrupted
            if method == "POST":
                sessions.append(json.loads(data))
                return 200, {"Location": "https://www.googleapis.com/upload/session"}, b""
            span = headers["Content-Range"]
            if span == "bytes */10":
                if len(received) == 10: return 200, {}, b"{}"
                return 308, {"Range": f"bytes=0-{len(received)-1}"} if received else {}, b""
            start = int(span.split()[1].split('-')[0])
            self.assertEqual(start, len(received))
            received.extend(data)
            if not interrupted:
                interrupted = True
                raise DriveError("response lost after server accepted the chunk")
            return (200, {}, b"{}") if len(received) == 10 else (308, {"Range": f"bytes=0-{len(received)-1}"}, b"")

        with patch.object(client, "new_id", return_value="file-id"), patch.object(client, "metadata", side_effect=lambda fid: remote if len(received) == 10 else None), patch.object(client, "request", side_effect=request), patch("novel_blind_eval.drive_backup.CHUNK", 4):
            with self.assertRaises(DriveError): client.upload(file, "folder", state, lambda: stored.append(dict(state)))
            self.assertIn("session", state)
            result = client.upload(file, "folder", state, lambda: stored.append(dict(state)))
        self.assertEqual(received, b"1234567890")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(result, remote)

    def test_completed_upload_after_crash_is_verified_without_reupload(self):
        file = self.root / "weights.bin"; file.write_bytes(b"weights")
        client = DriveClient(VALUES)
        state = dict(id="old-id", size=7, md5=checksum(file))
        remote = dict(id="old-id", size="7", md5Checksum=state["md5"])
        with patch.object(client, "metadata", return_value=remote), patch.object(client, "request") as request:
            self.assertEqual(client.upload(file, "folder", state, lambda: None), remote)
            request.assert_not_called()

    def test_symlink_cannot_delete_outside_data(self):
        outside = self.root / "outside"; outside.mkdir()
        original = outside / "important.bin"; original.write_bytes(b"keep")
        out = self.root / "output"; out.mkdir()
        try:
            (out / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(DriveError): ArtifactStore(out, self.client).publish(out)
        self.assertEqual(original.read_bytes(), b"keep")

    def test_download_checks_content_and_never_overwrites_user_file(self):
        client = DriveClient(VALUES)
        path = self.root / "download" / "weights.bin"
        data = b"saved-model"
        md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
        with patch.object(client, "request", return_value=(200, {}, data)):
            client.download("id", path, len(data), md5)
            self.assertEqual(path.read_bytes(), data)
            path.write_bytes(b"user-data")
            with self.assertRaises(DriveError): client.download("id", path, len(data), md5)
        self.assertEqual(path.read_bytes(), b"user-data")
        other = self.root / "corrupt.bin"
        with patch.object(client, "request", return_value=(200, {}, data)):
            with self.assertRaises(DriveError): client.download("id", other, len(data), "bad-digest")
        self.assertFalse(other.exists())

    def test_cloud_preflight_rejects_missing_credentials_and_readonly_folders(self):
        with self.assertRaises(DriveError): DriveClient({})
        client = DriveClient(VALUES)
        with patch.object(client, "metadata", return_value={"id": "parent", "name": "Folder", "mimeType": "application/vnd.google-apps.folder", "capabilities": {"canAddChildren": False}}):
            with self.assertRaises(DriveError): client.check_folder()


if __name__ == "__main__":
    unittest.main()
