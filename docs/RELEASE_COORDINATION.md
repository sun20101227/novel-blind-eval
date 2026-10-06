# 发版协调板

总控对话：当前 Codex 总控会话。规则见根目录 `AGENTS.md`。

## 当前版本

- 数字最大远端标签：`server-v2.6.3`（d6c89e2）。
- GitHub 当前 Latest 发布包：[`server-v2.6.3`](https://github.com/sun20101227/novel-blind-eval/releases/tag/server-v2.6.3)，包含并发响应优化、人工 AI 擂台和 2.6.2 管理员故障维护能力；服务器归档与 SHA256SUMS 已发布。
- 发布流水线 [37470230293](https://github.com/sun20101227/novel-blind-eval/actions/runs/37470230293) 全部通过；下一个补丁版本为 `2.6.4`，仅由总控发布。
- `server-v2.6.1` 的发布任务失败，未生成 Release；保留原标签，不移动、不删除。
- 注意：`server-v2.5.003` 是在 2.6.0 之后误编的号，已被 2.6.1 包含。不要再以 2.5.x 为基准计算版本。

## 待合并（功能对话完成后在下面追加一行）

| 分支 | 内容 | 测试 | 提交者 |
|------|------|------|--------|
| codex/test-environment-20261006 | 安装 pytest 9.1.1，完成项目环境与回归验证；无功能代码改动 | Python 全量 287 通过、1 跳过；Node 29 通过；维护模块 2 通过；Windows 单测连接抖动单独重跑通过 | Codex |
| codex/human-ai-concurrency | 84ecee0：人工 AI 擂台在后台生成占用模型队列、慢速 Drive 保存、保存失败和模型失败时的并发回归测试；修复自动生成测试等待后台任务释放的竞态；仅测试改动 | Python 全量 321 项：320 通过、1 个 Windows 符号链接用例跳过；Node 34 通过；diff --check 通过；模型与 Drive 使用模拟数据 | Codex |
| claude/sidebar-collapse-arena-bar | 桌面侧边栏可收起为图标栏（状态本地记住）；擂台底栏重排：投票等宽并与提交同行，猜 AI / 备注 / 跳过放第二行，跳过原因改为弹出菜单，底栏与正文对齐、正文底部留白随底栏高度变化，手机端更紧凑；仅前端 | Node 52 通过；diff --check 通过；本地演示服务器桌面 / 844px / 手机宽度人工检查 | Claude |

## 已合并，待发版

| 分支 | 功能提交 / 主线合并 | 内容 | 总控验证 |
|------|-------------------|------|----------|
| codex/network-checkpoint | e9c99f5 + 9b875d9 / da0b712 | 已确认快照读取、缩短 Drive 锁占用、公平可取消排队、统计释放锁、轮询去重；补修恢复前备份失败且主文件未变时的读取状态；替代旧 codex/server-v2.5.003-network 功能交付 | Python 完整 309 项：308 通过、1 个 Windows 符号链接用例跳过；Node 30 项通过；diff --check 通过。模拟 Drive/模型请求，未验证生产吞吐。 |
| codex/human-ai-arena | ea3415b / 4f6f4ef | 人工片段提炼提示后生成 AI 对照，支持投票揭晓、连续对战和失败重试；私有样本与普通擂台、排行榜、反馈、训练集及公开导出隔离 | 与网络并发主线合并后 Python 完整 317 项：316 通过、1 个 Windows 符号链接用例跳过；Node 34 项通过；diff --check 通过。模型调用及 Drive 使用模拟数据。 |

| codex/high-load-runtime | 待提交 | 后端高负载有界接入、后台 AI 任务隔离、管理员救援进程与故障恢复压测 | 进行中 |
| codex/web-loading-performance | 待提交 | 前端资源缓存/压缩、首屏延迟加载、配置请求合并及高负载浏览器测量 | 进行中 |

账号云端对话负责后续区分 `cloud.store.ready()` 的写锁忙与真实云盘不可用，避免误触发账户维护判断；该账户功能尚未合入本行网络分支。

## 发版记录

| 版本 | 提交 | 包含分支 | 日期 |
|------|------|----------|------|
| 2.6.2 | 9041cb8 | 总控紧急修复：管理员故障维护登录（f278ef4 + 99821d5）；云端完整回归、页面测试、打包及启动校验通过 | 2026-10-06 |
| 2.6.3 | d6c89e2 | 总控发布：云盘上传期间只读响应、并发队列与恢复边界；人工 AI 擂台及私有样本隔离；包含 2.6.2 管理员维护能力 | 2026-10-06 |
| codex/web-loading-performance | d496941（含 e3945b7、f1217e6）：跨页会话暂时故障保留、初次 auth/me 503 不清空用户、资源缓存/压缩/轮询限流和浏览器测量 | Node 47 通过；Python 321 通过、1 跳过；探针 3 通过；Linux CI 通过 | Codex |
| codex/novel-blind-eval-cloud-ui | 3a960bd：Drive 故障期间独立账户库、跨页会话/CSRF 保持、管理员救援和账户恢复 | Python 338 通过、1 Windows 跳过；账户救援 37 通过；Node 35 通过；敏感信息扫描和 diff-check 通过 | Codex |
| codex/recovery-diagnostics | b9a9738：一键恢复、结构化详细错误、管理员运行日志筛选/分页/脱敏导出；恢复只处理可核验补缺并保留历史 | Python 全量 368 通过、1 跳过；Node 52 通过；恢复专项 12、页面专项 4、diff-check 通过 | Codex |
