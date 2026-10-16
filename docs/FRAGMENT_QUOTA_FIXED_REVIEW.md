# 固定片段/配额/预检组合：独立验收未通过

**结论：当前组合不能放行。** 2026-10-17（Asia/Tokyo）独立执行后端与生成闭环 24 项，21 通过、3 失败；前端专项 27/27 及原样真实 JS + HTTP 配置流程通过。三处失败属于实际调度/容量行为，不是页面验证问题。本报告不修改实现、不发布、不部署，也不将模拟多轮/时钟推进描述为生产长期运行。

## 固定对象与复现

| 对象 | SHA |
|---|---|
| 后端 | `1cd93fd334a03ce8a9b4de572b87398032ffe1d5` |
| 前端 | `5255587b094dc4e5bc6195c6b73185c353cedeac` |
| 独立组合 | `6b37105c99c088aeb45e7164800e957ad5a4e56e`，分支 `codex/fragment-quota-combination-audit` |
| 组合树 | `e743b2a583fb92352d640aa964d0b0ce5f808c9e` |
| 真实旧库生成版本 | `6c707833755a024740b55f297e210c88e2423e9b` |

组合只解决 `docs/RELEASE_COORDINATION.md` 的追加行冲突，保留双方记录。`novel_blind_eval/` 与固定后端逐文件一致，`static/` 与固定前端一致，版本元数据与后端一致。后端测试在 Git 归档运行，888 个文件前后哈希完全不变；前端测试使用另一份同 SHA 归档，所有文件同样未变。没有修改作者工作树或把失败修进验收副本。

```text
python -X utf8 -B tools/review_fragment_quota_candidate.py --ref 6b37105c99c088aeb45e7164800e957ad5a4e56e --output <新的证据目录>
```

工具自行归档旧/新提交，在分离进程中生成旧数据库并升级；临时 SQLite、合成主机密钥、loopback 应用/模型 HTTP，禁止外部 socket/DNS。没有 mock `llm.chat`、模型槽位、资源预留或发送门禁来证明生成闭环。Drive 路径使用隔离 FakeDrive。测试退出清理临时数据库；只提交日志、JSON 和脚本，不提交含合成账号凭据的数据库。

完整结果：[independent.json](evidence/fragment-quota-independent/6b37105-combination/independent.json)、[原始日志](evidence/fragment-quota-independent/6b37105-combination/independent.txt)、[归档及旧库清单](evidence/fragment-quota-independent/6b37105-combination/manifest.json)、[组合/UI 身份](evidence/fragment-quota-independent/6b37105-combination/combination.json)。工具 SHA256 `9126aced5e284f7395fe4351baf6afbaffcb177b0972d488534a1303e0d77089`。24 项共 88.5 秒（含套件创建），不能和其他轮次相加声称更多独立用例。

## 阻塞问题

### B1：不同计划上限使已合法预留的另一模型配额无法推进

- 复现：计划 A 的 `target_inventory=4`、x 题材配额 2，先真实生成两份；随后启用计划 B，`target_inventory=2`、y 配额 2。全站目标按 max 为 4，组目标和也是 4，B 的创建成功且有合格 y 来源。
- 实际：后续 6 轮调度 B 零请求；最终 `target=4, prepared=2, deficit=2`，模型 B 的 `prepared=reserved=0, deficit=2`，模型请求全部来自 A。
- 原因：固定后端 `human_ai_plans.py:261` 在新的全局配额准入之外，仍用 `stock.summary(c)['healthy_reserved'] >= plan['target_inventory']` 阻止 B。这将其他模型的两份成品当成 B 自己的总上限。
- 必须修复：有配额时以全站 max 容量和各组缺口共同决定准入，不能让较低单计划总目标饿死其合法组；保持非配额旧计划兼容及原子预留，不通过增加用户配置目标掩盖问题。
- 原样测试：`test_different_plan_caps_use_global_max_and_fill_late_group`。失败断言 `prepared: 2 != 4`。此项在固定单后端和固定组合都复现。

