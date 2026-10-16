# 服务器公共评测库存

## 范围与迁移

人工 AI 库存不再由账号独占。同一已保存 case/text 对可向不同读者分别发题，
`issues`、`human_ai_public_issues`、`blind_exposures` 和投票仍绑定读者。
首次领取不消耗公共成品；同一读者的旧 request_key 保持原左右顺序与幂等结果。
普通读者不能取消、重试公共生成任务，任务维护仍走主管理员接口及未知结果确认。

初始化新增 `human_ai_public_tasks`（公共资格/补库来源元数据）和
`human_ai_public_issues`（每读者发题映射）。迁移可重复执行，不调用模型或读取 Drive：

- 既有 human_ai_tasks 的空排队记录，以及 `public-blind-v1` 公共书库协议对应的任务进入公共库存。
- 旧同步人工 AI case 可补建任务映射；既有 task/case、owner、request_key、正文、模型快照及调用账本不修改。
- 既有 blind_battles 的首位读者发题顺序回填到新映射，ready 和 claimed 成品均可供其他读者领取。
- `plot:` 和 plot_logic_blind_runs 中的剧情实验、其他协议私人草稿不迁移。
- 凭据、用户配置、未审核文本和实验留出材料不因本次迁移公开。来源下线、转私人或用途冲突仍在领取前复核。

上传书库沿用已有共享 TXT 目录与来源资格检查；上传者仅管理员审计可见。
长篇只共享已经显式发布的对照，仍保留每读者章节/整体评测与评分记录；
未送评的研究草稿不自动公开。本次不改长篇生成/传输实现。

## 计划 API

既有 `/api/admin/human-ai/plans` CRUD、修订冲突、请求幂等及默认计划别名保持。

| 字段 | 含义 |
| --- | --- |
| `plan.target_inventory` | 1–1000，全站公共成品加在途预留的目标。多个计划共享实际库存，目标不相加。 |
| `plan.max_pending` | 1–12，本计划 queued/running/budget_wait 的容量；全部人工 AI 在途上限仍为 24。 |
| `plan.owners` | 仅旧配置/归属审计兼容，不再影响补库、领取或容量。新前端可不提交。 |
| `scope` / `target_mode` | `server_public` / `global_shared`。 |
| `owners_deprecated` | true；`capacity.per_account` 为 null。 |

旧计划缺少 target_inventory 时，按原 max_pending 读取为全站目标，下一次保存写入；
重复启动和仅编辑名称不会累计目标、换模型或重置账本。新计划默认目标 12。
停用/归档只停止在途补库，不删除已生成公共内容。未知调用原身份保留，不能通过换账号、
换计划、取消、重启或换 request_key 自动重发。

模型和时段仍可配置。上线要求由总控保存到具体计划：generation/extraction 指向同一个
gpt-6-astra profile，schedule 为 `utc_offset=480`、每周七天、17:00–21:00。
开始时间包含、结束时间不包含。旧冻结模型不可解析时显示 model_wait，不静默换快照。
此说明不代表已经修改生产配置。

每次新增发送均复核计划与窗口，包括等待实际模型槽位后、governance 持久预留后和
续写/下一阶段发送前。提炼跨窗完成先保存，正文等下次窗口；最后已发正文跨窗完成可保存 ready。
窗口及计划/人工 AI/全站预算阻塞记为 budget_wait，保留已成功步骤，不自动确认未知调用。

## 去重与失败控制

自动选择素材使用全站 `source_hash` 预留，不按 owner 分割；事务写锁内复核并创建 case。
既有 source（包括失败/未知）不会在自动补库中换身份重发，只有显式管理恢复复用原任务。
Drive source_hash 为原书 SHA256，因此同一本原书的历史 case 也阻止自动再抽该书；
本地 source_hash 为已发布正文摘要。历史重复成品不删除，每个 case 保留供审计和领取。

failed/uncertain 不计入健康库存或在途容量。新补库连续失败按 60 秒指数退避，最高一小时；
每 UTC 日全站及单计划最多 20 次新任务尝试（无源失败也计入），防止失败持续创建任务。
旧迁移记录不消耗这项新尝试计数，但既有真实调用仍消耗原每日预算。
服务重启不会清空退避、尝试计数、case 预留或预算。

## 计数与停止原因

`plans` 状态新增 `public_inventory`：

