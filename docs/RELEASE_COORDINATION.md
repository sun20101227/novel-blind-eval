# 发版协调板

总控对话：当前 Codex 总控会话。规则见根目录 `AGENTS.md`。

## 当前版本

- 数字最大远端标签：`server-v2.6.1`（f8626fa）；该标签的发布任务失败，尚无 Release。
- GitHub 当前 Latest 发布包：`server-v2.5.003`，不包含后续管理员维护登录修复。
- 总控正在准备：`2.6.2`，修复发布阻塞并交付管理员故障维护登录。
- 注意：`server-v2.5.003` 是在 2.6.0 之后误编的号，已被 2.6.1 包含。不要再以 2.5.x 为基准计算版本。

## 待合并（功能对话完成后在下面追加一行）

| 分支 | 内容 | 测试 | 提交者 |
|------|------|------|--------|
| codex/server-v2.5.003-network | 云端 checkpoint 抢占修复、网络并发测试 | 待总控验证 | Codex |
| codex/test-environment-20261006 | 安装 pytest 9.1.1，完成项目环境与回归验证；无功能代码改动 | Python 全量 287 通过、1 跳过；Node 29 通过；维护模块 2 通过；Windows 单测连接抖动单独重跑通过 | Codex |
| codex/human-ai-arena | 新增人工片段 vs AI 擂台模式；隔离内部样本，不进入普通擂台、排行榜、训练集和公开导出 | `python -m compileall -q novel_blind_eval` 通过；`python tests\\test_api.py` 17 项通过；Python 全量 291 项中 290 通过、1 项云端导入测试因 KeyError 失败，待总控复核 | Codex |

## 发版记录

| 版本 | 提交 | 包含分支 | 日期 |
|------|------|----------|------|
