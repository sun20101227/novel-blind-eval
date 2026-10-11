# 工作台与任务页库存口径

公共库存改造后的当前口径见 [PUBLIC_INVENTORY_UI.md](PUBLIC_INVENTORY_UI.md)：人工 AI 已领取内容继续供其他读者使用；账号仅做去重。下文保留原版本的实现与验收记录，其中“每账号/未领取库存”定义不再适用于公共库存版。

## 范围与依赖

`/workspace`、`/jobs` 展示同一组统计。功能分支 `codex/workspace-inventory` 已同步主线 `f2390ff`，arena 依赖已对齐固定 `7457c08`（含 `80fb083` 长篇进度与 `385ab77` 库存页）。总控可在 arena 依赖合入后选择本分支的功能提交；本功能不修改长篇后端、长篇任务组件或人工 AI 库存管理页。

人工 AI 管理入口保留 `/human-ai-inventory#inventoryForm`，指定计划为 `/human-ai-inventory?plan={id}#inventoryForm`。`7457c08` 已实现独立多计划，页面提供列表、新增、编辑、启停和归档；管理员读取，主管理员会话及 CSRF 执行写操作。工作台入口使用“人工 vs AI 库存计划”，不再硬编码单例。新版能力必须随 arena 依赖一起交付，不将其视为 server-v2.6.8 线上已有功能。

## 三种独立单位

| 类别 | 管理员卡片的数量 | 当前账号区域 | 入口 |
|---|---|---|---|
| AI vs AI | 普通公开池的 AI 文章（prompt、external）及同情境、不同写法的无序配对数 | 排除该账号已揭晓文章、已投/已跳过配对和整情境跳过后，剩余文章及配对数 | `/admin`、`/` |
| 人工 vs AI | ready 任务有同 owner 的 case、有目标匹配且非空的 output、未建 blind_battle，以 task_id 唯一身份计数的准备库存 | 只看会话 participant_id 的准备内容；明确已封存留出或本地来源下线的记录排除，其余等待实际领取复核 | `/human-ai-inventory#inventoryForm`；`/` 后选择“人工片段 vs AI” |
| 长篇对照 | 唯一 comparison_id 的实验组、run 版本数、独立/准备版本数，以及各版本非空 succeeded 章节累计数 | 参考该读者历史发题、固定对照、未答题和送评章节检查，显示候选组数量；来源、内容指纹及完整计划权限在阅读入口复核 | `/long-context`、`/jobs#long-tasks`、`/long-arena` |

普通池排除 inactive/archived 文章、inactive 情境、非 standard 模式、internal 写法、未审核或预筛写法、过期出题指纹和所有实验专用/留出书籍。仅使用当前公开池，**不统计批次专用可评库存**。同一文章可能参与多种配对，所以配对数不是独立可消耗库存；没有把真人锚点混进 AI vs AI 数量。

长篇两个对照版本属于一个实验组；独立生成和自动准备任务是版本，不命名为书。所有版本的章节相加明确写为“各版本累计章节”，旧 `long_context_scores`、读者评分行数均不参与数量计算。组完成要求至少两版本、全部 finished、各版本目标轮次都有非空成功章节；不完整的历史 finished 组标为未知。

任务状态分别展示完成、生成/排队、失败、暂停/等待预算、未确认、取消、未知；人工 AI 完成任务状态包含 ready 和 claimed，不等于未领取库存。长篇主状态以组为单位，展开区另列全部版本任务状态。混合组按未知、未确认、失败、暂停、取消、生成、完成顺序归类，避免部分完成显示为全部完成。

