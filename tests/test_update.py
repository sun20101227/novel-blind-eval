"""网页端更新：压缩包安装（假的 GitHub 接口）和 git 克隆（本地仓库）两种方式；自检不过不动代码；
.env、数据目录、自己加的文件不动；能回到上一版；令牌不会发给浏览器。"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())       # 单独跑这个文件时，不碰真正的数据目录
os.environ.setdefault("ADMIN_TOKEN", "test-token")

from novel_blind_eval import config, db, server, update  # noqa: E402

GOOD = "github_pat_" + "a" * 40
PASS = "import unittest, novel_blind_eval\n\nclass T(unittest.TestCase):\n    def test_version(self):\n        self.assertEqual(novel_blind_eval.V, {v})\n"
FAIL = "import unittest\n\nclass T(unittest.TestCase):\n    def test_broken(self):\n        self.fail('新版本坏了')\n"


def tree(v, **extra):
    """一个版本的全部代码文件。"""
    t = {"run.py": "print('run')\n", "novel_blind_eval/__init__.py": f"V = {v}\n", "static/a.txt": f"a{v}\n",
         "tests/test_ok.py": PASS.format(v=v)}
    t.update(extra)
    return {k: v for k, v in t.items() if v is not None}


class FakeGitHub:
    """假的 GitHub 接口：commits / compare / zipball（302 跳到下载地址），只认一个令牌；没带令牌 404（和私有仓库一样）。"""
    def __init__(self):
        self.commits = []                                # [(sha, message, files)]，从旧到新
        self.zip_override = {}
        gh = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, obj=None, raw=None, headers=()):
                data = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = urllib.parse.urlparse(self.path).path
                if path.startswith("/codeload/"):
                    return self.reply(200, raw=gh.zip(path.rsplit("/", 1)[1]))
                auth = self.headers.get("Authorization")
                if auth != "Bearer " + GOOD:
                    return self.reply(401 if auth else 404, {"message": "Bad credentials" if auth else "Not Found"})
                if path == "/repos/o/r/commits/main":
                    return self.reply(200, gh.commit(-1))
                m = re.fullmatch(r"/repos/o/r/compare/(\w+)\.\.\.(\w+)", path)
                if m:
                    i, j = gh.index(m.group(1)), gh.index(m.group(2))
                    if i is None or j is None:
                        return self.reply(404, {"message": "Not Found"})
                    st = "identical" if i == j else "ahead" if j > i else "behind"
                    return self.reply(200, {"status": st, "commits": [gh.commit(k) for k in range(i + 1, j + 1)]})
                m = re.fullmatch(r"/repos/o/r/zipball/(\w+)", path)
                if m:
                    return self.reply(302, {}, headers=[("Location", "/codeload/" + m.group(1))])
                return self.reply(404, {"message": "Not Found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def add(self, message, files):
        sha = hashlib.sha1(f"{len(self.commits)}{message}".encode()).hexdigest()
        self.commits.append((sha, message, files))
        return sha

    def index(self, sha):
        return next((i for i, c in enumerate(self.commits) if c[0] == sha), None)

    def commit(self, i):
        sha, message, _ = self.commits[i]
        return {"sha": sha, "commit": {"message": message + "\n\n正文", "committer": {"date": f"2026-10-0{i + 1}T00:00:00Z"},
                                       "author": {"name": "测试员"}}}

    def zip(self, sha):
        if sha in self.zip_override:
            return self.zip_override[sha]
        files = self.commits[self.index(sha)][2]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for path, content in files.items():
                zi = zipfile.ZipInfo(f"o-r-{sha[:7]}/{path}")
                zi.external_attr = (0o100755 if path.endswith(".sh") else 0o100644) << 16
                z.writestr(zi, content)
        return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root, data = self.tmp / "site", self.tmp / "data"
        self.root.mkdir()
        for name, value in dict(STORAGE_BACKEND="local", DATA_DIR=data, DB_PATH=data / "novel-blind-eval.db", BACKUP_DIR=data / "backups", GITHUB_TOKEN="",
                                UPDATE_REPO="o/r", UPDATE_BRANCH="main", UPDATE_GIT_URL="").items():
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        for p in (patch.object(update, "ROOT", self.root), patch.dict(os.environ, NOVEL_BLIND_EVAL_SUPERVISED="1")):
            p.start()
            self.addCleanup(p.stop)
        self.exits = []
        p = patch.object(update, "_exit", side_effect=self.exits.append)
        p.start()
        self.addCleanup(p.stop)
        db.init()

    def run_job(self, action, **kw):
        st = update.start(action, wait=True, **kw)
        return st["job"]

    def wait_exit(self):
        for _ in range(100):
            if self.exits:
                return self.exits
            time.sleep(0.05)
        return self.exits

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")


class ArchiveTest(Base):
    def setUp(self):
        super().setUp()
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.httpd.shutdown)
        p = patch.object(config, "UPDATE_API", self.gh.url)
        p.start()
        self.addCleanup(p.stop)
        self.v1 = self.gh.add("第一版", tree(1, **{"old_only.txt": "旧版才有\n", "start.sh": "echo 1\n"}))
        for rel, content in self.gh.commits[0][2].items():               # 服务器上装的是第一版
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(content, encoding="utf-8")
        update._write_manifest(dict(sha=self.v1, date="2026-10-01T00:00:00Z", message="第一版", files=sorted(self.gh.commits[0][2])))
        (self.root / ".env").write_text("ADMIN_TOKEN=原来的\n", encoding="utf-8")
        (self.root / "我的笔记.txt").write_text("自己加的文件\n", encoding="utf-8")
        (self.root / "data").mkdir()
        (self.root / "data" / "novel-blind-eval.db").write_text("数据库\n", encoding="utf-8")
        update.save_token(GOOD)

    def test_legacy_manifest_and_credentials_directory_protection(self):
        manifest = self.root / update.MANIFEST
        manifest.rename(self.root / ".renwei-install.json")
        self.assertEqual(update.current()["sha"], self.v1)
        for name in (".secrets/credentials.json", ".SECRETS/credentials.json", ".updates/state.json"):
            self.assertIsNone(update._rel(name))

    def test_update_then_roll_back(self):
        v2 = self.gh.add("第二版：加了 b", tree(2, **{"static/b.txt": "b\n", "start.sh": "echo 2\n", ".env": "ADMIN_TOKEN=被换掉\n",
                                                  "data/novel-blind-eval.db": "空数据库\n"}))
        self.assertEqual(update.mode(), "archive")
        info = update.check()
        self.assertEqual((info["status"], info["n_commits"], info["can_update"]), ("behind", 1, True))
        self.assertEqual(info["commits"][0]["message"], "第二版：加了 b")
        job = self.run_job("update")
        self.assertEqual(job["error"], "", job)
        self.assertEqual(self.read("novel_blind_eval/__init__.py"), "V = 2\n")
        self.assertEqual(self.read("static/b.txt"), "b\n")
        self.assertFalse((self.root / "old_only.txt").exists())                  # 新版本删掉的代码文件跟着删
        self.assertEqual(self.read(".env"), "ADMIN_TOKEN=原来的\n")              # .env、数据目录、自己加的文件都不动
        self.assertEqual(self.read("data/novel-blind-eval.db"), "数据库\n")
        self.assertEqual(self.read("我的笔记.txt"), "自己加的文件\n")
        self.assertEqual(update.current()["sha"], v2)
        if os.name != "nt":
            self.assertTrue(os.stat(self.root / "start.sh").st_mode & 0o100)
        self.assertEqual(self.wait_exit(), [update.RESTART_EXIT])                # 退出码 3，守护程序会重新启动
        self.assertTrue(list(config.BACKUP_DIR.glob("*-update.db")))             # 替换前备份了数据库
        self.assertEqual(update.check()["status"], "up_to_date")
        # 回到上一版
        job = self.run_job("rollback")
        self.assertEqual(job["error"], "", job)
        self.assertEqual(self.read("novel_blind_eval/__init__.py"), "V = 1\n")
        self.assertEqual(self.read("old_only.txt"), "旧版才有\n")
        self.assertFalse((self.root / "static" / "b.txt").exists())
        self.assertEqual(update.current()["sha"], self.v1)
        self.assertEqual(self.read("我的笔记.txt"), "自己加的文件\n")
        self.assertFalse(update.status()["rollback"])                            # 只能回退一步
        self.assertIn("没有可以回退", self.run_job("rollback")["error"])

    def test_broken_version_is_not_installed(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.gh.add("测试过不了", tree(3, **{"tests/test_ok.py": FAIL}))
        job = self.run_job("update")
        self.assertIn("没通过测试", job["error"])
        self.assertIn("新版本坏了", job["error"])
        self.gh.add("语法错误", tree(4, **{"novel_blind_eval/bad.py": "def (:\n"}))
        self.assertIn("语法错误", self.run_job("update")["error"])
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)                                          # 一个字节都没动
        self.assertEqual(self.exits, [])
        self.assertFalse(update.status()["last"]["ok"])

    def test_unsafe_archive_is_rejected(self):
        sha = self.gh.add("恶意的包", tree(5))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for path, content in tree(5).items():
                z.writestr(f"o-r-x/{path}", content)
            z.writestr("o-r-x/../../逃出去.txt", "x")
        self.gh.zip_override[sha] = buf.getvalue()
        self.assertIn("不安全的路径", self.run_job("update")["error"])
        self.assertFalse(list(self.tmp.rglob("逃出去.txt")))

    def test_token_problems_are_explained(self):
        self.gh.add("第二版", tree(2))
        update.save_token("")
        with self.assertRaises(update.UpdateError) as e:
            update.check()
        self.assertIn("私有", str(e.exception))
        update.save_token("ghp_" + "b" * 36)
        with self.assertRaises(update.UpdateError) as e:
            update.check()
        self.assertIn("令牌无效", str(e.exception))
        with self.assertRaises(update.UpdateError):
            update.save_token("这不是令牌")
        with patch.object(config, "GITHUB_TOKEN", GOOD):                        # 网页里填的优先，清掉以后用 .env 的
            self.assertEqual(update.token()[1], "page")
            update.save_token("")
            self.assertEqual(update.token(), (GOOD, "env"))
            self.assertEqual(update.check()["status"], "behind")

    def test_unknown_version_and_unsupervised(self):
        (self.root / update.MANIFEST).unlink()
        self.gh.add("第二版", tree(2))
        info = update.check()
        self.assertEqual((info["status"], info["can_update"]), ("unknown", True))
        with patch.dict(os.environ, NOVEL_BLIND_EVAL_SUPERVISED="", INVOCATION_ID=""):
            st = update.start("update", wait=True)
        self.assertEqual(st["job"]["error"], "")
        self.assertIn("手动重新启动", st["job"]["note"])                          # 没人守护：不退出，提示手动重启
        time.sleep(1.8)
        self.assertEqual(self.exits, [])
        self.assertEqual(self.read("novel_blind_eval/__init__.py"), "V = 2\n")
        self.assertEqual(self.read("old_only.txt"), "旧版才有\n")                 # 没有旧清单，不知道哪些是旧代码，不删

    def test_docker_is_refused(self):
        with patch.object(update, "mode", return_value="docker"):
            with self.assertRaises(update.UpdateError):
                update.start("update")
            self.assertIn("docker compose", update.status()["docker_note"])


class ReleaseChannelTest(Base):
    def test_archive_install_follows_server_release(self):
        old = "a" * 40
        new = "b" * 40
        update._write_manifest(dict(sha=old, date="2026-10-01T00:00:00Z", message="旧版", ref="server-v1.0.0",
                                    channel="release", files=[]))
        with patch.object(config, "UPDATE_CHANNEL", "release"), patch.object(config, "UPDATE_RELEASE_PREFIX", "server-v"), \
             patch.object(update, "_api", side_effect=lambda path, raw=False: {
                 "/repos/o/r/releases?per_page=100": [{"tag_name": "server-v1.0.1", "name": "server-v1.0.1",
                                                         "published_at": "2026-10-02T00:00:00Z", "html_url": "https://example/release"}],
                 "/repos/o/r/commits/server-v1.0.1": {"sha": new, "commit": {"committer": {"date": "2026-10-02T00:00:00Z"},
                                                                            "author": {"name": "release-bot"}, "message": "服务器版"}},
                 f"/repos/o/r/compare/{old}...{new}": {"status": "ahead", "commits": []},
             }[path]):
            result = update.check()
        self.assertEqual(result["channel"], "release")
        self.assertEqual(result["status"], "behind")
        self.assertEqual(result["latest"]["ref"], "server-v1.0.1")


@unittest.skipUnless(shutil.which("git"), "没有 git")
class GitTest(Base):
    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=测试员", "-c", "user.email=t@example.com", *args], cwd=cwd,
                              capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()

    def commit(self, files, message):
        for rel, content in files.items():
            (self.dev / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.dev / rel).write_text(content, encoding="utf-8")
        self.git(self.dev, "add", "-A")
        self.git(self.dev, "commit", "-q", "-m", message)
        self.git(self.dev, "push", "-q", "origin", "main")
        return self.git(self.dev, "rev-parse", "HEAD")

    def setUp(self):
        super().setUp()
        bare, self.dev = self.tmp / "origin.git", self.tmp / "dev"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(bare))
        self.git(self.tmp, "clone", "-q", str(bare), str(self.dev))
        self.git(self.dev, "checkout", "-q", "-b", "main")
        self.v1 = self.commit(tree(1), "第一版")
        shutil.rmtree(self.root)
        self.git(self.tmp, "clone", "-q", str(bare), str(self.root))             # 服务器上 git clone 的
        p = patch.object(config, "UPDATE_GIT_URL", str(bare))
        p.start()
        self.addCleanup(p.stop)

    def test_fast_forward_then_roll_back(self):
        self.assertEqual(update.mode(), "git")
        self.assertEqual(update.current()["sha"], self.v1)
        v2 = self.commit(tree(2, **{"static/b.txt": "b\n"}), "第二版")
        info = update.check()
        self.assertEqual((info["status"], [c["message"] for c in info["commits"]]), ("behind", ["第二版"]))
        job = self.run_job("update")
        self.assertEqual(job["error"], "", job)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), v2)
        self.assertEqual(self.read("novel_blind_eval/__init__.py"), "V = 2\n")
        self.assertEqual(self.wait_exit(), [update.RESTART_EXIT])
        job = self.run_job("rollback")
        self.assertEqual(job["error"], "", job)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.v1)
        self.assertFalse((self.root / "static" / "b.txt").exists())

    def test_local_changes_block_update(self):
        self.commit(tree(2), "第二版")
        (self.root / "run.py").write_text("print('服务器上改过')\n", encoding="utf-8")
        info = update.check()
        self.assertEqual((info["dirty"], info["can_update"]), (["run.py"], False))
        self.assertIn("改过这些代码文件", self.run_job("update")["error"])
        self.assertEqual(self.read("run.py"), "print('服务器上改过')\n")
        self.git(self.root, "checkout", "--", "run.py")
        self.commit(tree(3, **{"tests/test_ok.py": FAIL}), "测试过不了")
        self.assertIn("没通过测试", self.run_job("update")["error"])
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.v1)


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        p = patch.object(config, "RATE_LIMIT_PER_MIN", 100000)
        p.start()
        self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def call(self, method, path, body=None, admin=True):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"X-Admin-Token": config.ADMIN_TOKEN} if admin else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode("utf-8")

    def test_token_never_goes_back_to_browser(self):
        self.assertEqual(self.call("GET", "/api/admin/update", admin=False)[0], 401)
        s, page = self.call("GET", "/update", admin=False)
        self.assertEqual(s, 200)
        self.assertIn('id="authForm"', page)  # protected pages redirect visitors to account login
        s, out = self.call("POST", "/api/admin/update/token", {"token": GOOD})
        self.assertEqual(s, 200, out)
        self.assertNotIn(GOOD, out)
        self.assertEqual(json.loads(out)["token"], {"set": True, "source": "page", "hint": "…aaaa"})
        self.assertEqual(self.call("POST", "/api/admin/update/token", {"token": "不是令牌"})[0], 400)
        self.assertEqual(self.call("POST", "/api/admin/update/nope", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
