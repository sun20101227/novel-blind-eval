"""Google OAuth and Drive blob storage. All file content stays in memory."""
import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import credentials

SCOPE = "https://www.googleapis.com/auth/drive.file"
API = "https://www.googleapis.com/drive/v3"
MAX_FILE = 128 * 1024 * 1024


class DriveError(Exception):
    pass


class Conflict(DriveError):
    pass


def request(url, *, method="GET", data=None, headers=None, limit=MAX_FILE):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read(limit + 1)
            if len(body) > limit:
                raise DriveError("云盘文件超过当前内存存储上限（128 MiB）")
            return body, dict(r.headers)
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        if code == 412:
            raise Conflict("云盘数据已被其他实例修改，请重新连接；不要同时运行两台服务器") from None
        if code in (401, 403):
            raise DriveError("Google 授权失效或没有权限，请在网页重新授权") from None
        if code == 404:
            raise DriveError("云盘文件不存在或当前 Google 账号无权访问") from None
        raise DriveError(f"Google 服务返回 {code}，本次操作未确认成功") from None
    except (OSError, TimeoutError):
        raise DriveError("无法连接 Google，稍后在网页重试") from None


def token_exchange(values):
    data, _ = request("https://oauth2.googleapis.com/token", method="POST",
                      data=urllib.parse.urlencode(values).encode(),
                      headers={"Content-Type": "application/x-www-form-urlencoded"}, limit=1024 * 1024)
    result = json.loads(data)
    if not result.get("access_token"):
        raise DriveError("Google 未返回访问令牌，请重新授权")
    return result


class OAuth:
    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def start(self, client_id, client_secret, redirect_uri):
        if not client_id.endswith(".apps.googleusercontent.com") or not client_secret:
            raise DriveError("请填写 Google OAuth Web 应用的 Client ID 和 Client Secret")
        state, verifier, browser = (secrets.token_urlsafe(32) for _ in range(3))
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v["expires"] > time.monotonic()}
            if len(self.pending) >= 20:
                raise DriveError("授权请求太多，请稍后重试")
            self.pending[state] = dict(client_id=client_id, client_secret=client_secret,
                                       redirect_uri=redirect_uri, verifier=verifier, browser=browser,
                                       expires=time.monotonic() + 600)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(dict(
            client_id=client_id, redirect_uri=redirect_uri, response_type="code", scope=SCOPE,
            access_type="offline", prompt="consent", state=state, code_challenge=challenge,
            code_challenge_method="S256"))
        return url, browser

    def finish(self, state, code, browser):
        with self.lock:
            pending = self.pending.pop(state, None)
        if not pending or pending["expires"] < time.monotonic() or not secrets.compare_digest(pending["browser"], browser):
            raise DriveError("授权会话已过期或不属于这个浏览器，请重新点击授权")
        result = token_exchange(dict(client_id=pending["client_id"], client_secret=pending["client_secret"],
                                     redirect_uri=pending["redirect_uri"], code=code,
                                     code_verifier=pending["verifier"], grant_type="authorization_code"))
        if SCOPE not in result.get("scope", "").split() or not result.get("refresh_token"):
            raise DriveError("需要允许此应用管理它创建的云盘文件，并取得离线授权")
        return dict(google_client_id=pending["client_id"], google_client_secret=pending["client_secret"],
                    google_refresh_token=result["refresh_token"])


oauth = OAuth()


