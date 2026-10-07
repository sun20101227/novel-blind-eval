# 多计划持续演进与候选真人复评契约

本功能从冻结候选 `b1c489c` 单独开发，不并入该冻结版本。正式写法发布仍需主管理员明确批准、发布；研究计划自动选择的只是下一轮研究基线。

## 数据与状态契约

每轮保存独立 `plan_id → cycle_id → candidate_id → evaluation_run_id → comparison_id → baseline/candidate long_context_run_id → participant-bound issue_id → reader_scores`。模型、策略、来源、用途、预算及评审门槛冻结。旧来源评分、旧正文评分、管理员代填评分、其他候选评分均不能计入此候选真人提升证据。

流程：`waiting → proposing → evaluating → generating_reviews → awaiting_readers → selected/rejected`。选中后将该候选的受约束策略作为下一轮研究基线；原正式写法不变。达到总轮数后 `completed`，待正式审批候选达到上限后 `awaiting_approval`。例外状态：`paused`、`budget_wait`、`retry_wait`、`needs_review`、`circuit_open`、`archived`。

每个计划独立启停、模型基线、开发反馈集、模型留出集、真人留出集、时段、间隔和预算。后台在计划间轮转，一次推进一个提议、一个模型评测案例或一章对照。等待真人时不会伪造分数，也不会空转付费。

## 管理 API

沿用 `/api/admin/evolution` 的管理员读取、真实主管理员会话写入与 CSRF 权限；API key、普通管理员及维护会话不能越权启用或发布。

- `GET /plans`：`{plans, limits, production_auto_apply:false}`。
- `POST /plans`：`{request_key,name,enabled,spec}`；同键同体幂等，不同体冲突。
- `GET /plans/{id}`：配置、状态、当前轮次、研究基线、消耗及各轮候选/评测/复评关联。
- `PUT /plans/{id}`：名称、启停、完整 spec。未完成轮次只允许改名和启停；其他修改需结束当前轮次或新建计划。
- `DELETE /plans/{id}`：停用归档，保留证据和费用账本。
- `POST /plans/{id}/retry`：`{confirm_retry:true|false}`；不明模型结果必须显式确认可能重复计费，预算不清零。
- `GET/PUT /plan-limits`：多个演进计划共用的每日 `daily_calls`、`daily_tokens` 上限，UTC 换日。
- `GET /candidates/{id}/reader-evidence`：返回候选新正文的成对真人证据、每组有效独立读者数、完成章节、归一化差值及冻结评审门槛。明确 `quality_proven:false`，有限样本不是普遍质量保证。
- 原 `/candidates/{id}/approve`、`/publish`、`/releases/{id}/rollback` 保留；本功能候选新增真人证据门槛，不能从旧接口绕过。

`spec` 初始字段：

```json
{
  "base_variant_id": 1,
  "development_dataset_id": 0,
  "holdout_dataset_id": 2,
  "reader_dataset_id": 3,
  "max_cases": 1,
  "reader_cases": 1,
  "turns": 2,
  "context_strategy": "rolling_summary",
  "context_limit": 8000,
  "output_tokens": 2000,
  "min_readers": 3,
  "min_human_delta": 0.05,
  "min_model_delta": 0.01,
  "max_calls": 100,
  "max_tokens": 1000000,
  "daily_calls": 100,
  "daily_tokens": 2000000,
  "max_cycles": 3,
  "max_pending": 3,
  "interval_seconds": 3600,
  "schedule": null
}
```

`development_dataset_id=0` 从有效开发反馈自动建立本轮开发集；非零必须为已批准的非留出开发集。两类留出集均须已批准、相互独立，来源不得进入提议。`schedule` 可用 `{utc_offset:480,weekdays:[0,1,2,3,4,5,6],start:"22:00",end:"06:00"}`。研究策略沿用基础写法冻结的模型，不接受模型返回的地址、凭据或模型切换。

## 受约束策略 DSL v1

本轮模型只能返回 `name,description,system_prompt,final_prefix,pre_steps,post_steps,workflow`；workflow 仅 `classic`，`pre_steps/post_steps` 必须为空数组，每条提示词长度有上限。基础写法也必须为单步 classic。只有 system_prompt/final_prefix 是对照变量，双方共享上下文策略。本轮不把执行步骤/记忆策略差异伪装为提示词对照。字段只作为提示词，不支持代码、shell、工具调用、插件或模型自动修改服务器文件。异常字段、结构、长度直接拒绝，保留计费与错误记录。