长篇卡片统计的是已保存版本状态，不推断活动 worker 的阶段。实时进度沿用 [长篇进度契约](LONG_GENERATION_PROGRESS_FIX.md) 和原有 `LongTasks` 组件：`/jobs#long-tasks`、`/long-context#long-tasks` 读取 `execution`、`error_code`、`last_success_at`；“阅读已生成章节”进入 `/long-context?task={id}#task-content`。本功能没有另写逐任务阶段/诊断/重试映射，没有修改 `long-tasks.js`。人工 AI 使用 [已实现的多计划契约](HUMAN_AI_MULTI_PLANS.md)，全站计数直接读取任务和计划关联元数据，不调用开销较大的计划详情列表。

人工 AI 库存按 `human_ai_tasks.id` 计一次，计划归属来自 `human_ai_plan_tasks(task_id PRIMARY KEY, plan_id)`。`plan_prepared` 覆盖所有计划（含默认计划及归档后的历史准备记录），`default_plan_prepared` 只是其中默认计划的子集，`other_prepared` 是没有计划关联的读者预热等准备；`plan_prepared + other_prepared = prepared`。同一个 task 不因旧关联、多个计划的重叠目标账号或配置修订重复计数；不同 task 即使历史 case 重用也保持各自任务身份，不再按 case 合并。

`plan_count` 包含归档计划，`archived_plan_count` 单独报告。数量不从最近 50 份任务列表、账号名单或计划数推算。生成中、失败、未知及已领取任务不计入未领取准备库存。计划页状态表是所选计划任务的原始状态计数；工作台另检查同账号 case、匹配且非空的 output、尚未建立 blind_battle，历史不完整记录可能使数字不同。

## 新旧路由和未集成边界

| 已集成代码 | 管理页 | 读取接口及统计范围 |
|---|---|---|
| `385ab77` 及此前库存单例版 | `/human-ai-inventory#inventoryForm`，单例 | `/api/admin/human-ai/inventory` 为旧单例；没有 `/plans` |
| `7457c08` 多计划版 | 原入口仍可用；`?plan={id}` 选择计划 | `/api/admin/human-ai/plans` 返回全部计划；`/plans/{id}` 返回单计划；旧 `/inventory` **仅代表默认计划** |

新旧写入差异：多计划版包括兼容 `/inventory` 在内的更新都要求先读取 `revision`，旧客户端无 revision 的 PUT 返回 409。工作台不执行任何计划写入，不绕过该检查。

聚合读取检测两张多计划表是否同时存在：完整时返回 `plan_mode=multiple`；两表都没有时使用旧单例关联并返回 `singleton`，界面明确提示“旧版单例，需先集成多计划版本”；只有一张表或查询异常时整类暂不可用，不冒充零库存或完整能力。未返回 plan_mode 的旧统计响应显示“能力待核验”。工作台不会自行运行多计划迁移，亦不以旧 `/inventory` 的默认计划统计替代全站总量。

## “待核验”不是零

准备成功不保证当前仍可读取。人工 AI 实际领取还会验证云端共享资格、来源及跨模块留出内容；长篇阅读还需验证冻结指纹、计划撤销、来源内容与远端文件。这些规则由各自阅读入口负责，统计接口不发题，也不通过昂贵扫描或网络请求假装确认它们。

因此当前账号的人工 AI / 长篇 `personal.available` 在存在候选时为 `null`、`state=needs_validation`，同时显示 `pending_validation` 候选数。这个数**不是已核准可读数**。没有候选且元数据完整时才可显示已知的 0。未知历史记录、类别查询错误和整体请求失败均显示待核验/暂不可用；请求失败也不会保留旧数量冒充新结果。

只有管理员密钥、没有账号会话时，`personal.state=no_reader`，个人数量均为 null。禁止请求参数指定其他读者；管理总量也不会回传来源、模型、正文、提示词或账号标识。

## 只读接口

`GET /api/admin/workspace/inventory` 使用统一管理员鉴权和已确认的 `db.read()` 快照。响应保留 `schema_version=1`、`snapshot_at` 和 `scope=admin_totals_and_session_reader`：

