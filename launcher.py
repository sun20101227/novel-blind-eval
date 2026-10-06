"""Stable supervisor installed once. Subsequent compatible releases are installed from the web."""
import json
import os
import subprocess
import sys
import time
import secrets
import urllib.error
import urllib.request
from pathlib import Path


def limit_child(process, mebibytes):
    """Linux child-only ceiling; leave supervisor address space independent."""
    if not mebibytes:
        return
    if sys.platform != 'linux' or mebibytes < 256:
        raise ValueError('NOVEL_CHILD_MEMORY_MIB 仅支持 Linux，最少 256 MiB')
    import resource
    ceiling = mebibytes * 1024 * 1024
    resource.prlimit(process.pid, resource.RLIMIT_AS, (ceiling, ceiling))


def main():
    root = Path(__file__).resolve().parent
    os.environ.setdefault("UPDATES_DIR", str(root / ".updates"))
    os.environ.setdefault("SECRETS_FILE", str(root / ".secrets" / "credentials.json"))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["NOVEL_BLIND_EVAL_SUPERVISED"] = "1"
    from novel_blind_eval import config, updater
    if config.STORAGE_BACKEND == "local":
        while True:
            result = subprocess.call([sys.executable, "-B", str(root / "run.py"), *sys.argv[1:]], cwd=root)
            if result != 3:
                return
    if sys.version_info < (3, 12):
        raise SystemExit("正式云盘模式需要 Python 3.12 或以上")
    if config.ADMIN_TOKEN_GENERATED:
        print("首次管理口令：" + config.ADMIN_TOKEN, flush=True)
    # Load bootstrap .env once; every release uses the same infrastructure configuration.
    os.environ["PUBLIC_URL"] = config.PUBLIC_URL
    port = config.PORT
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    updater.directory().mkdir(parents=True, exist_ok=True)
    lock = (updater.directory() / "supervisor.lock").open("a+b")
    if os.name == "nt":
        import msvcrt
        lock.write(b"0")
        lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    proc = None
    rescue = None
    rescue_port = config.env_int('RESCUE_PORT', 0)
    if rescue_port:
        from novel_blind_eval.rescue import Service
        control = Path(os.environ.get('NOVEL_RUNTIME_CONTROL', str(updater.directory() / 'control')))
        rescue = Service(control, root, updater, rescue_port)
        os.environ['NOVEL_RUNTIME_CONTROL'] = str(control.resolve())
        print(f'独立救援监听 127.0.0.1:{rescue_port}，令牌文件位于配置的 control/token', flush=True)
    try:
        while True:
            current = updater.state()
            target = Path(current["current"]).resolve()
            releases = (updater.directory() / "releases").resolve()
            if target != root and not target.is_relative_to(releases):
                raise RuntimeError("更新目录不属于本安装")
            env = dict(os.environ)
            boot_id = secrets.token_urlsafe(16)
            env["NOVEL_BLIND_EVAL_BOOT_ID"] = boot_id
            if current.get("recover_backup"):
                env["NOVEL_BLIND_EVAL_RECOVER_BACKUP"] = current["recover_backup"]
            proc = subprocess.Popen([sys.executable, "-B", str(target / "run.py"), *sys.argv[1:]], cwd=target, env=env)
            try:
                limit_child(proc, config.env_int('NOVEL_CHILD_MEMORY_MIB', 0))
            except Exception:
                proc.terminate()
                proc.wait(timeout=10)
                raise
            if rescue:
                rescue.attach(proc, boot_id)
            if current.get("pending"):
                healthy = False
                deadline = time.monotonic() + 180
                while proc.poll() is None and time.monotonic() < deadline:
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                            health = json.load(response)
                            healthy = health.get("ok") is True and health.get("instance") == boot_id
                    except (OSError, ValueError):
                        pass
                    if healthy:
                        break
                    time.sleep(1)
                if not healthy:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    updater.save_state(dict(current=current["previous"], sha=current.get("previous_sha", "initial"),
                                            previous=None, pending=False, recover_backup=current["backup_id"],
                                            result="新版本启动失败，已回退代码；正在从云盘恢复更新前数据"))
                    continue
                current.update(pending=False, result="更新成功，云盘连接和服务健康检查已通过")
                updater.save_state(current)
            if current.get("recover_backup"):
                # Keep the recovery marker until the old process confirms restoration.
                while proc.poll() is None:
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                            health = json.load(response)
                            if health.get("ok") is True and health.get("instance") == boot_id:
                                current.pop("recover_backup", None)
                                current["result"] = "新版本启动失败，已恢复原版本和更新前云盘数据"
                                updater.save_state(current)
                                break
                    except (OSError, ValueError):
                        pass
                    time.sleep(2)
            if rescue:
                while True:
                    rescue.poll()
                    try:
                        result = proc.wait(timeout=.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            else:
                result = proc.wait()
            if result == 0 and not rescue:
                return
            time.sleep(1)
    except KeyboardInterrupt:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    finally:
        if rescue:
            rescue.close()
        lock.close()


if __name__ == "__main__":
    main()