- `generated`：有已确认正文的唯一公共 case 数，包括因后续来源撤销而暂停服务的成品。
- `prepared`：ready/claimed 且基本来源条件仍成立的唯一公共 case 数。
- `generating`：queued+running；`reserved`：queued+running+budget_wait。
- `healthy_reserved`：prepared+reserved；`failed`、`uncertain`、`budget_wait`、`cancelled` 单列任务数。
- `available`、`pending_validation`、`validation_state`：状态 GET 只读确认快照，不能替代完整来源/远端/用途复核；
  有候选时 available=null、validation_state=needs_validation，pending_validation 为候选数；确定无候选时 available=0。

`workspace` 的 human_ai、long_form 同样追加 scope=server_public 及上述三项资格计数字段。
公共计数不受当前读者历史影响；`personal` 才减去该读者曝光/已评记录。human_ai 按唯一 case 去重，
claimed 不再扣除。long_form 按已发布且具备章节/整体内容的对照组去重，未发布草稿不计候选。
资格未知/结构损坏不伪报为零。GET 不下载原书、不生成正文、不执行写事务。

计划 `service_state` 包含 target_reached、capacity_wait、model_wait、schedule_wait、budget_wait、
failure_backoff、attempt_limit、source_wait；后者只在实际选材明确无源且处于退避时给出。
`stop_reason` 是对应中文说明，`retry_at` 是退避结束 Unix 秒或 null。
`inventory` 是本计划任务状态汇总，包含 claimed；全站成品只读 public_inventory，不能累加各计划重复公共总数。

## 验证记录

本地临时 SQLite、FakeDrive、loopback HTTP 与合成模型；没有生产、付费模型或真实 Google 调用。
定向回归分批通过：计划/旧库存配置/工作台 28 项，读者任务与未知重试 16 项。
公共迁移/跨账号/并发/窗口专项另有记录。原固定 `13f44a49` 发送边界脚本逐字节运行 8/8，
其中三项原红灯关闭；原公共脚本 human 2/2。

旧独立 legacy 脚本使用新调度器在同一 source 上制造旧 11 owner 状态，第二份 ready 的前置
与新全局去重冲突，原样两项失败日志保留。由独立验收维护者改为固定旧 main 产生真实 DB、
新候选初始化迁移再验证，并非修改断言放行。最终固定 SHA 的完整发送/迁移验证结果另交总控。
本对话未执行本机全仓或生产配置验收；前端对话另已报告后端66ec40e与前端8c68ee4的
HTTP/浏览器组合通过及Node180/180，独立后端验收仍待完成；发布归总控。

## 固定候选预算结果勘误（2026-10-11）

业务候选为 `66ec40e824943fa369dddeb9b295350d856a2450`。
原样独立脚本取自 `388b28e6b5790b932438c90fc9c5cbddc01467ac`，SHA256 为
`a4afd2ed6118a572cc29b6d6e49d0a6346497bd1c23db1de24e14e5d9f9e412a`。
完整运行 **14 项，13 通过、1 错误，31.655 秒**，不是全绿。

本对话此前在协作消息中误报“两个 task 均为 budget_wait 的断言已通过”，现正式撤回。
原始 observations 实际为 `['budget_wait','failed']`；状态断言位于管理员重试之后，
原调用仍使用旧 owner 权限，在脚本第 202 行返回 403，因此尚未执行该状态断言。

| 原预算测试的检查 | 实际结果 |
| --- | --- |
| 发送一次、模型为 gpt-6-astra、全站调用额度一次 | 已执行，通过 |
| 全站账本一行且 succeeded、模型槽位及队列无泄漏 | 已执行，通过 |
| 两个任务状态 | 仅 observations 记录为 budget_wait、failed；不是通过的两等待状态断言 |
| 显式重试后没有新发送、账本逐行不变 | 未执行，403 在这些断言之前 |
| 两个任务重试前后均 budget_wait | 未执行，不得报告通过 |

独立验收另报告：仅把调用适配为 `admin=True` 后，为 13 通过、1 失败，第二 worker
因单一书源已被公共去重预留而得到 source_unavailable。该结果是验收对话的独立报告，
不替代本段原样运行。后续由验收维护者提供两个独立合格来源隔离预算竞争，保留原断言与历史证据。
无源失败继续按来源问题处理，不为让预算测试通过而改成 budget_wait；公共任务权限也不放宽。

