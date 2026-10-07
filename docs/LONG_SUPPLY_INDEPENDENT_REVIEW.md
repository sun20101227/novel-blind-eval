# 长篇真人复评独立验收

首次固定候选：`84bfca4`（`codex/long-arena-supply`），原样导出到本工作区 ignored `outputs/arena-supply-84bfca4`。后续固定复验记录见下文。未修改 arena 或总控工作区，不属于已发布 2.6.8。

## 最新结论

本次指定范围通过：最终 arena **`6ffef3d75274011998812855b14d8d4ad23617cd`**、writing **`8ea834a81ba912ad5f81dd89810a66aca2f64510`**、resource **`58734c174b098d826ae5b87689d7abd073e192c9`**。按总控指定的精确三方提交再次原样执行接入测试 **17/17，零跳过**；writing 原验收头 `1c273e5` 仅比 `8ea834a` 多文档，运行时代码、页面和测试逐字相同，保留此前后端及页面证据。

既有证据：原独立脚本 4/4、固定后端组合 28/28、额外独立真实槽位/回调观察 2/2；页面修复后新增 HTTP 用户流程 2/2、Node 页面 3/3 及独立页面执行探针通过。另引用实现方桌面/390×844 浏览器证据，注明预制正文、合成模型与临时本地库边界。各组有范围重叠，不相加当作全仓验收。

这不是整体可发布结论：resource 原全量的 6 项失败/错误尚未修复，统一 Drive 自动恢复仍未交付。原 arena `679e954` 只保留后端证据，不作为页面候选。

新增用户流程阻塞：长篇无法生成/无进度，以及工作台未统计人工 AI 和长篇，已由 arena 与工作台负责人继续修复。本报告固定 SHA 的通过不能覆盖后续改动。取得新固定提交后，独立验证长篇真实模型入口的全站预算/暂停、Drive 慢写时进度读取，以及工作台三类聚合的权限、计数口径和故障不伪装为零；不重复作者全套测试。

## 历史结论：84bfca4

独立 4 项：**3 通过，1 项按书隔离失败，暂不作可合并结论**。测试使用临时数据库、合成短文和模拟模型；不访问真实书源、Drive 或付费服务。

通过：

- 新对照只统计绑定的新 run、新章节票和整体票；旧对照的票不计入；evaluation 即使达到读者门槛仍 `usable_for_training=false`。
- 公共文本停用后不能再次发放、不能提交此前发出的新票。
- 读者、缺 CSRF、缺授权声明均被拒绝；未知结果确认要求主管理员会话，普通管理员和管理口令不可替代。

失败：`test_public_book_evaluation_isolates_other_fragments_from_training`。同一合成公共书内两个不同片段，第一个已进入 evaluation，第二个通过同一服务端 `text_id` 仍被接纳为 training。测试同时验证另一部独立书的正常 training 可创建，避免以禁用所有训练伪装修复。

静态原因：`long_context_supply.source_gate` 派生了 `book_keys` 但只用于当次检查；请求保存的 `source_evidence` 仍只有 `text_id`。`long_context_tasks.safe_source` 对已有长篇 evaluation 的关联来源检查只覆盖 `file_id/source_hash`，而 `evolution_feedback.holdout_material` 对此来源只收录被选中的片段。因此未重合的同书片段不在保护范围。应由 arena 在服务端持久化规范化书籍来源，创建、发送、发放、投票和证据消费使用同一按书边界；不能信任调用方自报的书名/hash 代替核对。

尚需静态复核的相邻边界：Drive `remote_source` 在 `process` 进入生成前执行，等待模型槽位时的 `supply.check_request/source_gate` 不重新读取远端公共资格。后续治理 scope 的发送复查需明确覆盖远端来源变更，或有等价的已确认来源版本约束。此项未在本轮四项中动态验收，不将其声称为已复现缺陷。

