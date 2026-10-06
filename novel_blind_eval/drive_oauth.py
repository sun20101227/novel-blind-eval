"""Browser OAuth for an administrator's personal Google Drive.

The administrator enters only the Google OAuth web-client credentials in the
settings page. The authorization code is exchanged on the server; the refresh
token and the app-created folder ID are stored in SQLite through the normal
integration settings table. No database or command-line credential editing is
needed.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from . import integrations

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_NAME = "novel-blind-eval训练成果"
STATE_TTL = 600


class OAuthError(Exception):
    pass


def _json_request(url, *, method="GET", body=None, access_token=""):
    headers = {"Accept": "application/json"}
    if access_token:
        headers["Authorization"] = "Bearer " + access_token
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            return json.load(response)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError, KeyError):
        raise OAuthError("Google 请求失败，请检查 OAuth 配置和服务器网络") from None


def _token(values, code, redirect_uri, verifier):
    body = urllib.parse.urlencode({
        "code": code,
        "client_id": values["DRIVE_CLIENT_ID"],
        "client_secret": values["DRIVE_CLIENT_SECRET"],
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            result = json.load(response)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError, KeyError):
        raise OAuthError("Google 授权失败，请检查 Client ID、Secret 和回调地址") from None
    if not result.get("access_token"):
        raise OAuthError("Google 没有返回访问令牌，请重新连接 Google Drive")
    return result


def _check_client(values):
    if not values.get("DRIVE_CLIENT_ID") or not values.get("DRIVE_CLIENT_SECRET"):
        raise OAuthError("先保存 Google OAuth Client ID 和 Client Secret")


def begin(c, values, redirect_uri):
    _check_client(values)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    patch = {
        "DRIVE_OAUTH_STATE": hashlib.sha256(state.encode()).hexdigest(),
        "DRIVE_OAUTH_VERIFIER": verifier,
        "DRIVE_OAUTH_REDIRECT": redirect_uri,
        "DRIVE_OAUTH_EXPIRES": str(time.time() + STATE_TTL),
    }
    integrations.set_values(c, patch)
    query = urllib.parse.urlencode({
        "client_id": values["DRIVE_CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return {"url": AUTH_URL + "?" + query, "expires_in": STATE_TTL}


def _folder(access_token, existing=""):
    if existing:
        try:
            found = _json_request(DRIVE_API + "/files/" + urllib.parse.quote(existing, safe="") +
                                  "?supportsAllDrives=true&fields=id,name,mimeType,trashed,capabilities(canAddChildren)",
                                  access_token=access_token)
            if (found.get("id") == existing and not found.get("trashed") and
                    found.get("mimeType") == "application/vnd.google-apps.folder" and
                    found.get("capabilities", {}).get("canAddChildren")):
                return found
        except OAuthError:
            pass
    query = urllib.parse.urlencode({
        "q": "name='" + FOLDER_NAME.replace("'", "\\'") + "' and mimeType='application/vnd.google-apps.folder' and trashed=false",
        "spaces": "drive", "pageSize": "10", "fields": "files(id,name,mimeType,trashed,capabilities(canAddChildren))",
    })
    found = _json_request(DRIVE_API + "/files?" + query, access_token=access_token).get("files", [])
    for item in found:
        if item.get("capabilities", {}).get("canAddChildren"):
            return item
    return _json_request(DRIVE_API + "/files?supportsAllDrives=true&fields=id,name,mimeType", method="POST",
                         body={"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"},
                         access_token=access_token)


def finish(c, values, params, redirect_uri):
    if params.get("error", [""])[0]:
        raise OAuthError("Google 授权已取消，请重新点击连接 Google Drive")
    state = params.get("state", [""])[0]
    expected = values.get("DRIVE_OAUTH_STATE", "")
    if not state or not expected or not hmac.compare_digest(hashlib.sha256(state.encode()).hexdigest(), expected):
        raise OAuthError("Google 授权状态已失效，请从设置页重新开始")
    if values.get("DRIVE_OAUTH_REDIRECT") != redirect_uri or float(values.get("DRIVE_OAUTH_EXPIRES") or 0) < time.time():
        raise OAuthError("Google 授权已超时，请从设置页重新开始")
    code = params.get("code", [""])[0]
    verifier = values.get("DRIVE_OAUTH_VERIFIER", "")
    if not code or not verifier:
        raise OAuthError("Google 没有返回完整授权信息，请重新开始")
    token = _token(values, code, redirect_uri, verifier)
    refresh = token.get("refresh_token") or values.get("DRIVE_REFRESH_TOKEN", "")
    if not refresh:
        raise OAuthError("Google 没有返回长期授权，请重新连接并允许离线访问")
    access = token["access_token"]
    about = _json_request(DRIVE_API + "/about?fields=user(emailAddress,displayName)", access_token=access)
    folder = _folder(access, values.get("DRIVE_FOLDER_ID", ""))
    integrations.set_values(c, {
        "DRIVE_REFRESH_TOKEN": refresh,
        "DRIVE_FOLDER_ID": folder["id"],
        "DRIVE_ACCOUNT_EMAIL": about.get("user", {}).get("emailAddress", ""),
        "DRIVE_CONNECTED_AT": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "DRIVE_OAUTH_STATE": "", "DRIVE_OAUTH_VERIFIER": "", "DRIVE_OAUTH_REDIRECT": "", "DRIVE_OAUTH_EXPIRES": "",
    })
    return {"ok": True, "email": about.get("user", {}).get("emailAddress", ""), "folder": folder["name"]}


def disconnect(c):
    integrations.set_values(c, {"DRIVE_REFRESH_TOKEN": "", "DRIVE_FOLDER_ID": "",
                                 "DRIVE_ACCOUNT_EMAIL": "", "DRIVE_CONNECTED_AT": ""})
    return {"ok": True}
