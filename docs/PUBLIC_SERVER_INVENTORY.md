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
尚未执行本机全仓/前端组合/生产配置验收；发布归总控。
