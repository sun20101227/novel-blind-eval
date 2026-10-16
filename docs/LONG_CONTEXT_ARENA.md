# 长篇生成与逐章盲评（研究版）

管理员在 `/long-context` 创建同源比较组；普通登录读者通过 `/long-arena` 对管理员显式送评的故事逐章评分。研究评分独立保存，不混入普通擂台排名。后台接口、模型配置、来源审计与内部提示仅管理员可访问。

## 七种策略与预算

`POST /api/admin/long-context/comparisons` 固定同一来源、模型快照、任务、章节数、实验 seed 和输出预算，比较 `full`、`tail`、`rolling_summary`、`hierarchical`、`character_memory`、`event_memory`、`retrieval`。也可通过 `/runs` 创建单个实验。

源文本最多 20,000 字，最多 8 章，保存的单章正文最多 5,000 字。压缩策略上下文容量最多 8,000 字；`full` 可配置到 60,000 字，超容量直接拒绝，不截断冒充完整上下文。每次调用前持久预留调用次数和保守 token 预算，达到上限即停止。

滚动摘要、分层摘要采用摘录规则；人物和事件记忆保留段落证据；检索使用关键词匹配。这些方法与连续性提示是可审计的研究信号，不证明质量提高。实验 seed 用于记录条件，`model_seed_applied=False`，不控制供应商采样。

## 后台执行与恢复

`POST /api/admin/long-context/runs/<id>/resume` 启动共享有界后台池。逐次保存调用预留、已返回输出和章节检查点；恢复时复用已确认结果。`/pause` 在章节间暂停。重启后由管理员恢复，尚未实现长篇自动重启扫描。

发送中或结果未知的调用不会自动重放；管理员核对后，可在恢复请求中显式提交 `acknowledge_uncertain=true`，接受可能重复计费。原有预算记录仍保留，不因恢复归零。

## 读者盲评与用途隔离

管理员通过 `POST /api/admin/long-context/comparisons/<comparison_id>/publish` 送评。每位读者跨章保持同一匿名 A/B 顺序，并看到必要前文；`/api/long-context/next` 分配题目，`/vote` 保存双侧因果、人物动机、伏笔与时间线四维评分。同票重放幂等，改票和使用他人题目被拒绝。

实验创建时冻结 `split=training/evaluation`；同一来源摘要不能跨用途，旧记录缺 split 按 evaluation 处理。读者评分不能修改用途。当前长篇同源识别以原文 SHA256 为基础，未覆盖同书不同截段或近重复文本。训练反馈消费和候选复测边界见 [连续演进说明](CONTINUOUS_EVOLUTION.md) 与 [集成验收](INTEGRATION_ACCEPTANCE.md)。

## 指标与验证范围

逐章记录策略版本、模型快照、完整与保留上下文字数、压缩比、供应商 token 用量和延迟。仅在配置价格且供应商返回用量时计算估算费用；缺失用量不视为零消耗。管理仪表盘独立展示人工评分。

回归采用真实本机 HTTP 与合成模型/Drive；覆盖七策略多章执行、预算、暂停恢复、未知请求、权限、用途冻结和读者章节连续。浏览器已验证首章投票、第二章衔接及 390px 布局。真实付费模型质量、生产吞吐和多进程故障恢复未验证。

## 流式错误后的双臂恢复（2026-10-11）

基于 `origin/main` 的 `8ef9a51` 排查 2.6.14 现场，只读取授权的 `diagnose-run-10.json`、`diagnose-run-11.json`、`diagnose-run-12.json` 和 `inspect-long-context-tasks.json` 脱敏副本。准备 run10 为 0/8；实际 full 臂 run11 保存 2 章、rolling_summary 臂 run12 保存 1 章，失败发生在后者第 2 章。计划的 `completed_turns=1` 是两臂已完成章数的最小值，不是丢失另一臂的第 2 章。`rolling_summary` 此处为本地摘录策略，不会调用记忆模型。

