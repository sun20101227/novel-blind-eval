# 人工 AI 库存配置页补齐

公共库存版的当前配置与统计说明见 [PUBLIC_INVENTORY_UI.md](PUBLIC_INVENTORY_UI.md)。目标账号选择已改为全站公共目标与独立生成并发上限；下文为旧单计划版本的历史记录。

本文记录 `385ab77` 的单计划 UI 修复；后续独立多计划实现与最新接口见 [HUMAN_AI_MULTI_PLANS.md](HUMAN_AI_MULTI_PLANS.md)。

入口为 `/human-ai-inventory#inventoryForm`。此提交仍为全站单一计划，页面明确说明保存是更新配置，不提供虚构的新增多计划入口；独立多计划按 `HUMAN_AI_MULTI_PLAN_DESIGN.md` 后续实施。

生成模型从管理员模型目录选择；已失效绑定保留显示，不静默替换默认模型。显示实际已保存生成模型，以及系统当前默认 analysis / generation 提炼模型。生成模型在保存时冻结供新任务使用；提炼模型目前在选取每份原文时冻结，不支持本页单独指定。修改配置不重写已存在 ready/unknown 任务和样本的两种模型快照，也不清账或自动重发。

GET/PUT `/api/admin/human-ai/inventory` 增加 `can_edit`；主管理员登录会话可以写，普通管理员只读。原后端权限及 CSRF 检查保持。状态增加 `plan_mode=singleton`、`service_state`、`extraction={model,available}`、最近最多 50 项 `tasks`（账号、阶段、状态、错误编号、任务模型、修订和时间）。不返回隐藏提示、原文或模型密钥。服务状态区分停用、全站暂停、存储等待、调度器未启动、时段和预算。

页面每 5 秒刷新库存和阶段，保留未保存表单；保存期间锁定表单，过期读取响应不得覆盖保存结果，离开页面由 App 生命周期停止轮询。

验收使用临时库、合成模型及真实 HTTP/worker，覆盖配置启用后无人 warm 也自动生成、领取后有界补货、重复领取幂等、权限、预算、移除目标时停止发送、修改配置后保留 ready/unknown 与原模型/账本。页面脚本测试覆盖实际提交事件、错误恢复、只读权限、模型选项、状态转义、保留编辑和迟到响应。浏览器修复后端到端仍受已记录 IAB 模态阻塞影响，未声明通过。未写生产数据或调用付费模型。

本次定向结果：Python `test_human_ai_inventory` 与 `test_arena_user_journeys.InventoryJourney` **8/8**；Node `human-ai-inventory.test.cjs` **5/5**；`git diff --check` 通过。未重跑全量。
