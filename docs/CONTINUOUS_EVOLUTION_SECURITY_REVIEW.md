# 连续演进安全差异审查与修复复验

## 当前结论：b766cdc 的三项具体阻断已修复

固定复验提交：`b766cdc95dfef8b860df49c70b091344026ae3cd`。使用该提交的原样 `git archive`，无运行代码覆盖或补丁；只在本审查目录执行。

原三项复现保持，增加正常对照后 **5/5 通过**：

| 检查 | 固定修复提交的独立观测 |
|---|---|
| 长篇 training 重用封存留出 | 训练记录 0；未发送提议；提议中无留出内容 |
| 回滚后已排队演进 | 新增模型调用 0；任务停止，状态为 failed |
| 普通管理员重新启用回滚写法 | HTTP 403；发布保持 rolled_back；不可生成 |
| 普通未回滚写法状态管理 | HTTP 200；仍可生成 |
| 未回滚的发布写法与排队演进 | 正常生成成功；新一轮 4 次模型调用，运行 succeeded |

另外独立运行 `test_continuous_evolution test_evolution_feedback test_evolution_revocation test_prompt_evolution_safety`：**23/23 通过**，覆盖原演进流程、预算与未知调用保护、模型并发等待期间回滚、新封存留出的发送前核验等相关边界。两组测试有重叠，不合计为 28 个独立场景。

日志：`outputs/security-evolution-b766cdc-probes.log`、`outputs/security-evolution-b766cdc-regression.log`。正常对照在旧基线 49dbdaa 也已通过，日志 `outputs/security-evolution-positive-baseline.log`。

本轮三项具体发布阻断可关闭，未发现这次修复通过整体禁用正常功能来规避断言。该结论不替代最终集成 SHA 的全量发布门禁，也不扩展为对任意改写或近重复书籍的隔离证明。

父提交 `d9c9498` 是 49dbdaa 与 29fd821 的依赖合并；本审查没有将其合入功能分支，没有重复应用父提交。集成按总控安排挑选 `b766cdc`。

## 49dbdaa 原始阻断记录

审查提交：`49dbdaa9879b93ca6e910050785ce74cde90c059`。仅在本目录导出的隔离副本执行；没有修改集成目录、运行代码、版本或 main。

新增模块原有定向测试 16/16 通过，但以下三个新增边界断言均失败。修复应由写作负责人完成，本分支只交付复现脚本。

## 复跑

