# 恢复、任务诊断与运行日志

功能分支：`codex/recovery-diagnostics`。基于已交付前端性能分支，保留 `supply.js` 的 20 任务分页、按需检查点和 `poll` 生命周期；诊断面板由独立 JS/CSS 实现。未操作生产凭据或生产任务，未修改版本、标签或发布记录。

自动写作的容量、轮询尾延迟、事件监控和取消/恢复压力边界见[自动写作监控与容量边界](AUTO_WRITING_OBSERVABILITY.md)。

## 行为

- 工作台和任务页提供“检查并恢复安全任务”。先核对存储、模型绑定、分组启用状态、密钥是否存在和目录版本，再用同一队列及协议发起一次简短连接测试。同一模型配置在每批只测试一次。
- 自动处理最近最多 100 个失败/中断/暂停任务，同一 variant 每批最多处理一个（最新）请求；存在同请求后续任务、活动任务或持久化接续记录时跳过。每批至多一个后台工作线程，重复点击返回当前批次；请求编号不可换参数复用。
- 401/403 不自动重放；明确失败与结果未确认分开。取消任务、旧式无可验证绑定、追加生成、导入和定时窗口任务需原入口处理。结果未确认必须指定任务并明确接受重复计费风险。
- 绑定已移除优先诊断为 `profile_removed`，不推断为缺少 secret。任务历史错误和本次连接结果分开显示；此前 401 或成功测试不代表当前模型可用。当前 502/503/流式失败会阻止本批启动任务。
- 更换模型必须指定 `replacement_profiles` 和确认，创建/复用新方案并记录旧方案、新方案、新任务映射。旧 variant、文章、检查点、已删除绑定均不改写；不自动迁移实验或替换其模型。新方案从原任务请求补缺，不把旧模型文章算为新模型产物。
- 原方案恢复会再次核验配置、取消状态、任务状态；发现配置变化或需要归档旧文章则跳过。已保存步骤仍由既有 generation_runs/steps 机制复用。
- 启动新任务之前持久化 `recovery_items` 的 dispatching 声明，随后写入新任务 ID。启动结果不明确时保留声明，阻止静默重放；管理员需核对后续任务和服务商记录。
- Drive 异常时仅在无活动任务且非维护状态下尝试一次现有安全重连，先对账确认快照。不会撤回已确认文章或绕过 Drive 确认。

## HTTP 接口与整合

管理员接口（沿用管理密钥或账号/CSRF）：

| 方法 / 路径 | 输入 / 输出 |
| --- | --- |
| `POST /api/admin/recovery` | `request_id` 必填；可选 `job_ids`；不确定结果需 `confirm_retry:true`；迁移需 `replacement_profiles:{variant_id:profile_id}` 和 `confirm_migration:true`。立即返回批次。 |
| `GET /api/admin/recovery` | 当前/最近一批状态，用于请求回复丢失后的核对。 |
| `GET /api/admin/recovery/{id}` | 存储诊断、逐任务检查/连接/排队/完成/跳过状态、新方案与新任务 ID。 |
| `GET /api/admin/runtime-logs` | `after` 游标，`level`、`since`/`until` Unix 秒、`job_id`、`error_id` 筛选。返回 `next_cursor`、`has_more`、`dropped`、`reset`。 |
| `GET /api/admin/jobs` | 原字段之外新增 `diagnostics`，包括类别、HTTP 状态、任务/模型/绑定/阶段、错误编号、时间与修复建议。 |

整合钩子是 `recovery_jobs.handle(method, parts, body, query)`，`parts` 为 `['recovery', id]` 或 `['runtime-logs']`。必须先认证和检查 CSRF，再在所有 DB/Drive 作用域之外调用。本分支在 server.py 提供最小路由接入；与总控高负载接入合并时保留该边界。

`logs.event(operation, *, error=None, elapsed=None, level=None, status=None, job_id=None, variant_id=None, model=None, profile_id=None, stage=None, category=None)` 返回错误编号，兼容旧调用；`tail()` 仍返回字符串。HTTP 日志仅状态与耗时，不记录 URL/查询/请求头；模型日志仅阶段、用量之外的诊断标识，不记录正文和原始错误体。

## 有界性与限制

- 日志内存最多 2000 条；每次最多扫描 500 条，默认返回最多 100 条，`export=1` 也最多 500 条。客户端保留最近 300 条，可暂停、分页、筛选和显式导出当前页。轮询使用游标，且不访问数据库、磁盘或 Drive 写锁。
- 最近 32 个恢复批次的完整进度保存在内存，进程重启后详细进度消失；接续声明和映射保存在业务数据库。重复旧请求编号在重启后只提示核对，不重放。
- 诊断阶段最多运行 10 分钟（检查点间判断），生成监测最多一小时，之后显示交接给任务列表。任务继续由既有工作线程运行；未完成不标成成功。
- 维护账号可查看日志和进度；业务恢复需先恢复 Drive 并使用正常管理员会话，或已有管理密钥。
- 未验证真实服务商吞吐或线上恢复。所有测试使用合成密钥和模拟模型/Drive；生产 variants 15/24 的操作由总控负责。

## 验证

新增 Python 用例覆盖旧 401 与删除绑定、当前 503/401、secret 缺失、迁移保留历史、去重、取消和未确认请求、配置在探测期间改变、CSRF、无写锁状态读取、有界脱敏日志。新增 Node 用例覆盖重复点击、页面退出后的迟到回复、明确计费确认、HTML 转义、暂停及增量日志、失败写入不重发。

最终运行结果：主线合并后的全量 `python -B -m unittest discover tests` 为 368 项通过、1 项 Windows 符号链接跳过；`node --test tests/*.test.cjs` 为 52 项通过。
