# 人工 AI 对战准备任务

进入「人工片段 vs AI」会为当前账号预热一场对战：从合格公共真人书库随机选取未读片段，服务端提炼隐藏剧情提示，再结合预置生成提示词生成对照。点击开始领取已准备的两篇正文，成功领取后补充一场。后台准备可能产生模型费用。主管理员还可显式启用[服务端库存计划](HUMAN_AI_INVENTORY.md)，在无人浏览时为指定账号有界补充库存；默认关闭。

## 接口

所有接口需要已登录账号；POST 还需要会话 CSRF。公开响应不含原文来源、上传者、隐藏提示、模型参数或密钥。

| 接口 | 行为 |
| --- | --- |
| `POST /api/human-ai/warm`，`{}` | 幂等预热本人一份，返回 202 和任务；已有失败或未知结果时返回原任务，不自动重试 |
| `POST /api/human-ai`，`{"request_key":"..."}` | ready 时领取并返回 200；空库存返回 202 和持久任务。重试须保留原 key；并发绑定同一任务的其他 key 也保留映射 |
| `GET /api/human-ai/tasks/<id>` | 本人读取 confirmed snapshot，返回 `mode`、`task`；其他账号 404 |
| `POST /api/human-ai/tasks/<id>/cancel`，`{}` | 停止排队/后续阶段；已领取对战不可取消 |
| `POST /api/human-ai/tasks/<id>/retry`，`{}` | 显式恢复失败/取消任务，复用已确认提炼与生成结果，不重置预算 |
| `POST /api/admin/human-ai/tasks/<id>/retry`，`{"acknowledge_uncertain":true}` | 仅主管理员有效会话可确认未知计费结果并恢复；普通管理员、管理令牌不行 |

`task` 字段：`id`、`kind:"human_ai"`、`status`、`stage`、`error`、`error_code`、`retryable`、`needs_ack`、`claimable`、`cancellable`、`updated_at`。状态为 queued / running / ready / claimed / failed / uncertain / cancelled / budget_wait；阶段包括 selecting / extracting / generating。库存计划预算或时间窗口等待使用 budget_wait，保留已确认提炼。失败响应保留阶段，仅返回受控原因和日志编号。202 的 `queued` 表示未领取，不代表失败任务仍会自动执行。

前端每两秒单飞查询活动任务，准备完成后沿用原 key 自动领取。失败显示恢复按钮；未知结果提示主管理员核对。取消、切换模式和迟到响应不会触发重复领取。旧同步接口留下的 case / battle 也沿用原 key，可确认结果不会再次调用模型。

## 容量与恢复

- 每账号一份活动库存；所有账号合计排队、运行和 ready 最多 24 份。人工 AI 全局执行并发为 1，复用应用有界后台池，不为每个请求新建线程。
- 每账号每天最多新建 20 个准备任务；本功能每天全局最多 100 次模型尝试，输入 UTF-8 字节数加预留最大输出 token 合计上限 500000；每 case 最多 4 次调用。失败、取消、重试均保留调用账本。一天按服务器 `db.now()` 的日期计算。
- 每次模型调用 attempts=1、timeout=120 秒；阶段检查上限 180 秒，等待模型槽位时持续检查取消和超时。网络超时仍以底层传输实现为准，不承诺强制杀死已发送请求。
- 重启后，running 任务若有 sending / uncertain 记录即转 uncertain，绝不自动重放；其余恢复排队，复用持久输出。取消无法撤回已发出的请求；请求返回后会保存结果，但不发布已取消对战。工作线程尚未退出时禁止恢复。
- 准备和领取都检查留出/来源资格；Drive 元数据检查在数据库连接之外执行。模型快照和提示版本保留于原盲测账本，ready 领取不调用模型。对战继续与普通擂台、排行榜、训练/反馈导出隔离。

状态 GET 不等待慢 Drive 上传，也不提前展示未确认写入。入队、取消、领取等写操作仍须等待 Drive 确认；浏览器写请求超时时保留原 key 重试。当前只限制活动库存和每日开销，不自动清除历史任务/审计数据。

## 验证

`test_human_ai`、`test_human_ai_tasks`、`test_shared_download_pool` 和 `test_api.FlowTest.test_3b_human_ai_arena` 覆盖公共源选择、隐藏提炼、库存领取与补充、并发与幂等、权限/CSRF、失败与管理员确认、取消/重启、预算、来源失效及慢 Drive confirmed snapshot。`human-ai-arena.test.cjs` 覆盖原页面操作以及 202 → 轮询 → 原 key 领取、预热竞态、失败/取消和切换模式。测试使用合成正文、模拟模型和 Drive；未验证真实模型质量或生产延迟。
