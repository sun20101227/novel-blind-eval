# 长篇真人复评独立验收

首次固定候选：`84bfca4`（`codex/long-arena-supply`），原样导出到本工作区 ignored `outputs/arena-supply-84bfca4`。后续固定复验记录见下文。未修改 arena 或总控工作区，不属于已发布 2.6.8。

## 最新结论

本次指定范围通过：最终 arena **`6ffef3d75274011998812855b14d8d4ad23617cd`**、writing **`1c273e5b47bf3a39a42747b71c1405ee10db36dc`**、resource **`58734c174b098d826ae5b87689d7abd073e192c9`**。原独立脚本 4/4、固定后端组合 28/28、额外独立真实槽位/回调观察 2/2；页面修复后新增 HTTP 用户流程 2/2、Node 页面 3/3 及独立页面执行探针通过。各组范围不同，不相加当作全仓验收。

这不是整体可发布结论：resource 原全量的 6 项失败/错误尚未修复，统一 Drive 自动恢复仍未交付。原 arena `679e954` 只保留后端证据，不作为页面候选。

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
