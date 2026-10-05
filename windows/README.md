# Windows 版

`Renwei.exe`（`Renwei.Launcher/`，.NET 8 WinForms）只是个启动器：用嵌入式 Python 运行 `run.py`，显示网站的输出，提供打开网页、复制管理口令、改常用设置这些按钮。网站本身和 Linux 上的是同一份 Python 代码，没有另写一份。

| 文件 | 作用 |
|---|---|
| `Renwei.Launcher/AppPaths.cs` | 找网站代码和 Python：打包后是 exe 旁边的 `app\` 和 `python\`；开发时往上找 `run.py`，用电脑上装的 Python |
| `Renwei.Launcher/ServerHost.cs` | 启动、停止网站进程，收集输出；网站以退出码 3 结束（网页端更新完）时自动重新启动 |
| `Renwei.Launcher/EnvFile.cs` | 读写 `app\.env`，只改要改的那几行 |
| `Renwei.Launcher/MainForm.cs`、`SettingsForm.cs` | 主窗口和设置窗口 |
| `package.py` | 打包：发布启动器、下载嵌入式 Python（校验 SHA-256）、导出网站代码、写安装清单、压缩 |

**打包：** 装好 .NET 8 SDK 和 git，在仓库根目录运行 `python windows/package.py`，生成 `dist/renwei-windows-x64-<版本>.zip`。`--self-contained` 把 .NET 运行时打进 exe，`--ref` 指定打哪个版本。GitHub Actions 里的「打包 Windows 版」做的是同一件事。

**开发时试运行：** `dotnet run --project windows/Renwei.Launcher`，它会用仓库里的代码和电脑上装的 Python。

几个容易踩的坑：

- 嵌入式 Python 有 `python314._pth`，会忽略 `PYTHON` 开头的环境变量，也不会把脚本所在的目录加进 `sys.path`。所以 `package.py` 在 `._pth` 里加了 `..\app`，启动器用 `-X utf8 -u` 这两个命令行参数打开 UTF-8 和不缓冲的输出。
- 网页端更新只替换 `app\` 里的代码文件（按 `app\.renwei-install.json` 里的清单），不碰 `.env`、数据目录和启动器本身。
