# 公共库存片段、配额与预检 v1

本功能分支独立于冻结公共库存交付 `66ec40e` / `83cd2bf`。不修改发布候选、前端、模型传输或 Drive 存储实现。

## 数据与迁移

- 新增旁表保存片段的 case、书籍键、章节键、规范化章节内容 hash、半开区间 `[start,end)`、片段 hash 和题材。坐标按 CRLF/CR 转 LF 后的 Unicode 字符计算，片段边缘去空白后同步偏移。
- 同书同章区间不能重叠；同章内容版本不同则保守拒绝；同章节正文 hash 的别名也共享区间；相同片段内容不能重复。预留与 case 在同一写事务内执行，失败、取消、unknown 都不释放片段身份。其他章和不重叠片段可以继续使用。
- 历史 case 无可靠坐标时保守锁定同书，不能借切片绕过未知调用。迁移不改原 task/case/request/call、账户、阅读记录或输出。旧计划不自动增加配额；返回的缺省 `quotas: []` 只表示未启用。
- 整书 training/evaluation、授权来源和发送前校验仍执行；片段身份不能替代整书隔离。
- 新任务旁表冻结模型分组与预留题材；选段后冻结实际题材。旧库存从原 target 与本地 premise 题材读取；Drive 或缺少可信题材用 `__unknown__`，不调用模型猜测。

## 配额语义

每个计划仍绑定一个生成模型。可选 `quotas: [{"genre":"悬疑","target":4}]`，最多 16 行；题材 NFKC、trim、casefold，空值规范为 `__unknown__`，不支持通配符。每行目标 1–1000，不允许重复题材，行目标和不得超过计划 `target_inventory`。多个模型用多个计划配置；模型组键取冻结快照的非秘密身份（group/profile、profile revision、endpoint revision、模型、协议、白名单参数），不取凭证 revision，不含密钥。旧式配置只识别无 userinfo/query 的标准 API 根地址；无法确定时归 `__unknown_model__`，不能冒充某个已知组。仅凭证轮换不会创建新组，组报告仅返回不透明 ID 和模型安全标签。

全站总目标取所有启用且未归档计划的 `target_inventory` 最大值。同模型+题材跨计划目标取最大值，不相加。create/update/enable 在写事务内验证活跃组目标之和不得超过全站总目标；紧急 disable/archive 始终允许，若因此缩小总目标则暂停新增并报告超额，不删除成品或取消已发送调用。所有可用成品与在途预留均占全站容量，一个 case 只计一次。无配额计划只能使用扣除所有分组缺口后的余量，不能挤占其他模型尚未生成的配额。未启用任何配额时保持旧调度行为。

已有库存不会为了满足新配额而删除。库存总量已满但组内不足时，报告容量冲突并等待管理员处理；合法草稿仍可保存。配额和预检不是调用授权，发送前保留原全站/计划预算、时段、unknown 与在途保护。

## API（契约版本 1）

`GET /api/admin/human-ai/plans/capabilities`：普通管理读取权限，返回：

```json
{"version":1,"preflight":true,"quotas":true,"fragments":true,"max_quota_rows":16,"unknown_genre":"__unknown__","quota_model":"plan_snapshot","genres":["__unknown__"],"can_edit":true}
```

题材选项来自本地已记录元数据；允许输入未列出的合法题材。此 GET 不下载 Drive、不扫描全文、不解析模型凭据。

`POST /api/admin/human-ai/plans/preflight`：主管理员或有效管理员 key，Cookie 请求保留 CSRF/Origin；只读。

```json
{"plan_id":"default","draft":{"revision":1,"target_inventory":12,"quotas":[{"genre":"悬疑","target":4}]}}
```

新计划使用 `plan_id:null`，draft 不带 revision/request_key。已有计划 draft 必须带当前 revision；其他字段沿用 create/PUT 的部分更新规则。省略未变 `profile_id` / `extraction_profile_id` 保留原冻结模型快照；不要把服务端 snapshot/id/archived 等响应字段整包回传。

报告结构：

```json
{"version":1,"can_save":true,"can_run":false,"plan_revision":1,"draft_fingerprint":"sha256",
 "summary":{"target":12,"prepared":2,"reserved":1,"deficit":9,"quota_mode":true,"over_target":0,"quota_conflict":false},
 "groups":[{"group_key":"hash","model_key":"hash","model":"model-name","plan_ids":["default"],"genre":"悬疑","target":4,"prepared":1,"reserved":1,"deficit":2}],
 "sources":{"available":null,"known_candidates":0,"legacy_book_lock":0,"eligibility":"unknown","reason":"remote_not_scanned"},
 "calls":{"min":18,"max":36,"basis":"new_items_only","conditional":true},"cost":null,
 "next_run":{"epoch":1792166400,"utc_offset":480,"window_start":null,"window_end":null},
 "issues":[{"severity":"warning","code":"source_unknown","message":"来源资格待执行时验证","field":null,"group_key":null}]}
```