`error=stream` 对应 transport 收到上游 SSE `error`/`response.failed` 事件后抛出的应用错误；脱敏副本不含上游事件内容，无法确定服务商的具体故障或实际账单，不能据此认定不支持流式、超时、并发不足或 Drive 写入故障。此前同模型已完成多次流式请求。调度器将计划/复评转为 `needs_review` 后停止发送，属于人工核对门禁。

修复范围：

- native 与 legacy 收到流内错误时保守标记 `uncertain`，保留预留预算，禁止自动重试、续写或发布未确认的部分正文；不透出上游错误正文。
- 旧版具名计划保留 `error=stream`、关联调用被误记为 `rejected` 时，状态查询与恢复入口同样要求明确确认。仅从现有记录判断，不迁移 schema、不改历史账单；确认后保留旧的全站 `failed` 记录及其预算。
- 双臂恢复在外层同一事务提交。此前内层逐臂提交导致后臂拒绝恢复时，前臂的重试计数已经持久化；现在整组失败回滚，不留下部分确认。
- 修正文案为“模型服务返回流式错误”，提示完整结果及计费待核对；未知状态仍优先显示未知结果提示。没有换模型、关闭流式、加并发或更改冻结参数。

恢复入口仍是具名任务的 `POST /api/admin/long-context/tasks/<id>/retry`。主管理员或既有授权管理员 API 密钥须核对服务商记录后明确提交 `{"acknowledge_uncertain":true}`；确认本身不发送请求。任务在已启用且北京时间 17:00–21:00 内，受原有每轮/每日/共享预算控制，从缺失章节继续。既有已确认章节与模型快照复用，未知请求若经确认重发仍可能再次计费。本次没有执行线上恢复，也不保证上游下一次请求一定成功。

新增 `test_long_review_stream_recovery` 使用真实 loopback SSE、真实管理员 HTTP 与调度器、临时库和模拟 Drive：五种协议流错误无重发；八章双臂模拟 0/8、2/8、1/8 的同型故障，Drive 重开后状态不变，未经确认/普通管理员/读者/缺 CSRF 的操作均不改变记录；确认保留两本账预算，时段外和停用零发送，恢复只追加余下 13 章，原 3 章逐条不变。旧版误分类记录也不能经任务或复评入口绕过确认。首轮新增专项发现双臂部分提交的两项失败，修复事务边界后 **3/3，23.356 秒**。页面测试 **171/171**；不是线上或付费模型验收，相关后端回归另登记。

相关回归 `test_protocols test_writing_continuation_transport test_long_context_execution test_long_context_tasks test_long_context_progress test_long_context_supply test_long_context_memory test_server_safety` 加原样独立 `GenerationAccounting`、`RetryAuthority`、`WireAndSetup` 两种续写，共 **81 项，80 过、1 失败，195.018 秒**。失败是既有 `test_blank_topic_live_stages_three_chapters_and_admin_only_content` 将阶段观察为 `storage` 而非 `topic`。从 `8ef9a51` 原样 archive 到本机隔离目录，运行 `test_long_context_execution test_long_context_progress` 同样 **11 项、10 过、同一项同一断言失败（29.311 秒）**；直接运行 arena 的测试遗留线程阶段记录，临时数据库重复使用 run_id 后会被进度查询选中。本补丁不扩大到阶段生命周期修复。单项复跑 **1/1（6.908 秒）**，具名任务与进度组合复跑 **18/18（48.115 秒）**，不能表述为原 81 项单轮全绿或全仓通过。

原始日志在本机 `outputs/long-review-stream-recovery/`：`focused.txt` 保留首次事务失败；`focused-fixed.txt`、`regression.txt`、`baseline-progress.txt`、`progress-recheck.txt`、`progress-combined-recheck.txt`、`node.txt` 为对应验证记录。无 schema、路由、公共库存领取函数或版本改动；未读取凭证、未请求线上接口、未调用真实模型，也未发布。

