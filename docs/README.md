# 文档索引

`docs/` 里的文件按用途分成三类。先看「使用与运维」；「设计与契约」给改代码的人；「验收与审查记录」是某次交付的留档，只反映写作当时的状态，不代表当前行为。

文件暂不搬目录：协调板、发布说明和其他分支里有大量相对链接，搬动会让并行开发的分支冲突。新增文档时请在本页登记到对应分类。

## 使用与运维

| 文档 | 内容 |
|---|---|
| [INSTALL.md](INSTALL.md) | Linux 服务器部署与网页管理 |
| [云盘部署.md](云盘部署.md) | 个人 Google Drive 存储与网页维护 |
| [ACCOUNT-STORAGE.md](ACCOUNT-STORAGE.md) | 云盘故障期间的账户服务、账户卷备份 |
| [ACCOUNTS-CLOUD.md](ACCOUNTS-CLOUD.md) | 账号、邮件与存储模式 |
| [ADMIN-API.md](ADMIN-API.md) | 管理员 API 密钥 |
| [USER-UPLOADS.md](USER-UPLOADS.md) | 用户上传、来源记录与个人 API |
| [MODEL-SERVICES.md](MODEL-SERVICES.md) | 分组模型与自动供稿 |
| [AUTOMATIC-TASKS-UI.md](AUTOMATIC-TASKS-UI.md) | 多自动任务：配置一次后按计划运行 |
| [AUTOMATION.md](AUTOMATION.md) | 自动上传与提示词迭代协议 v1 |
| [FANQIE-BRIDGE.md](FANQIE-BRIDGE.md) | POf-L 下载器 TXT 导出目录桥接 |
| [FANQIE-PUBLIC-RANK.md](FANQIE-PUBLIC-RANK.md) | 番茄公开榜单（仅发现） |
| [DOWNLOADS.md](DOWNLOADS.md) | 平台内批量下载（So Novel） |
| [DOWNLOAD-DISCOVERY.md](DOWNLOAD-DISCOVERY.md) | 热门来源发现：配置与运维 |
| [RECOVERY_DIAGNOSTICS.md](RECOVERY_DIAGNOSTICS.md) | 恢复、任务诊断与运行日志 |
| [RUNTIME_RESCUE.md](RUNTIME_RESCUE.md) | 有界运行时与独立救援 |
| [SELF_EVOLUTION_OPERATIONS.md](SELF_EVOLUTION_OPERATIONS.md) | 管理员操作：离线策略候选评测 |
| [LONG_CONTEXT_ARENA.md](LONG_CONTEXT_ARENA.md) | 长篇生成与逐章盲评 |
| [PLOT_LOGIC_LEADERBOARD.md](PLOT_LOGIC_LEADERBOARD.md) | 剧情与逻辑评测榜单 |
| [TRAINING.md](TRAINING.md) | 用导出数据训练模型 |
| [RELEASE_COORDINATION.md](RELEASE_COORDINATION.md) | 发版协调板（多对话协作必读） |

## 设计与契约