arena 拥有长篇生成和读者分发，evolution 通过 `long_context_supply.request_review(c,body)` 创建全新对照，通过 `evidence(c,review_id)` 读取证据；完整桥接以 `docs/LONG_ARENA_SUPPLY_CONTRACT.md` 为准。baseline/candidate 各为 `{id,revision,prompt,fingerprint}`，fingerprint 使用 `blind_protocol.digest({id,revision,prompt})`。必传共同 task、source_authorized:true、冻结模型和来源，source_evidence 为手动授权 `{}`。计划/候选/案例身份保存在 evolution 自己的关联表，不塞进来源资格字段。提示词由已验证单步策略编译，版本为 `single-prompt-v1`。

桥接执行时需要调用 evolution 侧只读 `evolution_reader.check_request(c,review_id)`，在模型槽位后重查启停/撤销；在长篇调用预留的同一事务内调用 `evolution_reader.reserve_check(c,review_id,tokens)`，计入演进计划单轮/每日/共享预算。evolution 侧只读现有 run/issue/score 表核对新票，不修改 arena 拥有的文件或补写旧票。缺少桥接能力时计划保持等待，不用假证据继续。

## arena 接入函数契约（本批冻结）

- 可供 arena 合入的函数提交：`7efa1f3795e74fa318d5e9fe5948f20ff0c4da20`，分支 `codex/evolution-human-loop`；它以 arena 已提交依赖 `84bfca4` 为基底，并已同步 `origin/main`。固定历史封存补丁为前置独立提交 `2cec6c9a47f76937819232d8a863ada43b8a72b6`；若逐个 cherry-pick，先取封存补丁再取函数提交。
- 两处调用由 arena 负责人接入；当前分支基底 `84bfca4` 尚未接入。`backend()` 要求 arena 提供可调用的 `evolution_adapter(c,row)`，缺少时计划停在 `waiting_dependency`，提议也不发送。此能力名称与 arena 负责人当前实现一致；不能仅添加空函数来跳过检查。
- `evolution_reader.check_request(c, review_id, *, sending=True)`：只读，无网络、锁获取、提交或账本写入。普通复评返回 `None`；有效演进复评返回解码后的 cycle 字典，其中含 `id`、`plan_id`、冻结 `spec`。`review_id` 是复评组 ID，不是 run ID。
- `sending=True` 核对计划启用/时段/配置 revision、候选/基础写法/祖先回滚、留出快照及双方运行请求指纹。arena 必须在排队前、模型槽位等待中、取得槽位后且发送前，通过既有 guard 使用新连接重查；不能复用等待前的 SQLite 读快照。
- `sending=False` 供既有读者发放/证据资格复核：不因暂时暂停或时段外阻断已有读者，仍拒绝归档、回滚、关联和快照改变。arena 自己的取消/关闭规则仍然适用。
- `evolution_reader.reserve_check(c, review_id, tokens)`：成功返回 `None`，只读核验本次一个新调用的预算；`tokens` 必须是正整数，使用 arena 同一次预留的估算值（提示 UTF-8 字节数 + 输出 token 上限）。已确认结果复用不调用此函数，不再次预留。
- 调用方持有 `db.write()`，在同一连接的写入单元内先核验，再插入本次唯一的 `long_context_calls` 行，提交确认后才能发送。此函数不自行提交、回滚、创建 model_calls 或写全站治理账本。并发预留必须共用该写锁，不能把检查与 INSERT 拆成两个锁区间。
- 累计值来自现有 `model_calls`（此计划评测 run 的 reserved_tokens）和关联两侧 `long_context_calls`（包括记忆调用）。所有状态均计入保守预算，失败、未发送、未知、已确认重试都不清账；UTC 每日上限只筛日期，单轮总上限永久保留。恢复与检查本身不扣第二份额度；全站 request_scope 仅由实际模型入口登记，不在 adapter 内再次计费。
- 异常：`generation_control.Paused` 表示暂停/时段外/未确认关联；其子类 `evolution.Revoked` 表示归档或撤销，应停止继续发送；`evolution_runtime.Budget` 的 `daily=True` 表示 UTC 次日可重新检查，未设置或为 false 表示单轮总额已用完，不能自动清零；`ValueError` 表示输入、来源或指纹不一致，要求人工核对。异常向上传递，不用 boolean 吞掉。`evolution:` 请求缺少本地关联时抛 `Paused`，普通无关联请求为 no-op。
- arena 恢复状态分类仍由 arena 负责人负责。本分支只修复演进模型评测阶段 `paused → waiting` 的自动恢复；不把 arena 当前统一 `needs_review` 的失败分类宣称为已支持每日自动恢复。未知调用保持显式确认；读取证据不能触发恢复。
- Drive 恢复复用资源治理方统一状态机，不新增循环。`evolution_worker.task()` 管理存储任务租约，调用预留必须持久化确认后发送；连接/写入异常退出本轮，已确认模型响应从原账本复用。待治理接口提交后再做实际对接，不假设尚未交付的接口存在。

