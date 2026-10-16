# 公共库存独立验收

本轮按用户要求验收服务器共享内容：上传书籍、人工 AI 成品和已发布长篇对照面向合格读者共享；账户仍拥有各自的阅读、曝光与投票历史。验收分支 `codex/public-stock-acceptance` 只添加独立检查工具、证据与报告，不改业务实现、原测试、版本或发布。

初始基线为 `8ef9a513279fe0f6b8e4ce71ad486d9a87a89c98`。后端固定 `66ec40e824943fa369dddeb9b295350d856a2450`、前端固定 `8c68ee4425b04f84668f6ae1e1d37f9eb82c5b64` 的公共组合已独立通过本轮22项与Node180项，详见下方固定组合结果。含writing修复的首个完整候选487dbfc出现6项全量失败，原证据保留；测试契约/索引修复后的最终候选**1442a57验收通过：Linux Python936/936、Node180/180，精确包和无凭据启动通过**，详见末节。仅交总控合并发版，本对话未部署或发布。

## 已确认的实现和缺口

| 范围 | 基线证据 | 当前判断 |
|---|---|---|
| 上传书籍 | `user_uploads.handle` 用 `shared=True` 列举/预览，章节与片段使用共享选择器；读者序列化剥离上传者，后台保留审计 | 已有共享实现，复跑原样 HTTP 权限/脱敏测试 |
| 人工 AI 任务 | `human_ai_tasks.enqueue` 按 owner 查 queued/running/ready/failed/uncertain/budget_wait 后直接复用；`human_ai_plans.tick` 同样按 owner 跳过 | 一人一份阻塞；提高数量上限不能解决 |
| 人工 AI 对战 | `blind_battles` 以 case_id 为主键，首次发票后没有逐读者关联；任务 request 仍按 owner 选择 | 未实现公共成品多读者领取；不能简单去掉 get 的 owner 条件 |
| 库存状态 | `status` 可能报告 scheduled，但全部 owner 已占位；failed/uncertain 属于 OCCUPIED | 状态需说明真实停止原因；保留未知操作但不得永久吃掉健康目标 |
| 全站数量 | `workspace_inventory._human` 只选 ready 且没有 blind_battles 的成品；前端标记“已准备、未领取”并说明按准备账号归属 | 旧 prepared 不是累计成功产量，也不是公共可评测组数 |
| 长篇评测 | 已发布 comparison 对不同 participant 独立发 issue，唯一约束为 participant/comparison_id/turn，投票检查归属与幂等 | 先独立验证现状，不重复改造 writing/stream |
| 窗口与模型 | 现有时段 helper 支持 UTC+8；旧计划默认 schedule=None，模型按绑定/默认解析，没有本轮部署限制证明 | 明确配置后验证两阶段及发送边界；不把 helper 通过当整条调度通过 |

## 固定候选的放行标准

