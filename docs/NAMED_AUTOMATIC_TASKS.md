# 具名长篇自动任务 API

管理员接口，沿用现有登录、权限及 CSRF 校验。普通供稿多计划仍使用 `/api/admin/generation-schedules`，自动导入多文本任务仍使用 `/api/admin/automation/texts`；旧配置和历史不搬移、不覆盖。新增长篇计划使用独立持久表，旧数据库启动时幂等建表。

## 前端契约

- `GET /api/admin/long-context/tasks`：返回 `{tasks, limits}`。
- `POST /api/admin/long-context/tasks`：创建，返回任务对象。`request_key` 必填，同键同内容幂等，同键不同内容返回冲突。
- `GET /api/admin/long-context/tasks/{id}`：任务对象，含 `spec`、`enabled`、`revision`、`status`、`error`、`next_due`、`progress`。
- `PUT /api/admin/long-context/tasks/{id}`：修改 `name`、`enabled`、`spec`；`spec` 必须完整。进行中的计划只允许改名、启停；改模型或预算须等待本轮结束或新建任务。
- `DELETE /api/admin/long-context/tasks/{id}`：停用并归档，保留运行和计费账本。
- `POST /api/admin/long-context/tasks/{id}/retry`：人工重试；未知请求必须显式传 `acknowledge_uncertain: true`，并提示可能重复计费。
- `GET /api/admin/long-context/task-limits` 与 `PUT`：共享 `daily_calls`、`daily_tokens` 上限；UTC 换日。

创建示例：

```json
{
  "request_key": "client-generated-unique-id",
  "name": "夜间悬疑长篇",
  "enabled": true,
  "spec": {
    "source_mode": "model",
    "source": "",
    "topic": "悬疑，可留空让模型选择题材",
    "task": "接着前文写下一章，保持人物与时间线一致。",
    "profile_id": "已绑定模型的 profile id；省略则冻结当前默认模型",
    "strategy": "rolling_summary",
    "split": "training",
    "turns": 3,
    "context_limit": 8000,
    "output_tokens": 2000,
    "max_calls": 8,
    "max_tokens": 200000,
    "daily_calls": 20,
    "daily_tokens": 500000,
    "interval_seconds": 3600,
    "max_runs": 1,
    "schedule": null
  }
}
```

`source_mode` 为 `manual`（必填 source）、`public_library`（公共书库合格素材）、`model`（模型生成原创题材与开篇，topic 可空）。`max_runs` 是明确授权的总轮数上限；每轮含 turns 章，模型选题另计一次调用。`schedule` 可为 `{utc_offset:480,weekdays:[0,1,2,3,4,5,6],start:"22:00",end:"06:00"}`，否则按间隔执行。每次后台调度只推进一章或一次题材生成，各任务轮转，浏览器无需保持打开。

最多保存 100 个未归档任务。`profile_id` 是模型目录中的实际绑定 ID，示例中的说明文字须替换或整个字段省略。GET 返回的 `spec.model_snapshot` 是服务器冻结的只读字段，PUT 时不要回传。每日预算耗尽会周期检查，UTC 换日后可继续；每轮与任务总轮数预算不随重试或重启清零。

`progress` 返回本轮 `run_id`、`completed_turns`、`turns`、累计 `runs`、`calls`、`reserved_tokens`，不返回密钥。状态为 `waiting/running/paused/budget_wait/needs_review/completed/archived`。暂停在下次模型调用前生效，已发送请求仍可能计费。确认输出复用；未知结果、失败、配置变化不自动重放。单轮预算耗尽不能靠重试清零。来源无可用素材会显示待核对，不暗中切换来源。

长篇仍是研究任务，结果不自动发布为正式写法或自动送读者评审；不包含候选人类复评关联。新旧任务均保留既有模型并发与后台容量限制，新增任务再受共享每日预算限制；此预算不是模型供应商的实际货币账单。

公共书库来源仅适用于已连接 Drive 的合格公开 TXT，不抓取外部正文；训练用途排除封存书籍及已知评测来源的文件/整书摘要，并在后续发送前复核。现有连续演进单例属于另一研究流程，本轮未转换。旧数据库通过新增两张独立表升级，重复初始化不改旧配置、任务状态或模型结果。

## 验证

合成模型及模拟 Drive：具名任务专项覆盖 CRUD/幂等、两任务逐章轮转、独立模型、真实 worker、每日与单轮预算、池容量、暂停、未知请求确认、确认输出复用、重启恢复、书库留出排除及 HTTP 权限。与既有长篇、Drive、演进撤销回归共 64 项通过；书库边界补充后具名任务专项重跑 14/14 通过。未调用真实付费模型，未做生产吞吐或生成质量验证。

## 旧自动化暂停边界修复

独立验收 `1f84a25` 原始用例在 `329c214` 上复现：旧 `automation.call` 等待模型名额时暂停后仍发送 1 次。后续修复将任务身份临时传入 `generation_control.guard`，等待中及取得槽位后的调用前均复查持久任务、全局启停、轮次、模型配置和来源资格；结束时恢复线程上下文。阻止发送的预留仍留在预算账本中，不能靠暂停或重启重置额度。

暂停前已发送的请求无法撤回：其确认结果仍保存，暂停状态阻止发布，恢复后直接复用。模拟传输回归覆盖 legacy 与 OpenAI 协议、单任务与全局暂停、正常任务对照及确认结果复用。原样导出的 `1f84a25:tests/test_automatic_task_acceptance.py` 3/3 加本分支自动化 19/19，共 22/22 通过；原样 `tools/review_automatic_features.py --area long` 4/4 通过。未扩大 schema 或路由，具名任务 API 不变。
