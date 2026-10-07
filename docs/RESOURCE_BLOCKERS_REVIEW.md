# 三项资源阻塞修复与工作台真实 schema 增量验收

2026-10-07，本轮只处理总控指定的三项资源回归与工作台 `1b8bdd3`，不增加产品范围。修复固定提交 **`bcdbfbbde188f3fbc4b7f7b35f59e4cbc0646e81`**，仅修改测试，未放宽运行时门禁或 unknown 判定。

## 原样复现与根因

原样组合：resource `71fde45b6073f0ea379b37bf7c0c5bb2c084defd` + writing `8ea834a81ba912ad5f81dd89810a66aca2f64510` + arena `7457c0804291133f5d5966b35df89c920ab38d04` + workspace `1b8bdd328ca48408badc4c80ec9475f8f402be2e`。树 `a46d797a68b57dbd5870f691694a8920cf43c57f`，616 个导出文件与 archive 核对，只有协调文档冲突保留双方行。

原样运行三个指定用例：**2 失败、1 错误，3.005 秒**，日志 `outputs/resource-three-original-1b8bdd3.log`。

| 用例 | 原因 | 最小修复与证据 |
|---|---|---|
| `test_model_groups.Groups.test_waiting_call_and_retry_revalidate_removed_group` | 旧 `waiting_slot()` 不接受 `priority/check`，请求在替身处 TypeError，尚未验证真实队列 | 移除槽位替身，持有真实互动槽位，让后台请求确实进入生产队列后删除分组；零发送、零全站预留，名额及排队票据释放。保留限流后删组仅一次发送的检查，并增加健康分组成功对照；全站状态为 failed/succeeded，无 unknown |
| `test_evolution_revocation.EvolutionRevocationSafety.test_rollback_while_waiting_for_model_slot_stops_at_transport_boundary` | 同一类旧槽位替身 TypeError；演进层保守记 unknown，原测试实际未执行回滚 | 使用真实队列，核对等待中局部账本 sending、全站尚未预留；回滚后在名额仍占用时线程退出、零发送，局部 failed、checkpoint failure=revoked、无 sending/uncertain；线程上下文恢复且健康请求随后成功。不通过更改 unknown 语义放行 |
| `test_server_safety.SafetyTest.test_cloud_model_test_accepts_settings_and_legacy_urls` | 全站治理令两次真实模型测试各增加两次必要持久写；旧断言要求 Drive 版本完全不变 | 精确断言版本增加 4，并解析实际确认的每份 Drive SQLite：顺序必须 sending/succeeded/sending/succeeded；发送前已有非零额度预留，HTTP 成功前结果已确认；恰好两个调用 ID，其他所有业务表不变。新增预留保存失败时 HTTP 503、零传输且远端数据/版本不变的反向对照 |

最后一项不是把版本检查改成“大于等于”或忽略写入次数；新增写入的阶段、内容及唯一变更表均有独立断言。

## 修复后的精确组合

| 组件 | SHA |
|---|---|
| resource（含 Drive 恢复与本次测试修复） | `bcdbfbbde188f3fbc4b7f7b35f59e4cbc0646e81` |
| writing | `8ea834a81ba912ad5f81dd89810a66aca2f64510` |
| arena | `7457c0804291133f5d5966b35df89c920ab38d04` |
| workspace | `1b8bdd328ca48408badc4c80ec9475f8f402be2e` |

树 **`d5febe7b9d5d8ae501c7473c1c022bde90e2e79b`**，隔离副本 `outputs/workspace-combination-bcdbfbb`，618 个导出文件逐字节校验及 SHA256 清单位于 `fixture-manifest.json`。未修改他人 worktree、产品候选程序或发布文件。

在此固定副本执行 `python -B -m unittest test_model_groups test_evolution_revocation test_server_safety -v`：**36/36，零跳过，34.083 秒**。日志 `outputs/resource-three-modules-bcdbfbb.log`。三项原阻塞在此组合关闭；本地开发阶段的四项最小验证不与这 36 项重复相加。

## 工作台真实 schema / HTTP 验收

新增独立 `tools/review_workspace_inventory.py` 在上述四方组合 **3/3，零跳过，6.303 秒**。使用真实 `db.init`、账号库、Store.commit、生产路由与聚合函数；合成记录保存到隔离 fake Drive，未 mock 库存 API 返回值。

- 普通池 4 篇 AI 文章、5 种同题不同方案配对；真人锚点、作废文本不混入。普通任务 completed/generating/uncertain/unknown 各 1，独立于后两类。
- 56 份 ready 且输出匹配、尚未领取的库存：所有计划 54，默认计划 2（属于 54 的子集），其他准备 2；一个计划有 51 份历史记录，不受最近 50 项列表截断。旧新关联共存、重叠目标账号、归档计划、历史 case 重用均按唯一 task_id 统计，不按账号或 case 再聚合。
- 60 个 completed 状态任务不等于 56 份库存：已领取、缺输出、目标不匹配或已经发题的 ready 记录不算可领取准备量。uncertain 与未知状态各单列 1；两个管理员各自的个人准备量为 55 与 1，不泄露彼此身份或正文。
- 长篇为 2 个对照组、5 个生成版本、1 个独立版本、8 章累计；仅 1 组完整完成，另一组虽标 finished 但缺成功章节，列 unknown。评分行不变成库存，两个对照版本不计为两本书。
- 真实 GET `/workspace`、`/jobs` 均加载库存组件并指向 `/human-ai-inventory#inventoryForm`；带 `?plan={id}` 的实际页面和计划接口均可达。普通读者被拒绝，普通管理员可读但不可改计划，主管理员可编辑；无读者身份的管理密钥只返回管理总量、个人区域为 no_reader。
- 统计 GET 不调用业务写连接、不增加 Drive 版本；慢写期间返回旧的已确认数量，写入成功后才出现新数量。仅一张多计划表存在时该类 unavailable、另两类正常；两张表均不存在时明确 singleton，不执行迁移；Drive 故障返回 503，不用伪 0 掩盖。
- 响应中无正文、提示、来源、模型名称或账号 ID。

日志 `outputs/workspace-inventory-bcdbfbb-independent.log`。工作台单一页面文件 `workspace-inventory.test.cjs` **5/5、零跳过**（`outputs/workspace-inventory-bcdbfbb-page.log`）；没有重复作者页面全量。

## 剩余范围

原 resource 全量六项失败/错误中，本方三项已关闭。另三项 `test_auto_generation` 恢复/状态回归由 writing 处理，**本轮 writing 固定点仍为 8ea834a，未收到或纳入其后续修复，不宣称已关闭**。全仓最终组合测试仍归总控。

工作台 `1b8bdd3` 已明确固定并完成上述真实 schema 增量验收，旧报告“尚无工作台 SHA”已过期。实现方工作台四视口/计划链接/只读/草稿浏览器证据使用合成接口，本方没有冒称其为真实后端浏览器端到端通过。人工 AI 多计划完整浏览器旅程仍有既有模态点击超时缺口；本方路由 HTTP 检查不是浏览器视觉验收。

Drive 自动恢复固定实现仍为 `71fde45`，已包含于本轮 resource；本轮不新增模型调用逻辑、存储逻辑、版本号、标签或 Release，也未进行生产 Drive、真实付费请求或生产升级。
