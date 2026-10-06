# Windows 版

`novel-blind-eval.exe` 是 .NET 8 WinForms + WebView2 单窗口应用。打开后在窗口内直接登录、阅读、管理、更新；本机设置作为内嵌面板显示，日志默认收起。嵌入式 Python 运行与 Linux 相同的后端，关闭主窗口会终止该后端。

| 文件 | 作用 |
|---|---|
| `NovelBlindEval.Launcher/AppPaths.cs` | 找网站代码和 Python：打包后是 exe 旁边的 `app\` 和 `python\`；开发时往上找 `run.py`，用电脑上装的 Python |
| `NovelBlindEval.Launcher/ServerHost.cs` | 启动、停止网站进程，收集输出；网站以退出码 3 结束（网页端更新完）时自动重新启动 |
| `NovelBlindEval.Launcher/EnvFile.cs` | 读写 `app\.env`，只改要改的那几行 |
| `NovelBlindEval.Launcher/MainForm.cs`、`SettingsForm.cs` | 主窗口、WebView2 和内嵌设置面板 |
| `package.py` | 打包：发布启动器、下载嵌入式 Python（校验 SHA-256）、导出网站代码、写安装清单、压缩 |

**打包：** 装好 .NET 8 SDK 和 git，在仓库根目录运行 `python windows/package.py`，生成 `dist/novel-blind-eval-windows-x64-<版本>.zip`。默认把 .NET 8 运行时打进包里；只有使用 `--framework-dependent` 才生成需要另装 .NET 8 Desktop Runtime 的轻量包。`--ref` 指定打哪个版本。GitHub Actions 里的「打包 Windows 版」做的是同一件事。

**开发时试运行：** `dotnet run --project windows/NovelBlindEval.Launcher`，它会用仓库里的代码和电脑上装的 Python。

WebView2 Runtime 使用 Evergreen 分发，缺少时自动下载/运行官方引导安装程序，先验证 Microsoft Authenticode 签名。首次安装需要网络；已安装后日常本地界面不依赖外部浏览器。参考 [Microsoft 分发文档](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)。

Actions 默认生成包含 .NET 8 的版本。每个安装目录有独立的单实例锁和 WebView2 用户数据目录，浏览器会话保存在 `%LOCALAPPDATA%\NovelBlindEval\<安装编号>\WebView2`，不占源码更新目录。

几个容易踩的坑：

- 嵌入式 Python 有 `python314._pth`，会忽略 `PYTHON` 开头的环境变量，也不会把脚本所在的目录加进 `sys.path`。所以 `package.py` 在 `._pth` 里加了 `..\app`，启动器用 `-X utf8 -u` 这两个命令行参数打开 UTF-8 和不缓冲的输出。
- 网页端更新只替换 `app\` 里的代码文件（按 `app\.novel-blind-eval-install.json` 里的清单），不碰 `.env`、数据目录和启动器本身。