初次交接验证使用测试内 adapter 接线；下述组合夹具修复已移除它，改为直接执行 arena 的生产接线。本批不新增页面、schema 或路由范围；仅保留此前已写的计划注册/内部路由作为函数依赖。

本批结果：恢复/演进/撤销/正式审批/Drive 故障/迁移定向 40/40，补充独立每日限额和 arena 槽位暂停及原 supply 回归 8/8；另一个可独立摘取的封存补丁 `2cec6c9` 为固定共同历史增加 4 项回归，反馈/人工 AI 合计 25/25。均为临时库、模拟模型与 Drive，无付费模型请求。未改前端，本批没有运行页面测试，也未执行全仓发布门禁。

### 组合夹具兼容修复

`test_evolution_plans.py` 不再替换 `supply.evolution_adapter/check_request/reserve_check`，直接验证真实生产 hook（仅缺依赖负例暂时把 adapter 设为空）。缺少 arena 生产 adapter 的旧分支显式跳过该集成测试类，不能将跳过算作通过；组合验收必须零跳过。

槽位替身显式接收 `priority/check`，先执行 guard 和传入 check，再模拟等待期间的状态变化，最后委托真实 `models.slot` 执行取得名额前的复查。禁止吞掉参数或省略暂停/撤销检查。暂停用例额外断言评测失败类别为 `paused`、没有 `sending/uncertain` 调用。新增测试在 `_legacy_chat` 协议边界模拟响应，验证计划预算拒绝时 arena/全站账本都不新增调用、健康计划成功，以及真实 TimeoutError 保留未知结果且不自动重放；未修改生产异常分类。

隔离组合：资源固定 `58734c174b098d826ae5b87689d7abd073e192c9` + writing 本分支 + arena 工作树快照（基于 `81f20ae`）。`db.py` 只在临时组合副本合并双方既有 schema 注册；没有修改 arena/resource 原工作树。演进专项命令为 `python -B -m unittest test_evolution_plans -v`，15/15 通过、零跳过（20.488 秒）；临时库、模拟传输，无真实模型请求。快照文件 SHA256 清单及原始日志在隔离目录 `fixture-manifest.json`、`evolution-plans-regression.log`。arena 尚非固定提交，因此本结果不等于最终发布或全仓验收。

固定夹具提交 `8ea834a81ba912ad5f81dd89810a66aca2f64510` 已通过 `git show` 原样提取并逐字节校验后复验：`python -B -m unittest test_evolution_plans test_arena_resource_integration -v`，17/17 通过、零跳过（24.295 秒）。包含额外的 arena/资源嵌套记忆计费与双层未知确认测试；原始日志为同一隔离目录下 `evolution-plans-fixed-sha.log`。后续最终组合必须使用此夹具提交及 arena 的固定 SHA，不能沿用临时适配副本。

## 真人证据与隔离

- 每轮每个真人留出案例新建两条独立长篇运行；执行各自冻结的单步提示词，不能只把策略名写到元数据中。
- 两侧同源、同模型、同章节数及预算。通过现有 `/long-arena` 匿名分发，只返回必要正文，不返回候选、策略、模型、来源或侧别映射。
- 同一读者必须完成两侧全部章节四维评分，才构成该案例一个独立配对样本。每个案例达到 `min_readers` 后冻结最先完成的合格读者集合；后续票不能悄悄改写已选中证据。
- 按读者求章节平均，再计算 `(候选分−基线分)/5`；每个案例均达到门槛才选中。模型评分仍只是另一道门槛，不可替代真人票。
- 留出正文、评审正文和真人留出评分不进入下轮提议。下轮只继承已选中的策略及开发集反馈。
- 回滚、基线停用、模型变化、关联篡改均阻止新请求；检查覆盖模型槽位等待后。已发送且确认的结果保存复用，不明结果不自动重放。

## 分阶段验收

1. **新候选真人关联**：真实提议/生成/发布匿名复评/登录读者评分/证据查询；不同策略确实产生不同请求；旧票、代填票、跨候选票、伪造关联不计分。
2. **端到端闭环**：一次启用，两轮运行；新候选仅在自己的新正文达到真人门槛后成为下一轮研究基线；失败候选保留旧基线；没有真人票时无后续付费生成。
3. **多计划与恢复**：独立模型/暂停/时段，公平推进，共享费用不因计划数增加；重启复用已确认提议、策略步骤和章节；未知结果确认、每日预算恢复、单轮预算保持、已知暂态失败退避与熔断。
4. **发布与回滚边界**：主管理员审批前核验新证据；旧接口不可绕过；回滚后排队模型调用为零，撤销候选不再发放；留出内容不进入训练/提议。
5. **交付**：必要 Python/页面回归与原独立安全探针，功能分支提交推送；不改冻结版本、标签、Release 或 main。合成模型与模拟 Drive 验证功能，不宣称真实模型质量或生产吞吐提升。
