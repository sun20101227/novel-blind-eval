"""Resumable Google Drive uploads. Only verified files are removed locally.

Uses OAuth user credentials (personal Drive or a shared drive the user can write).
No archive is built: files stream in 8 MiB chunks, avoiding a second model-sized copy.
"""
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

API = "https://www.googleapis.com/drive/v3/"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
CHUNK = 8 * 1024 * 1024


class DriveError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        os.chmod(temp, 0o600)
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def checksum(path):
    h = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


class DriveClient:
    def __init__(self, values):
        self.values = values
        if any(not values.get(k) for k in ("DRIVE_CLIENT_ID", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN", "DRIVE_FOLDER_ID")):
            raise DriveError("请先配置 DRIVE_CLIENT_ID、DRIVE_CLIENT_SECRET、DRIVE_REFRESH_TOKEN 和 DRIVE_FOLDER_ID；未开始训练")
        if not re.fullmatch(r"[\w-]+", values["DRIVE_FOLDER_ID"]):
            raise DriveError("DRIVE_FOLDER_ID 应为文件夹 ID，而不是网址")
        self.access, self.expires = "", 0
        self.opener = urllib.request.build_opener(NoRedirect)

    def refresh(self):
        data = urllib.parse.urlencode(dict(client_id=self.values["DRIVE_CLIENT_ID"],
                                          client_secret=self.values["DRIVE_CLIENT_SECRET"],
                                          refresh_token=self.values["DRIVE_REFRESH_TOKEN"], grant_type="refresh_token")).encode()
        try:
            with self.opener.open(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=60) as r:
                result = json.load(r)
            self.access = result["access_token"]
            self.expires = time.time() + int(result.get("expires_in", 3600)) - 60
        except (OSError, ValueError, KeyError):
            raise DriveError("Google 授权失效或网络不可用，请重新授权后重试；本地成果已保留") from None

    def request(self, method, url, data=None, headers=None, accepted=()):
        target = urllib.parse.urlparse(url)
        if target.scheme != "https" or not (target.hostname or "").endswith(".googleapis.com") or target.username:
            raise DriveError("Google 返回了无效的上传地址")
        for attempt in range(5):
            if time.time() >= self.expires:
                self.refresh()
            req = urllib.request.Request(url, data=data, method=method,
                                         headers={"Authorization": "Bearer " + self.access, **(headers or {})})
            try:
                with self.opener.open(req, timeout=120) as r:
                    return r.status, dict(r.headers.items()), r.read()
            except urllib.error.HTTPError as e:
                with e:
                    code, response_headers, payload = e.code, dict(e.headers.items()), e.read()
                if code in accepted:
                    return code, response_headers, payload
                if code == 401:
                    self.expires = 0
                elif code not in (408, 429, 500, 502, 503, 504):
                    raise DriveError(f"Google Drive 请求失败（HTTP {code}），请检查授权、文件夹权限和云盘剩余空间；本地成果已保留") from None
            except (OSError, urllib.error.URLError):
                pass
            if attempt < 4:
                time.sleep(2 ** attempt)
        raise DriveError("Google Drive 连续连接失败；本地成果已保留，可运行上传命令继续")

    def json(self, method, url, body=None, accepted=()):
        code, _, data = self.request(method, url, json.dumps(body).encode() if body is not None else None,
                                     {"Content-Type": "application/json"}, accepted)
        return code, json.loads(data or b"{}")

    def metadata(self, fid):
        code, data = self.json("GET", API + "files/" + urllib.parse.quote(fid, safe="") +
                               "?supportsAllDrives=true&fields=id,name,mimeType,size,md5Checksum,trashed,capabilities(canAddChildren)", accepted=(404,))
        return None if code == 404 else data

    def check_folder(self):
        folder = self.metadata(self.values["DRIVE_FOLDER_ID"])
        if not folder or folder.get("trashed") or folder.get("mimeType") != "application/vnd.google-apps.folder" or not folder.get("capabilities", {}).get("canAddChildren"):
            raise DriveError("云盘目标不是可写文件夹，请检查文件夹 ID 和当前 Google 账号的权限")
        return {"ok": True, "id": folder["id"], "name": folder["name"]}

    def new_id(self):
        return self.json("GET", API + "files/generateIds?count=1&space=drive&type=files")[1]["ids"][0]

    def folder(self, fid, name, parent):
        self.json("POST", API + "files?supportsAllDrives=true&fields=id", dict(
            id=fid, name=name, mimeType="application/vnd.google-apps.folder", parents=[parent]), accepted=(409,))

    @staticmethod
    def verified(remote, size, md5):
        return bool(remote and not remote.get("trashed") and str(remote.get("size")) == str(size) and remote.get("md5Checksum") == md5)

    def upload(self, path, parent, state, save):
        """Persist remote ID/session before I/O; retry never creates a second completed file."""
        size, md5 = path.stat().st_size, checksum(path)
        if state and (state.get("size") != size or state.get("md5") != md5):
            raise DriveError(f"文件在上次上传后改变：{path.name}；请使用新的输出目录")
        if not state:
            state.update(id=self.new_id(), size=size, md5=md5)
            save()
        remote = self.metadata(state["id"])
        if self.verified(remote, size, md5):
            return remote
        # On a network interruption, query Range instead of guessing how many bytes arrived.
        for restart in range(3):
            if not state.get("session"):
                _, headers, _ = self.request("POST", UPLOAD + "?uploadType=resumable&supportsAllDrives=true&fields=id,size,md5Checksum", json.dumps(
                    dict(id=state["id"], name=path.name, parents=[parent])).encode(),
                    {"Content-Type": "application/json", "X-Upload-Content-Type": "application/octet-stream", "X-Upload-Content-Length": str(size)})
                state["session"] = next((v for k, v in headers.items() if k.lower() == "location"), "")
                if not state["session"]:
                    raise DriveError("Google 没有返回上传地址；本地成果已保留")
                save()
            code, headers, _ = self.request("PUT", state["session"], b"", {"Content-Range": f"bytes */{size}"}, accepted=(308, 404, 410))
            if code in (404, 410):
                remote = self.metadata(state["id"])
                if self.verified(remote, size, md5):
                    return remote
                state.pop("session", None)
                save()
                continue
            offset = 0
            previous_offset, stalled = -1, 0
            with path.open("rb") as f:
                while code == 308:
                    byte_range = next((v for k, v in headers.items() if k.lower() == "range"), "")
                    offset = int(byte_range.rsplit("-", 1)[-1]) + 1 if byte_range else 0
                    stalled = stalled + 1 if offset == previous_offset else 0
                    previous_offset = offset
                    if stalled >= 3:
                        raise DriveError("云盘上传没有进展；本地成果已保留，请稍后续传")
                    if offset > size:
                        raise DriveError("云盘上传偏移量不正确")
                    f.seek(offset)
                    block = f.read(CHUNK)
                    if not block and size:
                        raise DriveError("云盘未确认完整文件；本地成果已保留")
                    span = f"bytes {offset}-{offset + len(block) - 1}/{size}" if size else "bytes */0"
                    code, headers, _ = self.request("PUT", state["session"], block,
                        {"Content-Type": "application/octet-stream", "Content-Range": span}, accepted=(308, 404, 410))
                if code in (404, 410):
                    state.pop("session", None)
                    save()
                    continue
            remote = self.metadata(state["id"])
            if not self.verified(remote, size, md5):
                raise DriveError(f"云盘文件校验未通过：{path.name}；本地成果已保留")
            return remote
        raise DriveError("上传会话已过期，请稍后重试；本地成果已保留")

    def download(self, fid, path, size, md5):
        """Range downloads bound memory use; publish only a verified, complete local file."""
        if path.exists():
            if path.stat().st_size == size and checksum(path) == md5:
                return
            raise DriveError(f"不覆盖已有不同内容的文件：{path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".drive-part")
        # Only the explicitly named partial file is written; destination appears after verification.
        if temp.is_symlink():
            raise DriveError("下载临时文件不能是符号链接")
        with temp.open("wb") as f:
            for start in range(0, size, CHUNK):
                end = min(size, start + CHUNK) - 1
                code, _, data = self.request("GET", API + "files/" + urllib.parse.quote(fid, safe="") + "?alt=media&supportsAllDrives=true",
                                             headers={"Range": f"bytes={start}-{end}"})
                if len(data) != end - start + 1 or (size > CHUNK and code != 206):
                    raise DriveError("下载分块大小不正确，请稍后重试")
                f.write(data)
        if temp.stat().st_size != size or checksum(temp) != md5:
            raise DriveError("下载文件校验失败，请重试")
        os.replace(temp, path)


class ArtifactStore:
    """One durable receipt per training output directory; no recursive deletion."""
    def __init__(self, output, client=None):
        from .integrations import settings
        from . import config
        if config.STORAGE_BACKEND != "local":
            raise DriveError("训练成果的本地处理仅限显式本地模式")
        self.client = client or DriveClient(settings())
        self.root = Path(output).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.receipt = self.root / ".drive-state.json"
        self.state = json.loads(self.receipt.read_text(encoding="utf-8")) if self.receipt.exists() else {
            "run": time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8],
            "parent": self.client.values["DRIVE_FOLDER_ID"], "folders": {}, "files": {}}
        if self.state["parent"] != self.client.values["DRIVE_FOLDER_ID"]:
            raise DriveError("云盘目标与已有上传记录不同，请使用新的输出目录")
        self.save()

    def save(self):
        atomic_json(self.receipt, self.state)

    def folder(self, relative):
        if relative not in self.state["folders"]:
            self.state["folders"][relative] = self.client.new_id()
            self.save()
        fid = self.state["folders"][relative]
        if relative == ".":
            parent, name = self.state["parent"], "novel-blind-eval-" + self.state["run"]
        else:
            parent = self.folder(Path(relative).parent.as_posix())
            name = Path(relative).name
        self.client.folder(fid, name, parent)
        return fid

    def publish(self, directory):
        directory = Path(directory)
        if directory.is_symlink() or not directory.resolve().is_relative_to(self.root) or not directory.is_dir():
            raise DriveError("上传目录必须位于训练输出目录中，不能是符号链接")
        paths = sorted(directory.rglob("*"))
        if any(p.is_symlink() or not p.resolve().is_relative_to(self.root) for p in paths):
            raise DriveError("训练目录包含符号链接，已停止上传和清理")
        for path in paths:
            if not path.is_file() or path.name in (".drive-state.json", ".drive-state.json.tmp"):
                continue
            relative = path.relative_to(self.root).as_posix()
            state = self.state["files"].setdefault(relative, {})
            before = path.stat()
            parent = self.folder(path.parent.relative_to(self.root).as_posix())
            remote = self.client.upload(path, parent, state, self.save)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or checksum(path) != state["md5"]:
                raise DriveError(f"上传期间文件发生变化：{relative}；本地文件未删除")
            if not self.client.verified(remote, after.st_size, state["md5"]):
                raise DriveError(f"校验失败：{relative}；本地文件未删除")
            state.update(verified=True, link="https://drive.google.com/file/d/" + remote["id"] + "/view")
            state.pop("session", None)
            self.save()                 # receipt is durable before the local file is deleted
            path.unlink()
            print(f"已上传并校验：{relative}（{after.st_size / 1e6:.1f} MB），本地文件已清理", flush=True)
        # Remove empty directories only, deepest first. Never remove output root/receipt.
        for path in sorted((p for p in paths if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            try:
                path.rmdir()
            except OSError:
                pass
        if directory.resolve() != self.root:
            try:
                directory.rmdir()
            except OSError:
                pass
        return "https://drive.google.com/drive/folders/" + self.folder(".")


def main():
    import argparse
    ap = argparse.ArgumentParser(description="继续上传训练成果；逐文件校验成功后清理本地文件")
    ap.add_argument("output", help="训练输出目录（包含 .drive-state.json）；也可指定首次上传的模型目录")
    ap.add_argument("--download", metavar="SUBDIR", help="从该目录的上传记录下载指定子目录（例如 lora 或 .）")
    ap.add_argument("--to", help="下载到哪个本地目录；下载副本用于后续训练/推理，不会自动清理")
    args = ap.parse_args()
    store = ArtifactStore(args.output)
    store.client.check_folder()
    if args.download is None:
        print(store.publish(store.root))
        return
    if not args.to:
        ap.error("--download 需要指定 --to")
    prefix = Path(args.download)
    if prefix.is_absolute() or ".." in prefix.parts:
        ap.error("下载子目录需要是相对路径")
    target = Path(args.to).resolve()
    found = 0
    for name, item in store.state["files"].items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise DriveError("上传记录包含无效文件路径")
        if not relative.is_relative_to(prefix) or not item.get("verified"):
            continue
        dst = target / relative.relative_to(prefix)
        if not dst.resolve().is_relative_to(target) or dst.is_symlink():
            raise DriveError("下载路径不能通过符号链接离开目标目录")
        store.client.download(item["id"], dst, item["size"], item["md5"])
        found += 1
        print("已下载并校验：", dst)
    if not found:
        raise DriveError("上传记录中没有这个子目录的已验证文件")


if __name__ == "__main__":
    main()
