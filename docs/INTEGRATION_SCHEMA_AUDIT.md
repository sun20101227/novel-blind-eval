# 集成 schema 修复交付（2026-10-07）

分支：`codex/integration-security-audit`，基线：`e119445`。

## 可独立合并的提交

- `02bdd51`：schema 隔离、旧库原子迁移及 6 项迁移回归；不依赖路由补丁。
- `4520c68`：已有路由兼容补丁，独立提交供集成人员选择。不要与集成目录中的路由修复重复套用。

本分支未修改版本元数据、发布说明或标签，未创建 Release，也不向 main 推送协调记录。

## schema 与迁移

生产审批流程继续使用 `evolution_runs`、`evolution_candidates`、`evolution_audit`、`evolution_releases` 等原表。
离线策略评测改为 `self_evolution_runs`、`self_evolution_candidates`、`self_evolution_events`，全部读写和索引同步改名。

`db.init()` 在创建生产 schema 前识别旧离线表：三张表必须具备完整的旧字段，目标名称不能已存在。
通过一个显式 SQLite savepoint 整体重命名，任一 DDL 失败则全部回滚；保留原行、ID 和审计事件。
结构残缺、同名目标或孤立且非空的旧事件表会阻止迁移，要求核对恢复点，不删除或覆盖记录。
失败的混合 schema 初始化可能留下空的旧事件表；此表保留原状，不妨碍生产表与新离线表共存。

新库初始化、重复初始化、旧库含数据迁移、残缺旧库、目标冲突、第二次重命名失败回滚及生产记录保持均已覆盖。

## HTTP 路由清单（4520c68）

以下路径均相对于 `/api/admin`；原有管理员权限与 CSRF 分发保持，生产 `/evolution` 写操作继续只允许主管理员会话。

| 方法 | 路径 | 本补丁行为 |
|---|---|---|
| GET | `/self-evolution` | 恢复离线运行列表 |
| POST | `/self-evolution/runs` | 恢复离线候选创建 |
| GET | `/self-evolution/runs/<id>` | 恢复候选和审计详情 |
| POST | `/self-evolution/runs/<id>/approve/<candidate>` | 恢复离线批准，不改生产写法 |
| POST | `/self-evolution/runs/<id>/rollback/<candidate>` | 恢复离线回滚 |
| GET | `/long-context` | 保留原有列表 |
| POST | `/long-context/runs` | 保留原有创建与执行 |
| GET | `/long-context/runs/<id>` | 恢复脱敏仪表盘返回 |
| POST | `/long-context/runs/<id>/retry` | 保留原有重试 |
| GET | `/long-context/dashboard` | 恢复汇总仪表盘，支持 run_id 查询 |
| GET | `/long-context/runs/<id>/dashboard` | 恢复单次运行仪表盘 |
| POST | `/long-context/runs/<id>/steps/<turn>/score` | 恢复逐轮评分 |
| GET | `/plot-logic` | 恢复四维分数榜单 |
| POST | `/plot-logic/runs` | 恢复服务端选择片段后创建运行 |
| GET | `/plot-logic/runs/<id>` | 恢复隐藏来源及提示的运行详情 |
| POST | `/plot-logic/runs/<id>/samples/<sample_id>/score` | 恢复样本评分 |

页面映射恢复 `GET /model-evolution`、`GET /long-context`；直接 `/static/model-evolution.html` 和 `/static/long-context.html` 也检查管理员权限。

已知边界交由集成人员处理：

- 文档中的 `GET /api/admin/self-evolution/runs` 列表别名仍未实现。
- `/model-evolution` 尚未加入 `static/app.js` 的局部导航集合及前端管理员检查列表；服务端权限已恢复。
- 离线 `/self-evolution/.../publish/...` 刻意不存在，HTTP 测试验证返回 404。
- 剧情逻辑创建恢复旧实现的顶层来源字段拒绝规则；候选内 `text` 等输入的进一步边界不在本 schema 修复范围。
- 除离线自进化接口外，恢复的长上下文、剧情逻辑 HTTP 路由尚未逐一端到端验证，不宣称全部 HTTP 通过。

## 验证记录

使用临时 local 数据库和模拟 Drive，无真实模型请求或生产库写入。

- `test_evolution_schema_migration`：6/6 通过。
- `test_self_evolution`、`test_prompt_evolution_safety`：4/4 通过。
- `test_model_evolution_integration`：3/3 通过（管理员会话、管理 token/API key、读者拒绝、禁止 publish、Drive 故障拒绝写入）。
- 上述合计 13/13 通过。
- 扩展到剧情逻辑、长上下文、校准、管理员登录和 Drive 首次保存恢复：25 项中 24 通过，1 失败。失败为 `test_long_context_arena.LongContextArenaTest.test_failed_turn_keeps_checkpoint_and_retry_resumes_without_replaying`：已保存 result 缺少 `compression_ratio`。此既有长上下文指标缺口未在本次扩展修改。
- 账户安全扩展 `test_cloud_accounts test_auth_recovery_drill test_auth_cross_module_security test_admin_account_security`：61 项中 60 通过，1 失败。失败为 `AccountsOutage.test_human_ai_write_queues_on_busy_lock_while_account_requests_continue` 的错误文案断言：期望包含“盲测协议”，实际返回“公共盲测不接受正文、来源或上传者字段”；未发现迁移异常。本次不替集成人员改人工 AI 接口或其断言。
- Python 编译与 `git diff --check` 通过。

全量测试和最终发布由总控负责。