## 重跑

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONIOENCODING='utf-8'
python -B tools/review_long_supply.py --checkout outputs/arena-supply-84bfca4
```

日志：`outputs/arena-supply-84bfca4-review.log`，4 项耗时 6.375 秒。修复后在新固定提交原样复跑本脚本；不要写入实现方数据库。

## 阶段复验：679e954，后端限定通过、页面阻塞

2026-10-07 原样复跑 `tools/review_long_supply.py`，arena 固定 `679e9545309501aa2e7492a1b8dee0d6a1ee8142`：**4/4，通过，5.161 秒**。首次发现的同书不同片段跨 evaluation/training 问题已关闭。导出为 `outputs/arena-supply-679e954`，日志 `outputs/arena-supply-679e954-review.log`。

随后使用三方不可变提交建立独立组合副本：

| 所属 | 固定提交 |
|---|---|
| resource | `58734c174b098d826ae5b87689d7abd073e192c9` |
| writing | `1c273e5b47bf3a39a42747b71c1405ee10db36dc`，含夹具修复 `8ea834a`；替代旧 `716896a` |
| arena | `679e9545309501aa2e7492a1b8dee0d6a1ee8142` |

Git 自动合并业务代码，只有协调文档冲突，保留双方记录；没有手改组合源代码、测试或注入兼容回调。组合树为 `720ba1e8de28dd9b13f1f7389ea2f5e99d5a7970`。导出 `outputs/arena-combination-679e954` 的 594 个文件逐字节匹配该树的 `git archive`（包括导出换行属性）；关键源代码和测试另与所属固定提交逐字节核对。完整文件 SHA256 清单为副本中的 `fixture-manifest.json`。公共 db/server 保留全站治理路由、演进计划/复评/记忆/库存 schema，以及 `Deferred(request_external)` 的锁外 Drive 读取。

限定组合回归 **28/28，零跳过，30.274 秒**：

- 治理兼容 3 项：仅完整旧安装可降级，模块缺损或初始化失败阻止发送。
- 远端资格 2 项：Drive 元数据读取不占业务锁，读取期间取消可完成；返回后与槽位等待中撤销均零发送。
- 资源桥接 2 项：记忆和正文各计一次；本地确认不能越过全站未知结果。
- 演进计划 15 项：真实生产接线、暂停、预算、读者新票、正常任务对照及真正超时的未知状态。
- 共同参考章节封存 4 项；整书双向隔离 2 项。

另新增独立脚本 `tools/review_arena_governance.py`，**2/2，3.188 秒**：只在模型最终传输层返回合成内容，不替换生产 slot/scope/guard；实际占满唯一槽位，确认排队任务暂停后立即退出、零发送、无 sending/uncertain 残留，且正常后续请求可执行。对生产 adapter 使用 `wraps` 观察，不补调 callback；单次 supply 入口只转发一次对应 reader 回调，预算检查不新增收费行。

这些结果不相加宣称全仓通过。日志分别为 `outputs/arena-combination-679e954-review.log`、`outputs/arena-governance-independent-679e954.log`。

### 页面阻塞与最终固定提交 6ffef3d

`tools/review_long_context_page.cjs` 实际执行页面内联脚本及 `App.mount`，并检查初始化加载、运行详情、模型记忆请求和转义显示。在原样 `679e954` 上报 `SyntaxError: Missing } in template expression`，确认 `static/long-context.html` 的模型记忆模板会阻止整段挂载。日志 `outputs/arena-page-679e954-review.log`。

最终修复 **`6ffef3d75274011998812855b14d8d4ad23617cd`** 已取到远端固定提交。与 `679e954` 相比只有一行 HTML 模板修复、页面执行测试、两个 HTTP 用户流程测试及文档变化，Python 运行时代码未变。保持上述 resource/writing 固定提交，新的自动组合树为 `33d2cd4d85a3bd5dbb518f5f3ad15a7931c3e152`，导出 `outputs/arena-combination-6ffef3d`；596 个文件与该树 archive 核对，新 HTML 和测试另与 arena 固定提交逐字节核对。清单在该副本 `fixture-manifest.json`。保留原后端证据，没有重复无关专项。

新增原样复验：

- `test_arena_user_journeys` **2/2，14.419 秒**。真实本机 HTTP 和后台 start 调度：管理员配置双臂任务，普通读者完成逐章及整体投票，新对照不继承旧票；主管理员设置库存，在无 warm 请求时仍补充，领取幂等、有界补货及暂停后预算保留。此组在 `llm.chat` 返回合成内容，不单独作为资源预算接入证明；资源接入证据来自前面的真实治理/模拟传输组。
- `long-context-score-dashboard.test.cjs` **3/3、零跳过**，包括实际执行内联挂载和刷新后逐章/整体新票证据。
- 独立 `tools/review_long_context_page.cjs` **通过**：实际执行内联 App.mount、初始化请求、运行详情、记忆引用请求和转义显示。与旧 SHA 的解析失败构成失败/修复对照，没有修改页面程序或测试断言。

日志：`outputs/arena-user-journeys-6ffef3d.log`、`outputs/arena-page-6ffef3d-test.log`、`outputs/arena-page-6ffef3d-independent.log`。

本方页面探针使用受控 DOM/API 对象，验证 JavaScript 执行路径，不宣称浏览器排版或手机验收。arena 文档报告的桌面浏览器操作由实现方执行，本方只核对其记录，没有将它冒充独立浏览器验收。**679e954 不可作最终页面候选；本轮应采用 6ffef3d。**

### 实现方追加浏览器证据：桌面、390×844 与库存

2026-10-07 按交接读取并核对以下两份原始 JSON；执行方为 arena，对应固定候选 `6ffef3d75274011998812855b14d8d4ad23617cd`，无后续代码修改。本方没有重新运行或冒称独立完成这些浏览器流程。

| 原始证据 | SHA256 |
|---|---|
| `C:/Users/ronfu/.codex/worktrees/dcf3/novel xunlian/outputs/arena-browser-acceptance-evidence.json` | `3d5154008cdbdf2fb85079a4aa257bb6121e5cbe34715ec6953727627056e738` |
| `C:/Users/ronfu/.codex/worktrees/dcf3/novel xunlian/outputs/arena-browser-acceptance-result.json` | `2ade075a287b1cfa909e7678631c1d61dd1f35b0afb8417aaee221336fb509f7` |

报告与结束数据库审计相符：

- 两个独立读者分别在桌面和 390×844 视口登录，完成两章与整体评分；逐章完整读者和整体读者均为 2。evaluation 的 `ready_for_decision=true`、`usable_for_training=false`；结果不是模型质量证明。
- 主管理员在手机视口只选择指定账号启用库存，真实后台准备一份；没有 warm 请求驱动准备，合成模型恰好调用 2 次。停用后活动库存清空，审计为一个 cancelled 任务，报告记录调用账本 2 次及预留 5909 token 保留。
- 所检查页面没有 error/warn；390×844 请求视口下，竖向滚动条存在时文档 clientWidth/scrollWidth 均为 375，章节卡片和主要库存字段未横向溢出。此结论仅覆盖报告中的页面、数据和视口。

边界：长篇两臂各两章在浏览器投票前已准备，本次浏览器证据不覆盖“新建并启用长篇任务到模型生成”的完整流程；这一段仍引用之前真实 HTTP/调度测试。库存领取后补货、重复领取、跨账号与故障恢复等仍来自此前自动化测试。所有正文为合成数据，存储为临时本地库；未验证真实付费模型、生产 Drive、真实手机触摸设备、完整键盘/辅助技术或生产吞吐。报告记录服务、后台、临时库、测试页及视口覆盖已清理；截图和 JSON 留存于实现方 ignored outputs。

原报告中仍提到旧 `716896a` 和临时 42/42；该段只作为历史背景，不用作当前三方放行证据。当前原样组合以本报告下列明确固定提交及实际测试记录为准。

### 总控指定精确三方提交再验

| 所属 | 本轮精确固定提交 |
|---|---|
| resource | `58734c174b098d826ae5b87689d7abd073e192c9` |
| writing | `8ea834a81ba912ad5f81dd89810a66aca2f64510` |
| arena | `6ffef3d75274011998812855b14d8d4ad23617cd` |

由这些提交自动组合得到树 `5877212fb8d8d3b7ce89ea43367001376de90d1c`，仅协调文档冲突保留双方行；未修改业务代码、测试夹具、生产 hook 或 callback。隔离副本 `outputs/arena-combination-fixed-8ea834a` 的 596 个导出文件与 archive 校验一致，SHA256 清单位于其 `fixture-manifest.json`。与上轮树 `33d2cd4d85a3bd5dbb518f5f3ad15a7931c3e152` 比较，`novel_blind_eval/`、`static/` 和 `tests/` 均无差异，因此不重复已完成的浏览器与无关后端流程。

在该精确副本原样运行 `python -B -m unittest test_evolution_plans test_arena_resource_integration -v`：**17/17，零跳过，23.787 秒**。结果覆盖生产 adapter、priority/check、暂停零发送、预算拒绝及正常任务对照、未知结果保护、记忆/正文不重复计费。日志 `outputs/arena-fixed-8ea834a-integration.log`。此结果取代临时适配 42/42 作为本轮接入验收；不代表全仓发布门禁通过。

资源运行时代码从 `58734c1` 到本方当前审查分支没有变化；后续提交只有审查脚本和文档，不应把审查提交误认为新 Drive 恢复实现。

### 统一 Drive 自动恢复交付状态

**尚未实施，没有可交付提交。** 当前 resource 的 `drive.request` 仍为单次请求；`cloud.Store.commit` 在保存未确认后恢复已确认内存并暂停业务读写；`recovery_jobs._storage` 和网页重连沿用 attach 核对。现有机制不等于临时故障分类、Retry-After/抖动退避、有界单飞探测、可取消恢复队列和重试状态展示，不能据本次资格/取消测试宣布已具备统一自动恢复。

resource 固定 `58734c1` 的全量仍有 5 失败、1 错误、1 跳过（614 通过），见 `RESOURCE_GOVERNANCE_CONTRACT.md`。本次未修改其实现或这些失败用例，因此该限制仍然有效；不把局部组合通过升级为资源全量、正式发布或生产吞吐结论。

### 本次命令

Python 使用 `STORAGE_BACKEND=local`、`PYTHONIOENCODING=utf-8`；组合 unittest 另设 `PYTHONPATH=tests`。全部为临时库、模拟 Drive 和模型，不写生产。

```text
python -B tools/review_long_supply.py --checkout outputs/arena-supply-679e954
python -B tools/review_arena_governance.py --checkout outputs/arena-combination-679e954
node tools/review_long_context_page.cjs outputs/arena-supply-679e954
node tools/review_long_context_page.cjs outputs/arena-combination-6ffef3d
```

在组合副本内：

```text
python -B -m unittest test_arena_governance test_arena_remote_guard test_arena_resource_integration test_evolution_plans test_evolution_holdout_history test_long_context_supply.SupplyTest.test_whole_book_provenance_blocks_other_fragments_and_revalidates_evidence test_long_context_supply.SupplyTest.test_previously_trained_book_cannot_become_fresh_evaluation -v
```

在最终组合副本内只补受影响测试：

```text
python -B -m unittest test_arena_user_journeys -v
node --test tests/long-context-score-dashboard.test.cjs
```

## 80fb083 进度候选及 385ab77 库存界面增量

本次仅复核新增范围，不重复作者无关全套，也不引入尚未固定的人工 AI 多计划工作树。

| 组件 | 精确提交 |
|---|---|
| resource | `58734c174b098d826ae5b87689d7abd073e192c9` |
| writing | `8ea834a81ba912ad5f81dd89810a66aca2f64510` |
| arena 进度候选 | `80fb083f55fac0f13fec824464dd388d7670cf86` |
| arena 库存增量（父为上述进度候选） | `385ab77b96e65e41a956185dca8d944277ad47ca` |

进度组合树为 `19d10b9a1bb9eb486498328423c620583a1f47c3`，库存增量组合树为 `15c0a30909efb9572bac4e5c4440e6634d92c10a`。分别导出到 ignored `outputs/arena-combination-80fb083` 与 `outputs/arena-combination-385ab77`，仅协调文档冲突保留双方行。600/601 个导出文件逐字节与 git archive 校验，每棵树的 `fixture-manifest.json` 记录全部 SHA256。没有业务代码、测试或 callback 临时适配，未改他人 worktree。

独立结果：

- 80fb083：`tools/review_arena_progress.py` **3/3、零跳过，5.641 秒**。覆盖真实 `llm.chat` 的队列容量 Busy 后续跑、全站额度/暂停及恢复（两章最终恰好两条全站收费记录，一个 run），慢 fake Drive 提交期间管理员只读已确认章节和进度、普通读者拒绝，局部 unknown 确认不能绕过全站 unknown。队列容量测试向队列注入 64 个等待占位，实际 slot/scope/预算函数保持生产实现；其本地保守预留不当作实际收费，测试预留足够的本地调用上限。
- 80fb083：既有独立 `tools/review_arena_governance.py` **2/2，3.410 秒**。真正持有模型槽位并让任务排队，暂停后零发送、无 unknown 残留及容量释放，正常请求对照成功；生产 reader/check/reserve 回调各转发一次，不补调用。
- 385ab77：同脚本 `--inventory` **1/1，2.910 秒**。实际 HTTP 的读者拒绝、普通管理员只读、主管理员写与 CSRF；真实 `llm.chat`、仅最终传输模拟，准备 ready/uncertain 后改计划模型，原 task、case 双模型快照、局部及全站完整账本均不变，未补新库存或发送新调用；响应不含私密正文、提示、上游错误或密钥。
- 修改页面原样测试：80fb083 三个页面文件 **13/13**，385ab77 库存页 **5/5**，均零跳过。

日志为 `outputs/arena-progress-80fb083-independent.log`、`arena-governance-80fb083-independent.log`、`arena-inventory-385ab77-independent.log`、`arena-progress-80fb083-page.log`、`arena-inventory-385ab77-page.log`。

本轮边界：没有浏览器视觉验收，6ffef3d 的历史桌面/手机证据不能直接继承为这两个新 SHA 的浏览器通过结果。只验证临时库、fake Drive 和合成最终传输，不证明真实供应商、生产 Drive 或生产吞吐。Drive 新实现 `71fde45` 为独立交付，**未混入以上固定组合**。全仓既有六项失败/错误未在本轮重跑或关闭，不能据本轮局部结果宣布整体可发布。

多计划 unknown 取消按最新契约保留原未知记录、原任务与账号占用，不采用早期“局部 acknowledged 后释放账号”的提议。尚无多计划固定 SHA，本轮没有对其工作树给出通过结论。

## 7457c08 多计划固定组合后续验收

上述“多计划未固定”是前一阶段状态。本次已收到并只验收下列精确提交；`590c0c5`、`98f1543` 为随后协调板同步/追加，不纳入产品候选身份。

| 组件 | 本次精确提交 |
|---|---|
| resource（含已交付 Drive 自动恢复） | `71fde45b6073f0ea379b37bf7c0c5bb2c084defd` |
| writing | `8ea834a81ba912ad5f81dd89810a66aca2f64510` |
| arena 多计划 | `7457c0804291133f5d5966b35df89c920ab38d04` |

原样组合树 `3df0093d72cad8a87e1409c1ef920a58315b2ead`，隔离副本 `outputs/arena-combination-7457c08`；610 个文件与 git archive 逐字节核对，`fixture-manifest.json` 记录文件 SHA256。仍只有协调文档冲突保留双方行，没有修改候选程序或测试，没有适配 mock scope/guard/slot 来使组合通过。

独立脚本 `tools/review_human_ai_plans.py` **3/3、零跳过，8.104 秒**：

- 两计划并发准备，直接将 `model_governance` 全站预算设为一次（没有改人工 AI 局部常量），真实 `llm.chat` 最终只发送一次、全站仅一条成功账本。提高额度并显式恢复原任务后两份 ready，最终四次物理调用、四条全站成功账本；嵌套 scope 的外层资格检查实际执行，未产生外层重复计费，四个 operation 精确等于原 task/owner 与 `case_id:extract`、`case_id:generate:<目标摘要>`。
- unknown 请求后取消、`db.init`、并发重新保存另一计划目标（一个 200、一个 409）和两个实际 tick，任务数仍为一、原 task/case/模型不变、局部未知与完整全站账本和预算不变。局部显式恢复后零模型发送，全站 unknown 仍拦截；再经独立主管理员全站风险确认和原任务恢复才完成，最终总额保留首次未知调用，共三次物理调用，原提炼 operation 沿用。缺 CSRF 的全站确认返回 403。
- 持有真实模型槽位，使计划 A 进入生产等待队列后用 HTTP 停用；等待线程及时退出，零发送、零全站预留，无局部 sending/uncertain 残留。计划 B 随后正常生成两次并 ready，模型槽位和排队票据释放。

这些测试只模拟最终 `_legacy_chat` 传输，保留 `llm.chat`、嵌套 `request_scope`、真实槽位、适配器与全站持久账本。不以作者适配测试替代实装接入。

同一组合追加 Drive 三项交叉回归 **3/3，3.651 秒**：未确认结果核对为已应用时复用不重复收费；核对为未应用时 unknown 持续阻断；离线管理员/维护取消权限与 CSRF 可达。多计划页面原样执行测试 **9/9**。日志分别为 `outputs/human-ai-plans-7457c08-independent.log`、`drive-recovery-7457c08-integration.log`、`human-ai-plans-7457c08-page.log`。

**浏览器缺口明确保留：**实现方报告只读 AX 可读取，旧 `localhost:4797/jobs` 模态页点击关闭时 `Input.dispatchMouseEvent` 5 秒超时后停止。双计划创建、双模型、启停、占用冲突、409、归档和 unknown 完整浏览器旅程均未完成；本方没有重复浏览器执行，也没有以 HTTP/VM 通过冒充浏览器或手机交互通过，没有因工具失败改断言或绕过 unknown。

本范围未发现新增资源接入阻塞，可作为这些固定提交的定向合并证据；不等于全仓发布通过。此前固定 resource 全量 5 失败/1 错误尚未关闭，其他负责人工作台统计修复仍未提供本方可验的固定 SHA；未运行生产 Drive、真实付费模型、生产部署或全量吞吐测试。

### 后续工作台交付与旧阻塞更新

已收到工作台固定 `1b8bdd328ca48408badc4c80ec9475f8f402be2e` 并纳入真实四方组合。resource 测试修复固定 `bcdbfbbde188f3fbc4b7f7b35f59e4cbc0646e81` + writing `8ea834a81ba912ad5f81dd89810a66aca2f64510` + arena `7457c0804291133f5d5966b35df89c920ab38d04` + 该 workspace，树 `d5febe7b9d5d8ae501c7473c1c022bde90e2e79b`。

总控分配给本方的三个旧失败已逐项原样复现并最小修复，相关模块 36/36、零跳过；工作台真实 schema、已确认 Drive、HTTP 三类计数与权限路由独立 3/3。其余三个 auto_generation 回归由 writing 处理，本轮未纳入新修复。此前“工作台未提供 SHA”及“全部六项仍未关闭”仅为历史阶段记录，当前状态以 `RESOURCE_BLOCKERS_REVIEW.md` 为准。未将真实 HTTP 路由检查、页面 VM 或作者合成接口的浏览器证据称为真实后端完整浏览器通过。