在任意目录用 Python 执行（候选目录必须包含 49dbdaa 的代码与测试 fixture）：

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONIOENCODING='utf-8'
python -B tools/review_continuous_evolution_security.py --checkout '候选源码的绝对路径' -v
```

脚本只从候选读取模块；关闭字节码写入，每例使用临时数据库、临时凭据和模拟模型。不会访问真实模型、Drive 或生产数据库。脚本不应用补丁。原三项安全断言保持不变，另有两项正常对照：修复前预期 3 个失败、2 个通过，修复后应为 5 个通过。可以在命令末尾指定 `SafetyProbes.<方法名>` 单独执行。

正常对照为 `test_unrevoked_release_still_generates_and_queued_evolution_runs` 与 `test_normal_strategy_status_api_remains_usable_by_secondary_admin`：未回滚的发布写法须可制定生成计划、执行生成、启动新的排队演进；普通写法的合法管理员状态更新须继续返回 200 并允许生成。两项在 49dbdaa 基线均通过，防止通过禁用全部功能让负向测试假通过。

依赖的原有 fixture 是候选的 `tests/test_continuous_evolution.py::ContinuousEvolution` 与 `tests/test_evolution_feedback.py::FeedbackContracts.seed_reviews`。后者仅负责构造符合长篇评审表结构的匿名双侧评分；不替代权限接口验证。

## 1. 普通管理员通过通用接口恢复已回滚版本

- 涉及代码：`evolution.py:378–390`、`server.py:1506–1510`、`llm.py:386–390`（均为 49dbdaa）。
- 脚本方法：`test_rollback_cannot_be_undone_by_generic_secondary_admin_status_api`。
- 前置流程：模拟生成候选，批准、发布，再调用现有 rollback；创建一个非主管理员的普通管理员，真实 HTTP 登录。
- 请求：`POST /api/admin/variants/{发布的 variant_id}/status`，JSON `{"status":"approved"}`；携带普通管理员登录 Cookie 与其合法 CSRF。
- 前置数据库状态：

```sql
-- rollback 后，此发布为 rolled_back，此写法为 rejected。
SELECT r.status AS release_status, v.status AS variant_status
FROM evolution_releases r JOIN variants v ON v.id=r.variant_id
WHERE r.id=:release_id;
```

实际请求返回 200；发布记录仍是 `rolled_back`，但写法变回 `approved`，`llm.generation_plan` 接受 1 个新的生成项。预期：通用状态接口不能恢复被演进回滚的版本，任何后续生成入口也不能仅根据可改写的 `variants.status` 放行。

原因：回滚只修改通用状态，而通用接口不检查回滚记录和演进权限。建议保留不可被普通状态更新抹去的回滚约束，并在生成入口核验；另建版本与重新审批应走明确流程。

## 2. 回滚没有停止已排队的演进任务

- 涉及代码：`evolution.py:387–390`、`evolution_runtime.py:33–49`、`evolution_worker.py:105`。
- 脚本方法：`test_queued_evolution_stops_using_a_rolled_back_baseline`。
- 前置流程：发布一个新写法；把连续演进的 `base_variant_id` 配为该写法，新增开发反馈并 enqueue；此时回滚该写法的发布，再执行下一次 `worker.tick()`。
- 对应网页接口为 `PUT /api/admin/evolution/continuous`（选择基线并启用）和 `POST /api/admin/evolution/releases/{release_id}/rollback`（`{"reason":"review regression"}`）；排队和 tick 在隔离脚本中直接调用原服务，以固定操作时序。
- 关键数据库前置状态：

```sql
-- 回滚后，引用该 parent 的演进 run 仍为 queued。
SELECT r.id, r.status, e.parent_variant_id, v.status AS baseline_status
FROM evolution_runs r
JOIN evolution_candidates e ON e.id=r.candidate_id
JOIN variants v ON v.id=e.parent_variant_id
WHERE e.parent_variant_id=:rolled_back_variant_id;
```

实际新增 4 次模型请求，运行最后为 `succeeded`；预期请求次数为 0。回滚仅取消 `jobs`，没有撤销相关 `evolution_runs`；演进请求仅检查自己的运行状态、循环开关和模型配置，没有核验当前基线是否仍获批准、其发布是否回滚。需在排队任务启动及每个新请求前检查，覆盖正在等待模型并发槽位的任务。

## 3. 长篇 training 反馈绕过另一模块的留出封存

- 涉及代码：`evolution_feedback.py:34,51,138–142`。
- 脚本方法：`test_long_context_training_cannot_reuse_sealed_evolution_holdout`。
- 前置：用原服务封存情境为演进留出集（`POST /api/admin/evolution/datasets/holdout`，`{"premise_ids":[pid]}`，随后批准数据集）。该情境文字为合成的 `HOLDOUT_SECRET`，书籍为 `unseen-book`。
- 再构造长篇 training 对照，以同一文字作为 source/context，两个 run 同一 source_digest、comparison_id、model_snapshot，已发布且两侧第一章 `succeeded`，有读者绑定 issue、四维 4 分、匹配的非空 ballot 和 voted_at。具体 INSERT 由上述 `seed_reviews` fixture 执行，digest 使用实际 SHA256。
- 关键前置值：

```sql
-- 全局演进留出确实已经封存。
SELECT d.source, d.status, p.source AS book, p.text
FROM evolution_datasets d
JOIN evolution_cases e ON e.dataset_id=d.id
JOIN premises p ON p.id=e.premise_id
WHERE d.source='holdout';
SELECT book, purpose FROM book_usage WHERE purpose='holdout';
-- 同一原文又出现在长篇 training 记录中。
SELECT id, source_digest, json_extract(request,'$.split') AS split
FROM long_context_runs;
```

实际 `collect()` 返回 2 条 training 记录，worker 向候选提议模型发送的消息包含 `HOLDOUT_SECRET`。预期应拒绝这些记录或拒绝建立跨用途关系，不能把封存留出正文送入候选改进。

原因：`collect()` 计算了全局留出书籍 `excluded`，只传给标准评分和对战适配器；长篇适配器仅排除 `long_context_runs` 自己的 evaluation source_digest，没有与演进/实验全局封存身份关联。应统一可信来源标识及留出排除，不能把缺失来源关系的记录直接视为可训练。该复现不声称普通读者能修改 split，也不要求实现通用语义近重复检测。

## 证据与收尾范围

在 49dbdaa 上，三个实际观测分别是：`HTTP 200 / release rolled_back / generation_items=1`、`new_model_calls=4`、`training_records=2 / holdout_in_proposal=true`。

原始日志位于审查目录 `outputs/security-evolution-probes.log`，原有模块测试日志为 `outputs/security-evolution-existing-tests.log`。修复后仅复核这三个边界及相关演进回归，不重跑无关账号模块，不以原有 16 项通过掩盖新增失败。