| 编号 | 必须验证的行为 | 证据与反例 |
|---|---|---|
| P01 | A 上传，B 可列举、预览、选章和取片段；Web、个人 key、后台、下载及历史来源均可读 | 真实本机 HTTP；上传者只在授权后台可见，普通响应不可含账号ID、邮箱、key、凭据、原始 metadata；共享读不能获得修改或后台权限 |
| P02 | 同一人工 AI 公共成品可被 A、B 独立领取并评测；领取不再次调用模型 | 同源 group/case/output 只存一份；逐读者 issue/曝光/顺序稳定；A 的领取或投票不会让 B 丢失资格；跨账号票据拒绝 |
| P03 | 同人重复请求和相同投票幂等，冲突投票拒绝；新 request_key 不绕过已读/揭晓/跳过限制 | 统计每个账号对每组的票数，不只看 HTTP 200；并发请求、刷新和旧 key 重放不新增成品或重复票 |
| P04 | 未登录、邀请口令、CSRF、禁用账号及 key 撤销遵循原登录策略 | 公共内容不等于匿名访问；个人 API key、管理员 key、账户会话边界保持；公共响应不附私人配置或后台审计 |
| P05 | 旧 7 ready、claimed、failed、uncertain 迁移可重复、重启可恢复、不丢成品/账本/原票 | 固定旧 schema 数据在新代码上初始化两次；逐字段核对 task/case/output/call IDs、正文、原 owner 审计、费用身份。claimed 只可从原公共选材协议安全纳入，不能绕过来源撤销/留出/损坏记录 |
| P06 | failed/uncertain 不计健康库存目标，健康新任务可被调度；旧未知任务不会借新 task/owner/model 重发 | unknown 的原请求、结果状态、计费预留保持；迁移、tick、换配置、重启、取消均不自动确认。新健康工作使用独立来源/操作身份，未知预算预留继续有效 |
| P07 | 全站健康公共库存按唯一条目/组计数，领取次数与评测次数单列 | A/B 各领取一次仍是一个组；跨计划重复关联、旧 default 链接、超过50条分页、claimed、多版本/多章不重复累加。损坏或缺 schema 为待核验，不能伪零 |
| P08 | 多计划并发不会重复预留或超额生成 | `target_inventory` 全站健康目标；`max_pending` 生成容量；两个 tick/worker 同时竞争最后槽位，原子预留一次。空 owners 不阻断；旧 owners 仅兼容/审计，不能继续限制成品数 |
| P09 | 连续失败不会永久占满健康目标，也不能形成无限补库风暴 | 固定时间多轮 tick，检查退避、间隔、任务并发、每计划与全站预算；失败耗费计入原账本；预算耗尽零新增发送；重启不清除退避/额度 |
| P10 | 北京时间每日 17:00–21:00 允许发送，17:00 含、21:00 不含 | UTC+8：08:59:59Z拒绝、09:00Z允许、12:59:59Z允许、13:00Z拒绝；排队后跨21点的提炼/正文/续写发送前再验，已完成结果仍保存；不按本机日本时区判定 |
| P11 | 本轮新任务仅使用经确认的 GPT6astra 绑定 | 提炼、正文及新增分片逐次核对真实传输模拟接收的模型ID；不能退回全局旧 Gemini/默认模型。旧任务冻结模型与未知身份不能被静默改写；不调用真实模型或改生产配置 |
| P12 | 已发布长篇对照对多个账号可评测，每人票据/章节进度隔离 | A 评完第一章后 B 仍从第一章开始；同票幂等/改票409/他人票403；public 数据只含必要正文；未完成或未送评不能冒充健康可评测组 |
| P13 | 页面与 API 口径一致，旧配置兼容、新字段真实保存 | 取消目标账号必选，清楚区分目标库存与并发；显示失败、未知、等待窗口、预算、退避等真实原因；工作台与库存页一致；刷新/跨页/冲突409保留编辑 |
| P14 | 模型不可用时仍能领取已有合格公共成品 | 禁用/删除当前profile、无默认模型、目录不可用时，已保存成品不依赖llm.enabled；读取0新增模型调用，来源有效性与登录检查仍必须执行 |
| P15 | 旧其他模型快照保持不变且model_wait，管理员保存有效绑定后只影响新生成 | 原case/target/未知调用身份不可改成gpt-6-astra以绕过账本；旧ready可读。旧target缺省时从max_pending迁移的目标只计算一次，反复初始化不漂移、不重复计库存 |
| P16 | 记账后发生窗口/预算暂停保留可恢复状态，最终已发结果可完成保存 | `Paused` 原样传播到budget_wait；未发送预留释放，slots不泄漏、恢复不重复记账；最后已发正文窗口外成功可保存ready，不用新请求激活旧结果 |
| P17 | 全站available/pending_validation与无书源原因独立于个人资格，状态查询只读 | A/B查询全站数一致、个人待评按个人历史变化；送评/领取次数不代替唯一组数。暂缺可用性/来源核验为unknown或待核验，不填0；无有效书源时明确stop reason。读取不调用模型、发票、做昂贵写入或触发补库 |

留出隔离、来源有效性、盲评前不泄露答案、账号权限、预算与不确定结果保护是既有约束。内容共享不授权取消这些保护。只完成已发布长篇公共链路的检查，不打断正在修 stream 的写作负责人。

## 独立测试安排

