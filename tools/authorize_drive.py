"""Run on your own computer to authorize Drive. Writes secrets to a local file only."""
import argparse
import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description="Google Drive OAuth 授权（本机运行，不在服务器浏览器内输入 Google 密码）")
    ap.add_argument("--client-file", required=True, help="Google Cloud 下载的桌面应用 OAuth 客户端 JSON")
    ap.add_argument("--out", default="drive-credentials.env", help="本地凭据输出文件，不要提交到 Git")
    args = ap.parse_args()
    client = json.loads(Path(args.client_file).read_text(encoding="utf-8")).get("installed")
    if not client:
        ap.error("需要桌面应用（installed）类型的 OAuth 客户端文件")
    target = Path(args.out).resolve()
    if target.exists():
        ap.error("输出文件已存在，请指定新的 --out 文件名")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            ok = parsed.path == "/callback" and secrets.compare_digest(query.get("state", [""])[0], state)
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if ok:
                result.update(code=query.get("code", [""])[0], error=query.get("error", [""])[0])
            self.wfile.write(("授权响应已收到，可返回终端。" if ok else "无效的授权响应。").encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(dict(
            client_id=client["client_id"], redirect_uri=redirect, response_type="code", state=state,
            scope="https://www.googleapis.com/auth/drive.file", access_type="offline", prompt="consent",
            code_challenge=challenge, code_challenge_method="S256"))
        print("请在打开的浏览器中完成 Google 授权（5 分钟内有效）。")
        print("若未自动打开，可复制以下授权地址：\n" + url)
        webbrowser.open(url)
        deadline = time.time() + 300
        server.timeout = 1
        while not result and time.time() < deadline:
            server.handle_request()
    if not result.get("code"):
        raise SystemExit("授权取消或超时，没有保存凭据。")
    body = urllib.parse.urlencode(dict(code=result["code"], client_id=client["client_id"], client_secret=client["client_secret"],
                                      redirect_uri=redirect, code_verifier=verifier, grant_type="authorization_code")).encode()
    try:
        with urllib.request.urlopen("https://oauth2.googleapis.com/token", data=body, timeout=30) as response:
            token = json.load(response)
        refresh = token["refresh_token"]
        # drive.file can only access files created/selected for this app. Create a dedicated
        # folder now so we never request full read/write access to the user's entire Drive.
        req = urllib.request.Request("https://www.googleapis.com/drive/v3/files?fields=id", data=json.dumps(
            dict(name="novel-blind-eval训练成果", mimeType="application/vnd.google-apps.folder")).encode(),
            headers={"Authorization": "Bearer " + token["access_token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as response:
            folder = json.load(response)["id"]
    except (OSError, ValueError, KeyError):
        raise SystemExit("Google 授权或创建文件夹失败，请检查网络和 Drive API 设置后重试。") from None
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        for key, value in dict(DRIVE_CLIENT_ID=client["client_id"], DRIVE_CLIENT_SECRET=client["client_secret"],
                               DRIVE_REFRESH_TOKEN=refresh, DRIVE_FOLDER_ID=folder).items():
            f.write(f"{key}={value}\n")
    print(f"授权成功，凭据已写入 {target}。把其中四项填到管理员设置页或 GPU 服务器的 .env。")
    print("专用云盘文件夹：https://drive.google.com/drive/folders/" + folder)


if __name__ == "__main__":
    main()
