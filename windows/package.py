"""打包 Windows 版：.NET 8 启动器 + 嵌入式 Python + 网站代码 → dist/novel-blind-eval-windows-x64-<版本>.zip

  python windows/package.py                    把 .NET 8 运行时一起打进去（不用另装 .NET）
  python windows/package.py --framework-dependent 生成轻量包（目标电脑要另装 .NET 8 Desktop Runtime）
  python windows/package.py --ref v1.2         打某个标签或提交的代码（默认当前的 HEAD）

需要 .NET 8 SDK 和 git；嵌入式 Python 从 python.org 下载（校验 SHA-256，缓存在 windows/.cache/）。
在 Windows 和 Linux 上都能打包。解压后的目录：
  novel-blind-eval/
    novel-blind-eval.exe       启动器：启动、停止网站，看输出，改常用设置
    python/          嵌入式 Python（不用另装 Python）
    app/             网站代码；.env 和数据目录（默认 app/data）也在这里，网页端更新不会动它们
"""
import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYTHON = "3.14.4"
# 下载的嵌入式 Python 要对得上这个校验值，防止下载到被篡改的文件。换版本时把新版本的值加进来
PYTHON_SHA256 = {"3.14.4": "cda80a9b1e75c0f1b4f9872ca1b417f0d19bce32facc811aea9180e70fad5fb9"}
MANIFEST = ".novel-blind-eval-install.json"      # 和 novel_blind_eval/update.py 里的一样：网页端更新靠它知道装的是哪个版本、哪些是代码文件

GUIDE = """novel-blind-eval Windows 版

1. 双击 novel-blind-eval.exe。阅读、登录、管理和设置都在同一个窗口内直接操作。
   缺少 WebView2 时会自动从 Microsoft 下载并安装；首次安装需要联网。
   本发布包已经包含 .NET 8；只有使用 --framework-dependent 打出的轻量包才需要另装 .NET 8 Desktop Runtime。
   Windows 提示“已保护你的电脑”：点“更多信息”→“仍要运行”（这个程序没有花钱买代码签名）。
2. 首次在系统设置用启动日志中的管理口令连接个人 Google Drive；授权前暂停业务读写。
3. 连接后管理员账号为 admin，初始密码为该管理口令。在账户页修改密码，邮件与服务中配置 SMTP。
4. 默认业务数据只保存到个人 Drive，服务器只保留凭据与代码。显式 STORAGE_BACKEND=local 才使用 app/data。
5. 网页更新：系统设置中填写私人 GitHub 仓库与只读令牌，检查版本后更新。保留 app/.env、app/.secrets 和 app/.updates。
6. 关掉 novel-blind-eval.exe 的窗口，服务就停了。默认只有这台电脑能打开；想让局域网里的人也能读，在“本机设置”里打开。
"""


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def fetch_python(version):
    cache = HERE / ".cache"
    cache.mkdir(exist_ok=True)
    f = cache / f"python-{version}-embed-amd64.zip"
    if not f.exists():
        url = f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
        print("下载", url, flush=True)
        with urllib.request.urlopen(url, timeout=120) as r:
            data = r.read()
        f.write_bytes(data)
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    want = PYTHON_SHA256.get(version)
    if want and digest != want:
        f.unlink()
        sys.exit(f"嵌入式 Python 的校验值不对（{digest}），已删掉缓存，请重试")
    if not want:
        print(f"注意：Python {version} 没有登记校验值，这次下载的是 {digest}", flush=True)
    return f


def export_app(sha, dst):
    """git archive 导出这个版本的全部代码文件（和 GitHub 的源码包一样），返回文件列表。"""
    data = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", sha], capture_output=True, check=True).stdout
    files = []
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        for ti in tf:
            if not ti.isfile() or ti.name.split("/")[0] == "data":
                continue
            out = dst / ti.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(tf.extractfile(ti).read())
            files.append(ti.name)
    return sorted(files)


def main():
    ap = argparse.ArgumentParser(description="打包 Windows 版")
    ap.add_argument("--ref", default="HEAD", help="打哪个版本的代码（标签、分支或提交），默认 HEAD")
    ap.add_argument("--python", default=PYTHON, help=f"嵌入式 Python 的版本，默认 {PYTHON}")
    ap.add_argument("--self-contained", dest="self_contained", action="store_true",
                    help="把 .NET 8 运行时一起打进去（默认）")
    ap.add_argument("--framework-dependent", dest="self_contained", action="store_false",
                    help="不打包 .NET 运行时，目标电脑需要 .NET 8 Desktop Runtime")
    ap.set_defaults(self_contained=True)
    ap.add_argument("--out", default=str(ROOT / "dist"))
    a = ap.parse_args()

    sha = git("rev-parse", f"{a.ref}^{{commit}}")
    date, message = git("log", "-1", "--format=%cI%x00%s", sha).split("\x00")
    out = Path(a.out).resolve()
    pkg = out / "novel-blind-eval"
    if pkg.resolve().parent != out or pkg.is_symlink():
        sys.exit("打包目录不安全")
    if (pkg / "app" / ".env").exists() or (pkg / "app" / "data").exists():
        sys.exit("旧打包目录已有配置或数据，请用 --out 指定新目录，不覆盖正在使用的软件")
    shutil.rmtree(pkg, ignore_errors=True)
    pkg.mkdir(parents=True)

    # 1. 启动器（.NET 8，单个 exe）
    run(["dotnet", "publish", str(HERE / "NovelBlindEval.Launcher" / "NovelBlindEval.Launcher.csproj"), "-c", "Release", "-r", "win-x64",
         "--self-contained", "true" if a.self_contained else "false", "-p:PublishSingleFile=true",
         "-p:EnableWindowsTargeting=true", "-p:DebugType=none", "-p:GenerateDocumentationFile=false", "-o", str(pkg)])

    # 官方 WebView2 安装引导程序，运行前由 MainForm 校验 Microsoft 签名。
    with urllib.request.urlopen("https://go.microsoft.com/fwlink/p/?LinkId=2124703", timeout=120) as r:
        (pkg / "MicrosoftEdgeWebview2Setup.exe").write_bytes(r.read())

    # 2. 嵌入式 Python。它有 ._pth 文件：不读 PYTHON 开头的环境变量，也不会把脚本所在的目录加进 sys.path，
    #    所以在 ._pth 里加上 ..\app，让 run.py 找得到 novel_blind_eval 包
    with zipfile.ZipFile(fetch_python(a.python)) as z:
        z.extractall(pkg / "python")
    pth = next((pkg / "python").glob("python*._pth"))
    pth.write_text(pth.read_text(encoding="utf-8").rstrip() + "\n..\\app\n", encoding="utf-8", newline="\r\n")

    # 3. 网站代码 + 安装清单
    files = export_app(sha, pkg / "app")
    (pkg / "app" / MANIFEST).write_text(json.dumps(dict(
        sha=sha, date=date, message=message, ref="main", installed_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), files=files),
        ensure_ascii=False, indent=1), encoding="utf-8")
    (pkg / "使用说明.txt").write_text(GUIDE, encoding="utf-8-sig", newline="\r\n")

    # 4. 压缩（Python 的 zipfile：路径分隔符和中文文件名在各种解压工具里都正常）
    zip_path = out / f"novel-blind-eval-windows-x64-{sha[:7]}.zip"
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(pkg.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(out).as_posix())
    print(f"\n打包好了：{zip_path}（{zip_path.stat().st_size / 1e6:.1f} MB），版本 {sha[:7]}：{message}")


if __name__ == "__main__":
    main()