## 阶段显示失败的增量修复（2026-10-11 起，10-16 收尾）

上节 `18d8f05` 的单项失败是业务生命周期缺陷，基线同样失败不构成发布豁免。精确用例为 `test_long_context_progress.ProgressJourney.test_blank_topic_live_stages_three_chapters_and_admin_only_content`，断言后台正在生成选题时 `execution.phase == 'topic'`；该契约正确。

在干净的 `18d8f05` 上运行以下原样命令，**11 项、10 过、1 失败，31.949 秒**，仍为 `storage != topic`：

```text
PYTHONPATH=tests python -B -m unittest -v test_long_context_execution test_long_context_progress
```

原因是 `arena._model_part` 无条件向进程级 `_stages[线程ID]` 登记阶段，但仅具名任务 `unit` 在退出时清理。前一模块直接运行 arena 后，主线程残留某个 run_id 的 `storage`；下一模块的临时库再次使用该 run_id，具名 worker 虽已写入真实 `topic`，查询仍先匹配到旧线程记录。直接调用失败也会遗留 `chapter`。问题在登记与清理范围不一致，不能通过清空测试全局变量、换执行顺序或放宽阶段断言解决。

增量只修改 `long_context_tasks.py` 的阶段跟踪：`unit` 进入时登记任务归属；`mark_phase` 仅更新已登记的当前 worker，直接 arena 调用不产生具名任务阶段；状态查询同时匹配任务 ID 和当前运行 ID；原 `finally` 负责成功或异常时清理。不改数据库、调度顺序、调用/确认/计费、公共库存文件或未知请求恢复。

原进度模块全部 7 个辅助/测试方法通过 AST 对照确认未改；仅追加 3 个回归，验证直接 arena 成功/异常不残留阶段、后台结果保存阻塞时仍准确显示 `storage` 且已确认章数为 0、成功及失败 worker 均释放记录。新增测试初稿曾缺 model_snapshot 且数据库替身未保持连接对象契约，修正夹具后、改业务前仍观察到预期的两条阶段泄漏失败；原失败日志全部保留。业务修复后按原复现顺序运行 **14/14，44.571 秒**（原 11 项加 3 项新增），原 `topic` 断言通过。

本机日志目录 `outputs/long-review-phase-lifecycle/`：`before.txt` 为原用例失败；`new-tests-before.txt` 为夹具初稿错误；`new-tests-before-valid.txt` 为有效夹具捕获业务泄漏；`after.txt` 为 14/14。全部为临时本地库、真实本机管理员 HTTP、合成模型和受控保存阻塞；未操作线上、确认线上未知调用或读取凭证。后续组合回归结果在本节追加，保留上节历史红灯证据。

10 月 16 日保留原未提交改动继续收尾。旧 `regression.txt` 没有最终退出结果，途中记录了 `test_previously_trained_book_cannot_become_fresh_evaluation` 的 ERROR 但无堆栈，不能计为通过，也不能断言其原因。该用例保持原样单独复核 **1/1，1.048 秒**；本次重新按原顺序收齐组合回归，不覆盖旧日志。自动任务页面专项既有 **7/7**，对应 `page.txt`，本次未改页面。

最终组合 **87/87，169.924 秒，exit 0，零跳过**：按上节原 81 项的模块顺序运行，包含本次新增 3 项阶段回归，再追加 `test_long_review_stream_recovery` 的 3 项流式恢复回归；原阶段断言、原供评隔离用例、原样独立续写/记账/权限检查均通过。日志 `regression-20261016.txt`。本分支保留父提交 `18d8f05` 的恢复保护，增量业务仅 `long_context_tasks.py`，无需重新提交或改写父提交。本结果是该功能分支的相关回归，公共库存三分支最终组合和全仓发布门禁仍由总控与独立验收执行。
