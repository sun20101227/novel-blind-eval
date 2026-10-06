"""网页端更新：管理页「从 GitHub 更新」拉新版本，自检通过后替换代码、自动重启。

两种安装方式，自动判断：
- git 克隆：git fetch，只做快进合并，跟随 UPDATE_BRANCH。服务器上改过代码、或者和 GitHub 分叉了，就不更新。
- Release 压缩包：默认只看 UPDATE_RELEASE_PREFIX 开头的 GitHub Release，只替换代码文件；
  .env、数据目录和自己加的文件都不动。替换前把要覆盖、删除的旧文件备份一份，可以一键回到上一版。
在 Docker 里不做网页更新：代码打包在镜像里，重建容器就回到镜像的版本。

仓库是私有的，要一个只读令牌：GitHub → Settings → Developer settings → Fine-grained tokens，
只选这个仓库，权限 Contents: Read-only。在管理页里填（存在数据目录的 .github_token），或者写在 .env 的 GITHUB_TOKEN。

替换之前先在临时目录里自检（编译全部代码，再跑一遍测试），不通过就不动现有代码。
更新完进程以退出码 3 结束，由守护它的程序重新启动：start.sh / START.bat 里的循环、systemd、Windows 版启动器。
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import config, db

RESTART_EXIT = 3                      # 退出码 3：已经更新好了，请重新启动我
MANIFEST = ".novel-blind-eval-install.json"     # 压缩包安装的清单：装的是哪个版本、哪些文件是代码
PROTECTED = {".env", ".secrets", ".updates", ".renwei-install.json", MANIFEST}        # 更新永远不碰的文件；数据目录 data/ 也不碰
MAX_ZIP = 100 * 1024 * 1024
KEEP_BACKUPS = 3
ROOT = config.ROOT
_exit = os._exit                      # 测试里换掉
DOCKER_MSG = ("在 Docker 里不能从网页更新：代码打包在镜像里，重建容器就会回到镜像里的版本。"
              "请在服务器上 git pull，再 docker compose up -d --build。")
# 跑新版本的测试时只带这些环境变量，免得 .env 里的口令、key 混进测试
KEEP_ENV = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
            "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG", "LC_ALL"}
# 自检：只从新版本目录里导入代码，跑它自己的测试
SELF_TEST = """import sys, unittest
stage = sys.argv[1]
sys.path.insert(0, stage)
import novel_blind_eval
assert novel_blind_eval.__file__.startswith(stage), "测的不是新版本：" + novel_blind_eval.__file__
suite = unittest.defaultTestLoader.discover(stage + "/tests")      # 和 python -m unittest discover tests 一样
sys.exit(0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1)
"""


class UpdateError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def need(cond, msg, status=400):
    if not cond:
        raise UpdateError(msg, status)


# ------------------------------------------------------------ 环境

def mode():
    """docker：不支持网页更新；git：git 克隆的目录；archive：压缩包安装。"""
    if Path("/.dockerenv").exists():
        return "docker"
    if (ROOT / ".git").exists() and shutil.which("git"):
        return "git"
    return "archive"


def supervised():
    """更新完退出以后，会不会有程序把它重新拉起来（start.sh / START.bat / Windows 启动器设 NOVEL_BLIND_EVAL_SUPERVISED=1，systemd 会设 INVOCATION_ID）。"""
    return os.environ.get("NOVEL_BLIND_EVAL_SUPERVISED") == "1" or bool(os.environ.get("INVOCATION_ID"))


def _dir():
    """下载、临时解压、旧代码备份、上次更新的结果都放在 <数据目录>/updates/。"""
    need(config.STORAGE_BACKEND == "local", "云盘模式请使用系统设置中的版本更新")
    d = config.DATA_DIR / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _repo():
    need(re.fullmatch(r"[\w.-]+/[\w.-]+", config.UPDATE_REPO or ""), f"UPDATE_REPO 应该是“所有者/仓库名”，现在是：{config.UPDATE_REPO}")
    return config.UPDATE_REPO


def _channel():
    """Release archives follow server-v* releases; git installs follow a branch."""
    need(config.UPDATE_CHANNEL in ("branch", "release"), "UPDATE_CHANNEL 只能是 branch 或 release")
    return config.UPDATE_CHANNEL


# ------------------------------------------------------------ 令牌

def _token_file():
    return config.DATA_DIR / ".github_token"


def token():
    """(令牌, 来源)。网页里填的优先，其次是 .env 的 GITHUB_TOKEN。"""
    try:
        t = _token_file().read_text(encoding="utf-8").strip()
        if t:
            return t, "page"
    except OSError:
        pass
    return (config.GITHUB_TOKEN, "env") if config.GITHUB_TOKEN else ("", "")


def save_token(value):
    """在网页里填令牌；填空就删掉网页里填的那个（回到 .env 的）。"""
    value = str(value or "").strip()
    f = _token_file()
    if not value:
        f.unlink(missing_ok=True)
        return
    need(re.fullmatch(r"[A-Za-z0-9_]{20,255}", value), "令牌的格式不对：应该是 github_pat_ 或 ghp_ 开头的一串字母数字")
    f.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)    # 只有运行网站的用户能读
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    os.chmod(f, 0o600)


# ------------------------------------------------------------ 当前版本

def _manifest():
    try:
        path = ROOT / MANIFEST
        if not path.exists():
            path = ROOT / ".renwei-install.json"  # Existing archive installs keep their version identity.
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def _write_manifest(m):
    tmp = ROOT / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ROOT / MANIFEST)


def current():
    """现在装的版本：{sha, date, message}。不知道的话 sha 是空的（比如自己下载源码包解压的）。"""
    if mode() == "git":
        out = _git("log", "-1", "--format=%H%x00%cI%x00%s", check=False)
        sha, date, msg = (out.split("\x00") + ["", "", ""])[:3]
        return dict(sha=sha, date=date, message=msg)
    m = _manifest()
    return dict(sha=m.get("sha", ""), date=m.get("date", ""), message=m.get("message", ""))


# ------------------------------------------------------------ git

_git_ver = None


def _git_version():
    global _git_ver
    if _git_ver is None:
        m = re.search(r"(\d+)\.(\d+)", subprocess.run(["git", "--version"], capture_output=True, text=True).stdout)
        _git_ver = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return _git_ver


def _git(*args, check=True, auth=False, timeout=180):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C", LANGUAGE="C")
    cmd = ["git", "-C", str(ROOT)]
    tok = token()[0] if auth else ""
    if tok:
        # 令牌放在请求头里，不写进 .git/config，也不出现在 FETCH_HEAD 里；git 2.31 起连命令行也看不到
        header = "Authorization: Basic " + base64.b64encode(f"x-access-token:{tok}".encode()).decode()
        if _git_version() >= (2, 31):
            env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader", GIT_CONFIG_VALUE_0=header)
        else:
            cmd += ["-c", "http.extraHeader=" + header]
    try:
        r = subprocess.run(cmd + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UpdateError("git 等了太久没有反应，检查服务器到 GitHub 的网络", 502) from None
    if check and r.returncode:
        raise UpdateError(_git_error(r.stderr or r.stdout), 502)
    return r.stdout.rstrip()          # 不去掉开头的空格：status --porcelain 第一行的状态列可能是空格


def _git_error(msg):
    m = msg.strip()
    if "dubious ownership" in m:
        return (f"git 拒绝操作：代码目录 {ROOT} 的所有者不是运行网站的用户。把目录交给运行网站的用户"
                f"（sudo chown -R <用户> {ROOT}），或者以这个用户运行 git config --global --add safe.directory {ROOT}")
    if re.search(r"Authentication failed|could not read Username|terminal prompts disabled|\b40[13]\b", m):
        return "GitHub 拒绝了：令牌无效、过期，或者没有这个仓库的读取权限"
    if re.search(r"Repository not found|not found", m, re.I):
        return f"找不到仓库：私有仓库要填有读取权限的令牌，或者检查 UPDATE_REPO（现在是 {config.UPDATE_REPO}）"
    if re.search(r"Could not resolve host|Failed to connect|timed out|unable to access", m):
        return "连不上 GitHub，检查服务器的网络：" + m[-200:]
    return "git 出错了：" + m[-500:]


def _fetch(ref=None):
    """把 GitHub 上的分支拉到 FETCH_HEAD。填了令牌就用令牌走 https；没填就用克隆时的 origin（比如配好的 SSH 部署密钥）。"""
    remote = config.UPDATE_GIT_URL or (f"https://github.com/{_repo()}.git" if token()[0] else "origin")
    _git("fetch", "--no-tags", "--quiet", remote, ref or config.UPDATE_BRANCH, auth=True)
    return _git("rev-parse", "FETCH_HEAD")


def _is_ancestor(a, b):
    return subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", a, b], capture_output=True).returncode == 0


def _dirty():
    out = _git("-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=no")
    return [line[3:] for line in out.splitlines() if line.strip()]


# ------------------------------------------------------------ GitHub 接口

class CredentialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        out = super().redirect_request(req, fp, code, msg, headers, newurl)
        if out and urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            out.remove_header('Authorization')
        if out and urllib.parse.urlsplit(req.full_url).scheme == 'https':
            need(urllib.parse.urlsplit(newurl).scheme == 'https', '拒绝不安全的下载跳转')
        return out


def _api(path, raw=False, asset=False):
    tok = token()[0]
    req = urllib.request.Request(config.UPDATE_API.rstrip("/") + path, headers={
        "Accept": "application/octet-stream" if asset else "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "novel-blind-eval-updater",
        **({"Authorization": "Bearer " + tok} if tok else {})})
    try:
        with urllib.request.build_opener(CredentialRedirect).open(req, timeout=60) as r:
            data = r.read(MAX_ZIP + 1)
    except urllib.error.HTTPError as e:
        with e:
            raise UpdateError(_api_error(e), 502) from None
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"连不上 GitHub（{getattr(e, 'reason', e)}），检查服务器的网络", 502) from None
    need(len(data) <= MAX_ZIP, "下载的文件太大了，不像是这个项目", 502)
    return data if raw else json.loads(data)


def _api_error(e):
    if e.code == 401:
        return "GitHub 令牌无效或者已经过期，请重新生成一个"
    if e.code == 403 and e.headers.get("X-RateLimit-Remaining") == "0":
        return "GitHub 接口的调用次数用完了，过一会儿再试"
    if e.code in (403, 404):
        return (f"在 GitHub 上找不到仓库 {config.UPDATE_REPO} 的更新源。仓库是私有的，"
                "要填一个有这个仓库读取权限（Contents: Read-only）的令牌；也可能是 UPDATE_REPO、分支或 Release 前缀写错了")
    return f"GitHub 返回了错误 {e.code}"


def _commit(c):
    return dict(sha=c["sha"], date=c["commit"]["committer"]["date"], author=c["commit"]["author"]["name"],
                message=c["commit"]["message"].split("\n", 1)[0])


def _latest_release():
    releases = _api(f"/repos/{_repo()}/releases?per_page=100")
    candidates = [r for r in releases if not r.get("draft") and not r.get("prerelease") and
                  str(r.get("tag_name", "")).startswith(config.UPDATE_RELEASE_PREFIX)]
    need(candidates, f"GitHub 上还没有 {config.UPDATE_RELEASE_PREFIX} 开头的服务器 Release")
    release = max(candidates, key=lambda r: r.get("published_at") or r.get("created_at") or "")
    tag = release["tag_name"]
    latest = _commit(_api(f"/repos/{_repo()}/commits/{urllib.parse.quote(tag, safe='')}"))
    latest.update(ref=tag, release=release.get("name") or tag, release_url=release.get("html_url", ""))
    latest['assets'] = [{k: a[k] for k in ('id', 'name')} for a in release.get('assets', []) if 'id' in a and 'name' in a]
    return latest


# ------------------------------------------------------------ 检查

def check():
    """问 GitHub 有没有新版本：当前版本、最新版本、中间的提交、能不能更新。"""
    m = mode()
    need(m != "docker", DOCKER_MSG)
    cur, dirty = current(), []
    if m == "git":
        dirty = _dirty()
        published = _latest_release() if _channel() == 'release' else None
        sha = _fetch(published['ref'] if published else None)
        need(not published or sha == published['sha'], 'Release 标签在检查中变化，请重新检查')
        fmt = "--format=%H%x00%cI%x00%an%x00%s"
        latest = dict(zip(("sha", "date", "author", "message"), _git("log", "-1", fmt, sha).split("\x00")))
        if published:
            latest.update(published)
        log = _git("log", "--reverse", fmt, f"{cur['sha']}..{sha}") if cur["sha"] else ""
        commits = [dict(zip(("sha", "date", "author", "message"), line.split("\x00"))) for line in log.splitlines() if line]
        status = ("up_to_date" if sha == cur["sha"] else "behind" if _is_ancestor(cur["sha"], sha)
                  else "ahead" if _is_ancestor(sha, cur["sha"]) else "diverged")
    else:
        channel = _channel()
        latest = (_latest_release() if channel == "release" else
                  _commit(_api(f"/repos/{_repo()}/commits/{urllib.parse.quote(config.UPDATE_BRANCH, safe='')}")))
        commits, status = [], "unknown"
        if cur["sha"] == latest["sha"]:
            status = "up_to_date"
        elif cur["sha"]:
            try:
                cmp = _api(f"/repos/{_repo()}/compare/{cur['sha']}...{latest['sha']}")
                status = {"ahead": "behind", "behind": "ahead", "identical": "up_to_date"}.get(cmp["status"], "diverged")
                commits = [_commit(c) for c in cmp.get("commits", [])]
            except UpdateError:
                status = "unknown"              # 当前版本在 GitHub 上找不到（比如从没推送的提交打的包）
    return dict(mode=m, channel=_channel() if m != "docker" else "docker", current=cur, latest=latest, status=status,
                commits=commits[-200:], n_commits=len(commits),
                dirty=dirty, can_update=status in ("behind", "unknown") and not dirty)


# ------------------------------------------------------------ 后台任务：更新 / 回退

_busy = threading.Lock()
_job = {}


def _step(text):
    _job.setdefault("steps", []).append(f"{time.strftime('%H:%M:%S')}  {text}")


def start(action, wait=False, **kw):
    """在后台更新或回退，同时只能有一个。页面轮询 status() 看进度。"""
    need(mode() != "docker", DOCKER_MSG)
    need(_busy.acquire(blocking=False), "已经有一个更新在进行了", 409)
    _job.clear()
    _job.update(action=action, running=True, steps=[], error="", restart=False, restarting=False, note="", result={})

    def run():
        try:
            _job["result"] = (_apply if action == "update" else _rollback)(**kw)
        except UpdateError as e:
            _job["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            _job["error"] = f"出错了：{type(e).__name__}: {e}"
        finally:
            if _job["error"]:
                _step("没有完成：" + _job["error"].split("\n", 1)[0])
            try:
                _save_last()
            except OSError:
                pass
            _job["running"] = False
            _busy.release()
            if _job["restart"]:
                _restart_soon()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    if wait:
        t.join()
    return status()


def _apply(skip_tests=False, expected_sha=None):
    m = mode()
    _step("问 GitHub 要最新版本")
    info = check()
    need(not expected_sha or expected_sha == info['latest']['sha'], '新版本已变化，请重新检查后再更新')
    need(not info["dirty"], "服务器上改过这些代码文件，不自动更新（先处理掉再来）：" + "、".join(info["dirty"][:8]))
    need(info["can_update"], {"up_to_date": "已经是最新版了", "ahead": "服务器上的版本比 GitHub 上的还新，不更新",
                              "diverged": "服务器上的版本和 GitHub 上的分叉了（GitHub 上可能改写过历史），不自动更新"}
         .get(info["status"], "现在不能更新"))
    old, new = info["current"]["sha"], info["latest"]
    with tempfile.TemporaryDirectory(dir=_dir()) as tmp:
        stage = Path(tmp) / "app"
        _step(f"下载新版本 {new['sha'][:7]}（{new['message']}）")
        files = (_download_release(new, stage) if m == 'archive' and info['channel'] == 'release' else
                 _download(new['sha'], stage, m))
        _step("自检：编译全部代码")
        _compile_all(stage)
        if skip_tests:
            _step("跳过测试（管理员选的）")
        else:
            _step("自检：跑一遍新版本的测试（大约一分钟）")
            _run_tests(stage)
        _step("备份数据库")
        snapshot = db.backup('update')
        _step('启动检查：用数据库副本启动新版本，确认网页接口可用')
        _smoke(stage, snapshot)
        _step("替换代码")
        if m == "git":
            _git("merge", "--ff-only", "--quiet", new["sha"])
            backup = ""
        else:
            backup = _install(stage, files, new, old)
    result = dict(from_sha=old, to_sha=new["sha"], to_message=new["message"], mode=m, backup=backup)
    (_dir() / "rollback.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    _step(f"更新好了：{old[:7] or '原来的版本'} → {new['sha'][:7]}")
    _job["restart"] = True
    return result


def _rollback():
    rb = _rollback_info()
    need(rb, "没有可以回退的更新")
    cur = current()["sha"]
    need(cur == rb["to_sha"], "现在装的已经不是上次更新到的版本，不自动回退")
    if rb["mode"] == "git":
        need(mode() == "git" and not _dirty(), "服务器上改过代码文件，不自动回退")
        _step(f"回到 {rb['from_sha'][:7]}")
        _git("reset", "--keep", rb["from_sha"])
    else:
        bdir = _dir() / rb["backup"]
        info = json.loads((bdir / "restore.json").read_text(encoding="utf-8"))
        _step("把备份的旧文件放回去")
        for rel in info["saved"]:
            _put(bdir / "files" / rel, ROOT / rel)
        for rel in info["added"]:
            (ROOT / rel).unlink(missing_ok=True)
        if info["manifest"]:
            _write_manifest(info["manifest"])
        else:
            (ROOT / MANIFEST).unlink(missing_ok=True)
    (_dir() / "rollback.json").unlink(missing_ok=True)       # 只能回退一步
    _step(f"回到上一版了：{rb['to_sha'][:7]} → {(rb['from_sha'] or '原来的版本')[:7]}")
    _job["restart"] = True
    return dict(from_sha=rb["to_sha"], to_sha=rb["from_sha"], mode=rb["mode"])


def _rollback_info():
    try:
        return json.loads((_dir() / "rollback.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _restart_soon(delay=1.5):
    if not supervised():
        _job["note"] = ("新代码已经装好了，但这个进程不是由 start.sh、START.bat、systemd 或 Windows 版启动器运行的，"
                        "不会自动重启：请手动重新启动网站，新版本才会生效")
        return
    _job["restarting"] = True
    exit_process = _exit

    def go():
        time.sleep(delay)
        exit_process(RESTART_EXIT)
    threading.Thread(target=go, daemon=True).start()


def _save_last():
    rec = dict(action=_job.get("action"), ok=not _job.get("error"), error=_job.get("error", ""), at=db.now(),
               steps=_job.get("steps", []), **(_job.get("result") or {}))
    (_dir() / "last.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def _last():
    try:
        return json.loads((_dir() / "last.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------ 下载、自检、替换

def _rel(name, strip_top=False):
    """压缩包里的路径 → 装到程序目录里的相对路径；数据目录和 .env 返回 None（不装）。不安全的路径直接报错。"""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if strip_top:
        parts = parts[1:]                       # GitHub 的源码包外面套了一层 <所有者>-<仓库>-<sha>/
    if not parts:
        return None
    need(all(p != ".." and ":" not in p for p in parts) and not name.startswith(("/", "\\")), f"压缩包里有不安全的路径：{name}")
    rel = "/".join(parts)
    if parts[0].casefold() in ({'data', '.git'} | {p.casefold() for p in PROTECTED}) or rel in PROTECTED:
        return None
    target = ROOT / rel
    need(not any(p.is_symlink() for p in [target, *target.parents] if p != ROOT.parent), '更新路径包含符号链接')
    if config.DATA_DIR.resolve().is_relative_to(ROOT.resolve()):
        need(not target.resolve().is_relative_to(config.DATA_DIR.resolve()), '更新包不能覆盖数据目录')
    return rel


def _download_release(new, stage):
    assets = new.get('assets', [])
    version = new['ref'].removeprefix('server-')
    name = 'novel-blind-eval-server-' + version + '.tar.gz'
    by_name = {a['name']: a['id'] for a in assets}
    need(name in by_name and 'SHA256SUMS.txt' in by_name, 'Release 缺少服务器包或校验文件，暂不更新')
    def download(key):
        aid = by_name[key]
        need(isinstance(aid, int) and aid > 0, 'Release 资产编号无效')
        return _api(f'/repos/{_repo()}/releases/assets/{aid}', raw=True, asset=True)
    sums = download('SHA256SUMS.txt').decode('utf-8')
    matches = [line.split()[0] for line in sums.splitlines() if len(line.split()) == 2 and
               line.split()[1].lstrip('*').split('/')[-1] == name]
    need(len(matches) == 1 and re.fullmatch(r'[a-fA-F0-9]{64}', matches[0]), 'Release 校验文件格式不正确')
    data = download(name)
    need(hashlib.sha256(data).hexdigest() == matches[0].lower(), 'Release 包 SHA256 校验失败，旧版未改变')
    files, total, manifest = [], 0, None
    stage.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tf:
        for ti in tf:
            need(not ti.issym() and not ti.islnk(), 'Release 包包含链接，不更新')
            if not ti.isfile():
                continue
            total += ti.size
            need(total <= MAX_ZIP, 'Release 解压内容过大')
            if ti.name.endswith('/' + MANIFEST):
                manifest = json.load(tf.extractfile(ti))
                continue
            rel = _rel(ti.name, strip_top=True)
            if rel:
                with tf.extractfile(ti) as src:
                    _write(stage / rel, src, ti.mode)
                files.append(rel)
    need(manifest and manifest.get('sha') == new['sha'], 'Release 包与发布提交不一致')
    need('run.py' in files and 'novel_blind_eval/__init__.py' in files, '服务器包缺少程序文件')
    return sorted(files)


def _download(sha, stage, m, ref=None):
    stage.mkdir(parents=True)
    files = []
    if m == "git":
        with subprocess.Popen(["git", "-C", str(ROOT), "archive", "--format=tar", sha], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
                for ti in tf:
                    rel = _rel(ti.name) if ti.isfile() else None
                    if rel:
                        with tf.extractfile(ti) as src:
                            _write(stage / rel, src, ti.mode)
                        files.append(rel)
            err = p.stderr.read().decode("utf-8", "replace")
            need(p.wait() == 0, _git_error(err), 502)
    else:
        data = _api(f"/repos/{_repo()}/zipball/{urllib.parse.quote(ref or sha, safe='')}", raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for zi in z.infolist():
                mode_bits = zi.external_attr >> 16
                if zi.is_dir() or (mode_bits & 0o170000) == 0o120000:      # 目录和符号链接跳过
                    continue
                rel = _rel(zi.filename, strip_top=True)
                if rel:
                    with z.open(zi) as src:
                        _write(stage / rel, src, mode_bits)
                    files.append(rel)
    need("run.py" in files and "novel_blind_eval/__init__.py" in files, "下载的不像是这个项目的代码（没有 run.py），不更新")
    return sorted(files)


def _write(dst, src, mode_bits=0):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as out:
        shutil.copyfileobj(src, out)
    if mode_bits & 0o111:
        os.chmod(dst, 0o755)


def _compile_all(stage):
    for f in sorted(stage.rglob("*.py")):
        try:
            compile(f.read_bytes(), str(f), "exec")
        except SyntaxError as e:
            raise UpdateError(f"新版本有语法错误，不更新：{f.relative_to(stage).as_posix()} 第 {e.lineno} 行：{e.msg}") from None


def _run_tests(stage):
    if not (stage / "tests").is_dir():
        _step("新版本没有测试，跳过")
        return
    with tempfile.TemporaryDirectory() as data:
        env = {k: v for k, v in os.environ.items() if k.upper() in KEEP_ENV}
        env.update(STORAGE_BACKEND="local", ADMIN_TOKEN="update-test-only", DATA_DIR=data, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", "-c", SELF_TEST, str(stage)], cwd=stage, env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        except subprocess.TimeoutExpired:
            raise UpdateError("新版本的测试跑了 15 分钟还没完，不更新") from None
    lines = [x for x in (r.stderr + "\n" + r.stdout).splitlines() if "ResourceWarning" not in x and x.strip()]
    need(r.returncode == 0, "新版本没通过测试，不更新。最后几行输出：\n" + "\n".join(lines[-30:]))


def _smoke(stage, snapshot):
    # Minimal synthetic repos in updater tests have no HTTP server.
    if not (stage / 'novel_blind_eval' / 'server.py').exists():
        return
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        shutil.copyfile(snapshot, data / 'novel-blind-eval.db')
        os.chmod(data / 'novel-blind-eval.db', 0o600)
        env = {k:v for k,v in os.environ.items() if k.upper() in KEEP_ENV}
        env.update(STORAGE_BACKEND="local", ADMIN_TOKEN="update-test-only", DATA_DIR=tmp, DB_PATH=str(data/'novel-blind-eval.db'), PYTHONUTF8='1')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            port = sock.getsockname()[1]
        code = "import sys,runpy;sys.path.insert(0,sys.argv[1]);sys.argv=[sys.argv[1]+'/run.py',*sys.argv[2:]];runpy.run_path(sys.argv[0],run_name='__main__')"
        with subprocess.Popen([sys.executable,'-X','utf8','-c',code,str(stage),'--host','127.0.0.1','--port',str(port)],
                              cwd=stage,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as p:
            try:
                for _ in range(60):
                    if p.poll() is not None:
                        break
                    try:
                        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/api/config',timeout=1) as r:
                            if r.status == 200 and 'site_name' in json.load(r):
                                return
                    except (OSError, ValueError):
                        pass
                    time.sleep(.25)
                raise UpdateError('新版本无法使用当前数据库副本启动，旧版未改变')
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=10)


def _put(src, dst):
    """先写临时文件再替换，单个文件不会只写了一半。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.updating")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _install(stage, files, new, old_sha):
    """压缩包安装：覆盖、新增，删掉旧版本有、新版本没有的代码文件。会被覆盖、删除的旧文件先备份，回退时放回去。"""
    old = _manifest()
    new_files = set(files)
    remove = sorted(f for f in set(old.get("files", [])) - new_files if _rel(f) and (ROOT / f).is_file())
    bdir = _dir() / f"backup-{time.strftime('%Y%m%d-%H%M%S')}-{(old_sha or 'unknown')[:7]}"
    saved, added = [], []
    for rel in sorted(new_files) + remove:
        if (ROOT / rel).is_file():
            _put(ROOT / rel, bdir / "files" / rel)
            saved.append(rel)
        else:
            added.append(rel)
    (bdir / "restore.json").write_text(json.dumps(dict(saved=saved, added=added, manifest=old), ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    try:
        for rel in sorted(new_files):
            dst = ROOT / rel
            _put(stage / rel, dst)
        for rel in remove:
            (ROOT / rel).unlink(missing_ok=True)
        _write_manifest(dict(sha=new['sha'], date=new['date'], message=new['message'],
                             ref=new.get('ref', config.UPDATE_BRANCH), channel=_channel(),
                             installed_at=db.now(), files=sorted(new_files)))
    except Exception:
        for rel in saved:
            _put(bdir / 'files' / rel, ROOT / rel)
        for rel in added:
            (ROOT / rel).unlink(missing_ok=True)
        if old:
            _write_manifest(old)
        else:
            (ROOT / MANIFEST).unlink(missing_ok=True)
        raise
    for d in sorted(_dir().glob("backup-*"))[:-KEEP_BACKUPS]:
        shutil.rmtree(d, ignore_errors=True)
    return bdir.name


# ------------------------------------------------------------ 管理接口

def status():
    tok, src = token()
    m = mode()
    job = {k: _job.get(k) for k in ("action", "running", "steps", "error", "restarting", "note", "result")} if _job else {}
    return dict(mode=m, supervised=supervised(), repo=config.UPDATE_REPO, branch=config.UPDATE_BRANCH,
                channel=_channel() if m != "docker" else "docker", release_prefix=config.UPDATE_RELEASE_PREFIX,
                root=str(ROOT),
                token=dict(set=bool(tok), source=src, hint=("…" + tok[-4:]) if tok else ""),
                current=current() if m != "docker" else {}, job=job, last=_last(),
                rollback=_rollback_info(), docker_note=DOCKER_MSG if m == "docker" else "")


def admin(method, parts, body):
    """/api/admin/update/...，管理口令已经在 server 里检查过。"""
    if method == "GET" and parts == []:
        return status()
    if method == "POST" and parts == ["check"]:
        need(not _job.get("running"), "正在更新，等它做完再检查", 409)
        return check()
    if method == "POST" and parts == ["token"]:
        save_token(body.get("token"))
        return status()
    if method == "POST" and parts == ["apply"]:
        return start("update", skip_tests=bool(body.get("skip_tests")), expected_sha=body.get('sha'))
    if method == "POST" and parts == ["rollback"]:
        return start("rollback")
    raise UpdateError("没有这个接口", 404)