工具 [`tools/review_public_stock.py`](../tools/review_public_stock.py) 显式运行，不进入原 `unittest discover`；基线需求失败会返回非零状态，不使用 expectedFailure 或跳过把红灯变绿。

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONUNBUFFERED='1'
python -B tools/review_public_stock.py --output outputs/public-stock-baseline/result.json
```

第一轮包含原样书库共享/权限/脱敏 5 项，人工 AI 共享与登录策略 2 项，长篇双读者真实 HTTP 1 项，旧 7 ready + 3 failed + 1 uncertain 的重复初始化和阻塞复现 2 项，UTC+8 窗口 helper 边界 1 项。fixture 为临时数据库、FakeDrive、合成 llm.chat，禁止外部 socket 和真实模型 transport。原样书库测试借用既有夹具与断言；新增检查不修改业务状态机。

这轮仅覆盖基线行为，不证明新迁移已经通过；站点预算和真正发送边界须在固定候选上用真实 governance/slot 加本地模拟传输核验，不能用替换 llm.chat 的结果代替。

首轮基线于 2026-10-11 完成：**11 项，56.562 秒，9 通过、2 失败，0 错误/跳过**。原始 [JSON](evidence/public-stock/baseline-8ef9a51.json) 与 [日志](evidence/public-stock/baseline-8ef9a51.txt) 保留失败，不改断言。

| 检查 | 首轮结果 |
|---|---|
| 原样上传共享、所有来源与后台审计、登录/邀请/CSRF、读不授写、跨账号分页脱敏 | 5/5 |
| 人工 AI 登录与 CSRF/后台访问策略 | 1/1 |
| A 成品供 B 复用 | 失败：A 领取200后，B 返回202、新 owner 队列任务；本次读取0模型调用，但未复用成品。后续双人投票断言因此前置失败未执行，不算已覆盖 |
| 已发布长篇两账号独立历史 | 1/1：同组、不同 issue，A 投票后B仍为第一章；他人票403、原票重放不加行、改票409；两人共4条双臂评分 |
| 旧7 ready + 3 failed + 1 uncertain重复初始化 | 1/1：两次db.init后task/case/output/call/site账本行不变，7份已完成正文保留，0模型调用；此为同版本幂等基线，尚非新schema迁移 |
| 同一旧池继续补健康库存 | 失败：容量12、11个已占账号，tick=False，任务仍11个；旧正文和调用行不变。测试直接执行tick，未起自动daemon，状态显示worker_stopped，因此不把该次结果写成scheduled |
| 北京17–21 helper四边界 | 1/1；发送前跨窗口、提炼/正文、排队边界待固定候选 |

这两个红灯是本轮公共化目标与现有实现的差距，不表示已发布2.6.14违反它原先的私人库存契约。新方案改了配置/API后，可以按已确定契约调整独立夹具的准备入口，但必须保留旧基线工具/日志，并保持共享、迁移、预算与未知保护的行为断言。

## 实际模型 HTTP 与发送边界基线

[`tools/review_public_stock_sends.py`](../tools/review_public_stock_sends.py) 保持真实 `llm.chat`、`models.slot`、全站 governance 和任务请求检查，向临时本机模型 HTTP 发送合成请求。只替换凭据读取为合成字符串及 `schedules.datetime` 时钟；模型 ID 为 `gpt-6-astra`，绑定在临时库创建，不是线上 profile。用实际等待队列确认争用槽位，再切时钟至21:00，不能用跳过guard的假槽位通过。

首轮8项在 `9f3c2e6`（应用仍为8ef9a51）上执行，**5过3失败，21.338秒，零错误/跳过**，见 [JSON](evidence/public-stock/sends-initial.json)、[日志](evidence/public-stock/sends-initial.txt)。原8项脚本 SHA256 为 `339e00aae82fcac4a18c9aaf2ccde624de6a2218b426a19c80dff9413a060f8b`。

| 方法（`SendBoundary`） | 首轮结果 |
|---|---|
| `test_human_normal_two_steps_use_only_confirmed_model_binding` | 通过，提炼+正文两个真实HTTP均gpt-6-astra、站点账本两条succeeded |
| `test_human_actual_slot_wait_crossing_21_sends_nothing` | 失败：真实排队后跨21，发送0、无槽位泄漏，但task=failed，应budget_wait |
| `test_human_pause_after_durable_reservation_preserves_budget_wait` | 失败：真实全站预留后跨21，发送0、site=not_sent、收费调用计数0，无槽位泄漏；task=failed，应budget_wait |
| `test_human_extraction_finishes_outside_window_then_resumes_without_replay` | 通过，窗口外保存提炼，下一次窗口只发正文，原提炼不重放 |
| `test_human_final_sent_generation_can_save_ready_after_21` | 失败：最后正文已发并成功，output=1、两条site succeeded，但task=budget_wait，应保存为ready |
| `test_long_model_topic_slot_crossing_21_prevents_send` | 通过，长篇自动选题真实排队跨21，发送0 |
| `test_long_confirmed_topic_saved_and_chapter_waits_for_window` | 通过，选题窗口外保存，下次窗口只发章节 |
| `test_disabled_long_plan_and_out_of_window_tick_never_send` | 通过，禁用保持禁用，窗口外tick发送0 |

```powershell
python -B tools/review_public_stock_sends.py --output outputs/public-stock-sends/result.json
```

已向总控交接三项失败。后端已说明初稿修复方向为 `blind_protocol.call` 记账后原样传播 `Paused`、最后正文保存时区分发送与已确认结果检查；尚未拿到固定SHA，不能据作者专项通过关闭独立红灯。

原8项源码固定于 `13f44a49daff3417a14f39766c17a93959bae5cb`。后续只向同脚本添加5项和 `--filter` 选择参数，原8项方法保持不变。新增部分在相同应用代码上 **5/5、12.838秒**，见 [JSON](evidence/public-stock/sends-expanded.json) 与 [日志](evidence/public-stock/sends-expanded.txt)，脚本 SHA256 `3e82d1726241ab4897b07f1bb63125366081682272b8e36a51eaf9152e97259a`。共13个不同测试分批覆盖10通过、3红；没有声称单轮13项全过。

新增方法分别验证：摘要实际slot等待跨21零发送；摘要成功在窗口外保存、后续章节不重做摘要；自动双臂对照第一臂跨21完成后保留、下一窗口只生成第二臂；演进提议实际slot跨21零发送；已发演进提议可保存，窗口外后续评测不发送。均使用真实本机模型HTTP、同一合成gpt-6-astra绑定与实际账本/队列。这里只验证演进提议与阻止下一阶段，并未覆盖完整演进评价/真人阶段所有分支。

```powershell
python -B tools/review_public_stock_sends.py --filter memory --filter comparison --filter evolution --output outputs/public-stock-sends/expanded.json
```

待后端提交契约后增加新旧数据库跨版本迁移、claimed 安全公共化、最后一个槽位并发、持续失败退避/预算、模型冻结及发送时段组合；前端固定 SHA 到位后运行原页面回归及两账号真实浏览器链路。每轮记录应用 SHA/tree、测试 blob/工具 hash、全部失败与最终通过，不改旧夹具来求绿。

追加真实全站预算并发方法 `SendBoundary.test_two_human_workers_share_last_site_call_and_resume_as_budget_wait`，同一旧应用上 **1项失败，4.153秒，零错误/跳过**，见 [JSON](evidence/public-stock/sends-budget.json) 与 [日志](evidence/public-stock/sends-budget.txt)。两个 worker 竞争最后1次额度：真实发送1次、计费1次、仅一条 succeeded、无槽位泄漏；显式重试后仍无新增发送，账本逐行不变。唯一失败为两任务均 `failed`，要求 `budget_wait`，属于全站预算暂停分类缺口。当前14个不同发送方法分批覆盖10过4红，未进行单轮14项全量；原8项及后续5项方法不变，当前脚本 SHA256 `a4afd2ed6118a572cc29b6d6e49d0a6346497bd1c23db1de24e14e5d9f9e412a`。

```powershell
python -B tools/review_public_stock_sends.py --filter two_human_workers --output outputs/public-stock-sends/budget.json
```

## 不可变旧库存快照

新版公共调度的来源去重会拒绝旧工具按11个 owner 从同一个来源造数。该差异是准备数据的契约变化，不能据此认定迁移失败，也不能删除同源旧成品以使测试通过。旧工具和原始红灯保留；跨版本迁移使用独立的 [`capture_legacy_public_stock.py`](../tools/capture_legacy_public_stock.py)，先强制核对业务目录完全等于旧 `8ef9a51`，再用真实旧 scheduler 生成数据库，复制为不可覆盖的 SQLite 快照。

捕获已完成，见 [manifest](evidence/public-stock/legacy-capture-manifest.json) 与 [日志](evidence/public-stock/legacy-capture.txt)。两份数据库仅含合成身份、模拟正文，在忽略目录 `outputs/public-stock-legacy-8ef9a51` 保留，不提交数据库：

| 文件 | 旧状态 | 正文 | SHA256 |
|---|---|---|---|
| old-seven-ready.db | 7 ready、3 failed、1 uncertain | 7份 | `c249895e252a8a27b6385764385a73bfce50b8cb81dbb30276b2de558b3f43f0` |
| old-one-claimed.db | 6 ready、1 claimed、3 failed、1 uncertain | 7份 | `1d11e18f0c898efc413cea0a9c775f4b846e3c6b1cb18ecd35e6f38d46447e58` |

claimed 变体通过真实 HTTP 领取已有正文产生，领取不新增模型调用。迁移将在固定新业务上仅操作快照的临时副本，核对任务/成品/调用身份、正文、owner 审计、旧票据和两次初始化幂等。旧快照的模型别名为 `GPT6astra`，与当前确认 ID `gpt-6-astra` 不同；旧模型快照必须保留，新生成需管理员显式保存另建的合成有效绑定，并使用不同的合格新来源。迁移完整性、新来源补库与同源去重分别检查。

此时只完成旧数据捕获，**尚未在新候选执行迁移**。旧 fixture 替换了 `llm.chat`，因此包含真实 `blind_calls` 未知行，但 `site_model_calls` 为空；不得据此声称非空全站未知账本的迁移已经覆盖。该部分需另加真实 transport 旧快照或注明来源的持久种子。捕获工具 SHA256 为 `62b4f43ab8fded590ea51019c929dd0f91d6155970cabdcfbc1db27a414b541d`。

## 固定公共组合独立结果（10月11日执行，10月16日恢复核对并归档）

组合 `866b9f80c8b38037afc87fb6d7978d57a7020711` 合入后端 `66ec40e` 和前端 `8c68ee4`，只解决协调板追加行冲突并保留双方记录。组合树为 `c6b6149dd2be0bbac3c9a528338b7b96ac187069`，业务树 `0b3f511d16440a28242cac649ce7b9c00493a176`，static树 `1234c0ca848dbb7eb5a2268c7e5e3be996b47c9a`。原归档所有文件与固定SHA的新git archive逐字节匹配；`.bat`按仓库属性输出CRLF，因此不与其LF Git blob混比。见[固定应用封套](evidence/public-stock/fixed-application-envelope.json)。

独立工具 [`review_public_stock_candidate.py`](../tools/review_public_stock_candidate.py) SHA256 `f7792e7a931ce1cdb45ff3872300ddf9444ee86b3e406ae2f0ce815a186af642`：**22/22，73.790秒，0失败/错误/跳过**，见[JSON](evidence/public-stock/combination-866b9f8-independent.json)、[日志](evidence/public-stock/combination-866b9f8-independent.txt)。业务文件运行前后hash相同。原发送工具在归档内从 `388b28e` 原样复制，哈希不变；新工具继承13项原方法，仅预算方法做经总控认可的契约适配：两名worker各有合格不同来源，并通过明确管理员操作重试，仍严格检查发送1、全站记账1、两个budget_wait、无槽位泄漏、重试不重放且两本账逐行不变。

额外8项覆盖：真实HTTP主管理员维护/非主管理员及原owner拒绝/客户端伪造admin字段拒绝/CSRF；多计划最后目标槽位只预留1次，同一source不新发模型；无源stop_reason、60秒指数退避至1小时、实际20次当日上限及重启保持；模型禁用/默认解析失败时已有成品仍可领；全站1与个人0分离，待核验不填0，状态读取无模型/下载/来源扫描/补库写入，损坏schema为unavailable；真实旧claimed复用和旧owner无维护权；旧model_wait与新管理员HTTP绑定、不同source补库，原身份/正文/账本不变；真实旧site unknown在迁移、两账号新key、重复process、未确认重试和取消后仍不清账、不重发。

**必须保留的失败及适配记录：**

- 原样388b28工具在66ec40e上14项为13通过、1错误（36.070秒）：普通owner重试403。其observations实际为budget_wait/failed，不能称两任务等待已通过；状态断言位于重试之后尚未执行。[原JSON](evidence/public-stock/sends-fixed-66ec40e-original.json)、[原日志](evidence/public-stock/sends-fixed-66ec40e-original.txt)。这些原工具的candidate字段是外层验收仓库388b28e，实际业务66ec40e由封套和归档hash明确，不改原证据。
- 仅改管理员重试的首适配14项为13过1失败（42.045秒）：第二worker因唯一来源被全局预留而failed，属于新source去重契约。随后给两个worker分别提供独立合格来源才通过，另加单源去重负例保留保护。[首适配JSON](evidence/public-stock/sends-fixed-66ec40e-adapted.json)、[日志](evidence/public-stock/sends-fixed-66ec40e-adapted.txt)、[双源定向通过](evidence/public-stock/budget-fixed-66ec40e-final.json)。
- 合约首轮5项4过1失败：新source合成原文30次重复过长，旧fixture正文不足实际70%字数，业务正确拒绝。仅将新source缩为20次重复使原文/正文长度匹配，保留全部断言；定向通过后在最终22项单轮通过。[首轮](evidence/public-stock/contract-fixed-66ec40e-initial.json)、[复验](evidence/public-stock/refill-fixed-66ec40e-final.json)。

[`review_public_stock_migration.py`](../tools/review_public_stock_migration.py) SHA256 `ccbc94c80b158a7fe56d331232eed6718f504def2bab847ffe1cd4009070b7a0`：源文件以只读immutable打开、校验hash、只迁移临时副本，前后固定应用hash。两份7正文旧库迁移均过，所有原非meta表原列逐值保留；仅允许plan添加目标字段，旧spec值/时间/模型保留。第二次init新增公共字段/迁移meta也完全相同（只排除通用data_version计数）。旧缺省目标通过契约 `plans.settings`有效读取12，保存时才持久化，第二次启动不漂移。[迁移结果](evidence/public-stock/migration-fixed-66ec40e.json)。

另用 [`capture_legacy_site_unknown.py`](../tools/capture_legacy_site_unknown.py) SHA256 `62918c69c61c00d692f7347027cba22c082560ba637e3a82b2b71a3d7c0ce3d8` 在固定旧8ef9a51生成**独立合成历史样本**：真实scheduler、llm.chat、治理、slot和本机HTTP返回缺失finish元数据，1次发送形成1条blind unknown、1条site unknown、0正文。不是手写SQL账本，也不是7ready快照中的原记录。`old-site-unknown.db` SHA256 `60a4bb1a210d5afb0db950d077eefa04511b40e918126618e91378b8045de606`；[捕获manifest](evidence/public-stock/site-unknown-capture-manifest.json)、[日志](evidence/public-stock/capture-site-unknown.txt)、[迁移1/1](evidence/public-stock/migration-site-unknown-66ec40e.json)。全部三份DB只在忽略outputs目录，不入Git/发布。

公共组合全量Node **180/180**（[日志](evidence/public-stock/combination-866b9f8-node.txt)）。原前端真实HTTP工具独立执行，控制器创建/更新/revision、目标与并发分离、不提交owners、合法synthetic模型/22–06跨日窗口、两读者同文本幂等投票和全站不扣减均通过。真实CUA浏览器已登录合成账号，保存停用计划目标24/并发2，刷新保留编辑、重载后持久化；工作台全站1/个人0；库存/工作台/jobs三页320、390、768、1440px均无横向溢出，console warning/error为空。该浏览器观察记录不冒充原始JSON自动断言；无线上配置变更。浏览器已关闭，10月16日核对14507端口已无监听。

该阶段公共组合专项完成后，再纳入writing固定修复进行最终全量，结果见下一节。旧6a00e2f上一版本全绿与本轮结果无关。仍无真实模型质量、生产吞吐、真实Drive或线上故障恢复结论。

## 含writing的最终固定候选（10月17日）

最终候选分支 `codex/release-public-stock-candidate` 已推送固定 `487dbfc2a1cd447b3ffee7c0bfb17b821395a661`，树 `122f4a700357356529ec9ea3ded044558639a590`，业务树 `a0b4e1be4fb0c95c3620f3276fa8325684cd0c9f`，页面树保持 `1234c0ca848dbb7eb5a2268c7e5e3be996b47c9a`。包含公共后端66ec40e、后端纯证据83cd2bf、前端8c68ee4、独立工具/证据81a9a66、writing238201e及其父18d8f05。只处理协调板追加行冲突；未含下一阶段片段去重、分类配额或预检优化。

| 独立验证 | 结果及证据 |
|---|---|
| 原样固定工具的公共/预算/窗口/权限/迁移恢复 | 22/22，55.513秒，0失败/错误/跳过；[JSON](evidence/public-stock/final-487dbfc/final-487dbfc-independent.json)、[日志](evidence/public-stock/final-487dbfc/final-487dbfc-independent.txt) |
| 原书库共享/脱敏权限 | 5/5，19.221秒；[日志](evidence/public-stock/final-487dbfc/final-487dbfc-library.txt) |
| 原长篇同组双读者票据/章节/幂等 | 1/1，3.081秒；[日志](evidence/public-stock/final-487dbfc/final-487dbfc-long.txt) |
| 阶段问题旧版独立复现 | 固定旧8ef9a51按execution→progress原顺序，11项10过1失败，26.982秒，仍为storage!=topic；[原日志](evidence/public-stock/final-487dbfc/baseline-8ef9a51-writing-phase.txt) |
| 最终阶段及流式恢复 | 相同模块顺序再加stream recovery，17/17，57.179秒；旧progress7个方法AST未改，新增3项生命周期检查；[日志](evidence/public-stock/final-487dbfc/final-487dbfc-writing.txt) |
| 演进发布门禁 | 11模块48/48，模块测试时间合计100.103秒；成本、校准、权限、回滚、秘密/元数据检查均通过；[日志](evidence/public-stock/final-487dbfc/final-487dbfc-gate.txt) |
| 运行后代码身份 | 825个归档文件逐字节等于固定候选git archive；[manifest](evidence/public-stock/final-487dbfc/manifest.json)记录各证据hash及原工具外层HEAD说明 |

writing专项使用真实本机SSE和HTTP、模拟Drive：五种协议流内错误均保留unknown、不自动重发；双臂已确认2+1章保留，未经确认/非主管理员/缺CSRF均不改账，确认本身不发请求；窗口外与停用不发送，恢复只补缺失13章。旧版误标rejected/failed的流错误也需明确确认，保留既有预算记录。阶段旧缺陷已实际修复，不能用“基线也失败”豁免；以上独立结果关闭该项。

[固定候选CI 38920279764](https://github.com/sun20101227/novel-blind-eval/actions/runs/38920279764)已完成：**Python936项，930通过、6失败，469.765秒，零错误/跳过；Node180/180，1.790秒；打包及无凭据启动成功。整体结论为不放行。** [Python原日志](evidence/public-stock/final-487dbfc/ci-python.txt)、[六项堆栈](evidence/public-stock/final-487dbfc/ci-failure-stacks.txt)、[Node日志](evidence/public-stock/final-487dbfc/ci-node.txt)、[包验证](evidence/public-stock/final-487dbfc/ci-verify.txt)分别保留，不能由本地专项通过替代全量结果。

原artifact ZIP为13,168,297字节，SHA256 `b7886f165622271c628ed195ae5fe48131f28589b9b1878fbc51fd84bead5987`，与GitHub digest匹配且CRC通过。服务器包SHA256 `bc9957e7282833d36a1937b443387926417e002acd8f59d0336062c20e62c7d3`，解包825个文件逐字节等于487dbfc的git archive，安装manifest对应同SHA，无数据库/私密生成目录。网络缓慢造成的未完成下载保留为下载记录，未触发CI重跑。

[失败归因与最小命令](evidence/public-stock/final-487dbfc/FAILURE_ANALYSIS.md)：remote_guard和shared_download_pool仍使用旧读者取消权限；inventory journey仍按个人owner观察并期待领取即补库；writing continuation仍期待预算不足failed且后续使用普通reader恢复；并发tick测试把同波try-lock调用当成必然两次成功；文档索引缺两个新文档。前四为新旧契约差异，并发为调度时序依赖，索引为集成遗漏，目前没有CI环境故障证据。后端和writing负责人分别修复，必须交固定SHA复验。

独立补充真实锁争用检查1/1、1.405秒：7个竞争者跳过，首轮1条，后续tick必须补齐2条；再次到期8次并发不能超目标且原任务逐行不变，模型0。原并发方法仅单跑一次通过（2.430秒），不覆盖或抵消CI失败。索引独立修复提交5dd9692只加两行；固定候选临时文档副本覆盖该索引，原测试2/2、0.005秒。没有修改业务或原断言，没有生产部署或线上未知计费确认操作。

## 修复后固定候选1442a57（10月17日）

总控交付的后端测试修复ca2b8cc、索引修复5dd9692、writing预算/管理员恢复测试4c4a517已逐项审查并单独cherry-pick，冻结为 **`1442a57f695fdc64818ab74a6879339aeefd724b`**，树 `f1c2cdf42b8b404ed5f7b273873be911776e5798`。同步main仅纳入协调板记录，没有纳入下一阶段业务。相对487dbfc，业务树仍为 `a0b4e1be4fb0c95c3620f3276fa8325684cd0c9f`，页面树仍为 `1234c0ca848dbb7eb5a2268c7e5e3be996b47c9a`，版本和发布说明目录无差异。

修复保留并加强读者403/合法管理员维护、远端metadata等待时取消不持DB锁、两读者同组独立投票与个人去重、领取后不重复补库、提高全站目标后真实worker补缺、暂停保留成品、预算暂停后保留片段与两本账且只续写一次等保护。并发测试必须在后续调度中精确补齐2条，两计划再次到期也不能超额。5个测试文件中仅预期6个方法（含wait_ready）变动，其他49个方法AST完全相同，方法集合没有减少；后端源码及原日志hash与负责人manifest一致。[源码范围核验](evidence/public-stock/final-1442a57/final-1442a57-test-scope.json)。

| 独立复验 | 固定1442a57结果 |
|---|---|
| 原固定公共/迁移/窗口/预算工具 | 22/22，49.616秒，零失败/错误/跳过；[JSON](evidence/public-stock/final-1442a57/final-1442a57-independent.json)、[日志](evidence/public-stock/final-1442a57/final-1442a57-independent.txt) |
| 四后端模块、全部续写transport与索引 | 36/36，82.950秒，零跳过；[日志](evidence/public-stock/final-1442a57/final-1442a57-contract-regression.txt) |
| 独立确定性真实锁争用/后续补齐/目标不超额 | 1/1，1.482秒；[JSON](evidence/public-stock/final-1442a57/final-1442a57-tick-liveness.json) |
| 演进完整门禁 | 11模块48/48，测试时间合计99.060秒，校准/成本/回滚/权限/秘密等门禁全过；[日志](evidence/public-stock/final-1442a57/final-1442a57-gate.txt) |
| 运行后源码身份 | 830个归档文件逐字节等于固定候选git archive，业务源码hash前后一致；[manifest](evidence/public-stock/final-1442a57/manifest.json) |

[CI38924246130](https://github.com/sun20101227/novel-blind-eval/actions/runs/38924246130)最终**成功**：Linux Python **936/936、504.701秒、零失败/错误/跳过**；Node **180/180、2328.600234毫秒、零失败/跳过**；精确构建和无凭据启动/权限/无本地业务库检查全部通过。[Python日志](evidence/public-stock/final-1442a57/ci-python.txt)、[Node日志](evidence/public-stock/final-1442a57/ci-node.txt)、[环境](evidence/public-stock/final-1442a57/ci-environment.txt)、[启动核验](evidence/public-stock/final-1442a57/ci-verify.txt)。

原artifact ID12056262542，13,174,630字节，SHA256 `994fb08f48f6a8ad96757e716532805c513114bcd1901322a6d1859fd6614b4b`，与GitHub digest相同且ZIP CRC通过。服务器包13,127,038字节，SHA256 **`d3bfefcbaa30f6c8a67d05b12d0a9c36906d48939cb8abb88ffcd643110c6872`**；830个文件逐字节等于1442a57的git archive，install manifest文件清单和提交SHA匹配，无数据库或私密生成目录。[包校验文件](evidence/public-stock/final-1442a57/ci-package-sha256.txt)、[完整manifest](evidence/public-stock/final-1442a57/manifest.json)。原ZIP和安装包仅留忽略outputs目录。

**结论：1442a57在本轮定义的范围内验收通过，交总控合并发版。** 本对话保持候选不变，最后证据单独提交验收分支，不改版本或发标签/Release，不部署生产。原487dbfc的6项完整失败证据固定在42ccb63，修复归因、原断言和新证据均留档；没有用单跑绿色覆盖全量失败。模型/Drive使用合成数据，既有真实本机HTTP/浏览器证据不代表真实模型质量、生产吞吐或线上Drive故障恢复已验证。

## 交付依赖与当前状态

- 后端固定66ec40e及契约、修复ca2b8cc、前端8c68ee4和writing修复4c4a517已在最终1442a57独立/全量验证；下一阶段片段去重、分类配额和预检优化未纳入。
- 前端固定8c68ee4的页面/真实HTTP及浏览器检查已完成；当前全量Node180/180。
- 总控已确认模型 ID 为 `gpt-6-astra`；线上非敏感标识 profile_id `ea211129b8b54d43a7874c5ec99549cd`、group_id `1aa58e65b4b34afd8112267b2e55e04c`。人工 AI generation/extraction、长篇 profile/memory、生成/分析/改进路由均同一绑定。独立测试使用另建合成绑定，不读取凭据、不调用线上。
- 北京 UTC+8 每日 17:00（含）至21:00（不含）覆盖所有自动计划新增发送：选题、人工文本提炼、正文、摘要/压缩、对照分支、自动重试/恢复及演进。拿到槽位后再检查；窗口外不得新发，已经发出的请求允许收完保存，后续步骤等窗口。原禁用计划保持禁用；旧冻结未知任务不擅自换模型或恢复。首轮helper与后续实际发送边界模拟分开留档。
- 固定1442a57最终验收完成，Linux全量/精确包/启动与独立专项均通过；总控负责正式版本元数据与发布。487dbfc及旧全部红灯、适配说明和原始日志继续保留。
