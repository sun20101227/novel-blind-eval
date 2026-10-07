# 自动供稿与全站治理阻塞收尾

2026-10-07，分支 `codex/auto-generation-governance-repair`。本次只修改经协调授权的 `model_governance.py`、`generation_control.py`、`llm.py` 三处业务实现，以及回归和交接资料；无新 schema、路由或前端功能。

## 精确基底

| 组件 | 固定提交 |
| --- | --- |
| resource | `71fde45b6073f0ea379b37bf7c0c5bb2c084defd` |
| writing | `8ea834a81ba912ad5f81dd89810a66aca2f64510` |
| arena | `7457c0804291133f5d5966b35df89c920ab38d04` |

原样组合提交 `9b2752551285fcb8a044caa022c9b39ac53ba9d1`，树 `3df0093d72cad8a87e1409c1ef920a58315b2ead`。从该树导出 610 个文件并记录 SHA256 后运行原测试，三项均按原断言失败。修复分支从此组合创建，仅另外合并 origin/main 的协调板更新；未修改资源或总控的工作区。

`bcdbfbbde188f3fbc4b7f7b35f59e4cbc0646e81` 是资源另三项旧阻塞的测试修复，只改 `test_evolution_revocation.py`、`test_model_groups.py`、`test_server_safety.py`，与本补丁没有文件重叠；不是本次运行的基底，未将其结果混入本次统计。本次修复可由总控在上述三方依赖之上单独 cherry-pick。

## 原三项与真实缺陷

| 原测试 | 原因与最小修复 |
| --- | --- |
| `test_checkpoint_retry_reuses_finished_step_and_quota_survives_restart` | 第四次调用已由本地窗口预留，发送前 guard 又按“需新预留”判断满额，导致少发一次。为已预留检查增加明确参数，只略过重复配额比较；取消、时段、计划 revision、资格与全站预算仍检查。原测试保留完成 1、物理调用 4、窗口累计 4 的断言。 |
| `test_invalid_stage_is_not_replayed_and_identical_review_steps_are_separate` | `usage=None` 导致保存已返回结果时 AttributeError，制造 sending/uncertain。缺少用量现在保留 actual_tokens=NULL 和保守预留，正文仍确认保存。校验拒绝时，两层账本同一事务记 rejected，保留原正文和额度，避免全站成功缓存反复返回已拒绝正文；不同审稿阶段仍有独立 operation。 |
| `test_uncertain_result_requires_explicit_retry` | 旧测试只有本地确认，全站 unknown 正确阻止重发。测试改走真实主管理员登录、CSRF 与全站 acknowledge HTTP，再重试原任务；不直接改状态、不 mock 全站门禁。 |

另外，新增回归证明本地预留后、真正模型传输前抛出的资格校验错误会误记 unknown。将本地预留和最终检查移到全站 `before_send` 边界；此时失败记全站 not_sent、本地 failed，不释放本地保守预留。只有真正进入传输后结果不明仍记 unknown。

未知确认回归明确断言：仅本地确认后零新请求，全站完整账本不变，重连后仍阻断；缺确认字段 400、缺 CSRF 403；主管理员确认不触发模型请求、不退还配额且记录操作者；恢复后 3 个正常阶段完成，全站和窗口均保留首次未知尝试，共 4 次累计。

## 回归与正常对照

全部使用临时账户/数据库、fake Drive 和合成模型传输；保留真实 `llm.chat`、scope、队列、两层账本、持久化与权限实现。测试不绕过全站 unknown，也不清空计费记录。

- 原样固定组合三项：**0/3**，原失败完整复现，见 [原日志](evidence/auto-generation-governance/original-three-before.txt)。新增缺用量、双层额度、拒绝缓存、发送前拒绝四项也在未修运行时失败，见 [边界日志](evidence/auto-generation-governance/boundaries-before.txt)。
- 最小修复后，自动供稿 23 项 + 新边界 4 项 + 全站治理 17 项共 44 项：**42 通过、2 项旧文案断言失败**，原三项与新增四项均通过，见 [首次专项日志](evidence/auto-generation-governance/regression-first.txt)。
- 两项清理边界失败在原样固定组合上同样复现，见 [固定基底对照](evidence/auto-generation-governance/cleanup-baseline.txt)。新 Drive 恢复器先返回“云盘正在完成已有任务”，旧测试只匹配“后台请求尚未结束”。测试兼容两种忙碌文案，并新增内存数据库未替换、远端版本不变、存储仍 ready 的断言；Drive/队列释放前等待条件完整保留。
- 两项清理边界复验 + Drive 已应用结果复用、不明写入仍阻断、离线权限与 CSRF 三项：**5/5**，见 [最终增量日志](evidence/auto-generation-governance/cleanup-drive-after.txt)。
- 因此本次覆盖 **47 个不同测试，分批最终均通过，零跳过**；不将首轮 44 项称为一次性全通过。原三项已关闭。Python 语法及 `git diff --check` 通过。未重跑全仓发布门禁。

正常对照包括：确认 preparation 不重付；全站一次额度耗尽后提高至三次，在同一窗口与 run 复用准备步骤并完成；恰好用完三次本地额度仍完成最后一步，第四次被拒；已拒绝 outline 显式重试后五个正常阶段完成；发送前拒绝后原任务正常恢复；真实 unknown 保留额度和身份后经两层确认恢复；Drive 已应用结果不新增计费，未应用结果继续 unknown。

复验命令（`STORAGE_BACKEND=local`、`PYTHONPATH=tests`、`PYTHONIOENCODING=utf-8`）：

```text
python -B -m unittest test_auto_generation test_auto_generation_governance test_model_governance -v
python -B -m unittest test_auto_generation.Supply.test_failed_waits_for_drive_and_pool_cleanup_before_reconnect test_auto_generation.Supply.test_finished_waits_for_drive_and_pool_cleanup_before_reconnect test_storage_recovery.RecoveryTest.test_automatic_reconciliation_reuses_applied_model_result_without_new_charge test_storage_recovery.RecoveryTest.test_automatic_reconciliation_keeps_unknown_model_result_blocked test_storage_recovery.RecoveryHttpTest.test_offline_cancel_keeps_admin_and_maintenance_access_with_csrf -v
```

## 先前浏览器交付：另一个独立补丁

固定 SHA：`2764c796bd382d0718765f3226c4b7319c5df756`，已推送 `codex/evolution-human-loop`。总控已合 `8ea834a` 后，只需另取 `2764c79`，无需重复 cherry-pick 旧父提交。

该提交相对 `8ea834a` 的业务增量只有 `evolution_worker.status` 返回已有 checkpoint 的 plan_id；前端增量为 `static/evolution-plans.js`、`static/model-evolution.html` 的已有 API 操作面板，以及 `static/continuous-evolution.js` 排除计划运行。另有三份回归测试、验收文档、三张截图及协调行。`8ea834a..2764c79` 中的其他提交仅是验收/协调文档，无额外业务修复。此次自动供稿分支没有混入该前端补丁。

浏览器工具早先点击/按键无效的问题已用受支持的 AX 键盘交互完成验证：页面创建甲乙、暂停甲而乙不受影响、恢复甲、甲 3/3 新票批准但未启用、乙仍 0/3、普通管理员只读。对应 Python 11/11、Node 12/12，console error 为空；证据见该提交的 `docs/EVOLUTION_USER_ACCEPTANCE.md`。本次没有继续扩展页面，也没有把旧浏览器截图算作新固定组合的完整浏览器验收。