原始证据逐字节保存在
[固定 14 项 JSON](evidence/public-server-inventory/66ec40e/fixed-14.json) 与
[原始运行日志](evidence/public-server-inventory/66ec40e/public-stock-sends-fixed-14.txt)。

### 正式 HTTP 无源核对

同一固定业务 SHA 上运行独立于预算脚本的作者补充探针：**1/1，2.764 秒**。
真实 localhost HTTP handler、临时 SQLite；模型响应、开放窗口、退避时钟和 worker 存活标记为合成。
未调用生产、真实模型或远端书库。

- 计划详情、任务状态、计划列表 GET 均为 HTTP 200。
- 单任务 `status=failed`、`error_code=source_unavailable`；计划 `service_state=source_wait`。
- `stop_reason=没有新的合格公共书源，退避后再次检查`，并返回数值型 retry_at。
- 公共计数 failed=1、budget_wait=0、available=0；GET 不改任务或调用记录。
- 退避内三次 tick 均不新增任务，blind_calls=0、模型调用=0。
- 加入新的合格公开来源，模拟退避结束且合法窗口开放后，创建不同任务并以两次合成调用完成 ready；原无源失败保留。

[最终 HTTP 探针日志](evidence/public-server-inventory/66ec40e/source-wait-http-66ec40e-final.txt) 与
[探针源码存档](evidence/public-server-inventory/66ec40e/check_source_wait_http.py) 已保存。
源码用于审计；复现时放至仓库 outputs 或 tools 后执行 `python -X utf8 -B <script>`。
首次探针在输出中文 JSON 时触发本机 cp1252 编码错误，未记为通过；
[该错误日志](evidence/public-server-inventory/66ec40e/source-wait-http-66ec40e.txt) 一并保留。
最终探针修正输出编码并追加退避/新来源检查后通过，没有修改业务代码或独立预算脚本。

## 487dbfc 发布 CI 的公共库存测试契约修正

原 Linux CI `38920279764` 的四处公共库存失败均保留：普通读者取消公共任务应为 403；后台库存 owner 已为服务器；领取共享成品不减少全站库存；非阻塞 tick 的同波竞争不能保证两次成功。本次只改四个测试文件，应用与 static 树相对固定候选 `487dbfc2a1cd447b3ffee7c0bfb17b821395a661` 无差异。

- 远端元数据锁测试先验证原请求者取消返回 403，再以显式管理员服务调用取消；取消线程异常回传主测试，保持两秒内取消、不发送、无调用/成品记录断言。
- 共享下载池保留 Alice HTTP 取消 403 和失败任务未改变的负例，随后以管理员服务边界维护。reader-created 公共任务没有计划维护 HTTP 路由，不为测试新增或放宽接口。
- HTTP 旅程运行真实后台 worker：无需浏览器预热即备好一项；两个读者复用同一对、各自投票且重复投票幂等、个人已读不再候选；领取后真实 scheduler wake 不新增。通过主管理员 API 将目标 1 提到 2 才补齐第二项，调用总计四次；停用保留成品与预算账本。
- 并发用例强制持锁，八次竞争 tick 均不进入；释放后三波调度最终必须精确两条、分属两个计划，每波均不超二。再次令计划到期后并发八次，任务逐行不变且不调用模型。原同书去重断言仍保留。

本机原样四项 **3 失败、1 通过，20.985 秒**；并发本次通过不抵消原 CI 的 `1 != 2`。首轮修正四项 **4/4，15.344 秒**。增加再次到期断言后，关联四模块中的 **17/17，52.498 秒**（仅 InventoryJourney 类，未运行无关长篇旅程）。命令：

```text
python -X utf8 -B -m unittest -v test_arena_remote_guard test_arena_user_journeys.InventoryJourney test_public_server_inventory test_shared_download_pool
```

从仓库根目录执行并设置 `PYTHONPATH=tests`。逐字节[原失败](evidence/public-server-inventory/ci-38920279764/before.txt)、[首轮四项](evidence/public-server-inventory/ci-38920279764/after-four.txt)、[最终17项](evidence/public-server-inventory/ci-38920279764/final-seventeen.txt)与[文件哈希清单](evidence/public-server-inventory/ci-38920279764/manifest.json)一并保存。未运行本机全量；其余 CI 失败由对应负责人处理，组合与正式发布门禁仍由总控负责。片段/配额/预检新优化未混入本修复。