| 文档 | 内容 |
|---|---|
| [RESOURCE_GOVERNANCE_CONTRACT.md](RESOURCE_GOVERNANCE_CONTRACT.md) | 跨子系统资源治理契约 |
| [ADMIN_KEY_AUTHORITY.md](ADMIN_KEY_AUTHORITY.md) | 管理员密钥权限、执行前重验与受保护页面契约 |
| [ADMIN_KEY_WEB_ACCESS.md](ADMIN_KEY_WEB_ACCESS.md) | 管理员密钥网页接入、站内切换与清除边界 |
| [QUICK_SETUP_SAFETY.md](QUICK_SETUP_SAFETY.md) | 快速配置测试成功后切换用途与分组复用 |
| [TRUNCATED_WRITING_CONTINUATION.md](TRUNCATED_WRITING_CONTINUATION.md) | 已确认截断正文续写、预算与未知结果保护 |
| [DRIVE_CREATE_IDEMPOTENCY.md](DRIVE_CREATE_IDEMPOTENCY.md) | Drive 创建身份预留、写入核对与恢复限制 |
| [AUTO_WRITING_OBSERVABILITY.md](AUTO_WRITING_OBSERVABILITY.md) | 自动写作监控、容量与恢复边界 |
| [CHECKPOINT_TEST_DRAIN.md](CHECKPOINT_TEST_DRAIN.md) | 任务终态与后台资源释放边界 |
| [CONTINUOUS_EVOLUTION.md](CONTINUOUS_EVOLUTION.md) | 连续演进交接 |
| [EVOLUTION_HUMAN_LOOP.md](EVOLUTION_HUMAN_LOOP.md) | 多计划持续演进与候选真人复评契约 |
| [EVOLUTION_RELEASE_GATES.md](EVOLUTION_RELEASE_GATES.md) | 模型自进化发布前门禁 |
| [SELF_EVOLUTION_EVALS.md](SELF_EVOLUTION_EVALS.md) | 离线策略候选评测 |
| [DESKTOP_PROMPT_SYNC.md](DESKTOP_PROMPT_SYNC.md) | 桌面账号授权与正式提示词同步 |
| [NAMED_AUTOMATIC_TASKS.md](NAMED_AUTOMATIC_TASKS.md) | 具名长篇自动任务 API |
| [LONG_ARENA_SUPPLY_CONTRACT.md](LONG_ARENA_SUPPLY_CONTRACT.md) | 新对照生成、真人复评与自动供给契约 |
| [LONG_CONTEXT_SCORE_DASHBOARD.md](LONG_CONTEXT_SCORE_DASHBOARD.md) | 长上下文评分仪表盘 |
| [HUMAN_AI_INVENTORY.md](HUMAN_AI_INVENTORY.md) | 人工 AI 服务端库存计划 |
| [PUBLIC_SERVER_INVENTORY.md](PUBLIC_SERVER_INVENTORY.md) | 公共库存、逐读者评测、全站目标与旧记录迁移契约 |
| [PUBLIC_INVENTORY_UI.md](PUBLIC_INVENTORY_UI.md) | 公共库存页面字段、目标与并发配置及验证记录 |
| [HUMAN_AI_MULTI_PLANS.md](HUMAN_AI_MULTI_PLANS.md) | 人工 AI 独立库存计划 |
| [HUMAN_AI_MULTI_PLAN_DESIGN.md](HUMAN_AI_MULTI_PLAN_DESIGN.md) | 人工 AI 多计划方案 |
| [HUMAN_AI_PREPARATION.md](HUMAN_AI_PREPARATION.md) | 人工 AI 对战准备任务 |
| [HUMAN_AI_PRIVATE_ITERATION.md](HUMAN_AI_PRIVATE_ITERATION.md) | 人工 AI 私人对照与迭代边界 |
| [WORKSPACE_INVENTORY.md](WORKSPACE_INVENTORY.md) | 工作台与任务页库存口径 |
| [DRIVE_OUTAGE_ACCOUNT_ACCESS.md](DRIVE_OUTAGE_ACCOUNT_ACCESS.md) | Google 故障时的页面、账户与救援入口 |
| [ACCOUNT_MANAGEMENT_COMPLETE.md](ACCOUNT_MANAGEMENT_COMPLETE.md) | 账户管理与安全恢复 |
| [ACCOUNT_MANAGEMENT_UI.md](ACCOUNT_MANAGEMENT_UI.md) | 账户管理入口与前端恢复 |
| [MOTION.md](MOTION.md) | 界面动效 |
| [IMPROVEMENT_PLAN_20261011.md](IMPROVEMENT_PLAN_20261011.md) | 收敛改进计划：已完成项和待设计项 |

## 验收与审查记录（留档）

