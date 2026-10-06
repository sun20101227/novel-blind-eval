"""Build the dependency-free Linux server archive used by GitHub Releases.

The archive deliberately has no .git directory. It includes an install manifest so
an archive installation can still use the admin page's GitHub update and rollback
features after a read-only release install.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MANIFEST = ".novel-blind-eval-install.json"


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


def main():
    ap = argparse.ArgumentParser(description="打包 Linux 服务器版")
    ap.add_argument("--ref", default="HEAD", help="代码版本（标签、分支或提交），默认 HEAD")
    ap.add_argument("--label", default="", help="发布标签；例如 server-v1.0.0")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="输出目录")
    a = ap.parse_args()

    sha = git("rev-parse", f"{a.ref}^{{commit}}")
    date, message = git("log", "-1", "--format=%cI%x00%s", sha).split("\x00", 1)
    label = a.label or git("describe", "--tags", "--always", sha)
    version = label.removeprefix("server-")
    root_name = f"novel-blind-eval-server-{version}"
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{root_name}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="novel-blind-eval-server-") as temp:
        stage = Path(temp) / root_name
        stage.mkdir()
        data = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", sha],
                              check=True, capture_output=True).stdout
        import io
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as source:
            source.extractall(stage)

        files = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
        (stage / MANIFEST).write_text(json.dumps({
            "sha": sha, "date": date, "message": message, "ref": label, "channel": "release",
            "installed_at": "", "files": files,
        }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

        archive.unlink(missing_ok=True)
        with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as target:
            target.add(stage, arcname=root_name)

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    print(f"打包好了：{archive}（{archive.stat().st_size / 1e6:.1f} MB）")
    print(f"SHA256  {digest}")


if __name__ == "__main__":
    main()