- `calls` 是剩余新成品按每件正常提炼+生成 2 次、现有 worker 每 case 上限 4 次的条件区间，不含失败后新任务、旧在途续跑；不是实际消耗承诺。无法计算则 null。费用固定 null，未获取完整定价/响应前不能估算为零。
- `sources.available` 只有能够完整确认时才是整数，否则 null；`known_candidates` 是本地元数据候选数，不是已确认可生成片段数。`legacy_book_lock` 是缺可靠坐标而保守锁定的不同书籍数量，出现时附 `legacy_book_lock` warning；本轮不自动重定位历史成品，unknown 永不自动解锁。预检不扫描全文、不下载远端、不插入 case/task/ledger，也不修改 next_due。
- `next_run.epoch` 是时段/计划间隔约束下的最早检查时间，不保证模型会在该时刻发送；预算/退避/来源可能继续阻止。无合法配置时 null。
- issues 的 `severity` 为 `error` 或 `warning`。格式/revision/活跃配额总和错误阻止保存；窗口外、暂时预算/来源不足、库存已满、模型绑定暂时不可用、worker/存储等待仅阻止当前运行。未知来源属于警告，不能据此宣称可运行已获确认。
- 预检报告为瞬时观察；PUT/create 重新执行 revision/配置/配额校验。不能把预检成功当成发送许可。
- plans 列表/详情额外返回 `quota_summary`（上述 summary/groups）及 `capabilities_version:1`。旧后端不支持接口时，只禁用新控件，保留旧合法字段保存。

## 文件边界与验证

后端：新增 public_fragments、inventory_quotas、inventory_preflight；窄接线 public_inventory、human_ai_plans、human_ai_tasks、blind_protocol、cloud_books、admin_http。前端由另一功能对话负责。测试只用临时 SQLite、模拟 Drive/模型和本地 HTTP；验证并发片段预留、同书多片段/重叠、整书隔离、历史 unknown 原样、多模型配额/全站上限、保存预检一致、旧计划与只读预检。最终固定 SHA 和实际测试结果另行记录。

实现还同步了工作台逐读者计数，允许读者分别领取同书的不同新片段；旧无坐标曝光仍保守排除全源。停用/归档保留正在发送的调用，最终已确认响应可保存；尚未发送而被停用门禁拒绝的任务记 cancelled，unknown 保持 uncertain。等待模型槽位时再次校验配额配置。

## 作者交付验证

在合入总控 `origin/main 6c70783` 后，最终新专项 17 项 + 原公共库存 10 项 + 文档索引/版本一致性 2 项，**29/29，50.090 秒**。新专项包括：本地/模拟 Drive 同书章节与非重叠片段、跨别名及跨线程原子去重、整书 holdout、旧 unknown 原账本不变、双模型与重复计划去重、旧无配额计划预留边界、缺源组不饿死其他组、紧急停用、凭证轮换不换模型组、两份合法预检后并发启用仍只允许一份、真实 HTTP 整库 iterdump 零写/CSRF/次级管理员/管理员 key、等待槽位时配置改变不发送、在途最终响应保存、逐读者片段计数。

此前定向检查：新专项 17 + 任务 14 共 **31/31，63.314 秒**；计划/库存/工作台 **29/29，47.234 秒**。这些与最终检查有重叠，不能相加声称独立总数。最后另验证本地/模拟 Drive 的失败生成隔离夹具 **2/2，7.178 秒**。

保留的初次失败：相邻计划/库存/工作台 29 项中 6 失败，worker 两模块 32 项中 1 失败。三处旧夹具在同一 premise/chapter 下放两个正文版本，新坐标规则会保守拒绝；改为两本明确不同的合成书，预算与 unknown 断言未放宽。另修复了停用尚未发送任务被标为 failed 的状态分类。失败生成循环重置时也清空新增旁表，避免残留预留削弱后续模拟调用覆盖。原失败与复验日志见 [证据目录清单](evidence/inventory-optimization/manifest.json)。

最终命令（仓库根目录，`PYTHONPATH=tests`）：

```text
python -X utf8 -B -m unittest -v test_inventory_optimization test_public_server_inventory test_readme_version
```

限制：历史缺坐标书籍本轮不自动解锁；本地沿用每份来源最多 20000 字符的选择上限。Drive 来源数量仍未知，执行时逐书验证；没有远端下载或真实付费调用的验收结论。成本返回 null，调用区间是条件估计。前端组合、另一对话独立验收及整仓发布门禁需使用固定提交另行执行；本分支未操作生产或发布版本。
