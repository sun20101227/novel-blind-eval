# 真实截断响应的有界续写修复

分支：`codex/truncated-writing-continuation`。基线：`028b6bbf85c35149f13a8fcdfab9731341e8ff47`。

## 问题与行为

此前 `write_to_length` 虽检查终止原因，但 native transport 和 legacy 解码在 `length` 时已经抛错，业务拿不到正文；`generate_checkpointed` 又直接调用 `chat`。mock `chat` 的测试未覆盖真实路径。

- `chat` 默认仍拒绝截断；仅正文生成显式使用 `accept_truncated`。传输已确认的片段和终止原因保存在调用账本，`succeeded` 表示收到并保存响应，不表示完整文章可以发布。
- 正文最多追加两次请求，从半句话接续。字数够但仍被截断也必须继续到正常结束；仍截断则明确失败，不发布，不无限重试。无正文、过滤、未知结束原因或断流均不会触发续写。
- Responses 仅在 `incomplete_details.reason=max_output_tokens` 时视为可续写的长度停止；其他 incomplete 不按正常片段处理。
- 普通写作、断点写作的初稿/修订，以及 reviewed 工作流的正文阶段接入续写。提纲、审稿、情境提炼和模型记忆等结构化阶段保持严格拒绝截断。
- 长篇自动选题和章节、公共人工 AI 实际生成路径也接入；不修改 schema、授权路由、时段、模型选择或已有预算。

## 预算、身份与恢复

- 每次续写重新走模型槽位、持久预留、全站/所属任务检查，预留包含累计前文。没有临时绕过暂停、unknown 或预算。
- 首次请求保持原身份，兼容升级前“已付费成功、尚未保存阶段”的断点。续写独立 operation；普通断点使用 `阶段:part:序号` 保存片段及终止元数据，再保存完整阶段。无截断的正常阶段保留原来一阶段一 checkpoint 的布局。
- 长篇沿用 `long_context_calls`，首个选题/章节/记忆 turn 不变；续写 turn 为 `1000000 + (原turn + 1) * 3 + 序号`（序号 1、2）。这些行全部计入已有每轮、每日、共享和演进预算。只有完整章节进入 `long_context_steps`。
- 人工 AI 沿用 `blind_calls`，续写 stage 为 `generate:<目标摘要>:continue:序号`，与提炼/首次生成共同受现有 case 上限、任务每日额度和库存预算约束。默认 worker 的 4 次 case 上限可以容纳提炼、初稿和两次续写，失败请求也占用额度。
- 重启复用已确认片段；续写未知时保留未知状态，不重发首段。仍需原有授权确认入口处理 unknown；本分支不修改其权限。

## 验证与边界

新增 `tests/test_writing_continuation_transport.py` 使用临时本地数据库与真实 127.0.0.1 HTTP：覆盖四种协议 JSON/SSE、legacy、注册模型断点、旧 paid draft 兼容、两次续写上限、调用/token 预算、长篇暂停/恢复/unknown，以及人工 AI worker 每日额度阻断后复用片段进入 ready。没有 mock `chat` 或 `complete` 掩盖响应解码。

既有协议、自动生成、长篇、人工 AI、资源治理、reviewed 工作流回归按涉及范围运行；准确结果与固定提交验收随后登记。原测试将“字数足够但 finish_reason=length”视为完成，本分支把它改为需正常结束的断言；独立验收脚本保持原样。

独立验收来源：`8032260b307e5473e1d5c7c20b70331049b4e472` 的 `tests/test_release_audit_regressions.py`，只运行 WireAndSetup 的两种续写方法及 GenerationAccounting；其他负责人缺陷不在本分支修复。

未调用真实模型、Google 或生产服务，未验证付费模型质量或生产吞吐。预算不足仍会停止；结构化输出截断仍需核对。未修改版本、标签、Release 或推送 main。

## 固定候选独立验收

- 功能候选 SHA：`5e7bbf7374961c46bb28a34513472f36124ae2f0`。
- 独立测试 SHA：`8032260b307e5473e1d5c7c20b70331049b4e472`。
- 原样导出文件 SHA256：`7d3caf725db577ff8171134b734fe496d7934ddbcd22cee2a70507bd1165bc24`。
- 结果：**4/4 通过，11.225 秒**。从 Git 对象导出到临时目录，`PYTHONPATH` 包含临时目录、候选根目录和 `tests`；未合并其他业务补丁，未修改独立测试。

