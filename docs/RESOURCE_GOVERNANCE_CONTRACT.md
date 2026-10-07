# 跨子系统资源治理契约

治理分支：`codex/global-resource-governance`，起点 `b1c489c`。不修改冻结候选或发布版本。

## 业务接入

所有付费生成，包括正文、摘要、人物/事件记忆、反馈改进、演进和连接测试，都经过 `llm.chat`。目录发现不属于生成调用。业务自己的篇数、窗口、每日上限继续生效，但不能替代全站总账。

```python
with generation_control.request_scope(
    subsystem='long_context',       # generation / automation / evolution / long_context / human_ai / analysis / manual
    task_id=str(task_id),           # 服务端持久任务 ID
    operation_id=f'{run_id}:{turn}:character-memory',  # 稳定的步骤 ID；不能用当前时间或每次重试的新随机数
    owner_id=str(participant_id),   # 来自已验证会话/持久任务；共享管理任务可省略
    priority='background',          # interactive / background；人工点击不自动授权提高优先级
    check=check_current_request,    # 无参数：复查启用、取消、身份资格、留出及模型配置；不通过就抛 Paused
):
    text = llm.chat(messages, ep=endpoint, max_tokens=output_cap, attempts=1)
```

- 新增额外模型步骤必须给不同 `operation_id`；同一步重试沿用 ID，改变请求内容/模型参数必须创建新的方案/步骤版本。
- `check` 不得持有业务写锁等待模型槽位；使用已确认的只读快照。回调在排队期间、取得名额后和预算持久确认后的发送边界运行。全站暂停/排空保护叠加执行。
- `owner_id` 是隔离命名空间，不是权限证明。业务仍负责认证、CSRF、账号状态、任务归属、来源与留出隔离；不得直接采用读者提交的 ID/priority/check。
- 已有 generation/evolution/automation/long_task/human_ai 上下文由兼容层识别。新功能应显式使用上述 scope，不能只依靠兼容推断步骤。
- 不修改 `llm.chat` 内部计费，也不直接调用 transport；测试的模拟传输放在协议边界，避免绕过治理层。
- 不在业务侧调用 `model_governance.begin/execute`，它们是 `llm.chat` 的内部实现；手工调用会重复预留。arena 的 `long_context_calls.id` 仍是其账本内的调用身份，传入 scope 的逻辑步骤建议用稳定的 run/turn/阶段组合（topic、memory、正文分开），不要把重试序号当作新的逻辑步骤。
- writing 的 `evolution_reader.check_request(c, review_id, sending=True)` 经 arena 的现有 check 链复查；`reserve_check(c, review_id, tokens)` 留在原调用 INSERT 前同一个写事务，只检查计划限制，不创建另一条收费记录。全站与计划预留是两个门槛，不能相加称为 token 实耗。证据读取采用 `sending=False`，不占模型额度。

## 统一预算与恢复

`model_governance` 独占全站配置和 `site_model_calls` 账本。配置、预留、结果和用量均在业务数据库中；Drive 模式只经现有确认写入机制，不创建本地业务副本。每个实际发送尝试（含允许的服务端重试）原子占用同一个 UTC 日期的调用次数和 token 预留额度，子系统不能分别获得一份总额度。

预留量采用输入 UTF-8 字节、协议开销和最大输出量的保守计量。它是平台预留上限，不宣称跨供应商 tokenizer/隐藏推理收费的精确账单上限。返回可信用量可记录实际值；缺用量、失败及未知结果保留预留，不能通过重启、失败或切换子系统释放额度。

相同 scope 和请求的已确认结果可复用；正在发送/未知结果不能自动重放。scope 中的账号范围参与身份计算；相同步骤的请求配置发生变化时拒绝复用。未确认保存不能报告成功。业务自己的断点和发布资格检查继续有效，结果缓存不直接进入阅读池。

全站管理员接口提供限额、暂停、脱敏账本和未知结果确认。只允许主管理员会话与 CSRF 写操作；确认必须显式说明可能重复计费，并记录操作者。业务的未知调用记录也要通过其原有恢复流程确认，单独确认一层不绕过另一层保护。不得清零账本以恢复额度。

## 队列与救援

全站模型槽位保持容量有界；互动与后台采用加权轮转，同类 FIFO，后台不会被不断到来的互动任务饿死。不抢占已发送请求；取消/暂停的等待项退出并释放容量。服务端库存预热属于 background，用户立即等待的生成属于 interactive。

独立救援 supervisor 保持独立 HTTP 容量，不查询业务写锁或模型队列；主业务拥塞时仍可查看状态、暂停、按既有确认规则恢复。暂停不阻止已返回结果的持久保存。