| 文档 | 内容 |
|---|---|
| [RELEASE_COMBINATION_ACCEPTANCE.md](RELEASE_COMBINATION_ACCEPTANCE.md) | 四方固定组合全量、管理员密钥与失败快速配置独立验收 |
| [PUBLIC_STOCK_ACCEPTANCE.md](PUBLIC_STOCK_ACCEPTANCE.md) | 公共库存改造独立验收标准、基线与组合证据 |
| [FRAGMENT_QUOTA_ACCEPTANCE.md](FRAGMENT_QUOTA_ACCEPTANCE.md) | 片段、模型题材配额及只读预检的独立验收标准 |
| [FRAGMENT_QUOTA_FIXED_REVIEW.md](FRAGMENT_QUOTA_FIXED_REVIEW.md) | 固定片段/配额/UI 组合独立检查、三处调度阻塞及真实生成证据 |
| [ADMIN-ACCOUNT-SECURITY.md](ADMIN-ACCOUNT-SECURITY.md) | 管理员账户管理安全验收 |
| [ADMIN_KEY_INDEPENDENT_MATRIX.md](ADMIN_KEY_INDEPENDENT_MATRIX.md) | 管理员密钥后端独立矩阵与固定候选复验 |
| [RELEASE_AUDIT_REGRESSIONS.md](RELEASE_AUDIT_REGRESSIONS.md) | 权限、续写、快速配置与 Drive 独立回归 |
| [ARENA_USER_ACCEPTANCE.md](ARENA_USER_ACCEPTANCE.md) | 擂台用户操作链验收 |
| [AUTOMATIC_TASK_ACCEPTANCE.md](AUTOMATIC_TASK_ACCEPTANCE.md) | 自动任务独立精简验收 |
| [AUTO_GENERATION_GOVERNANCE_REPAIR.md](AUTO_GENERATION_GOVERNANCE_REPAIR.md) | 自动供稿与全站治理阻塞收尾 |
| [CONTINUOUS_EVOLUTION_SECURITY_FIX.md](CONTINUOUS_EVOLUTION_SECURITY_FIX.md) | 连续演进三项 P0 修复 |
| [CONTINUOUS_EVOLUTION_SECURITY_REVIEW.md](CONTINUOUS_EVOLUTION_SECURITY_REVIEW.md) | 连续演进安全差异审查 |
| [DRIVE_AUTOMATIC_RECOVERY.md](DRIVE_AUTOMATIC_RECOVERY.md) | Drive 自动恢复阶段交付 |
| [EVOLUTION_LONG_CONTEXT_MATRIX.md](EVOLUTION_LONG_CONTEXT_MATRIX.md) | 公共盲测、自进化与长上下文验收矩阵 |
| [EVOLUTION_USER_ACCEPTANCE.md](EVOLUTION_USER_ACCEPTANCE.md) | 独立演进计划页面验收 |
| [GOOGLE_OUTAGE_ACCEPTANCE.md](GOOGLE_OUTAGE_ACCEPTANCE.md) | Google 故障页面与权限验收 |
| [HUMAN_AI_BROWSER_ACCEPTANCE_AB071E2.md](HUMAN_AI_BROWSER_ACCEPTANCE_AB071E2.md) | 人工 AI 多计划浏览器验收 |
| [HUMAN_AI_INVENTORY_UI.md](HUMAN_AI_INVENTORY_UI.md) | 人工 AI 库存配置页补齐 |
| [INTEGRATION_ACCEPTANCE.md](INTEGRATION_ACCEPTANCE.md) | 集成候选验收 |
| [INTEGRATION_SCHEMA_AUDIT.md](INTEGRATION_SCHEMA_AUDIT.md) | 集成 schema 修复交付 |
| [INTEGRATION_SECURITY_AUDIT.md](INTEGRATION_SECURITY_AUDIT.md) | 集成账号与配置安全交付 |
| [LONG_ARENA_SUPPLY_VALIDATION.md](LONG_ARENA_SUPPLY_VALIDATION.md) | 自动供评与人工 AI 库存验证 |
| [LONG_GENERATION_PROGRESS_FIX.md](LONG_GENERATION_PROGRESS_FIX.md) | 长篇生成阻塞排查 |
| [LONG_SUPPLY_INDEPENDENT_REVIEW.md](LONG_SUPPLY_INDEPENDENT_REVIEW.md) | 长篇真人复评独立验收 |
| [PERFORMANCE_LOAD_REPORT.md](PERFORMANCE_LOAD_REPORT.md) | 高负载性能与故障救援验收 |
| [WEB-LOADING-PERFORMANCE.md](WEB-LOADING-PERFORMANCE.md) | 网页加载性能核验 |
| [LOCAL-CODE-SNAPSHOT-20261006.md](LOCAL-CODE-SNAPSHOT-20261006.md) | 本地代码上传记录 |
| [PRODUCT_COORDINATION_20261006.md](PRODUCT_COORDINATION_20261006.md) | 产品优化协调计划（历史） |
| [优化计划.md](优化计划.md) | 早期优化计划（历史设计） |
| [服务器试用实施.md](服务器试用实施.md) | 服务器试用实施记录 |
| [补充审查报告-2026-10-06.md](补充审查报告-2026-10-06.md) | 补充审查报告 |

`benchmarks/`、`evidence/` 下是性能和验收的原始证据；`releases/` 是各版本发布说明，只由总控对话新增。