```text
python -B -m unittest -v \
  test_release_audit_regressions.WireAndSetup.test_registered_transport_continues_and_accounts_both_requests \
  test_release_audit_regressions.WireAndSetup.test_legacy_transport_continues_and_accounts_both_requests \
  test_release_audit_regressions.GenerationAccounting
```

真实断点链路为 prepare → 截断 draft → continuation → revise，四次物理请求、四个独立计费身份；同一显式 scope 重放不会新发请求。独立 unknown 方法也验证了确认不退费、Drive 重连不清账，以及正常 prepare/draft/revise 仍为三个 checkpoint。

同一固定候选 `5e7bbf7`：`test_auto_generation`、`test_writing_continuation_transport`、`test_protocols` 合计 **43/43**，106.234 秒；其中新增真实 HTTP 续写专项 **15/15**。`git diff --check` 通过。

候选提交前最终专项：续写与 setup/recovery **25/25**；人工 AI worker＋自动生成治理＋server workflows **19/19**。扩展回归曾运行 100 项，其中 99 过、1 项发现普通完整正文额外产生片段 checkpoint；修复布局后，对应 server workflows 14 项已包含在上述 19/19 中通过，独立 unknown 检查也再次确认三个正常 checkpoint。资源治理/编排与当时的续写专项合计 **37/37**。这些组合有重叠，不累计成全量通过数；未重跑无关全量或页面测试。

## 组合阻塞：API 成功夹具缺结束标记

验收组合 `dddf1e9f5c6689f8fb27c3c481fa77e6e2b853b5` 的原样 `test_api.py` 为 17 方法、9 失败、1 错误；验收方从 `028b6bb` archive 原样对照为 17/17（46.839 秒）。两份日志已只读核对，未修改验收工作区。

历史 legacy 在缺 `finish_reason` 时仍返回正文，并把元数据缺值补成 `stop`；本轮真实响应安全检查不再将缺结束证据视为成功。API 的 `MockLLM` 全部正常分支恰好省略该字段，因此引发生成、提炼、总结等连锁失败。

本次追加补丁只改测试：给已完成的模拟 choice 显式 `finish_reason=stop` 和 JSON Content-Type；“禁词”空正文用例改为明确结束的空 content，仍执行原“模型未返回正文”和不发布断言。17 个 API 方法及其断言未修改。新增真实 loopback JSON/SSE × native/legacy 反例，缺结束原因（包括 SSE 有 `[DONE]`）仍记 unknown、零续写且禁止重发；明确结束的空正文是已知失败，不能发布。未修改应用代码。

修复后完整 `python -B -m unittest discover -s tests -p test_api.py -v`：**17/17**，51.189 秒。真实续写专项和协议回归 `test_writing_continuation_transport test_protocols`：**22/22**，43.564 秒。独立测试保持原样；新组合及全量由验收方重新固定验证，不以本功能分支结果替代组合结论。

## 安全测试成功夹具与协议扫描

只读核对旧组合 `dddf1e9` 的 Linux 日志后，确认 `test_cloud_model_test_accepts_settings_and_legacy_urls` 的两条路由均因模拟响应缺 `finish_reason` 返回 502；第三条失败是持久状态序列为 `sending/uncertain`，并非调用次数断言失败。本补丁只给该正常成功 choice 增加 `finish_reason=stop`，保留全部 13 个安全测试、权限/CSRF、正文、两次发送及独立计费身份、四次 Drive 持久写入和仅账本表变更的断言。

扫描本分支全部 `tests/`、`tools/` 的协议字段、HTTP 替身和传输结果构造，并只读对照组合 `953cb2d` 同范围：

| 夹具 | 完成证据与检查结果 |
| --- | --- |
| `test_api.py`、`test_model_http_safety.py`、`test_server_workflows.py` | 成功 OpenAI/legacy JSON 或 SSE 末帧均已有 `finish_reason=stop`；API 的所有正常分支统一写入该字段。 |
| `test_protocols.py`、`test_writing_continuation_transport.py` | OpenAI 为 `stop`；Responses 为 `status=completed` / `response.completed`；Anthropic 为 `stop_reason=end_turn` / `message_delta` 后 `message_stop`；Gemini 为 `finishReason=STOP`。未把一种协议的字段补到另一种协议。 |
| 组合中的 `test_release_audit_regressions.py` | 两个 wire 替身的末段均明确 `stop`，首段截断明确 `length`，原样保留。 |
| 8 个测试文件中的 16 处 `model_transport.Result`（含别名）及 `tools/load_test.py` | AST 核对全部 Result 的第四参数为 `stop`；负载工具的结果对象也显式标记 `stop`。这些是解码后的业务替身，未伪称真实协议验证。 |
| 缺标记的流式中间帧与失败夹具 | reasoning/content delta 中间帧不要求终止字段；断流、缺终止原因、只有 `[DONE]`、明确截断和空正文的反例保持原样。`test_setup_and_recovery.py` 的直接元数据替身也保持既有结束/截断分支。 |