## 分工与验收

本分支拥有 `generation_control`、`models.slot`、`llm.chat`、新 `model_governance` 及必要的横向管理入口。arena/writing/download 不应编辑这些实现；其业务模块只接入 scope。schema 通过 `generation_control.SCHEMA` 带入，避免争改各业务 schema。

分阶段验证：跨不同子系统的同一总额竞争、每次重试计数、UTC 换日与重启、未知结果拒绝重放、确认结果复用、账号命名空间、等待后撤销/留出复查、队列公平及取消、Drive 失败不发送/不发布、主业务堵塞时救援可用。所有失败路径配正常任务对照，不通过禁用业务取得通过。

## 第一阶段实现与验证

已实现 `request_scope`、`model_governance` 持久账本和 `llm.chat` 的统一预留；包括旧兼容协议以及四种协议入口。已有持久任务上下文可自动归类；没有任务上下文的即时调用计入总额，但跨重启步骤复用必须由调用方提供稳定 scope。嵌套记忆步骤保留外层账号范围与资格检查。

默认 UTC 每日 1000 次、10000000 token 预留，网页“系统设置 → 模型服务 → 全站模型预算”可调整。`GET /api/admin/model-governance` 返回脱敏摘要及最近 100 条记录；主管理员会话及 CSRF 可 `PUT` 限额/暂停，或 `POST /api/admin/model-governance/<call_id>/acknowledge` 携带 `acknowledge_uncertain:true`。活跃请求不可确认。所有尝试保留预留，不以失败、缺用量或实际值偏小退还；只对可以证明未发送的取消记录免计额度。

模型队列互动:后台为 3:1 的工作保持轮转，同类 FIFO，等待上限 64。取消尚未执行的后台 Future 会释放原租约，不占用后续正常任务容量。运行中的请求仍可保存结果。

阶段性隔离验证：治理/旧自动化停止边界/时段及救援 33/33；协议与 HTTP 边界 12/12（其中 2 项 HTTP 与前组重叠，不相加宣称独立项数）；嵌套范围新增专项通过；Node 治理及相邻设置 8/8。模型和 Drive 均为模拟，真实 loopback 仅验证本机接口。日志在本工作区 ignored `outputs/global-governance-*.log`。最终全量结果见下文，不能以专项通过代替全量验收。

集成注意：新增表为 additive migration。旧代码不会执行全站预算；如下一版要求回滚也保持新治理契约，总控须在发布能力/回滚门禁中登记最低兼容代码，不能把“旧代码能打开库”等同于治理仍然有效。单个主业务进程为调度所有者；不宣称支持多部署共写同一 Drive 数据库。

## 2026-10-07 收尾验收与待办

固定候选 `58734c1`（运行时代码 `419e24c`）：Python 全量 621 项，614 通过、5 失败、1 错误、1 跳过，耗时 747.567 秒；Node 全量 93/93 通过。Python 命令为 `python -B -m unittest discover -s tests`，环境 `STORAGE_BACKEND=local`、`PYTHONPATH=tests`。完整日志为工作区 `outputs/global-governance-full.log` 和 `outputs/global-governance-node.log`。

尚未通过的用例：

- `test_model_groups.Groups.test_waiting_call_and_retry_revalidate_removed_group`：模拟槽位不接受新增 `priority` 参数，产生 TypeError。
- `test_auto_generation.Supply.test_checkpoint_retry_reuses_finished_step_and_quota_survives_restart`：重试后完成数仍为 0。
- `test_auto_generation.Supply.test_invalid_stage_is_not_replayed_and_identical_review_steps_are_separate`：调用状态为 uncertain，预期 rejected。
- `test_auto_generation.Supply.test_uncertain_result_requires_explicit_retry`：明确重试后完成数仍为 0。
- `test_evolution_revocation.EvolutionRevocationSafety.test_rollback_while_waiting_for_model_slot_stops_at_transport_boundary`：调用状态为 uncertain，预期 failed。
- `test_server_safety.SafetyTest.test_cloud_model_test_accepts_settings_and_legacy_urls`：模拟云盘版本为 7，预期 3。

这些问题尚未修复，不能将本分支标为可合并或发布验收通过；后续需区分真实恢复状态回归与新增持久账本导致的测试契约变化，不能通过放宽未知结果保护取得通过。

