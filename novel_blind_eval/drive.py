"""Google OAuth and Drive blob storage. All file content stays in memory."""
import base64
import hashlib
import json
import math
import random
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime

from . import credentials

SCOPE = "https://www.googleapis.com/auth/drive.file"
API = "https://www.googleapis.com/drive/v3"
MAX_FILE = 128 * 1024 * 1024
WRITE_ATTEMPTS = 3      # 写入失败时最多发 3 次；每次重发前先核对上一次是否已经写进去
CREATE_ID = 'nbe_create_id'
CREATE_SIGNATURE = 'nbe_create_sig'
CREATE_CONFIRMED = 'nbe_create_done'
DATABASE_ID = 'nbe_database_id'


class DriveError(Exception):
    def __init__(self, message, *, category='unknown', retryable=False, status=None, retry_after=None, uncertain=False):
        super().__init__(message)
        self.category, self.retryable, self.status = category, retryable, status
        self.retry_after, self.uncertain = retry_after, uncertain


class Conflict(DriveError):
    def __init__(self, message):
        super().__init__(message, category='conflict', status=412)


class Cancelled(DriveError):
    def __init__(self):
        super().__init__('云盘重试已取消', category='cancelled')


def retry_after(headers):
    value = next((str(v) for k, v in (headers or {}).items() if k.lower() == 'retry-after'), '')
    try:
        seconds = float(value) if value.strip().isdigit() else parsedate_to_datetime(value).timestamp() - time.time()
        return max(0, seconds) if math.isfinite(seconds) else None
    except (ValueError, TypeError, OverflowError):
        return None


