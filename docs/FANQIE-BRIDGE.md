# POf-L 下载器：TXT 导出目录桥接

核对日期：2026-10-06；上游版本 `unsigned-v2026.10.5-1144-r731`。

上游 [README 的项目边界](https://github.com/POf-L/Fanqie-novel-Downloader#项目边界) 明确说明：公开仓库用于文档、Issues、Release 与发布工作流，Rust/Tauri 核心在私有仓库。公开文档和文件树没有可集成的 CLI、HTTP API 或下载完成 webhook。它支持 TXT/EPUB 导出，文档声称每批最多 10,000 本、逐本下载、断点续传；这里没有实际验证万本吞吐。

因此本次通过**TXT 导出文件**对接，不内嵌它的程序，不调用猜测的私有接口，也不复制下载核心。它继续负责取得和导出书籍；`tools/fanqie_bridge.py` 负责把完成的 TXT 交给网站。

另有基于用户提供的恢复版 Python 客户端制作的[实验采集适配器](FANQIE-ADAPTER.md)，接入平台“批量下载”页面，默认关闭。它不是公开 Rust 核心；真实注册请求尚未通过，不替代本文的 TXT 桥接方式。

## 配置

1. 网站更新到 2.3.0，在「自动导入与迭代」开启自动处理、设置每日预算并生成专用上传令牌。协议详见 [AUTOMATION.md](AUTOMATION.md)。
2. 在下载器中选择 TXT 导出，指定一个单独目录。桥接程序只读取该目录直接包含的 `.txt` 文件，不递归，不读取账号目录、Cookie、书架缓存、EPUB 或符号链接。
3. 在运行桥接程序的机器上设置 `NOVEL_UPLOAD_TOKEN` 环境变量，不把令牌填进网址、命令参数、源码或 Git。
4. 先预览，再运行。

```powershell
# 核对将发送哪些文件；等待稳定窗口，不调用网站或模型
python tools/fanqie_bridge.py "D:\FanqieExports" --url https://novel.yachiyo8000.cn --source-kind human --dry-run --once

# 持续观察目录并逐本上传，Ctrl+C 停止
python tools/fanqie_bridge.py "D:\FanqieExports" --url https://novel.yachiyo8000.cn --source-kind human
```

这是下载器导出的真人小说时才填 `human`。本地 fanqie 写作程序生成的小说应填 `--source-kind ai`，平台不会把它当成真人对照。两者不是同一个项目。

桥接默认每本抽 1 篇、只生成 1 版，预计每个成功任务 4 次模型请求，避免万本目录自动启动多轮生成。需要收到真人反馈后继续优化时，显式设置 `--max-rounds 3`；每版默认需要 5 位有效读者。目录里几万本不等于应立即给每本调用模型，网站队列和每日模型额度仍然生效。

## 稳定窗口与严格完成标记

默认每 15 秒扫描一次，每轮最多尝试 10 本，TXT 大小、修改时间及文件身份连续 60 秒稳定才读入；读取前后再次核对。可通过 `--poll-seconds`、`--batch-size`、`--settle-seconds` 调整。监测记录只存在桥接进程内存，重启会重新观察，但相同文本和参数的上传编号不变，服务器复用原任务。

**稳定窗口只是启发式判断。** 如果下载器直接写 `.txt` 并长时间暂停，不能据此保证书已完整导出。应选择只存放最终导出文件的目录；或者启用严格模式：

```powershell
python tools/fanqie_bridge.py "D:\FanqieExports" --url https://novel.yachiyo8000.cn --source-kind human --require-ready
```

严格模式只接受有同名 `书名.txt.ready` 文件的 TXT。ready 文件内容是对应 TXT 完整字节的 64 位 SHA-256，可以带末尾换行。摘要不一致时不上传。该标记需要由你控制的导出步骤在完成后写入；本工具不会假称上游提供了这一回调。例如对已经确认完成的文件：

```powershell
$novelExport = 'D:\FanqieExports\书名.txt'
(Get-FileHash -LiteralPath $novelExport -Algorithm SHA256).Hash.ToLowerInvariant() |
  Set-Content -LiteralPath ($novelExport + '.ready') -Encoding ascii
```

## 保留准确的书籍身份

不猜测下载器的文件名格式。默认 `source_id` 是 `fanqie-export:文件名去扩展名`，改名会改变身份。如已知真实书籍编号，在同目录放 `书名.meta.json`：

```json
{"source_id":"fanqie:123456789","title":"准确书名","genre":"悬疑","source_kind":"human"}
```

元信息最多 8 KiB。相同书籍应保持相同 source_id 和 title，以便防止开发数据与留出书籍混用。任务 key 包括文本和处理参数，修改文本/参数会创建新任务，可能产生新的调用；完全相同的任务跨进程重跑不重复创建。

## 保存、失败及边界

- 网站先把原文保存到 Drive，读回校验后排队；服务器不持久保存 TXT。桥接源机器上的下载器仍会保存导出文件，本工具不删除用户原文。如果要求下载器端也全程不落盘，则需要上游提供可用的流式接口或开放核心源码。
- 文件超过 16 MiB、解码失败、来源信息无效会报错。默认依次尝试 UTF-8、GB18030、Big5；也可 `--encoding utf-8-sig` 严格指定。
- 上传失败不记成功，保留原文件。队列满/断网时有限退避，失败文件冷却 60 秒再尝试，后续扫描可继续其他文件。失败不会触发无限并行请求。
- `--once` 只执行一个稳定窗口后的扫描，受 batch-size 限制，打印 accepted/pending/errors；它不代表目录所有文件都处理完成。
- 不自动发现热门榜单、不控制下载器任务、不安装下载器、不绕过登录或验证码，也不宣称已经实现万本采集。
- 当前验证使用临时 TXT、模拟模型、模拟 Drive 和真实本地 HTTP 处理器；尚未运行上游二进制做端到端下载，也未上传真实小说到生产网站。