在上述固定范围内未发现其他正常成功响应遗漏终止证据。真正缺结束标记的模型响应仍为 unknown，不续写、不自动重发；未修改任何应用、schema、路由、版本或发布文件。文档索引和最终组合全量由验收对话处理。

本次验证：`python -B -m unittest -v test_server_safety test_api test_protocols test_writing_continuation_transport` **52/52，131.003 秒，exit 0**，分别为 13、17、5、17 项，零跳过。包含 native/legacy JSON/SSE 缺终止标记（即使有 `[DONE]`）仍 unknown、不续写不重发，以及明确结束但空正文的已知失败回归。AST 对照确认 `test_server_safety.py` 原 78 处断言调用未变。

独立来源 `87561f2d26011277f2981bad399141038e3d1719:tests/test_release_audit_regressions.py` 原样导出到临时目录，SHA256 为 `96013c39f2b554bb2e334d2aaf538720097f5370ee9c2536e5fae9fbefe9f77f`；运行 `WireAndSetup` 两种续写方法及 `GenerationAccounting`：**4/4，12.884 秒，exit 0**。断言、来源文件及其他工作区均未修改。日志分别保存在本机 `outputs/safety-finish-fixture/affected-windows.txt` 和 `independent-windows.txt`。仅本地 HTTP、临时库与模拟 Drive/模型；本次未跑全仓和页面，不据此宣布最终组合可发布。

## 公共库存预算暂停与恢复权限回归（2026-10-17）

固定候选 `487dbfc2a1cd447b3ffee7c0bfb17b821395a661` 的 Linux CI `38920279764` 为 936 项、6 失败。本次只处理 `ContinuationTransport.test_human_ai_worker_reaches_ready_with_real_transport_and_daily_cap`：旧断言期待 `failed`，公共任务的预算耗尽契约已改为 `budget_wait`；后续读者直接 retry 也不再符合公共库存管理员维护契约。

- 修改前，在精确 `487dbfc` 上原样单测 **1 项失败，2.489 秒**，复现 `budget_wait != failed`；原始 CI 日志只读核对，未修改验收工作区。
- 仅改该测试：期待 `budget_wait`，通过真实本机 HTTP、有效读者/主管理员会话执行恢复权限检查。读者访问普通 retry 与管理员 retry 均为 403，任务及两份账本逐字段不变；主管理员使用现有确认恢复接口返回 200/queued，确认本身不发送模型请求、不改计费记录。
- 每日额度由 2 调整到 3 后，只补一次缺失续写。原 case/fragment、提炼及截断正文的完整账本行保持不变；重复 process 不重放，最终 3 个物理请求、3 个独立全站操作身份、3 笔累计计费和 1 份成品。原正文连接断言保留。
- AST 对照确认其他所有方法（包括缺终止标记、unknown、暂停、截断上限、断点复用）的代码和断言均未修改。应用、schema、路由、static 与候选相同。

单项修复后 **1/1，4.442 秒**；相关回归 **41/41，87.815 秒，exit 0，零跳过**：

```text
PYTHONPATH=tests python -B -m unittest -v test_writing_continuation_transport test_protocols test_human_ai_tasks test_public_server_inventory.PublicInventoryTest.test_failed_supply_backoff_daily_attempt_bound_and_unknown_not_replayed test_release_audit_regressions.GenerationAccounting test_release_audit_regressions.RetryAuthority
```

本机证据保存在 `outputs/public-budget-continuation/before-487dbfc.txt`、`after-targeted.txt` 和 `related-regression.txt`；修复分支从固定候选创建，按协作规则合入 `origin/main` 的 `1fd28c1`（仅协调板追加，冲突保留双方记录）。未调用真实模型、Google 或生产，未改版本/标签/Release、未推 main。本次未重跑全仓和页面，其他 5 项失败与最终组合放行由对应负责人和总控处理。
