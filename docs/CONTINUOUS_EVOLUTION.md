# 连续演进交接

默认关闭。主管理员在 `/model-evolution` 选择已批准基础写法、独立留出集和每日调用上限后启用。新开发反馈触发一次候选提议、固定案例的基线/候选写作和匿名模型量表比较；同一反馈快照不重复入队。后台单 worker，使用现有有界线程池，不在 HTTP 请求或数据库写锁内等待模型。

## 输入与划分

| 来源 | 开发输入 | 独立评估及归因 |
| --- | --- | --- |
| 标准单篇评分与擂台 | 仅 `issued-v1`、非快速提交且冻结 split 为 `development` / `training`；整本留出书排除 | 保留评分/对战 ID、批次、写法和生成快照；阅读意愿、胜负与“猜人类”分别记录，不能混称同一质量量表 |
| 公共人工 AI 盲测 | 必须同时匹配 `blind_battles`、`public-blind-v1` 和冻结开发 split；私人及无用途旧票不训练 | 保留 case、来源哈希、模型、提炼提示版本、上下文版本、AI 所在侧与胜负。现有未分 split 的公共票不会自动变为开发数据，需来源模块先提供合法冻结用途 |
| 长篇逐章普通读者 | `long_context_reader_scores` 经 `run_id` 关联冻结 `request.split='training'`；校验参与者所属 issue、已提交 ballot、同用途同来源组、已发布组和成功章节 | 保留实验、run、章节、来源 digest、策略、策略版本（若有）、策略配置指纹、模型快照、四维评分。`evaluation` 及旧无 split 记录只存独立证据摘要，不向提议模型传递正文、任务或评分；同 digest 跨用途时禁止训练 |

长篇消费契约来自 `989f4c1` / `662dac3`，本补丁不建表、不修改长篇路由。未合入依赖时该来源返回空，不回退读取管理员代填分数。测试使用依赖模块的持久表契约夹具；完整读者浏览器链路由集成分支验收。

## 成本、恢复与审批

- 调用前持久预留次数及保守 token 预算；模型只调用一次。成功结果和案例复用，重启不清零预算。`sending` / `uncertain` 不自动重发，明确确认可能重复计费后才可继续。
- 已确认 429 / 5xx 使用 30 秒起的退避，最多三次尝试；每日预算跨日恢复。暂停后可恢复；配置或模型快照改变则旧任务停下。最大待审候选默认 3 个；已完成且不合格的候选标记 rejected，失败运行保留待人工检查。
- 候选只能表达现有 `classic` 执行器支持的系统提示、前置步骤、正文前缀、修改步骤；拒绝模型返回代码、命令或端点字段。没有实现的新压缩/检索算法不能仅保存名字即称为可执行策略。
- 离线比较的输出 token 上限与正式生成的篇幅政策不同；检查 20 字仅用于排除空响应。批准依据独立留出案例的分层成对差值，每层均需达到门槛，不再“20 字即满分”。模型量表是代理证据，不是真人质量提升证明。
- 人类开发反馈是历史来源观察，不是新候选的真人得分。已有长篇 evaluation 票尚不能自动归属于新生产候选；本补丁只保留独立证据，不以它冒充候选验证或自动批准。
- 正式批准、发布、回滚复用 `/api/admin/evolution`，写操作仍要求真实主管理员会话及 CSRF。发布使用被冻结且经过比较的 classic 配置，创建正式 variant / strategy version；回滚停用该 variant 和文章、取消生成任务并恢复前版发布账本。
- `/api/admin/self-evolution` 仍是单独的离线账本：不调用模型，不直接发布。连续研究向其记录关联的生产候选/run，明确证据来源。

## 验证与边界

```powershell
$env:PYTHONPATH='tests'
python -B -m unittest test_continuous_evolution test_evolution_feedback test_prompt_evolution_safety test_auth_integration_regression
node --test tests/continuous-evolution.test.cjs tests/model-evolution-admin.test.cjs tests/model-evolution-ops-docs.test.cjs
```

覆盖真实后台两轮调度、已确认结果复用、未知请求不重放、预算累计、暂停/配置变化、429 退避、分层退化拒绝批准、真实 variant 发布回滚、长篇 training 反馈驱动提议和 evaluation 隔离、公共人工 AI 用途映射，以及真实 HTTP 权限。慢模拟模型期间以 3 客户端读取健康/配置共 24 请求，验证模型等待不占请求读取锁；这不是生产容量保证。

全部模型/Drive 使用模拟，数据库临时隔离。真实读者质量提升、真实模型与 Drive 持续运行、完整浏览器交互和合并后全量回归仍交集成负责人验证。功能分支不改服务器版本、标签或 Release。