### B2：移除最后一个配额后，总容量检查失效并发生额外发送

- 复现：普通计划 B 总目标 1，配额计划 A 总目标 2、x 配额 1。先合法准入 B 的一个待执行任务，再完成 A 的一份成品。停用 A 后，剩余全站目标为 1，但已有一份成品和 B 的预留，已经超额。
- 实际：停用成功，但 B 继续发送提炼和正文两次请求；请求计数 `2 → 4`，最终 `target=1, prepared=2, over_target=1, quota_mode=false`。这是停用后的新发送，不是停用前已经发出的响应。
- 原因：`inventory_quotas.py:195` 在没有活跃配额组时直接跳过 `check_send`；`admission` 同样早退。最后一个配额消失不意味着缩小后的容量约束可以消失。
- 必须修复：缩小总目标后暂停新发送，不删除成品/账本、不取消已经发送的最终响应，也不能以普通任务/无配额模式绕过此边界。
- 原样测试：`test_disabling_last_quota_still_blocks_over_target_unclassified_task`。失败断言 `wire_after: 4 != 2`。固定单后端和组合都复现；另一个“停用已发送最终响应仍保存”的正例通过。

### B3：当天提高预算后，自动任务仍永久等待到次日

- 复现：启用的计划每日至多 1 次调用、目标 1。提炼成功后预算耗尽，原任务为 `budget_wait`；通过真实管理 HTTP 将同一计划 `daily_calls` 改成 10。
- 实际：配置更新 200，但后续 8 轮调度仍 `budget_wait`，只保留一条 succeeded 提炼调用，正文没有发送。原任务占满目标容量，不能被其他新任务补齐。
- 原因：`human_ai_plans.py:253–254` 只在跨 UTC 日或错误含“时段”时恢复 waiting 行，没有针对同日预算/暂停/配额配置改变重新判断。
- 必须修复：当阻断条件解除时自动恢复原身份与检查点，并在发送前重验全站/计划预算、时段、unknown 及配额。不能统一改成无条件重试 uncertain。
- 原样测试：`test_raising_budget_same_day_automatically_resumes_confirmed_step`。失败断言 `budget_wait != ready`。另一个明确管理员重试后只补正文、不重发提炼的正例通过，说明当前故障是自动恢复而非检查点丢失。

## 已通过的独立证据

