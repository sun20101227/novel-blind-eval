# 自动任务独立精简验收（2026-10-07）

分支：`codex/automatic-tasks-acceptance`。已同步主线 `c6e47b7`；业务源文件与该主线保持一致，合并冲突采用主线已修复路由。本分支只新增测试与交付文档，不修改实现方工作区、版本、标签、Release 或 main。

## 范围与入口

- 旧多文本自动化：`/api/admin/automation/texts`；模块 `automation`。
- 原供稿计划：`/api/admin/generation-schedules`；现有多计划机制不重做。
- 新具名长篇任务：`/api/admin/long-context/tasks`、`tasks/{id}`、`tasks/{id}/retry`、`/api/admin/long-context/task-limits`；模块 `long_context_tasks`。
- 新人工 AI 库存：模块 `human_ai_tasks`，读者继续经 `/api/human-ai` 领取；独立验收调用真实持久服务及响应裁剪，不复制实现。

## 已复现阻断：旧自动化在等待模型名额期间暂停仍会发送

用例：`test_automatic_task_acceptance.AutomaticTaskAcceptance.test_pause_while_waiting_for_model_slot_prevents_send_and_other_task_still_works`。

两个独立持久任务处于 running。第一个调用 `automation.call`；在真实 `llm.chat` 获取 `models.slot` 后、进入模型传输前暂停该任务。只模拟传输，未替换 `llm.chat` 或鉴权。

期望：第一个任务不再发送（0 次），第二个仍可继续。主线实际：`_legacy_chat` 收到 1 次调用，随后写入步骤时才被 `_check` 拒绝。这会造成暂停后仍调用/计费。相关位置：`automation.call` 预留后至传输边界没有任务复核，`generation_control.guard` 尚未携带 automation 请求身份。

请 writing 负责人修复发送前及取得模型名额后的任务检查，保留已确认结果、预算账本和其他任务正常执行。此分支刻意不修业务代码。

## 验证结果

| 范围 | 结果 | 证据 |
|---|---|---|
| 新增旧自动化交叉回归 | 3 项：2 通过，1 个上述停止边界失败 | `outputs/automatic-task-acceptance-baseline.log` |
| 两个任务共享每日预留预算 | 通过；并发竞争只有 1 次请求，Drive 重连与 recover 不重置预算 | `tests/test_automatic_task_acceptance.py` |
| 未知调用和任务隔离 | 通过；重连后不明调用拒绝普通重试，其他任务可完成，步骤不串任务 | 同上 |
| 复用原有高风险基线 | 6/6：自动化 HTTP 权限/CSRF、reserved 重启、并发幂等；人工 AI 导出/训练隔离、已确认领取重放、未知调用保护 | `outputs/automatic-risk-baseline.log` |
| 新具名任务提交前快照 | 4/4：HTTP 权限/CSRF、两个任务隔离与创建幂等、两次初始化保持记录、并发共享预算与重启、未知调用阻断且其他任务正常、名额等待期间暂停为 0 次发送 | `outputs/automatic-review-long.log` |
| 新库存提交前快照 | 2/2：跨账号拒绝读取状态；公开状态与领取不泄漏来源/提示；重复领取零模型调用；准备完成后转为 holdout 拒绝领取且无发票记录 | `outputs/automatic-review-pool.log` |

新功能快照来自实现方未提交代码，复制到本目录 ignored `outputs/automatic-review-long` 和 `outputs/automatic-review-pool` 后运行；没有在实现方目录执行或写入。逐文件 SHA256 与基线记录在对应 `*-manifest.json`。这些结果不能表述为最终提交或集成候选通过。

## 固定候选复跑

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONPATH='tests'
python -B -m unittest test_automatic_task_acceptance
python -B tools/review_automatic_features.py --area long --checkout '固定长篇候选的绝对路径'
python -B tools/review_automatic_features.py --area pool --checkout '固定库存候选的绝对路径'
```

只运行对应候选包含的功能；没有用跳过测试伪装通过。所有模型为模拟，库和凭据位于临时目录。正常任务对照与失败任务在同一例执行，防止一刀切停用功能。

## 待合入与限制

- **`codex/ci-storage-fixtures` 的 `f15e063` 仍待合入**：隔离原有 local fixture 的存储默认值。没有复制其改动；本轮命令显式指定 `STORAGE_BACKEND=local`，不得据此宣称该提交已合并。
- 旧自动化停止边界失败需修复后原样复跑。具名任务最终提交仍待复验；人工 AI 库存已完成下述固定提交验收。
- 共享预算测试验证两个长篇任务间及旧自动化内部的共享计数，不证明所有不同后台子系统共用一个全站总预算。当前库存与长篇分别保留预算入口；最终契约如要求全站统一，应另验跨子系统总额。
- 两次 `db.init()`、Drive 重连与 durable unknown 记录覆盖持久恢复边界；不等于杀进程、真实 Drive 冲突、浏览器视觉验收或生产并发吞吐测试。
- 本轮按额度约束未重跑作者整套检查、全量 Node、发布门禁、真实模型或真实云盘。

## 人工 AI 库存固定提交验收：22f161d

候选：`22f161da374bb6b63809b20ce4d5d77b72353707`（`origin/codex/human-ai-ready-pool`）。原样导出到本工作区 ignored `outputs/human-pool-22f161d`，没有修改实现方或集成工作区。

结论：**本次人工 AI 库存任务审查范围内可合并，无新增实质阻塞。** 独立测试 **4/4 通过，7.434 秒**，日志为 `outputs/human-pool-22f161d-independent.log`；这不替代最终集成候选的发布验收。

| 独立场景 | 验证结果 |
|---|---|
| 两账号并发预算与重启 | 每日上限为 1 时只有 1 次模拟模型请求、1 条持久调用记录；重新初始化并调度不重置额度，不产生盲测对战 |
| ready 后新增留出限制 | 领取返回可见 failed 状态，无对战、无发放记录、零新模型调用 |
| 库存账号隔离、脱敏与领取幂等 | 其他账号不能读取状态；公开状态无隐藏提示、来源、模型、owner 或内部目标标识；初始化后重复领取同一对战，零新模型调用 |
| 未知调用确认边界 | 非主管理员、缺 CSRF、Admin-Token 方式或缺明确确认均拒绝；重新初始化不自动重发，错误脱敏；主管理员合法会话及 CSRF 加明确确认后成功，原账本转为 acknowledged 且仍只有 1 条 |

只读核对 `human_ai_tasks`、服务端路由、`blind_protocol` 和 `generation_control`：预算与预留在同一写事务内，调用前持久化；等待模型名额后复查任务及来源资格；未知结果重启后不自动重放；领取前重新检查来源和库存，公开状态使用字段白名单。

相较提交前快照，留出拒绝现在返回 failed 状态而非抛出异常，脚本仅调整对应接口预期，保留无对战、无发放及零模型调用的断言。

复跑命令：

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONIOENCODING='utf-8'
python -B tools/review_automatic_features.py --area pool --checkout outputs/human-pool-22f161d
```

全部使用临时库、模拟 Drive 和模型，不访问生产。没有重复作者 14 项任务、37 项相关覆盖及 10 项页面测试；不声称已完成真实 Drive、真实付费模型、性能或全站统一预算验收。上文旧 `automation.call` 停止边界问题仍交写作负责人处理，不属于此提交新增问题；`codex/ci-storage-fixtures` 的 `f15e063` 继续待合入。
