# 发版协调板

总控对话：当前 Codex 总控会话。规则见根目录 `AGENTS.md`。

## 当前版本

- 数字最大远端标签：`server-v2.6.2`（9041cb8）。
- GitHub 当前 Latest 发布包：[`server-v2.6.2`](https://github.com/sun20101227/novel-blind-eval/releases/tag/server-v2.6.2)，包含管理员故障维护登录、云盘重连和备份恢复修复；服务器归档与 SHA256SUMS 已发布。
- 发布流水线 [37462975421](https://github.com/sun20101227/novel-blind-eval/actions/runs/37462975421) 全部通过；下一个补丁版本为 `2.6.3`，仅由总控发布。
- `server-v2.6.1` 的发布任务失败，未生成 Release；保留原标签，不移动、不删除。
- 注意：`server-v2.5.003` 是在 2.6.0 之后误编的号，已被 2.6.1 包含。不要再以 2.5.x 为基准计算版本。

## 待合并（功能对话完成后在下面追加一行）

| 分支 | 内容 | 测试 | 提交者 |
|------|------|------|--------|
| codex/test-environment-20261006 | 安装 pytest 9.1.1，完成项目环境与回归验证；无功能代码改动 | Python 全量 287 通过、1 跳过；Node 29 通过；维护模块 2 通过；Windows 单测连接抖动单独重跑通过 | Codex |
| codex/human-ai-arena | 新增人工片段 vs AI 擂台模式；隔离内部样本，不进入普通擂台、排行榜、训练集和公开导出 | `python -m compileall -q novel_blind_eval` 通过；`python tests\\test_api.py` 17 项通过；Python 全量 291 项中 290 通过、1 项云端导入测试因 KeyError 失败，待总控复核 | Codex |
| codex/human-ai-arena | 完成收尾（ea3415b）：完整人工片段与 AI 对照、连续对战/失败重试、私有样本和批量生成隔离；已合并 server-v2.6.2 主线 | 本行替代上次测试状态：Python 全量 300 项（299 通过、1 跳过），Node 34 项全通过，API 17 项通过；compileall 与 diff --check 通过；未调用真实模型 | Codex |

## 已合并，待发版

| 分支 | 功能提交 / 主线合并 | 内容 | 总控验证 |
|------|-------------------|------|----------|
| codex/network-checkpoint | e9c99f5 + 9b875d9 / da0b712 | 已确认快照读取、缩短 Drive 锁占用、公平可取消排队、统计释放锁、轮询去重；补修恢复前备份失败且主文件未变时的读取状态；替代旧 codex/server-v2.5.003-network 功能交付 | Python 完整 309 项：308 通过、1 个 Windows 符号链接用例跳过；Node 30 项通过；diff --check 通过。模拟 Drive/模型请求，未验证生产吞吐。 |

账号云端对话负责后续区分 `cloud.store.ready()` 的写锁忙与真实云盘不可用，避免误触发账户维护判断；该账户功能尚未合入本行网络分支。

## 发版记录

| 版本 | 提交 | 包含分支 | 日期 |
|------|------|----------|------|
| 2.6.2 | 9041cb8 | 总控紧急修复：管理员故障维护登录（f278ef4 + 99821d5）；云端完整回归、页面测试、打包及启动校验通过 | 2026-10-06 |
