"""Web-triggered GitHub releases. Host storage contains code and deployment state only."""
import ast
import io
import json
import os
import re
import secrets
import stat
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from . import cloud, config, credentials, drive

_lock = threading.Lock()
_status = {"phase": "idle", "message": ""}
_checked = None
draining = threading.Event()


def directory():
    return Path(os.environ.get("UPDATES_DIR", str(config.ROOT / ".updates"))).resolve()


def state():
    try:
        return json.loads((directory() / "state.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"current": str(config.ROOT), "sha": "initial", "previous": None, "pending": False}


def save_state(value):
    directory().mkdir(parents=True, exist_ok=True)
    temp = directory() / "state.new"
    with temp.open("w", encoding="utf-8") as out:
        json.dump(value, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, directory() / "state.json")


def version_info(sha="initial"):
    """Read the running code's metadata, never the configured update branch or pending target."""
    def metadata(name):
        try:
            value = json.loads((config.ROOT / name).read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    release = metadata(".novel-blind-eval-release.json")
    installed = metadata(".novel-blind-eval-install.json")
    valid_sha = lambda value: isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value)
    # Old launchers record "initial" on fresh archive installations.
    if not valid_sha(sha) and valid_sha(installed.get("sha")):
        sha = installed["sha"]
    archive = valid_sha(sha) and sha == installed.get("sha") and installed.get("channel") == "release"
    tag = str(installed.get("ref", "")) if archive else ""
    version = str(release.get("version", ""))
    if re.fullmatch(r"server-v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", tag):
        version = tag.removeprefix("server-v")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        version = ""
    return dict(current=sha if valid_sha(sha) else "initial", version=version,
                short_sha=sha[:8] if valid_sha(sha) else "", channel="release" if archive else "source")


def status():
    s = state()
    # During a pending restart, state.json already points at the next release.
    # The current process must continue to report the code it is actually running.
    sha = s.get("sha", "initial")
    if s.get("pending") and Path(s.get("current", "")).resolve() != config.ROOT.resolve():
        sha = s.get("previous_sha", "initial")
    return dict(_status, **version_info(sha), supervised=os.environ.get("NOVEL_BLIND_EVAL_SUPERVISED") == "1",
                previous_available=bool(s.get("previous")), last_result=s.get("result", ""))


class GithubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname != "codeload.github.com":
            raise ValueError("GitHub 返回了不支持的下载地址")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            redirected.remove_header("Authorization")
        return redirected


def github(path, limit=2 * 1024 * 1024):
    token = credentials.get("github_token")
    if not token:
        raise ValueError("请先保存只读 GitHub 令牌")
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "novel-blind-eval-updater"})
    try:
        with urllib.request.build_opener(GithubRedirect()).open(req, timeout=60) as r:
            data = r.read(limit + 1)
            if len(data) > limit:
                raise ValueError("更新文件超过大小限制")
            return data
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError("无法读取 GitHub 私人仓库，请检查令牌权限、仓库名称和网络") from None
    except OSError:
        raise ValueError("无法读取 GitHub 私人仓库，请检查令牌权限、仓库名称和网络") from None


