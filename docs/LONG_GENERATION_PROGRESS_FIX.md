# 长篇生成阻塞排查与进度契约

## 已确认的根因与边界

已发布 `server-v2.6.8` 有具名长篇自动任务、`/jobs` 与 `/long-context` 编辑器和服务启动时的 `long_context_tasks.start()`。该版本没有本分支后续的人工 AI 库存管理页、双臂供评与模型记忆扩展。部署版本必须分别核对，不能把候选功能当成线上已有功能。

在修改前的 `6ffef3d`，真实浏览器从 `/jobs` 新增默认 `model` 来源、空选题、默认生成模型、三章任务并启用。真实调度线程通过真实 `llm.chat` 调用隔离 HTTP 合成模型，完成一次选题和三次正文；页面自动从 1/3 更新到 3/3。没有手工 tick、预填长篇结果或真实模型调用。这只证明本地默认路径可运行，不能证明用户线上故障已解决。

已确认并修复：

- 后台把来源、模型和检查点异常都压成一个不明原因错误码；现在保留脱敏分类及处理建议，公共书库无合格来源明确失败，不切换来源、不调用模型。
- 新建运行后立即写 `waiting`，选题进行中状态不准；现在由活动 worker、持久调用和检查点共同提供阶段及状态。后台容量暂满保持可调度，不能误变成需手动恢复的失败。
- 管理页没有安全重试入口，也没有单策略正文阅读入口。新增明确确认的重试与仅管理员可读的已确认章节接口；不公开源素材、提示词或留出正文。
- 页面原生确认框在本次 IAB 自动化环境阻塞后续输入。启用与重试改成页面内 dialog，仍需显式确认，未知调用仍单独提示可能重复计费。这是确认交互兼容修复，不视为用户生产故障根因。

## 给工作台和统计界面的契约

入口保持 `/jobs#long-tasks`、`/long-context#long-tasks`。列表和详情使用既有 `GET /api/admin/long-context/tasks`、`GET /api/admin/long-context/tasks/{id}`，不改变原字段含义，新增：

| 字段 | 含义 |
| --- | --- |
| `progress.completed_turns / turns` | 当前轮已保存完整章节/目标章节；双臂取两边已完成章节的较小值 |
| `execution.state` | `queued/running/waiting/paused/budget_wait/failed/completed` |
| `execution.phase` | `source/topic/chapter/memory/storage/completed` |
| `execution.current_chapter` | 当前待完成章号，完成后不超过总章节数 |
| `execution.reason_code/reason/action` | 脱敏诊断分类、用户原因、可执行的处理建议 |
| `execution.model_wait_includes_response` | 模型调用已进入执行链，可能等名额或等回复；不伪报精确队列位置或 token 流式进度 |
| `execution.can_retry/requires_acknowledgement` | 是否可重试、是否必须确认可能重复计费 |
| `error_code` | 稳定错误分类，不含上游响应正文、密钥或源小说 |
| `last_success_at` | 最近成功保存章节的时间，无成功记录则 null |
| `content_url` | 管理员读取当前轮已确认章节的接口 |

管理员正文入口：`/long-context?task={id}#task-content`，内容接口 `GET /api/admin/long-context/tasks/{id}/content` 返回 `name/progress/stories[{label,chapters[{chapter,content}]}]`。仅已保存章节，列表不携带正文，未登录/普通读者不能读取。公开匿名盲评仍走既有发布和 `/long-arena` 权限流程。

重试使用既有 `POST /api/admin/long-context/tasks/{id}/retry`；`acknowledge_uncertain` 默认为 false。没有明确 true 时，未知结果拒绝重试。确认不会删除调用账本，也不会重发已确认成功的章节。每轮配置冻结，不足以完成的预算须保留旧结果并另建已授权任务；每日预算等待 UTC 次日恢复。

## 线上定位仍需的证据

总控需核对实际部署版本/提交、失败页面 URL、任务 id，以及该任务的 `enabled/status/error_code/execution/progress/next_due/updated_at`。核对默认 generation 模型或指定 profile 是否仍有效、来源模式和资格、全站暂停、时段/预算、服务启动日志。只收集脱敏状态，勿发送 API Key、隐藏提示词或源小说。旧服务端缺少 `execution` 时页面明确提示需更新；本地合成成功不能替代生产排查。

## 验证记录

Python 真实本地 HTTP 和真实 worker 的新增进度专项覆盖：空题材选题进行中、三章完成、管理员读取及读者 403、无源零模型调用、预算等待、未知结果普通重试拒绝和账本保留。既有具名任务和双臂用户链一起定向执行。页面测试实际执行管理页脚本和启用/重试事件，验证取消确认零提交、明确确认才提交，以及正文转义；使用简化 DOM，不称浏览器验收。

最终定向验证：`test_long_context_progress`、`test_long_context_tasks`、`test_arena_user_journeys` 合计 Python **20/20**，包含容量不足后自动恢复且保存完整三章的回归；`automatic-task-actions.test.cjs`、`automatic-tasks.test.cjs`、`long-context-score-dashboard.test.cjs` 合计 Node **13/13**。未重复运行仓库全量测试。

修复前的默认空题材三章已完成真实浏览器验收，审计在忽略目录 `outputs/generation-before-audit.json`。修复后的 IAB 被原生确认框阻塞，getJsDialog、关闭该自建标签页也失败；Chrome/Edge 独立测试会话均不可用。按总控指示停止重复调用，不关闭整个用户浏览器或共享进程。修复后的完整浏览器启用、实时阶段和正文点击尚未验收，不能用 HTTP/脚本测试替代此结论。

使用临时本地数据库与合成模型；未触及生产 Drive、真实付费模型、全站统计页面、版本号、标签或 Release。
