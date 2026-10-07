# 新对照生成、真人复评与自动供给契约

基底 `b1c489c`；功能分支 `codex/long-arena-supply`，不属于冻结的 2.6.8。

## 文件边界

擂台负责 `long_context_arena/tasks/review/supply/memory`、`human_ai_tasks/inventory`、对应擂台界面和测试。`db.py` 仅注册 schema、`server.py` 仅接路由。writing 负责 DSL、evolution 及候选选择/正式发布，不修改上述模块。横向资源负责人管理 generation_control/runtime；擂台复用现有模型入口和后台池。

## 阶段一：新 run → 新真人票 → 候选证据

Python 接口 `long_context_supply.request_review(c, body, *, verified_source=None)`；HTTP 管理员 `POST /api/admin/long-context/reviews`。`request_key` 必填，同键同内容幂等，同键异内容 409。HTTP 使用服务端默认模型快照；内部 writing 接口必须传冻结 `model_snapshot`。该接口不接受任意代码，也不执行生成代码。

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

## 模型记忆与公平比较

原七种摘录策略保留，新增 `model_summary`、`model_character_memory`、`model_event_memory`，每章通过真实 `llm.chat` 生成 JSON 记忆，再调用模型续写。记忆有独立 `memory_model_snapshot`，`memory_output_tokens` 为 100–4000、默认 1000；具名任务使用 `memory_profile_id` 在保存时冻结模型。记忆与正文共同消耗本轮/每日预算，调用记录分别使用负 turn（-2 起）与非负 turn；-1 留给自动选题。已确认输出恢复时复用，格式或引用错误停止正文生成，未知调用必须核对后恢复。

模型记忆最多 12 条，每条保存主体、事实、逐字引用及其原文位置。引用必须能在输入原文中查到，保存模型/来源/上下文快照及模型报告用量。`GET /api/admin/long-context/runs/<id>/steps/<turn>/memory` 返回记忆证据。逐字引用验证不能证明模型解释正确，也不证明质量提高；页面的价格估算仅为正文生成费用，记忆用量另列。

`history_mode` 为 `independent_rollout`（默认，各自续写历史）或 `fixed_history`（冻结共同历史）。后者要求 `reference_chapters` 正好含 `turns-1` 个非空字符串，每章最多 5000 字；最多 8 章、起始来源最多 20000 字。每轮两侧看到相同的共同历史，run 和历史指纹随 manifest 冻结。完整上下文默认上限 60000 字、压缩策略上限 8000 字；同输出上限、同总预算，超出完整上下文上限直接停止，不暗中截断。整体/逐章新票分别报告，不能把不同历史条件的结果混为同一因果比较。

## 自动供给

具名长篇任务可保存 `review_policy: {enabled, strategy, scope, minimum_readers, max_pending}`。对照策略须与主策略不同；独立读者门槛 1–100，每计划待评组上限 1–8。服务端先准备共同来源，再幂等创建全新双臂对照，按章交替生成并匿名送评；每轮预算包含选题、两臂正文及所有模型记忆。准备 run 仅作为来源与父计划绑定，不多生成一份正文。达到待评容量后需完成并关闭旧对照，再显式恢复计划。

人工 AI 库存计划见 [HUMAN_AI_INVENTORY.md](HUMAN_AI_INVENTORY.md)：默认关闭，由主管理员明确选择账号，复用现有后台线程和有界执行池，无需浏览器保持在线。

## 来源封存、治理接口与恢复边界

公共 `text_id` 的整书键和整源指纹由服务端正文记录重新派生并持久化；同一本书的不同片段也不能跨 evaluation/training。已冻结正文或书籍身份改变会使证据失效。Drive 的客户端请求只接受 `file_id`，HTTP 经 `request_external` 在 DB 连接外读取并核验原文，再由内部 `verified_source` 传入可信书籍键和原始字节 SHA256。客户端不能传入 `book_keys/source_hash` 冒充凭证。

生成、发题、投票检查来源与全部共同参考章节。`source_qualified_in_snapshot` 表示证据读取时的本地已确认资格，不表示已重新下载远端全文。完整远端内容在生成推进及读者访问前核验；模型排队与发送检查复查远端元数据资格，不能检测保持元数据不变的远端字节篡改。远端读取始终在 DB 锁外，沿用现有传输超时；取消在读取返回后再次检查，不能强行中断已经发出的网络读取。没有新增 Drive 重试线程，统一存储恢复由资源模块负责。

显式接入 `generation_control.request_scope`：long_context 使用 run ID 和 `run:turn:memory|topic|prose`；human_ai 使用持久 task、`case:stage` 和服务端账号。只有治理模块确实不存在才兼容旧基线；模块存在但初始化/接口失败时禁止模型发送。业务不直接调用全站账本的 begin/execute；本地调用账本和全站预留是两个门槛，不能相加称作实际用量。任一账本存在未知结果都不得自动重放。

writing 可提供 `evolution_reader.check_request(c, review_id, sending=True)` 与 `reserve_check(c, review_id, tokens)`；后者与本地调用 INSERT 在同一写事务中，只检查计划预算。读取证据用 sending=False；evolution 前缀请求缺少适配器或适配器数据库未初始化时停止发送。writing 必须把 evaluation 的 `reference_chapters` 同步封存到全局反馈/提议留出检查。

## 验证边界

测试使用模拟模型和 Drive，不提供真实模型质量结论。实源试验需使用部署者已配置且获授权的来源/模型，不能用测试数据宣称生产性能。