arena 原 `84bfca4` 的 3/4 已由固定 `679e954` 原样 4/4 关闭；最终页面候选为修复内联语法的 `6ffef3d`。配合 writing `1c273e5`、resource `58734c1`，原样后端组合 28/28、额外真实槽位/回调观察 2/2、新 HTTP 用户流程 2/2、页面 3/3 及独立内联脚本执行通过。总控随后明确 writing 夹具固定点为 `8ea834a`，与 `1c273e5` 仅差文档；按 `58734c1 + 8ea834a + 6ffef3d` 精确组合再跑接入 17/17、零跳过。实现方追加的桌面及 390×844 浏览器证据已核对并注明来源与边界，未重复执行。保留的全量失败和 Drive 自动恢复缺口未因此关闭。完整 SHA、组合树和验收边界见 `LONG_SUPPLY_INDEPENDENT_REVIEW.md`。

Drive 临时故障自动重试和恢复状态机尚未实施，不包含在本次功能交付中。复用结果的计费元信息、历史未知调用的独立查询也仍待后续。当前提交只交付现有治理与审查工作，不修改版本号、标签或 Release；正式合并与发版由总控负责。

## 后续 Drive 恢复与多计划边界

上述收尾记录是 `58734c1` 阶段的历史状态。Drive 自动恢复已于独立提交 `71fde45` 实施，原有存储/授权/并发/账号回归 74/74、新增恢复与离线 HTTP 16/16、Node 95/95；细节、未验证范围及取消限制见 `DRIVE_AUTOMATIC_RECOVERY.md`。没有据此关闭原六项全量失败/错误。

人工 AI 多计划仍按原持久 task、服务端 owner、`case_id:stage` 组成 scope；计划版本不更换已有任务的调用身份。一个账号全站只能有一份活动、failed 或 uncertain 库存，归原计划所有，不得由其他计划收编改模型。领取仅复用已确认结果，不创建模型调用，不重记费用。

计划额度复查与 `blind_calls` 本地预留在同一个 Drive 确认事务内；全站账本只由 `llm.chat` 内部写入。各层预留不能相加称为实际费用。等待、取得槽位、发送前均复查原计划启用和归属；计划更改只影响新任务。

按 arena 最新收紧方案：取消 unknown 保留 `blind_calls` 的 sending/uncertain、原 task/case 和账号占用，只停止后续发送；即使有局部确认，也不得将局部或全站记录改成 acknowledged/succeeded。重新保存本计划或其他计划目标不能新建任务或 operation；账号 optout 与取消意图一起持久保存，不能只凭内存线程不存在释放占用。

仅显式恢复原任务可沿用原身份走原两层门禁；全站 unknown 的风险确认仍走独立主管理员与 CSRF 接口。DB 写事务与进程活动检查的既有锁序保持 DB → 活动锁，禁止持活动锁再等待 DB。无本机活跃调用是风险确认的必要条件，绝非远端已结束、未收费或结果已确认的证明。确认可能重复计费不退款、不补造成功文本，不自动触发发送。

全站门禁目前按 operation 身份查询，不能自动拦截换了 task/case 的新 operation。因此业务持久账号占用是必要前提，不能以“新任务仍会经过 llm.chat”代替该约束。多计划固定 SHA 尚未交付；这些是接入契约，不是其代码或测试已通过的结论。

后续已按 resource `71fde45b6073f0ea379b37bf7c0c5bb2c084defd` + writing `8ea834a81ba912ad5f81dd89810a66aca2f64510` + arena `7457c0804291133f5d5966b35df89c920ab38d04` 原样组合，独立多计划真实资源接入 3/3、Drive 交叉回归 3/3、页面执行 9/9。包括两计划共享一次全站额度、嵌套身份不重复收费、unknown 取消仍占用且局部恢复不绕全站门禁、槽位后停用零发送和其他计划正常对照。具体证据及尚未完成的完整浏览器链路见 `LONG_SUPPLY_INDEPENDENT_REVIEW.md`；不据此关闭旧全量六项失败/错误。

## 最新收尾：本方三项旧阻塞已关闭

修复固定为 `bcdbfbbde188f3fbc4b7f7b35f59e4cbc0646e81`，只改测试。两个旧 slot 替身换为真实生产队列，验证删除分组及回滚后零发送、账本和上下文正确；模型测试以精确确认预留/结果两次写入替代过时的“Drive 版本不变”假设，并断言其他表完全不变、预留保存失败零发送。

与 writing `8ea834a`、arena `7457c08`、workspace `1b8bdd3` 固定组合的三个相关模块 **36/36、零跳过**；工作台真实 schema 与 HTTP 独立验收 **3/3**。剩余三项 auto_generation 由 writing 负责，本轮尚未纳入其修复；不能把旧六项全部视为仍未解决或全部已解决。精确 SHA、原样失败、修复证据及浏览器缺口见 `RESOURCE_BLOCKERS_REVIEW.md`。
