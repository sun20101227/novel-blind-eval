# 人工 AI 独立库存计划

最新验收：总控已在固定组合 `ab071e2` 的独立 IAB 完成多计划正常、冲突、并发编辑、归档及未知取消流程，最终实际模型请求 3 次且无自动重发，站点已关闭。详见 [浏览器验收与脱敏审计](HUMAN_AI_BROWSER_ACCEPTANCE_AB071E2.md)。下文保留实现阶段测试及旧 IAB 阻塞的历史记录。

页面仍为 `/human-ai-inventory#inventoryForm`，支持新增、选择、编辑、独立启停和归档；指定计划可用 `/human-ai-inventory?plan={id}#inventoryForm`。工作台负责人可继续使用原入口。管理员只读，所有写操作要求主管理员会话和 CSRF。

## API

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/api/admin/human-ai/plans` | `plans` 状态列表、`default_plan_id`、`can_edit` |
| POST | `/api/admin/human-ai/plans` | 幂等创建：`request_key`、名称及配置；缺省停用 |
| GET | `/api/admin/human-ai/plans/{id}` | 配置、预算、库存、近期任务及账号占用原因 |
| PUT | `/api/admin/human-ai/plans/{id}` | 必须带读取时的整数 `revision`，只更新这个计划 |
| DELETE | `/api/admin/human-ai/plans/{id}` | JSON body 仅 `revision`；归档，保留历史及账本 |
| POST | `/api/admin/human-ai/plans/{id}/tasks/{task}/retry` | 恢复原任务，未知结果需要 `acknowledge_uncertain:true` |
| POST | `/api/admin/human-ai/plans/{id}/tasks/{task}/cancel` | 停止后续发送，不证明远端终止，不释放未知任务身份 |

配置为 `name/enabled/owners/profile_id/extraction_profile_id/schedule/interval_seconds/max_pending/daily_calls/daily_tokens`。客户端不得传模型快照。相同创建 key 与相同配置返回原计划，不同配置返回 409。所有更新的过期或缺失 revision 返回 409「计划已更新，请重新读取后核对再保存」，不会静默覆盖或 500。页面保留编辑修订号，收到 409 后可通过“放弃编辑并重新读取”恢复。

旧 GET/PUT `/api/admin/human-ai/inventory` 继续指向 id=`default`，共享同一权限、修订和账本；旧客户端 PUT 也必须先 GET 再携带 `plan.revision`。接口兼容读入口，不兼容无修订写入。

## 迁移与冻结

默认计划使用确定 id，迁移在一个事务内以 INSERT OR IGNORE 导入旧配置、任务关联及轮转记录，不解析模型、不生成调用、不清账。中途故障会回滚；重复启动不会建立多个默认计划。原 task/case id、ready/unknown、调用次数和 token 保留。

新保存的计划分别冻结生成与提炼绑定；每个新任务持久绑定提炼快照及原有 target，之后修改配置只作用后续任务。单独启停不重新选模型。旧迁移计划尚无提炼快照时，保留已选样本的原提炼模型；未选样本的新库存入队时冻结默认提炼模型，显式保存计划后改为计划级冻结。

## 账号、预算与未知结果

- 同账号全站仅一份占用任务，包含失败和未知结果。新计划不收编其他计划或旧自主任务。页面显示原计划名、task id、状态和等待原因；已失败任务可显式恢复或取消。
- 计划与账号各自持久轮转。一个计划耗尽预算或不在时段，不阻止其他可运行计划。每计划最多 12 份占用库存、最多 20 个未归档计划，仍受既有人工 AI 活动容量 24、人工 AI 总调用/token 预算和全站资源门禁限制。
- 计划调用/token 根据真实 task→plan 关联统计。预留与现有总预算检查在相同写事务内完成；修改、停用、重试和归档不重置账本。未发送但已预留的保守计数也不退还。
- 取消未知任务继续保留 `status=uncertain` 和原调用 `uncertain/sending`，仅持久记录 `stage=cancelled` 与账号 optout。本地明确确认不意味着远端已完成，预算不退，远端可能仍计费；保存目标、归档或另建计划不会自动生成新操作绕过它。原任务仍可查询，界面保留核验恢复入口。
- 恢复走已有主管理员确认机制，复用 task、case、模型快照及 `case_id:stage` 的 operation_id，仍受全站未知结果门禁约束。未新增清除全站账本或绕行发送的接口。归档后不再调度；未知状态和关联仍保留。
- 来源继续由服务端选择，发送前、领取前资格与留出隔离检查沿用。状态不含原文、提示或密钥；正文只进入既有账号私有盲评链。

## 验证边界

定向测试使用临时本地数据库、真实 HTTP/调度线程、合成模型与模拟资源接口。覆盖双计划无人 warm 准备及领取、预算独立与共享预留、冲突占用、并发修订、迁移中断与重启、两模型冻结、暂停等候名额零发送、未知取消不换身份等。

本次结果：

| 测试 | 结果与精确边界 |
| --- | --- |
| `test_human_ai_plans` | 11/11；最终增强的未知取消/重启/并发保存专项另复跑 1/1 |
| 迁移 | 故障注入回滚默认计划，重启两次只导入一次，原 unknown task 与一次计费记录保留，零生成 |
| 乐观锁 | 同 revision 两个并发 HTTP 更新，恰好一个 200、一个 409，revision 只增一次；旧 inventory 缺 revision 为 409 |
| 两种模型 | 提炼与生成分别冻结；改计划后的原任务及 case 不变，恢复沿用原 extraction operation_id，最后 ready |
| 暂停发送 | 计划 A 等待模型名额时停用，实际发送 0 次；计划 B 正常完成 2 次调用 |
| 预算 | 两计划并发准备共享全局一次调用限制，合计只预留/发送 1 次；单计划 token 不足零发送，另一计划正常完成 |
| 未知取消/重启 | 仍可查询 uncertain、needs_ack 与 cancelled 意图；db.init 后真实 tick 不重发；并发保存冲突计划后仍只有原 task 和 uncertain 调用，预算不退 |
| `test_human_ai`、`test_human_ai_tasks`、`test_arena_user_journeys` | 34/34，包含已有隔离、未知确认、重启复用、取消发送与真实后台用户链 |
| `test_human_ai_inventory` | 7/7，与第一轮多计划及库存真实用户链共同运行；冻结和原配置权限回归 |
| `test_arena_governance`、`test_arena_remote_guard` | 5/5，治理安装异常拒绝绕过、远端来源失效及 DB 锁外取消 |
| `human-ai-inventory.test.cjs` | 9/9，实际执行页面提交/确认/恢复事件、只读、两模型选择、幂等创建 key、编辑/修订/迟到响应保护和未知文案 |

`git diff --check` 通过。未重跑全仓库测试。

全站资源负责人分支尚待与本固定提交组合验收；本分支测试验证现有 request_scope 调用、稳定 operation_id 和缺失/损坏安装不绕过，不将其称为全站资源最终实装验收。修复后完整浏览器旅程仍因先前 IAB 模态阻塞未验证；页面为执行脚本和真实事件测试，不称浏览器视觉验收。没有生产 Drive 或付费模型调用，不声称线上长篇故障根因已解决。

## 固定候选后的限定浏览器验收尝试

产品代码固定为 `7457c0804291133f5d5966b35df89c920ab38d04`。之后的 `590c0c5` 仅同步主线协调板，`98f1543` 仅追加待合并记录，均未改变产品代码。

2026-10-07 按总控要求再次做限定环境检查：`cua.getState` 与只读 AX 正常，原 IAB tab 2 仍停在 `http://127.0.0.1:4797/jobs` 的旧“新增任务”窗口。只执行一次可见“关闭”按钮点击，返回 `Timed out running CDP command "Input.dispatchMouseEvent" for tab 2`。随即停止交互，没有重复 Input/Emulation、重试关闭整个浏览器、杀共享进程或切换非授权控制方式。浏览器可见性已恢复 false。

因此双计划新建、双模型选择、启停、冲突归属、409 编辑保护、归档、未知任务查询的**完整浏览器链路均未验收**。这次没有启动新的临时服务器或模型调用；前次合成预览已停止并保留审计。上述 HTTP/worker 与页面事件测试仅作为各自层面的证据，不能替代浏览器验收。后续由总控在输入恢复的测试浏览器上继续，不因此变更冻结候选或扩展功能。
