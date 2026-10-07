# 新对照生成、真人复评与自动供给契约

基底 `b1c489c`；功能分支 `codex/long-arena-supply`，不属于冻结的 2.6.8。

## 文件边界

擂台负责 `long_context_arena/tasks/review/supply/memory`、`human_ai_tasks/inventory`、对应擂台界面和测试。`db.py` 仅注册 schema、`server.py` 仅接路由。writing 负责 DSL、evolution 及候选选择/正式发布，不修改上述模块。横向资源负责人管理 generation_control/runtime；擂台复用现有模型入口和后台池。

## 阶段一：新 run → 新真人票 → 候选证据

Python 接口 `long_context_supply.request_review(c, body)`；HTTP 管理员 `POST /api/admin/long-context/reviews`。`request_key` 必填，同键同内容幂等，同键异内容 409。HTTP 使用服务端默认模型快照；内部 writing 接口必须传冻结 `model_snapshot`。该接口不接受任意代码，也不执行生成代码。

请求字段：

- `baseline`、`candidate`：各为 `{id, revision, prompt, fingerprint}`。id/revision 为最长 120 字的字符串，prompt 最长 4000 字；fingerprint 必须等于 `blind_protocol.digest({id,revision,prompt})`。请在 writing 侧将受约束 DSL 转为提示后固定这个描述符，不以旧样本分数代替新结果。
- `source`、`source_authorized:true`、`source_evidence`：必须明确授权使用原文；手动授权源使用 `{}`，公共原文可绑定 `{text_id}` 或 `{file_id}`。不接受调用方 book_keys/source_hash 作为资格凭证；服务端重新检查正文、公共资格和留出用途，Drive 检查在数据库连接之外。
- `task`：必填的共同续写任务；`split` 为 training 或 evaluation。两侧默认同源、同模型、同任务、同章节数、同输出及总预算。
- `strategy`、`turns`、`context_limit`、`output_tokens`、`max_calls`、`max_tokens`、`seed` 沿用长篇研究参数。
- `axis:"prompt"`（默认）只改变写作提示；此时不接受 `strategies`。`axis:"strategy"` 必须 baseline/candidate 描述符完全一致，另传两个不同的 `strategies`，明确仅比较上下文策略。
- `review_scope` 为 chapter / overall / both（默认 both），`minimum_readers` 默认 3。整体评测在所有章节完成后才可分配；两侧顺序在同一读者的后续章节和整体评测中保持一致。

返回 `review_id`、`comparison_id`、`run_ids`、status 与证据摘要。两侧均创建新 run、重新生成，完成后幂等送入匿名待评池。调度与具名任务按 last_served 轮转，每次最多推进一个章节；复评最多保留 24 组活动对照，显式关闭后释放容量。此通道每日局部上限为 200 次 / 2000000 预留 token，横向全站治理可以进一步收紧；它不是全站统一额度。

`evidence(c, review_id)` / `GET /api/admin/long-context/reviews/<id>` 只聚合该批新 run 的新票；逐章与整体分开，读者先按人聚合，完成全部章节才计入逐章独立读者数。返回 baseline/candidate 修订指纹、manifest 指纹、paired_delta、independent_readers、ready_for_decision、usable_for_training。evaluation 永远不可用于训练；ready_for_decision 仅表示读者门槛达到，不自动宣称质量提升或批准发布。管理员手工研究评分不计入该真人证据接口。

`POST /reviews/<id>/pause|resume|cancel|close` 控制整个对照组。未知调用需 `acknowledge_uncertain:true`，HTTP 仅主管理员有效会话可确认。已确认调用/章节恢复时复用，所有调用预留均保留。暂停/取消会在等待模型槽位和发送前通过现有 guard 重查。cancel/close 不可恢复；close 保留新票证据供审计。

## 后续阶段与验收

1. 首先验证新候选全新生成、匿名逐章/整体投票、仅新票证据，覆盖幂等冲突、指纹/授权、留出、预算、暂停/重启和未知调用。
2. 增加可选模型摘要/人物记忆/事件记忆，与摘录策略分开命名；模型记忆与续写进入同一调用账本，保留来源引用和快照，明确附加成本。公平比较区分冻结共同历史与各自续写历史，代理指标只作诊断。
3. 具名长篇任务通过明确 review_policy 自动生成同源对照并送评；人工 AI 管理员库存计划默认关闭，仅针对明确目标集合，服务端有界轮转补一份；移除目标或禁用阻止后续发送。验证无人浏览、预算/容量、公平性、来源失效及恢复。

测试使用模拟模型和 Drive，不提供真实模型质量结论。实源试验需使用部署者已配置且获授权的来源/模型，不能用测试数据宣称生产性能。
