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