- `standard`: `articles`、`possible_pairs`、任务状态、`personal`。
- `human_ai`: `prepared`、`plan_prepared`、`default_plan_prepared`、`other_prepared`、`plan_mode`、`plan_count`、`archived_plan_count`、任务状态、`personal.prepared`、`personal.pending_validation`。
- `long_form`: `groups`、`versions`、`standalone_versions`、`generated_chapters`、`published_groups`、组/版本状态、历史异常数量、`personal`。
- 每类 `state=ok` 或 `unavailable`；`unavailable` 不返回伪造零值。

旧 `GET /api/admin/workspace` 字段保持兼容，但界面不再将旧 `texts` 总数显示为“可评文章”。统计路由没有新增数据库表或迁移。

在读取阶段批量取必要数据，再通过 `Deferred(track=False)` 在离开数据库读取作用域后计算指纹、配对与分组。配对使用计数公式，不枚举 N² 对；长篇不查询评分、不加载章节正文/隐藏提示到响应对象，不访问 Drive 或模型，不取得业务写锁，不上传数据库。前端只在进入页面及手动刷新时请求，独立于原任务五秒轮询；单飞、离页取消后忽略响应，刷新不覆盖编辑表单。

## 验证与交付状态

自动测试均使用临时数据库和模拟服务，没有付费调用或生产数据写入。

- `python -B -m unittest discover -s tests -p test_workspace_inventory.py`：计数单位、混合状态、过期/归档/留出、跨账号、已领取、未知记录、批量查询、只读 HTTP 与权限。
- `node --test tests/*.test.cjs`：含三类卡片、错误/未知语义、单飞、离页响应和重试。
- `NODE_PATH=<Playwright 所在目录> node tests/workspace_inventory_ui.cjs`：两页面 320/390/768/1440px、站内切换、编辑保留、错误/空状态、真实页面文件及所有新增入口；截图在忽略目录 `outputs/workspace-inventory/`。

历史验证（`7d1139c`）：新增 Python 9/9，工作台/人工 AI/库存/长篇相关回归共 51/51（80.839 秒）；Node 全量 99/99；上述浏览器检查通过。功能提交为 `7d1139c`。

对齐 `80fb083` 后：工作台库存＋长篇进度/任务/真实 worker 用户链定向 Python **29/29**（44.585 秒），Node 全量 **103/103**；两页四屏宽及站内切换浏览器复验通过。新增浏览器检查直接使用 arena 组件读取合成 `execution`（持久 waiting、实时 running，第 2 章/已完成 1/3），并从工作台→长篇任务→管理员已保存正文完成点击；此浏览器验证使用模拟接口，不称真实 worker 或生产验收。无本范围兼容阻塞，未重复实现阶段状态映射。

对齐 `385ab77` 后：库存统计、人工 AI 库存及真实 worker 用户链定向 Python **18/18**（16.097 秒），Node 全量 **106/106**。浏览器两页四屏宽、SPA、编辑保留、错误/空态及三类入口通过；库存页落点验证 `can_edit=false` 只读控件、单计划说明及默认提炼模型显示。该浏览器使用合成 API，未覆盖真实库存页保存和无人 warm 补货全流程，也不是生产验收。该历史候选中的库存页保持 arena 原样，当时尚未实现多计划；现状以上文 `7457c08` 为准。

对齐 `7457c08` 后：工作台统计、多计划、库存和后台用户链定向 Python **30/30**（35.041 秒）；Node 全量 **111/111**；浏览器两页 320/390/768/1440px、SPA、编辑保留、错误/空态及三类入口通过，追加多计划列表、`?plan=second` 深链接、普通管理员只读、主管理员新增未保存草稿。浏览器使用合成 API，断言未请求旧 `/inventory`；没有提交计划或启动付费调用，不代表生产验收。新增元数据不完整保护另执行库存专项复验。

已实现和本地验收；待总控合并、发布、部署和真实站点验收。未修改版本元数据，未新增发布说明、标签或 Release。