def check():
    global _checked
    settings = cloud.settings.read()
    repo, ref = settings.get("GITHUB_REPOSITORY", ""), settings.get("GITHUB_REF", "main")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not ref or len(ref) > 200:
        raise ValueError("仓库请填写 owner/repository，分支不能为空")
    result = json.loads(github(f"/repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}"))
    sha = result.get("sha", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("GitHub 未返回有效提交")
    _checked = dict(repo=repo, sha=sha, expires=time.monotonic() + 600)
    return dict(sha=sha, message=str(result.get("commit", {}).get("message", ""))[:500],
                available=sha != status()["current"], url=f"https://github.com/{repo}/commit/{sha}")


def unpack(data, target):
    """Reject traversal, symlinks, duplicate paths and decompression bombs before extraction."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(e.file_size for e in entries) > 150 * 1024 * 1024:
            raise ValueError("更新包解压后过大")
        roots = {e.filename.split("/")[0] for e in entries}
        if len(roots) != 1:
            raise ValueError("更新包目录结构不正确")
        paths = set()
        checked = []
        for entry in entries:
            full = PurePosixPath(entry.filename)
            if "\\" in entry.filename or ":" in entry.filename or full.is_absolute() or ".." in full.parts:
                raise ValueError("更新包包含不安全路径")
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError("更新包不能包含符号链接")
            relative = Path(*full.parts[1:])
            if not relative.parts:
                continue
            # Credentials, user data and previous releases must never come from a repository archive.
            if relative.parts[0] in (".git", ".env", ".secrets", ".updates", "data"):
                continue
            key = relative.as_posix().casefold()
            if key in paths:
                raise ValueError("更新包包含重名路径")
            paths.add(key)
            resolved = (target / relative).resolve()
            if not resolved.is_relative_to(target.resolve()):
                raise ValueError("更新路径越界")
            checked.append((entry, resolved))
        target.mkdir(parents=True, exist_ok=False)
        for entry, dst in checked:
            if entry.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(archive.read(entry))
        for required in ("run.py", "novel_blind_eval/server.py", ".novel-blind-eval-release.json"):
            if not (target / required).is_file():
                raise ValueError("该版本不支持网页更新协议，请先把当前改造版推送到私人仓库")
        if json.loads((target / ".novel-blind-eval-release.json").read_text(encoding="utf-8")).get("protocol") != 1:
            raise ValueError("该版本需要升级首次安装的启动器")
        for source in target.rglob("*.py"):
            ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))


def require_compatible(target):
    """Older code must use a pre-upgrade Drive recovery point before code rollback."""
    from . import accounts, db
    if accounts.ready():
        try:
            source = (Path(target) / 'novel_blind_eval' / 'accounts.py').read_text(encoding='utf-8')
        except OSError:
            source = ''
        if 'HOST_IDENTITY_VERSION = 1' not in source:
            raise ValueError('目标代码不支持独立账户库，不能直接回滚。请保留服务器凭据目录并使用支持账户库的版本；恢复旧云盘备份不会回退账户和密码。')
    with db.connect() as c:
        required = db.get_meta(c, 'requires_models_v2')
    if required:
        try:
            manifest = json.loads((Path(target) / '.novel-blind-eval-release.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            manifest = {}
        if manifest.get('data_capabilities', 0) < 2:
            raise ValueError('目标代码不支持分组模型和自动任务数据。请先暂停计划，在系统设置 → 文件与恢复选择升级前的云盘恢复点，再回滚代码。')


def prepare_restart(target, sha):
    require_compatible(target)
    draining.set()
    _status.update(phase="draining", message="已停止启动新模型步骤，正在等待当前请求保存检查点")
    deadline = time.monotonic() + 930
    while True:
        with cloud.store.lock:
            cloud.store.require()
            idle = not cloud.store.active_tasks and not cloud.store.memory.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone()
        if idle:
            break
        if time.monotonic() >= deadline:
            raise ValueError("后台请求尚未结束，更新已暂停")
        time.sleep(.25)
    with cloud.store.lock:
        cloud.store.require()
        if cloud.store.active_tasks:
            raise ValueError("请等后台模型请求完成后更新")
        if cloud.store.memory.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
            raise ValueError("请等生成、导入任务完成后更新")
        backup = cloud.store.backup("before-update")
        old = state()
        save_state(dict(current=str(target), sha=sha, previous=old["current"], previous_sha=status()["current"],
                        pending=True, backup_id=backup["id"], result="等待启动新版本"))
        cloud.store.maintenance = True
    # The supervisor owns process restart and rollback. Never invoke a shell from a web request.
    _status.update(phase="restarting", message="正在重启并检查新版本，请稍后刷新网页")
    time.sleep(2)
    os._exit(75)


def install(sha):
    if os.environ.get("NOVEL_BLIND_EVAL_SUPERVISED") != "1":
        raise ValueError("首次安装需要通过 launcher.py 启动，之后才可以在网页更新")
    if not _checked or _checked["sha"] != sha or _checked["expires"] < time.monotonic():
        raise ValueError("版本检查已过期，请重新检查")
    if not _lock.acquire(blocking=False):
        raise ValueError("已有更新正在进行")
    checked = dict(_checked)

    def run():
        try:
            _status.update(phase="downloading", message="正在下载已确认的提交")
            data = github(f"/repos/{checked['repo']}/zipball/{sha}", 50 * 1024 * 1024)
            target = directory() / "releases" / (sha + "-" + secrets.token_hex(4))
            unpack(data, target)
            _status.update(phase="installing", message="正在保存云盘恢复点")
            prepare_restart(target, sha)
        except Exception:
            _status.update(phase="failed", message="更新未完成，当前版本继续运行；请检查网络、任务状态和更新包兼容性")
        finally:
            draining.clear()
            _lock.release()
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


def rollback():
    s = state()
    if os.environ.get("NOVEL_BLIND_EVAL_SUPERVISED") != "1" or not s.get("previous"):
        raise ValueError("没有可回滚的版本")
    require_compatible(Path(s["previous"]))
    if not _lock.acquire(blocking=False):
        raise ValueError("已有更新正在进行")

    def run():
        try:
            prepare_restart(Path(s["previous"]), s.get("previous_sha", "initial"))
        except Exception:
            _status.update(phase="failed", message="回滚未完成，请等后台任务结束后重试")
        finally:
            draining.clear()
            _lock.release()
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}