def http_error(status, body, headers=None):
    """Translate only known Google error codes; never expose raw provider text."""
    reasons = set()
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, str):
            reasons.add(error)
        elif isinstance(error, dict):
            for item in error.get("errors", []) + error.get("details", []):
                if isinstance(item, dict) and isinstance(item.get("reason"), str):
                    reasons.add(item["reason"])
    except (ValueError, TypeError):
        pass
    if status == 412:
        return Conflict("云盘数据已被其他实例修改，请重新连接；不要同时运行两台服务器")
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED", "API_DISABLED"}:
        return DriveError("此 OAuth 客户端所属的 Google Cloud 项目未启用 Google Drive API，或 API 已被停用。请在同一项目启用 Google Drive API，等几分钟后点击「重新连接云盘」；不必重复授权。", category='configuration', status=status)
    if reasons & {"invalid_client", "unauthorized_client", "deleted_client"}:
        return DriveError("Google OAuth 客户端配置无效。请核对同一个 Web 应用的 Client ID 和 Client Secret，保存新凭据后重新授权。", category='configuration', status=status)
    if "redirect_uri_mismatch" in reasons:
        return DriveError("Google OAuth 回调地址不匹配。请在 Google 控制台登记系统设置显示的完整回调地址，然后重新授权。", category='configuration', status=status)
    if "invalid_grant" in reasons:
        return DriveError("Google 授权码或刷新令牌已失效，请重新授权；测试状态的 OAuth 应用可能在 7 天后失去离线授权。", category='authorization', status=status)
    if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "appNotAuthorizedToFile", "insufficientFilePermissions"}:
        return DriveError("Google 未授予所需的云盘文件权限。请使用拥有工作目录的账号重新授权，并勾选允许管理此应用创建的文件。", category='permission', status=status)
    if "storageQuotaExceeded" in reasons:
        return DriveError("个人 Google Drive 存储空间不足。请释放云盘空间后点击「重新连接云盘」。", category='quota', status=status)
    if reasons & {'dailyLimitExceeded', 'QUOTA_EXCEEDED'}:
        return DriveError('Google Drive API 每日请求额度已达上限，请检查配额后在网页重连。', category='quota', status=status)
    if status == 429 or reasons & {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"}:
        return DriveError("Google Drive API 请求额度暂时受限，将按服务端等待时间重试。", category='rate_limit', retryable=True, status=status, retry_after=retry_after(headers))
    if status == 401:
        return DriveError("Google 拒绝了访问凭据（HTTP 401），请在网页重新授权。", category='authorization', status=status)
    if status == 403:
        return DriveError("Google 拒绝了云盘访问（HTTP 403）。请检查 OAuth 客户端所在项目是否启用 Drive API，以及账号和文件权限。", category='permission', status=status)
    if status == 404:
        return DriveError("云盘文件不存在或当前 Google 账号无权访问", category='not_found', status=status)
    return DriveError(f"Google 服务返回 HTTP {status}，本次操作未确认成功；请稍后重试。", category='temporary' if 500 <= status <= 599 else 'unknown', retryable=500 <= status <= 599, status=status, retry_after=retry_after(headers))


def request(url, *, method="GET", data=None, headers=None, limit=MAX_FILE, attempts=1, cancel=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    # A lost write response must be reconciled, never blindly sent again.
    attempts = max(1, min(3, attempts)) if method in ('GET', 'HEAD') else 1
    for attempt in range(attempts):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read(limit + 1)
                if len(body) > limit:
                    raise DriveError("云盘文件超过当前内存存储上限（128 MiB）", category='capacity')
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                return body, dict(r.headers)
        except urllib.error.HTTPError as e:
            with e:
                try:
                    body = e.read(16 * 1024)
                except OSError:
                    body = b""
            error = http_error(e.code, body, e.headers)
            error.uncertain = method not in ('GET', 'HEAD') and 500 <= e.code <= 599
        except (OSError, TimeoutError):
            error = DriveError("无法连接 Google，稍后在网页重试", category='network', retryable=True, uncertain=method not in ('GET', 'HEAD'))
        delay = max(random.uniform(.25, .5) * 2 ** attempt, error.retry_after or 0)
        # Long Retry-After waits belong to the nonblocking recovery coordinator.
        if not error.retryable or attempt + 1 == attempts or delay > 2:
            raise error from None
        if cancel is not None:
            if cancel.wait(delay):
                raise Cancelled()
        else:
            time.sleep(delay)


def token_exchange(values):
    data, _ = request("https://oauth2.googleapis.com/token", method="POST",
                      data=urllib.parse.urlencode(values).encode(),
                      headers={"Content-Type": "application/x-www-form-urlencoded"}, limit=1024 * 1024)
    try:
        result = json.loads(data)
    except ValueError:
        raise DriveError("Google 返回的令牌响应无法解析，请稍后重新授权或连接") from None
    if not isinstance(result, dict) or not isinstance(result.get("access_token"), str) or not result["access_token"]:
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

    def finish(self, state, code, browser, error=""):
        with self.lock:
            pending = self.pending.pop(state, None)
        if not pending or pending["expires"] < time.monotonic():
            raise DriveError("授权会话已过期、已使用或服务器已重启。请返回系统设置重新授权，并在 10 分钟内完成；多实例部署需让授权请求和回调到达同一实例。")
        if not browser or not secrets.compare_digest(pending["browser"], browser):
            raise DriveError("授权浏览器校验失败。请允许本站 Cookie，使用系统设置中回调地址对应的同一域名和同一浏览器重新授权。")
        if error == "access_denied":
            raise DriveError("Google 授权未获允许，请重新授权并允许此应用访问它创建的云盘文件；组织账号还需检查管理员的访问限制。")
        if error:
            raise DriveError("Google 未完成授权，请检查 OAuth 应用配置和账号访问限制后重试。")
        if not code:
            raise DriveError("Google 回调缺少授权码，请从系统设置重新开始授权。")
        result = token_exchange(dict(client_id=pending["client_id"], client_secret=pending["client_secret"],
                                     redirect_uri=pending["redirect_uri"], code=code,
                                     code_verifier=pending["verifier"], grant_type="authorization_code"))
        # RFC 6749 section 5.1 allows omission when the granted scope is unchanged.
        scope = result.get("scope", SCOPE)
        if not isinstance(scope, str) or SCOPE not in scope.split():
            raise DriveError("未取得云盘文件权限，请重新授权并勾选允许管理此应用创建的文件。")
        if not isinstance(result.get("refresh_token"), str) or not result["refresh_token"]:
            raise DriveError("Google 未返回离线授权凭据，请重新授权；若仍失败，请在 Google 账号中移除此应用的授权后重新连接。")
        return dict(google_client_id=pending["client_id"], google_client_secret=pending["client_secret"],
                    google_refresh_token=result["refresh_token"])


oauth = OAuth()


class Client:
    def __init__(self, auth=None, *, cancel=None, create_workspace=True):
        self.auth = auth or credentials.read()
        self.cancel, self.create_workspace = cancel, create_workspace
        self.access = ""
        self.expires = 0
        self.lock = threading.RLock()
        self.primary_lock = threading.RLock()
        self.create_lock = threading.RLock()
        self.folder = ""
        self.file_id = ""
        self.etag = ""

    def authorize(self, rejected=None):
        with self.lock:
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled()
            if time.monotonic() >= self.expires or rejected is not None and rejected == self.access:
                if not all(self.auth.get(key) for key in ("google_client_id", "google_client_secret", "google_refresh_token")):
                    raise DriveError("尚未保存完整的 Google 授权凭据，请先点击「授权 / 重新授权 Google」完成授权。", category='authorization')
                result = token_exchange(dict(client_id=self.auth.get("google_client_id", ""),
                                             client_secret=self.auth.get("google_client_secret", ""),
                                             refresh_token=self.auth.get("google_refresh_token", ""), grant_type="refresh_token"))
                self.access = result["access_token"]
                self.expires = time.monotonic() + max(1, int(result.get("expires_in", 3600)) - 60)
            return self.access

    def call(self, path, *, method="GET", data=None, headers=None):
        # A slow raw-book transfer must not monopolize the OAuth token lock
        # and prevent an unrelated database checkpoint from reaching Drive.
        for attempt in range(2):
            access = self.authorize()
            hdr = {"Authorization": "Bearer " + access, **(headers or {})}
            try:
                return request(path if path.startswith("https://") else API + path, method=method, data=data, headers=hdr,
                               attempts=3, cancel=self.cancel)
            except DriveError as exc:
                if attempt or exc.status != 401 or exc.category != 'authorization':
                    raise
                # A definite authentication rejection did not apply the write.
                # Refresh once, and reuse another request's concurrent refresh.
                self.authorize(rejected=access)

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
        if not folders and not self.create_workspace:
            raise DriveError('尚未核对到云盘工作目录，请在网页确认后重新连接', category='not_found')
        folder = folders[0] if folders else self.json("/files", method="POST", body=dict(
            name="novel-blind-eval", mimeType="application/vnd.google-apps.folder", appProperties={"novel-blind-eval": "workspace-v1"}))
        self.folder = folder["id"]
        files = self.find(f"'{self.folder}' in parents and appProperties has {{ key='kind' and value='database' }}")
        if len(files) > 1:
            raise DriveError("云盘出现多个主数据库，请在恢复前处理重复文件")
        # A list omission is not evidence that a pending create failed. The
        # folder holds the primary's reserved ID before the first upload starts.
        state, _ = self._creation_state()
        reserved = state.get(DATABASE_ID)
        if reserved:
            if files and files[0]['id'] != reserved:
                raise Conflict('云盘主数据库编号与预留编号不一致，请人工核对')
            item = self._created_file(reserved)
            if item is None:
                raise self._create_unknown()
            if item.get('appProperties', {}).get('kind') != 'database':
                raise Conflict('云盘预留主文件类型不符，请人工核对')
            self.file_id = reserved
            return self.read_primary()
        if not files:
            return None
        self.file_id = files[0]["id"]
        return self.read_primary()

    def read_primary(self):
        with self.primary_lock:
            return self._read_primary()

    def _read_primary(self):
        # v2 exposes the file ETag explicitly. Conditional media updates prevent lost updates.
        meta = self.json(f"https://www.googleapis.com/drive/v2/files/{self.file_id}?fields=id,etag")
        data, _ = self.call(f"/files/{self.file_id}?alt=media", headers={"If-Match": meta["etag"]})
        self.etag = meta["etag"]
        return data

    def save_primary(self, data):
        with self.primary_lock:
            return self._save_primary(data)

    def _save_primary(self, data):
        if len(data) > MAX_FILE:
            raise DriveError("数据库超过 128 MiB，本次写入未保存")
        if not self.file_id:
            made = self.create("novel-blind-eval.sqlite", data, "database")
            self.file_id = made["id"]
            self.read_primary()
            return
        digest = hashlib.md5(data).hexdigest()
        for attempt in range(WRITE_ATTEMPTS):
            try:
                raw, _ = self.call(f"https://www.googleapis.com/upload/drive/v2/files/{self.file_id}?uploadType=media&fields=id,etag",
                                   method="PUT", data=data, headers={"Content-Type": "application/octet-stream", "If-Match": self.etag})
                self.etag = json.loads(raw)["etag"]
                return
            except Conflict:
                # 重发时的 412 可能只是因为上一次“没收到回复”的上传其实已经写进去了
                if attempt and self._reconcile_primary(digest) == "applied":
                    return
                raise
            except DriveError as exc:
                if not (exc.uncertain or exc.retryable) or attempt + 1 == WRITE_ATTEMPTS:
                    raise
                # 断网或 5xx 时不知道写没写进去：按文件指纹核对，已写入就算成功，确定没写入才重发。
                # If-Match 保证重发不会覆盖其他实例的修改。
                if self._reconcile_primary(digest) == "applied":
                    return
                self._backoff(attempt, exc)

    def _reconcile_primary(self, digest):
        """核对云端主库：'applied' 已是这次的内容；'unchanged' 还是上一版，可以安全重发。"""
        meta = self.json(f"https://www.googleapis.com/drive/v2/files/{self.file_id}?fields=id,etag,md5Checksum")
        if meta.get("md5Checksum") == digest:
            self.etag = meta["etag"]
            return "applied"
        if meta.get("etag") == self.etag:
            return "unchanged"
        raise Conflict("云盘数据已被其他实例修改，请重新连接；不要同时运行两台服务器")

    def _backoff(self, attempt, exc):
        delay = min(8, max(random.uniform(.5, 1) * 2 ** attempt, exc.retry_after or 0))
        if self.cancel is not None:
            if self.cancel.wait(delay):
                raise Cancelled()
        else:
            time.sleep(delay)

    def create(self, name, data, kind, properties=None):
        with self.create_lock:
            return self._create(name, data, kind, properties)

    @staticmethod
    def _create_unknown():
        return DriveError('云盘新建文件尚未确认，已保留原文件编号；请稍后重连核对或重试原上传，不会另建文件',
                          category='network', retryable=True, uncertain=True)

    @staticmethod
    def _valid_id(value):
        return (isinstance(value, str) and 0 < len(value) <= 100 and
                all(c in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in value))

    def _creation_state(self):
        if not self._valid_id(self.folder):
            raise DriveError('请先连接云盘工作目录')
        meta = self.json(f'https://www.googleapis.com/drive/v2/files/{self.folder}?fields=id,etag,properties')
        if meta.get('id') != self.folder or not isinstance(meta.get('etag'), str) or not meta['etag']:
            raise self._create_unknown()
        values = {p['key']: p.get('value') for p in meta.get('properties', [])
                  if p.get('visibility') == 'PRIVATE' and p.get('key') in (CREATE_ID, CREATE_SIGNATURE, CREATE_CONFIRMED, DATABASE_ID)}
        if any(k in values and not self._valid_id(values[k]) for k in (CREATE_ID, CREATE_CONFIRMED, DATABASE_ID)):
            raise Conflict('云盘创建恢复编号无效，请人工核对')
        if bool(values.get(CREATE_ID)) != bool(values.get(CREATE_SIGNATURE)):
            raise Conflict('云盘创建恢复记录不完整，请人工核对')
        return values, meta['etag']

    def _created_file(self, file_id, *, signature=None, digest=None):
        try:
            item = self.json(f'/files/{file_id}?fields=id,name,parents,appProperties,md5Checksum,trashed,webViewLink')
        except DriveError as exc:
            if exc.status == 404:
                return None  # Only permits another attempt with THIS SAME ID.
            raise
        props = item.get('appProperties', {})
        if item.get('id') != file_id or self.folder not in item.get('parents', []) or item.get('trashed'):
            raise Conflict('云盘创建编号对应的文件位置或状态已变化，请人工核对')
        if signature is not None and (props.get('nbe_create_sig') != signature or
                                     item.get('md5Checksum') != (digest or props.get('nbe_content_md5'))):
            raise Conflict('云盘新建文件内容或恢复标识不一致，请人工核对')
        return item

    def _reserve_create(self, signature, kind):
        """Persist opaque create IDs on Drive, never on the host.

        Folder If-Match makes competing reservations exclusive. No upload is
        sent after a lost reservation response. A later caller can recover it.
        Keep the last ordinary reservation until another confirmed operation
        replaces it; the primary ID is permanent, including across restarts.
        """
        state, etag = self._creation_state()
        if kind == 'database' and state.get(DATABASE_ID):
            return state[DATABASE_ID]
        if kind != 'database' and state.get(CREATE_ID):
            if state[CREATE_SIGNATURE] == signature:
                return state[CREATE_ID]
            if state.get(CREATE_CONFIRMED) != state[CREATE_ID]:
                # An unrelated request must not consume/replace an unresolved
                # caller's recovery identity, even if its file just became visible.
                raise self._create_unknown()
        result = self.json('/files/generateIds?count=1&space=drive&type=files')
        ids = result.get('ids')
        if not isinstance(ids, list) or len(ids) != 1 or not self._valid_id(ids[0]):
            raise DriveError('Google 未返回有效的预留文件编号，未发送上传')
        file_id = ids[0]
        values = {DATABASE_ID: file_id} if kind == 'database' else {CREATE_ID: file_id, CREATE_SIGNATURE: signature}
        self._write_creation_state(values, etag)
        return file_id

    def _write_creation_state(self, values, etag):
        raw, _ = self.call(f'https://www.googleapis.com/drive/v2/files/{self.folder}?fields=id,etag,properties',
                           method='PATCH', data=json.dumps({'properties': [dict(key=k, value=v, visibility='PRIVATE')
                                                                          for k, v in values.items()]}).encode(),
                           headers={'Content-Type': 'application/json', 'If-Match': etag})
        try:
            meta = json.loads(raw)
            confirmed = {p['key']: p.get('value') for p in meta.get('properties', []) if p.get('visibility') == 'PRIVATE'}
            if meta.get('id') != self.folder or any(confirmed.get(k) != v for k, v in values.items()):
                raise ValueError('reservation not confirmed')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise self._create_unknown() from None

    def _confirm_create(self, file_id, kind):
        if kind == 'database':
            return  # The permanent primary ID is never replaced or cleared.
        state, etag = self._creation_state()
        if state.get(CREATE_ID) == file_id and state.get(CREATE_CONFIRMED) != file_id:
            # Record success before returning it. Later deletion of a completed
            # upload must not freeze unrelated creates behind a stale intent.
            # Never overwrite a newer concurrent reservation.
            self._write_creation_state({CREATE_CONFIRMED: file_id}, etag)

    def _create(self, name, data, kind, properties):
        # Pre-generated Drive IDs make POST retry idempotent (409 if already
        # created). upload_id/list queries alone provide no such guarantee.
        digest = hashlib.md5(data).hexdigest()
        identity = dict(name=name, kind=kind, sha256=hashlib.sha256(data).hexdigest(),
                        properties={k: v for k, v in (properties or {}).items() if k != 'uploaded_at'})
        signature = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        file_id = self._reserve_create(signature, kind)
        found = self._created_file(file_id, signature=signature, digest=digest)
        if found is not None:
            self._confirm_create(file_id, kind)
            return found
        boundary = "novel-blind-eval_" + secrets.token_hex(16)
        metadata = json.dumps(dict(id=file_id, name=name, parents=[self.folder], appProperties={
            **(properties or {}), 'kind': kind, 'upload_id': file_id,
            'nbe_create_sig': signature, 'nbe_content_md5': digest}), ensure_ascii=False).encode()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + metadata +
                f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + data + f"\r\n--{boundary}--\r\n".encode())
        for attempt in range(WRITE_ATTEMPTS):
            try:
                raw, _ = self.call("https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink",
                                   method="POST", data=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
                try:
                    made = json.loads(raw)
                    if made.get('id') != file_id:
                        raise ValueError('unexpected file ID')
                    self._confirm_create(file_id, kind)
                    return made
                except (ValueError, AttributeError):
                    raise self._create_unknown() from None
            except DriveError as exc:
                if not (exc.uncertain or exc.retryable or exc.status == 409):
                    raise
                # Even the final lost reply is reconciled. A 404 or failed read
                # remains unknown; it never authorizes a new ID or overwrite.
                try:
                    found = self._created_file(file_id, signature=signature, digest=digest)
                except Conflict:
                    raise
                except DriveError:
                    raise self._create_unknown() from None
                if found is not None:
                    self._confirm_create(file_id, kind)
                    return found
                if attempt + 1 == WRITE_ATTEMPTS:
                    raise self._create_unknown() from None
                self._backoff(attempt, exc)

    def files(self, kind):
        if kind not in ("backup", "auto-backup", "export", "raw"):
            raise DriveError("文件类型不正确")
        return self.find(f"'{self.folder}' in parents and appProperties has {{ key='kind' and value='{kind}' }}")

    def raw_by_hash(self, digest):
        if len(digest) != 64 or any(x not in '0123456789abcdef' for x in digest):
            raise DriveError('文件摘要不正确')
        return self.find(f"'{self.folder}' in parents and appProperties has {{ key='kind' and value='raw' }} "
                         f"and appProperties has {{ key='sha256' and value='{digest}' }}")

    def books_page(self, page='', *, owner=None, shared=False):
        if owner is not None and shared:
            raise DriveError('书库筛选条件不正确')
        args = dict(q=f"trashed=false and '{self.folder}' in parents and appProperties has {{ key='kind' and value='raw' }}",
                    fields='nextPageToken,files(id,name,size,modifiedTime,appProperties)', pageSize=50, orderBy='createdTime desc')
        if owner is not None:
            if len(owner) != 32 or any(x not in '0123456789abcdef' for x in owner):
                raise DriveError('上传账户编号不正确')
            args['q'] += f" and appProperties has {{ key='uploader_id' and value='{owner}' }}"
        # shared=True deliberately has no provenance filter. Case-insensitive
        # TXT/privacy/human-source/holdout checks live in cloud_books, so older
        # metadata and mixed-case extensions follow the same direct-read rules.
        if page:
            args['pageToken'] = page
        return self.json('/files?' + urllib.parse.urlencode(args))

    def file_info(self, file_id, kinds):
        if not file_id or any(x not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for x in file_id):
            raise DriveError("文件编号不正确")
        meta = self.json(f"/files/{file_id}?fields=id,name,size,parents,appProperties,trashed")
        if meta.get("trashed") or self.folder not in meta.get("parents", []) or meta.get("appProperties", {}).get("kind") not in kinds:
            raise DriveError("只能使用本应用工作目录中的对应文件")
        return meta

    def read_file(self, file_id, kinds):
        self.file_info(file_id, kinds)
        return self.call(f"/files/{file_id}?alt=media")[0]

    def trash(self, file_id):
        self.json(f"/files/{file_id}", method="PATCH", body={"trashed": True})