class Client:
    def __init__(self, auth=None):
        self.auth = auth or credentials.read()
        self.access = ""
        self.expires = 0
        self.lock = threading.RLock()
        self.folder = ""
        self.file_id = ""
        self.etag = ""

    def call(self, path, *, method="GET", data=None, headers=None):
        with self.lock:
            if time.monotonic() >= self.expires:
                result = token_exchange(dict(client_id=self.auth.get("google_client_id", ""),
                                             client_secret=self.auth.get("google_client_secret", ""),
                                             refresh_token=self.auth.get("google_refresh_token", ""), grant_type="refresh_token"))
                self.access = result["access_token"]
                self.expires = time.monotonic() + max(1, int(result.get("expires_in", 3600)) - 60)
            hdr = {"Authorization": "Bearer " + self.access, **(headers or {})}
            return request(path if path.startswith("https://") else API + path, method=method, data=data, headers=hdr)

    def json(self, path, *, method="GET", body=None):
        raw, _ = self.call(path, method=method, data=json.dumps(body).encode() if body is not None else None,
                           headers={"Content-Type": "application/json"})
        return json.loads(raw) if raw else {}

    def find(self, query):
        items, page = [], ""
        while True:
            args = dict(q="trashed=false and (" + query + ")", fields="nextPageToken,files(id,name,mimeType,modifiedTime,appProperties)",
                        pageSize=100, orderBy="createdTime desc")
            if page:
                args["pageToken"] = page
            result = self.json("/files?" + urllib.parse.urlencode(args))
            items.extend(result.get("files", []))
            page = result.get("nextPageToken")
            if not page:
                return items

    def open(self):
        # Include legacy workspaces so a rename never creates a separate dataset.
        folders = self.find("mimeType='application/vnd.google-apps.folder' and ("
                            "appProperties has { key='novel-blind-eval' and value='workspace-v1' } or "
                            "appProperties has { key='renwei' and value='workspace-v1' })")
        if len(folders) > 1:
            raise DriveError("发现多个应用数据目录，请先在云盘保留唯一的工作目录")
        folder = folders[0] if folders else self.json("/files", method="POST", body=dict(
            name="novel-blind-eval", mimeType="application/vnd.google-apps.folder", appProperties={"novel-blind-eval": "workspace-v1"}))
        self.folder = folder["id"]
        files = self.find(f"'{self.folder}' in parents and appProperties has {{ key='kind' and value='database' }}")
        if len(files) > 1:
            raise DriveError("云盘出现多个主数据库，请在恢复前处理重复文件")
        if not files:
            return None
        self.file_id = files[0]["id"]
        return self.read_primary()

    def read_primary(self):
        # v2 exposes the file ETag explicitly. Conditional media updates prevent lost updates.
        meta = self.json(f"https://www.googleapis.com/drive/v2/files/{self.file_id}?fields=id,etag")
        data, _ = self.call(f"/files/{self.file_id}?alt=media", headers={"If-Match": meta["etag"]})
        self.etag = meta["etag"]
        return data

    def save_primary(self, data):
        if len(data) > MAX_FILE:
            raise DriveError("数据库超过 128 MiB，本次写入未保存")
        if not self.file_id:
            made = self.create("novel-blind-eval.sqlite", data, "database")
            self.file_id = made["id"]
            self.read_primary()
            return
        raw, _ = self.call(f"https://www.googleapis.com/upload/drive/v2/files/{self.file_id}?uploadType=media&fields=id,etag",
                           method="PUT", data=data, headers={"Content-Type": "application/octet-stream", "If-Match": self.etag})
        self.etag = json.loads(raw)["etag"]

    def create(self, name, data, kind):
        boundary = "novel-blind-eval_" + secrets.token_hex(16)
        metadata = json.dumps(dict(name=name, parents=[self.folder], appProperties={"kind": kind}), ensure_ascii=False).encode()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + metadata +
                f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + data + f"\r\n--{boundary}--\r\n".encode())
        raw, _ = self.call("https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink",
                           method="POST", data=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        return json.loads(raw)

    def files(self, kind):
        if kind not in ("backup", "auto-backup", "export", "raw"):
            raise DriveError("文件类型不正确")
        return self.find(f"'{self.folder}' in parents and appProperties has {{ key='kind' and value='{kind}' }}")

    def read_file(self, file_id, kinds):
        if not file_id.isalnum() and any(x not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for x in file_id):
            raise DriveError("文件编号不正确")
        meta = self.json(f"/files/{file_id}?fields=id,parents,appProperties,trashed")
        if meta.get("trashed") or self.folder not in meta.get("parents", []) or meta.get("appProperties", {}).get("kind") not in kinds:
            raise DriveError("只能使用本应用工作目录中的对应文件")
        return self.call(f"/files/{file_id}?alt=media")[0]

    def trash(self, file_id):
        self.json(f"/files/{file_id}", method="PATCH", body={"trashed": True})
