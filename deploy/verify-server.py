"""Validate a built server archive and boot it without Google credentials."""
import hashlib
import argparse
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("--sha", required=True)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="novel-blind-eval-release-check-") as temp:
        base = Path(temp).resolve()
        with tarfile.open(args.archive, "r:gz") as archive:
            members = archive.getmembers()
            roots = {PurePosixPath(m.name).parts[0] for m in members}
            assert len(roots) == 1, "Expected one archive root"
            for member in members:
                path = PurePosixPath(member.name)
                assert not path.is_absolute() and ".." not in path.parts, "Unsafe archive path"
                assert member.isfile() or member.isdir(), "Unexpected archive entry"
                assert not any(p in (".env", ".secrets", ".updates", ".git", "__pycache__") for p in path.parts), "Private/generated content in archive"
                if "data" in path.parts and member.isfile():
                    assert path.name == ".gitkeep", "Business data in archive"
            archive.extractall(base, filter="data")
        root = base / roots.pop()
        required = ("run.py", "launcher.py", "novel_blind_eval/server.py", "static/settings.html",
                    "static/integrations.html", "static/motion.js", "static/fonts/fonts.css", "deploy/install.sh",
                    "static/uploads.html", "static/uploads.js", "static/uploads.css", "static/user-key.js",
                    "novel_blind_eval/user_keys.py", "novel_blind_eval/user_uploads.py", "tools/upload_user_book.py",
                    "deploy/novel-blind-eval.service.example", ".novel-blind-eval-release.json")
        for name in required:
            assert (root / name).is_file(), f"Missing {name}"
        manifest = json.loads((root / ".novel-blind-eval-install.json").read_text(encoding="utf-8"))
        assert manifest["sha"] == args.sha, "Release commit mismatch"
        assert json.loads((root / ".novel-blind-eval-release.json").read_text())["protocol"] == 1

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE"}}
        env.update(STORAGE_BACKEND="drive", ADMIN_TOKEN="release-check-only", PYTHONUTF8="1",
                   SECRETS_FILE=str(base / "secrets" / "credentials.json"),
                   UPDATES_DIR=str(base / "releases"), DATA_DIR=str(base / "no-business-data"),
                   PUBLIC_URL=f"http://127.0.0.1:{port}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def request(path, admin=False):
            req = urllib.request.Request(env["PUBLIC_URL"] + path,
                                         headers={"X-Admin-Token": "release-check-only"} if admin else {})
            try:
                response = opener.open(req, timeout=2)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                return response.status, response.read()

        with subprocess.Popen([sys.executable, "-B", "run.py", "--host", "127.0.0.1", "--port", str(port)],
                              cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(process.stderr.read().decode("utf-8", "replace"))
                    try:
                        if request("/api/config")[0] == 200:
                            break
                    except OSError:
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("Packaged server did not start")
                assert request("/settings")[0] == 200, "Bootstrap page unavailable"
                assert request("/api/admin/system")[0] == 401, "Admin endpoint is not protected"
                code, payload = request("/api/admin/system", admin=True)
                assert code == 200 and not json.loads(payload)["storage"]["ready"]
                code, health = request("/api/health")
                assert code == 503, "Unconnected Drive must not report ready"
                assert json.loads(health)["code_sha256"] == hashlib.sha256((root / "novel_blind_eval/server.py").read_bytes()).hexdigest(), "Loaded server differs from release"
                assert not (base / "no-business-data").exists(), "Business data written locally"
                assert not list(root.rglob("*.db")), "Database included or created on disk"
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    print("Server archive verified: commit, assets, bootstrap, permissions, and no local business database.")


if __name__ == "__main__":
    main()