| 范围 | 实际检查结果 |
|---|---|
| 片段原子性 | 八线程选择同章/别名，4 个合法不重叠 case；CRLF/CR/LF、边缘空白及非 BMP 字符坐标可回切；完全/部分重叠、包含、同章版本改变和跨别名重复被拒绝；相邻可用；真实 SQL abort 后没有孤儿预留 |
| Drive 来源与隔离 | 实际章节解析器消费合成 Drive 文本，得到同书两章四片段；整书 holdout 阻止别章；提炼响应期间新设 holdout 后正文零新发送、零成品 |
| 真正旧库迁移 | 父版本以真实 HTTP 生成一份成品和一次缺结束标志的 unknown，再由读者领取；新版本两次初始化后原 93 张表逐行保全；两个 legacy 整书锁，unknown 再处理零重发，原计划缺 quotas 保持未启用，改名不换旧模型/提炼快照 |
| 身份与配置事务 | 分组/profile/协议/模型/输出参数/revision 隔离；凭证轮换需先刷新目录、之后组身份不变；返回组摘要无端点或秘密。题材规范化/边界值检查；两个各自预检合法的计划并发启用，实际一 200 一 409，旧 revision 不可保存 |
| 多模型正常闭环 | 相同总目标 4 的两模型计划真实各生成两份，提炼与正文共 8 次 HTTP；两个组各 2 份，达到目标停止，普通无配额计划没有抢占缺口。**不同总目标场景仍被 B1 阻塞** |
| 多轮共享领取 | 三轮自动选材→提炼→正文→入库，3 份成品；两个读者各领取 3 份，6 个独立票据，相同请求重复提交仍复用；全站 prepared 仍 3，没有因领取而重复生成，模型总请求仍 6 |
| 故障与预算 | 缺源组和每计划预算不足不阻止另一合格组完成；全站只剩 1 次额度时两个真实 worker 合计只发送 1 次，均停为 budget_wait；明确 HTTP 400 后 8 次调度不重复发送，明确管理员重试复用同 case，最后仅 1 份成品 |
| 慢响应与未知结果 | 阻塞最终响应时成品未提前发布、reserved 仍 1，状态 HTTP 在本机约 0.016 秒返回；解除后保存。缺结束标志的 unknown 在初始化、再次处理及 10 轮检查后 ledger/case/output 原样，无新发送。该延迟数字不是生产 SLA |
| 时段与在途 | 跨午夜窗口关闭后不新发，下一周合法窗口复用已确认提炼；实际占用模型槽位时缩小配额，等待中的请求被拦；停用已经发送的最终步骤仍保存 ready。时钟推进仅模拟窗口，没有声称运行了一周 |
| 预检与权限 | 多次真实 HTTP + 全库 iterdump 相等；能力查询不解析模型密钥；主账号/真实管理员 key 可用，次级管理员不可预检、读者不可读，CSRF/跨 Origin/安装 token/匿名/过期会话/撤销 key 均拒绝。FakeDrive 预检数据库字节、版本及文件不变，零下载，故障时返回 503，业务不落本地 |
| 估算诚实 | 来源资格未知和费用为 null，正常新成品调用区间 2–4；固定 UTC+08 跨午夜窗口时间正确；暂时模型不可用/预算暂停仍允许保存合法草稿，不能据此称当前可运行 |

## 前端与剩余范围

在原样组合归档执行 `node --test tests/human-ai-inventory.test.cjs`，27/27，零跳过；[Node 日志](evidence/fragment-quota-independent/6b37105-combination/frontend-node.txt)。原样 `tools/check_inventory_preflight_ui.py --backend <同一组合归档> --mode preflight` 通过，[真实 JS/HTTP 日志](evidence/fragment-quota-independent/6b37105-combination/frontend-http.txt)。这些是本对话实际复验，未将前端作者自报的 194 项或浏览器结果算作独立测试。

本轮没有独立 CUA 浏览器/全屏宽验收、整仓发布门禁或生产连续运行；没有验证尚未交付的长篇修复与完整长篇对照送评。长周期跨日配额、全部来源授权场景及生产吞吐仍需后续固定候选验证。三处后端缺陷关闭前，配置页通过不能替代生成可靠性结论。

## 原始失败与夹具修正

- [单后端首轮](evidence/fragment-quota-independent/1cd93fd-initial/independent.json)：16 项，13 通过、2 失败、1 错误。三者是验收夹具问题：换密钥后未模拟成功目录刷新；将共享 `time.time()` 推进两天导致测试会话过期；实际调度可先选 B，但夹具只为 A 准备来源。
- 修正后仅针对这些用例和新增边界复验，[7 项结果](evidence/fragment-quota-independent/1cd93fd-boundaries/independent.json)：5 通过、2 失败，夹具问题均关闭，B1/B2 首次被证实。未修改被测源码，未放宽关键容量/安全断言。
- 最终固定组合原样 24 项中仅 B1/B2/B3 失败，没有错误或跳过。保留所有轮次的完整日志、原始 observations 和工具哈希，不把各轮重叠用例相加。

实现修复应由原后端增量分支提交。收到新的完整 SHA 后，先原样运行三条失败用例及相邻正例，再复验生成/迁移/配置组合；任何新的模型重试必须保留 paid unknown 保护。此验收分支不直接修业务，不修改 main、版本、标签、Release 或生产。
