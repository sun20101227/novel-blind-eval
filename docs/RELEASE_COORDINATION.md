# 发版协调板

总控对话：当前 Codex 总控会话。规则见根目录 `AGENTS.md`。

## 当前版本

- 数字最大远端标签及当前 Latest：[`server-v2.6.11`](https://github.com/sun20101227/novel-blind-eval/releases/tag/server-v2.6.11)，发布提交 `7acf0b1e09b599a519a925f06468e9b844fc87d5`。
- [Linux预发布38068009007](https://github.com/sun20101227/novel-blind-eval/actions/runs/38068009007)及[正式发布38068694911](https://github.com/sun20101227/novel-blind-eval/actions/runs/38068694911)均成功：Python802/802、Node145/145、归档与无Google凭据启动通过。
- 服务端只读桌面授权/提示词同步、Windows客户端便携包、完整对应源码、校验文件和客户端验收说明已发布。客户端应用05b533a、对应源码/打包75e01de；原目录322、提示词12、原页面组件样式47哈希不变。
- Windows客户端真实EXE可见窗口与包内Chromium153云端页检查通过；原生WebView2内的云端页未直接观察。需要系统WebView2，EXE未签名。未执行生产服务器升级或替换现有软件。
- 首轮Linux793项有2项测试政策依赖失败，已明确持久策略并补正反例；本机Windows全量原生异常退出未算通过。测试初始化清理修补不改变应用鉴权，最终以Linux802/802通过为准。
- 历史误编号server-v2.5.003不参与版本计算；所有已有标签保持不变。

## 待合并（功能对话完成后在下面追加一行）

| 分支 | 内容 | 测试 | 提交者 |
|------|------|------|--------|
| codex/uncertain-confirmation-authority | 统一未知结果确认的主管理员/API key边界；密钥生命周期防次级管理员/旧口令升级；账户事务及延后动作重验撤销；纯key剧情生成、管理HTML白名单入口；逐项覆盖及初装/故障前置条件见ADMIN_KEY_AUTHORITY.md。后端与HTTP测试，不改static/models/llm/drive | 自有权限/页面/密钥专项分批24项通过；固定独立测试8032260与735672b原样复验结果随候选SHA交总控。不含模型/Google/生产/全仓验收；无版本/标签/Release/main操作 | Codex |
| codex/quick-setup-safety | 管理员 API 密钥网页内存配置、跨页管理、轮换清除、权限显示、上传/下载接线与迟到结果保护；依赖后端固定17e5821d的受保护页面与生命周期授权，不合并其代码。前序63e883d快速配置修复保留；见 ADMIN_KEY_WEB_ACCESS.md | Node167/167；独立735672b管理员API3/3、8032260配置Node1/1（Python配置固定63e883d原样1/1）；固定后端归档+本前端真实loopback浏览器无Cookie跨页、模拟预算保存、错误key/清除/刷新及390px通过。无生产/付费模型/真实Drive/版本/标签/Release/main改动，整仓发布门禁交总控 | Codex |
| codex/truncated-writing-continuation | 组合 dddf1e9 发布阻塞的小补丁：仅补 API MockLLM 已完成响应的 finish_reason/JSON 类型，空正文改为明确结束的空 content；新增真实 JSON/SSE native/legacy 缺终止标记仍 unknown、不续写不重发及已知空正文失败回归。所有既有 API 断言保持；不改应用/授权路由 | 本分支完整 test_api 17/17；续写＋协议 22/22；diff-check 通过。组合原9失败1错误与028b6bb对照17/17日志已只读核实；新组合/全量待独立验收。未调用真实模型或生产，未改版本/标签/Release/main | Codex 写作 |
| codex/truncated-writing-continuation | 5e7bbf7：真实 transport/legacy 保留截断正文及终止原因；正文显式有限续写，普通断点、reviewed、长篇选题/章节、人工 AI 接入；每片段独立预算与幂等身份，unknown/暂停/额度边界保留。详见 TRUNCATED_WRITING_CONTINUATION.md；无 schema/授权路由改动 | 固定候选 5e7bbf7374961c46bb28a34513472f36124ae2f0 上原样独立验收 8032260b 的相关 4/4；最终自动生成/真实续写/协议 43/43（新增专项 15/15）。另 25/25、19/19 及治理 37/37 有重叠；扩展旧检查点断言失败已修并定向复验。不称全量；本地 HTTP、临时库/模拟 Drive，无真实模型/生产操作；未改版本/标签/Release，未推 main | Codex 写作 |
| codex/release-audit-regressions | 固定Drive实现069d8465eefbf22349b8dfc35df7bb4655b2d079（父028b6bb）隔离独立复验；8032260b原样DelayedDriveCreate及新增PrimaryDriveCAS，文件/主库内容无改动 | 原样1/1（0.016秒），扩充3/3（0.030秒）；database/raw晚完成、unknown停止、新Client恢复、已应用PUT不重发/他人写入不覆盖通过。初装工作目录创建不在范围，其他修复与整合全量仍待；仅测试/证据/文档 | Codex 独立验收 |
| codex/release-audit-regressions | 管理员key独立矩阵：18类管理GET、72组读凭据负例、48组写负例、实际确认/revision/账本；生命周期越权、读body撤销/哈希轮换、初装与Drive故障主机管理、公共前端key传递；见ADMIN_KEY_INDEPENDENT_MATRIX.md | 基线Python13方法分批最终覆盖9过4缺陷方法未过，Node1/3；保留首轮自身fixture层级错误及修正增量证据，不称单轮全绿。仅测试/文档，依赖权限和前端固定修复；无真实服务/生产/版本/tag/Release/main操作 | Codex 独立验收 |
| codex/release-audit-regressions | 028b6bb独立回归：主管理员未知确认权限、真实transport截断续写及checkpoint、失败快速配置路由、两阶段UI分组、Drive延迟创建与重启；恢复旧return跳过的CSRF/隔离/预算断言，24个旧失败分类见RELEASE_AUDIT_REGRESSIONS.md；只新增测试/证据/文档，依赖四个修复分支 | 基线Python8方法2通过6未通过（含子测试failures=6/errors=2），Node1失败，迁移相关原测试3/3通过；五类缺陷保持红灯，固定合并候选待验；合成模型/Drive与本机HTTP，无真实模型/生产/版本/标签/Release/main操作 | Codex 独立验收 |
| codex/account-management-complete | 6b46ad3候选最小阻塞修复：/users及静态别名复用HTML登录跳转与受控账户恢复页，补入统一管理员页面门禁；API仍严格JSON鉴权，不改密码重置逻辑 | 原样review_account_outage_candidate.py 5/5（24.731秒），新增页面权限本地/Drive 4/4（19.670秒）；固定候选独立重置邮件失败/手动fallback/个人key失效/新旧端点权限探针6/6（34.411秒）。真实SMTP未验，仅部署限制；无生产/版本/标签/Release/main改动 | Codex |
| codex/account-management-complete | 基于32adf0a并固定合入后端c95dad4、前端efbcd4a；独立/users全量搜索分页/详情/筛选；管理员限时一次性重置链接（邮件/明确手动）、强制改密、会话撤销、旧密码与个人key失效；固定主身份保护、会话/CSRF/Origin事务复核、修订冲突与脱敏审计；旧users别名同契约防旁路。参考sub2api/Keycloak已核验；见ACCOUNT_MANAGEMENT_COMPLETE.md | Python组合133项首轮131过2旧注入夹具失败；迁移真实写入前注入后4/4，Origin正反2/2，133个不同用例最终覆盖通过，非单轮全绿/非全仓；Node145/145；真实隔离HTTP窄屏/SPA/详情/确认取消/普通管理员同级只读浏览器通过；模拟邮件/Drive、无模型/生产。未改版本/标签/Release/main，最终发布门禁待总控 | Codex |
| codex/google-outage-acceptance | 固定ade2da4最终独立验收：旧role请求迁移为有效action/value/revision/confirm，保留普通admin403、主admin200+撤销会话；新增账号页/公开重置/一次性重置浏览器与HTTP工具，仅测试报告。6b46ad3的/users匿名及锁忙JSON阻塞已解除，历史红灯保留于GOOGLE_OUTAGE_ACCEPTANCE.md | Python原故障11+Drive页面7+账号页面4共22/22，新增独立5/5；Node145/145；合成API浏览器40/40、真实HTTP10/10。归档逐文件SHA256不变，临时服务与凭据清理；无生产/真实模型/SMTP/版本/main/tag/Release。仅本专项通过，整仓发布门禁交总控 | Codex 独立验收 |
| codex/evolution-human-loop | 7efa1f3：提交现有多计划/候选真人关联代码与只读 check_request/reserve_check 契约；最小修复模型阶段暂停误入 needs_review，保留未知确认/预算账本/已确认输出；停止扩展 schema/路由/页面。arena 两处接线及其恢复分类由 arena 负责人完成，缺 adapter 时等待依赖不发送；Drive 恢复由资源治理统一实现。见 docs/EVOLUTION_HUMAN_LOOP.md | 演进/恢复/撤销/审批/Drive 故障/迁移 40/40，补充每日限额/arena 槽位暂停及 supply 8/8；语法与 diff-check 通过。测试内接线，不声称 arena 固定版本已集成；未跑页面或全量发布门禁；未改版本/标签/Release/main | Codex |
| codex/evolution-human-loop | 独立隔离补丁：封存 evaluation 长篇的 reference_chapters，旧无 split 仍视为 evaluation；仅接受列表中的字符串，兼容旧记录及异常结构；阻止跨模块训练提议与人工 AI 公共来源复用参考正文，无 schema/路由/arena 文件改动 | 新增隔离回归 4/4（移除演进计划 WIP 后仍独立通过）；反馈及人工 AI 回归合计 25/25；合成模型/本地 HTTP/模拟 Drive，未改版本/标签/Release/main | Codex |
| codex/long-arena-supply | 679e954 后续必需 UI 修复：补齐长篇管理页内联模板字符串结束符，解除整页初始化阻断；新增实际执行初始化/刷新 VM 回归、两条真实 HTTP 与后台调度用户链；验收边界见 ARENA_USER_ACCEPTANCE.md。须与679一起交付，不将旧静态文案测试视为页面可执行 | 定向 Python2/2、Node3/3；真实桌面浏览器登录、长篇页初始化、新增任务字段与保存停用双臂任务通过，0模型调用；VM使用mock DOM/API，不称视觉验收。未重跑全量，原临时适配组合42/42仍待原样固定验收；未改版本/标签/Release/main | Codex |
| codex/long-arena-supply | 新候选双臂全新生成与匿名逐章/整体新票证据；具名计划自动供评；可选真实模型摘要/人物/事件记忆与共同历史指纹；主管理员明确账号的服务端有界人工 AI 库存；服务端派生整书来源、双向留出隔离及发送前资格检查；统一资源 scope 接入且安装异常禁止绕过。契约及依赖见 LONG_ARENA_SUPPLY_CONTRACT.md / LONG_ARENA_SUPPLY_VALIDATION.md | Python 相关99/99，最终来源改动定向29/29及DB锁外取消2/2；Node23/23；原样独立脚本工作树4/4；资源58734c1+writing716896a隔离组合42/42（writing夹具曾临时适配，非原样固定验收，待其更新SHA）；模拟模型/Drive，无真实付费调用。未改版本/标签/Release，未推main | Codex |
| codex/human-ai-ready-pool | 人工 AI 每账号预热一份、领取后补充；空库存 202 持久任务、本人状态/取消/恢复及主管理员未知计费确认；页面轮询与迟到响应保护；旧请求兼容、预算、公共源/留出资格和隔离保持；见 HUMAN_AI_PREPARATION.md | Python 人工 AI/任务/公共池/HTTP 专项首轮 34/34；最终任务专项 14/14（新增 3 项，合计覆盖 37 项）；Node 人工 AI 10/10；diff-check 通过。合成正文、模拟模型/Drive，无真实模型调用；不重复全量测试；未改版本/标签/Release/main | Codex |
| codex/named-automatic-tasks | 329c214 后续阻塞修复：旧自动化等待模型槽位时暂停仍发送；在队列等待及发送前复查持久任务身份/全局启停，恢复线程上下文；已发且确认的结果保留并复用，预算账本不清零。具名任务 API 不变 | 原始独立验收 1f84a25 3/3 + 自动化 19/19 = 22/22；原始具名长篇独立脚本 4/4；编译与 diff-check 通过。legacy/OpenAI、单任务/全局暂停零发送且健康任务继续；模拟模型/Drive，未改版本/标签/Release/main | Codex |
| codex/named-automatic-tasks | 具名长篇自动任务持久 CRUD、独立启停/时段/模型/来源/预算/进度；手填/合格公共书库/模型自动题材；真实后台按章公平推进、共享预算、重启检查点复用、未知结果需确认；兼容旧数据库与短文计划，候选真人复评 stash 保留。前端契约见 docs/NAMED_AUTOMATIC_TASKS.md | Python 定向 64/64；整书留出及发送前复核补充后具名任务 14/14；编译及 diff-check 通过。模拟模型/Drive，无真实付费调用或生产吞吐验证；未改版本/标签/Release，未推 main | Codex |
| codex/automatic-task-ui | 多自动任务前端：普通供稿显式新增入口；生成任务/长篇页面共用具名长篇列表、新增、编辑、启停与三种题材来源、独立模型/计划/预算，错误转义、轮询编辑保护及创建幂等。依赖 writing 的 codex/named-automatic-tasks API，未另建后端；README 与操作说明同步，未改 arena.html，复制/删除暂缓 | Node 专项 9/9、JS 语法和 diff-check 通过；与 writing 开发工作区进行真实本地 HTTP 契约联调：前端生成三种来源请求，多任务创建/编辑/启停/幂等/读者拒绝通过，禁止模型调用。待固定后端提交集成；最近成功字段缺失时如实显示未提供。未改版本/标签/Release/main | Codex |
| codex/ci-storage-fixtures | 测试夹具独立修复：账号、设定卡、本地制品上传/OAuth、发布资产、统计、训练导出、更新与投票显式选择 local，结束恢复配置；仅测试文件，不改变生产默认 Drive。工作流先行提交 2d42c0c 已交总控，支持不移动既有标签的手动完整验证与发布 | 清空 STORAGE 环境后先 discovery569，确认 config=drive，再混合运行13个受影响模块及CloudTest共118项：117通过、1 Windows符号链接跳过，结束config仍drive；原基线发布资产+账号12项曾10error。workflow actionlint、8段Bash语法、8非法标签/3身份负例、既有标签归档与启动校验通过；未改版本/标签/Release，未推main | Codex |
| codex/release-2.6.7 | 集成候选：公共人工 AI 与隐藏提炼、七策略多章比较与普通读者逐章盲评、training/evaluation 用途冻结、连续演进及三项 P0 修复、账号权限与共享书库、下载恢复与番茄仅元数据发现；修复早拒绝请求晚到正文导致 Win10053。详情见 INTEGRATION_ACCEPTANCE.md | 代码已冻结，最终 Python/Node/门禁/归档与启动校验运行中；各分支和旧 SHA 专项不替代本候选全量。无真实付费模型质量或生产吞吐结论；未改版本/标签/Release，未推 main | Codex 集成 |
| codex/evolution-safety-fixes | 49dbdaa 后续三 P0：全局留出与长篇 training 来源交叉排除、提议发送前重查；回滚核验覆盖模型并发槽位等待；通用状态/编辑/复制及生成方案不可重新启用已回滚写法；公共盲测 target 优先归因。仅 cherry-pick 安全提交，不重复合依赖基线 d9c9498（49dbdaa + 29fd821）；不含未完成候选真人复测关联 | 原样运行安全负责人 2bbbbf1 脚本 3/3：HTTP 403、回滚后模型调用 0、留出训练记录/提议泄漏 0；定向回归与精确命令见 docs/CONTINUOUS_EVOLUTION_SECURITY_FIX.md；无真实模型/Drive；未改版本/标签/Release，未推 main | Codex |
| codex/continuous-evolution | 默认关闭的有界连续候选调度、持久调用预算与断点复用；接入冻结 training 长篇逐章读者反馈，evaluation 与旧无 split 只留独立证据；显式映射标准/公共人工 AI 开发反馈；classic 配置实际执行、分层模型比较、复用主管理员正式发布与回滚停用。依赖账号 schema 02bdd51（已在分支），长篇来源契约 989f4c1/662dac3（由集成合入）；不修改其 schema 或通用路由 | Python 定向 101/101：连续 11、反馈契约 3、正式发布 2、HTTP 权限 9、迁移 6、自动导入 17、自动生成 23、Drive 30；Node 76/76；语法与 diff-check 通过。慢模拟模型期间 3 客户端/24 HTTP 请求 p95 27.07ms。无真实模型调用；完整门禁、打包和合并后全量交集成验证；候选真人长篇复测仍待建立关联。未改版本/标签/Release，未推 main | Codex |
| codex/auto-resume-scheduler | 重启后自动检查并续跑已授权写作与自动导入任务；复用已确认模型输出和步骤，未知结果需明确确认；worker 单飞、保留取消和配置变更保护、避免恢复与请求接纳锁反转；不包含 evolution schema/路由改动 | 自动导入 17/17（真实 worker 两轮链路，模拟模型/Drive）、自动生成 23/23、云端 30/30；Node 64/64；Python/JS 语法与 diff-check 通过；无真实模型调用，未验证生产吞吐；未改版本、标签或 Release | Codex |
| codex/download-recovery-ops | 发布前文案最小修复：清除设置页/下载说明“不会进入读者池”的旧表述，明确合格 TXT 共享只读、上传者与来源审计仅管理员可见；README 明确番茄无正文下载后端，外部 JSON 完整链路及追更仅适用于已支持书源；无功能代码变更 | README、下载/发现/番茄及用户上传说明、设置页文案交叉复核；现有 Node 发现设置/下载交接 4 项通过；diff-check 通过；未改版本/标签/Release | Codex |
| codex/download-recovery-ops | 第三批：新增 fanqie-public-rank-v1 原生公开榜单适配器、设置页选择与仅发现响应；真实官网 GET 200 / code=0 的 10 条元数据捕获与解析回归，不解码字体混淆，固定第一页/无凭据/受控代理。番茄路径不排队、不下载、不入库；保留外部授权来源完整下载链路。文档列明固定 So Novel 无番茄规则、恢复包正文协议未实测及所缺授权后端 | Python 采集器/下载/发现/公共池/番茄 41 项及 62 子测试通过；Node 10 项通过；Python 编译、JS 语法、diff-check 通过。真实探测仅官方榜单元数据；本地 HTTP 及模拟 Drive/Java/模型验证，无正文下载、付费调用、部署、版本/标签/Release 改动 | Codex |
| codex/download-recovery-ops | 第二批：发现调度加入暂停/排空、并发租约和配置变更核对；失败/取消/未确认任务不被定时重放；健康检查不请求外网并区分配置与实源验收，错误类别脱敏，轮询不覆盖未保存输入；新增来源证据、配置和既有救援运维指南。当前仍为外部 JSON 发现协议，未声称已支持番茄原生热榜 | Python 采集器/下载/发现运维/公共池 36 项及 51 个子测试通过；Node 9 项通过；编译、JS 语法和 diff-check 通过。真实本地 HTTP 配合合成来源、Java产物、Drive与模型；未进行真实小说下载、付费调用或服务器部署 | Codex |
| codex/download-recovery-ops | 公共原文池统一资格：普通/管理员/系统上传和下载、发现 TXT 可读并供随机盲测；普通目录/预览/选段同样隔离留出，校验摘要与改名副本，登记已公开使用；不扩大删除修改权，身份仅管理员可见。沿用 67f5e78 集成盲测协议；迁移依赖复用 02bdd51（本分支 340a378）。补真实本地 HTTP 合成榜单→collector→队列→模拟 Drive→擂台联调及 README/接口说明；修正 NO_PROXY 绕过采集代理 | Python 公共池/上传 22、下载/采集器 27、人工 AI/迁移 15 共 64 项通过；Node 7 项通过；编译和 diff-check 通过。真实本地 HTTP；Drive、Java下载产物及模型使用合成数据，无真实站点/付费调用 | Codex |
| codex/auto-writing-performance | 集成自动写作编排链（auto-writing-orchestration、self-running-integration、auto-writing-observability、observability-load-tests、auto-writing-observability-docs）：有界上下文与 token 预算、持久检查点/模型提示词版本、后台队列与取消恢复、脱敏事件与失败原因；另修复慢认证登录等待、任务页任务与计划独立渲染；兼容旧 generation 指纹并让最新事件可见 | Python 定向 49/49（自动生成、自动学习、编排、任务诊断、重启/运行时、并发压力）；Node 全量 64/64；合成 HTTP 压测 8 客户端业务 p95 369.17ms、健康 p99 32.03ms，107/31 请求均 200；py_compile、JS 语法与 `git diff --check` 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/auto-writing-orchestration | 有界续写上下文与设定卡、后台 token 预算守门、断点快照中的模型/提示词版本记录；保留现有并发队列、暂停恢复和重复任务保护 | Python 自动生成 18 项 + 编排边界 2 项通过；py_compile 通过；git diff --check 通过；未修改版本、标签或 Release | Codex |
| codex/test-environment-20261006 | 安装 pytest 9.1.1，完成项目环境与回归验证；无功能代码改动 | Python 全量 287 通过、1 跳过；Node 29 通过；维护模块 2 通过；Windows 单测连接抖动单独重跑通过 | Codex |
| codex/human-ai-concurrency | 84ecee0：人工 AI 擂台在后台生成占用模型队列、慢速 Drive 保存、保存失败和模型失败时的并发回归测试；修复自动生成测试等待后台任务释放的竞态；仅测试改动 | Python 全量 321 项：320 通过、1 个 Windows 符号链接用例跳过；Node 34 通过；diff --check 通过；模型与 Drive 使用模拟数据 | Codex |
| claude/sidebar-collapse-arena-bar | 桌面侧边栏可收起为图标栏（状态本地记住）；擂台底栏重排：投票等宽并与提交同行，猜 AI / 备注 / 跳过放第二行，跳过原因改为弹出菜单，底栏与正文对齐、正文底部留白随底栏高度变化，手机端更紧凑；仅前端 | Node 52 通过；diff --check 通过；本地演示服务器桌面 / 844px / 手机宽度人工检查 | Claude |
| codex/sidebar-arena-review | 第一阶段合并候选：基于 2.6.4 主线整合截图分支 a1712b2；修复 Enter 抢占跳过/模式按钮、补充跳过菜单焦点与方向键、收起侧栏首页名称，隔离底栏 actions 样式；未扩展书库及后端，版本文件不变 | Node 全量 54 通过；Python 人工 AI 7、静态资源 5 通过；diff-check 通过；本次未重做浏览器视觉验收 | Codex |
| codex/human-ai-library-arena | 第二阶段：擂台先选模式；人工 AI 保留粘贴并支持从本人上传书库选择章节/片段，按账号权限读取且不自动发送整书；移除擂台昵称提交，使用 session.username；投票后说明私人保存范围和公开自动迭代入口；私人下一版暂未实现并有专题文档 | Node 人工 AI 6 通过；Python 语法检查和 diff-check 通过；待总控合并后跑全量 | Codex |
| codex/web-interaction-performance | 模型服务设置分步目录/测试/默认用途、自动导入与补缺预览确认、任务启动预览、设置页懒加载、跨页脚本预取与公共动效限流；未修改版本文件、Release、标签或 arena.html | Node 全量 60 通过；Python 全量 368 通过、1 个 Windows 跳过，新增主线用户名专项 8 通过；全部脚本语法检查和 diff --check 通过 | Codex |
| claude/sidebar-nav-polish | 6fdf5fe：侧栏每个入口独立图标（收起后可辨认）；「管理」分组标题仅管理员可见，「关于项目」固定在底部，「我的上传」移入主导航；桌面条目加密、860px 以下高度隐藏标语，1280×800 管理员入口不再滚动；账户区改为头像+用户名与图标退出，收起时仍可用；收起时悬停/聚焦即时提示；手机菜单加遮罩、锁定背景滚动、点外部关闭、按钮显示「关闭」。仅改 static/app.js 的 header() 与 app.css 侧栏样式，已适配主线用户名统一（needs_username 显示待设置用户名）；未动擂台页和版本文件 | Node 全量 60 通过；diff --check 通过；本地演示服务器 1280×800 展开/收起与 375px 手机菜单人工验收 | Claude |
| codex/checkpoint-test-drain | 修复自动生成测试在任务终态早于 Drive 活动计数、后台池释放时的等待竞态；新增受控成功/失败清理边界回归，未修改运行时保护 | Python 全量 370 项：369 通过、1 个 Windows 符号链接跳过；Node 52 通过；自动生成专项 18 项通过；相关 3 用例重复 10 轮共 30 次通过；旧等待条件使新增 2 用例按预期失败；diff-check 通过 | Codex |
| codex/admin-account-backend | e48f2a5：严格主管理员角色变更权限、角色审计、会话/CSRF 撤销、旧账户库幂等迁移与路径/字段校验；主账号保护和维护凭据边界 | 管理员专项 32/32 通过（本地与模拟 Drive）；账户云端专项 20/20；Node 60/60；Python 语法与 git diff --check 通过。Python 全量受共享 Drive/限流测试状态干扰，未作为通过依据 | Codex |
| codex/invite-registration-backend | f334ddb：独立 INVITE_REQUIRED 邀请策略、注册 invitation_code 校验、管理员网页开关、旧配置迁移与 Drive 离线账户策略保持；未知字段拒绝 | 邀请定向 4/4；Node auth-form 8/8；Python 语法与 diff-check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/settings-site-eval-save | 修复云盘系统设置保存：布尔开关按服务端类型发送，兼容旧字符串回显；未修改值和合法修改可保存，错误类型明确拒绝 | Python `test_cloud.py` 30/30；Node `node --check static/settings.js`；`git diff --check` 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/fanqie-auto-download | 687c9e7：在现有合法 collector/bridge 队列上增加持久化启用/停用、dry-run 书单预览、URL 去重、后台限速、状态接口和脱敏管理员日志；保留人工重试、Drive 断点恢复与来源授权确认 | Python `test_downloads.py` 9/9；Python 语法、Node `--check static/settings.js`、`git diff --check` 通过；使用合成 TXT、模拟 Drive/collector，未访问真实书源 | Codex |
| codex/fanqie-download-monitor | 增加下载任务授权确认时间与脱敏持久化事件日志、管理员任务日志接口和设置页查看按钮；修复取消/重试状态更新，并补齐 dry-run、失败恢复、权限边界和日志脱敏回归；未修改版本元数据、Release 或标签 | Python `test_downloads.py` 10/10；Python 语法、Node `--check static/settings.js`、`git diff --check` 通过；Playwright UI 用例因当前环境未安装 `playwright` 未运行；使用合成 TXT、模拟 Drive/collector，未访问真实书源 | Codex |
| codex/fanqie-scheduler-recovery | 为合法下载队列增加持久化定时检查配置、管理员暂停/恢复、任务租约与原子领取、生命周期检查点和显式中断恢复；设置页增加定时控制，保留来源白名单、授权确认和 Drive 去重；未修改版本元数据、Release 或标签 | Python `test_downloads.py` 13/13、`test_cloud.py` 30/30、`test_auto_generation.py` 18/18；Python 语法、Node `--check static/settings.js`、`git diff --check` 通过；Playwright UI 未运行（环境未安装 `playwright`）；合成 TXT、模拟 Drive/collector，未访问真实书源 | Codex |
| codex/fanqie-scheduler-ops | 91fa1e3：补充下载调度运维状态、连续失败脱敏告警与确认、过期租约回收、URL 唯一约束并发去重回归、按任务/全局上限的事件保留策略；新增 `/ops` 与 `/ops/ack-alert` 管理接口 | `test_downloads.py` 16/16；Python 语法、Node `--check static/settings.js`、`git diff --check` 通过；模拟采集器与 Drive，未访问真实书源；未修改版本元数据、Release 或标签 | Codex |
| codex/download-recovery-ops | 补齐合法下载队列的管理员错误详情与一键恢复：固定错误类别/阶段/错误编号、幂等恢复仅重排队可安全中断任务、保留断点审计、限速前置、日志与运维脱敏；新增 `/error` 与 `/recover` 接口和操作说明 | `test_downloads.py` 19/19；Python 编译、Node `--check static/settings.js`、`git diff --check` 通过；使用合成 TXT、模拟 Drive/采集器，未访问真实书源 | Codex |
| codex/download-recovery-ops | 增加采集器 `collector-discover-v1`：受控代理访问部署者提供的授权 JSON 榜单、精确白名单、禁止重定向、512 KiB 响应上限、条目与书源 URL 校验、健康状态和 Compose 配置；补充未配置/成功/重定向/超大响应/非法 URL 回归 | `test_collector.py` 7/7、`test_downloads.py` 20/20、`test_user_uploads.py` 12/12；Python 编译、Node `--check static/settings.js`、`git diff --check` 通过；合成榜单与 Drive/采集器模拟，未访问真实番茄榜单 | Codex |
| codex/prompt-evolution-safety | ef51fa8 + c2e41a6：隔离的反馈评测集、提示词候选、离线评测、严格主管理员审批、版本化发布/回滚与审计；研究/候选阶段，默认关闭，未发布生产 | 隔离 local 测试 2/2；Python 语法与 git diff --check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/auth-login-identity | 3feb4e5：用户名/邮箱统一规范化登录，数据库身份键唯一约束，旧账户兼容迁移，恢复邮箱同步和并发注册保护；错误提示不泄露账户是否存在 | `test_username_identity.py` 8/8；`test_auth.py` 9/9；Python 语法与 git diff --check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/plot-logic-leaderboard | 新增公共书库随机盲测协议、服务端隐藏提示提炼与模型快照审计；新增剧情与逻辑榜单及管理员 API，四项 0–5 逻辑评分，公开读取去除来源和内部提示 | plot_logic 模块 smoke 通过；Python 全量语法检查、git diff --check 通过；旧人工 AI 测试仍发送已禁止的用户正文，按新协议返回 400，需总控合并后更新测试夹具 | Codex |
| codex/evolution-release-gates | 增加模型自进化发布前综合门禁：剧情逻辑、长上下文、成本/敏感信息扫描、批准回滚演练，以及只读 CI 工作流和操作说明；恢复三类合并功能的 schema/API | `python -B tools/evolution_release_gate.py`、Node 全量和 `git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
| codex/long-context-score-dashboard | 展示三种长上下文压缩策略的剧情逻辑四维评分、前后文一致性和失败恢复对比；新增逐轮评分账本、脱敏管理员 API、管理仪表盘和操作说明 | 门禁通过；Python 长上下文专测 4 项通过；Node 全量 66 项通过；`py_compile`、`git diff --check` 通过；完整 Python 回归因环境长测中断，未作为通过依据 | Codex |
| codex/long-context-experiment-calibration | 新增固定种子、模拟模型的三策略离线校准；验证四维评分、单次故障恢复计数、调用次数和 fingerprint 可重复，并补充非法 seed/请求边界测试 | 校准 CLI seed=17 两次 fingerprint 一致；校准与长上下文回归 7 项通过；`py_compile`、`git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
| codex/long-context-regression-gates | 将校准 CLI 接入发布前门禁；增加三种模型快照形态与三种压缩策略兼容矩阵、脱敏 retry_recovered/retry_pending 告警和门禁失败条件 | `python -B tools/evolution_release_gate.py` 通过；校准/长上下文回归 8 项、Node 面板 2 项、`py_compile`、`git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
| codex/auth-integration-regression | 52c5bb3：跨模块安全回归；统一用户名/邮箱身份键与邀请注册策略，Drive 故障时保留账户登录/注册与管理员维护入口，隔离私有书库上传者，限制提示词演进主管理员写操作；未修改版本元数据、Release 或标签 | `test_cloud_accounts.py` 20/20；`test_auth_integration_regression.py` 9/9；Python 语法、`git diff --check` 通过 | Codex |
| codex/auth-recovery-drill | 47af213：Drive 故障认证救援演练；邀请门禁与规范化并发注册、旧维护会话锁复用、密码撤销与旧备份恢复、API key/管理员令牌/自动化令牌越权、账户库丢失时安装口令救援；修复维护会话在账户连接内被误判失效 | 新增演练 5/5；维护入口回归 5/5；Python 语法、`git diff --check` 通过 | Codex |

| codex/plot-logic-leaderboard | 新增公共书库随机盲测协议、服务端隐藏提示提炼与模型快照审计；新增剧情与逻辑榜单及管理员 API，四项 0–5 逻辑评分，公开读取去除来源和内部提示 | plot_logic 模块 smoke 通过；Python 全量语法检查、git diff --check 通过；旧人工 AI 测试仍发送已禁止的用户正文，按新协议返回 400，需总控合并后更新测试夹具 | Codex |
| codex/evolution-release-gates | 增加模型自进化发布前综合门禁：剧情逻辑、长上下文、成本/敏感信息扫描、批准回滚演练，以及只读 CI 工作流和操作说明；恢复三类合并功能的 schema/API | `python -B tools/evolution_release_gate.py`、Node 全量和 `git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
| codex/auth-cross-module-security-regression | 公共云端书库改为已登录用户共享只读；普通用户目录、上传回执和章节/片段接口脱敏，管理员目录保留上传者审计信息；补充跨用户、个人密钥、分页、Drive 文件类型/篡改、导出和前端回归 | Python `test_user_uploads.py` 18/18、`test_auth_integration_regression.py` 9/9、`test_cloud.py` 30/30、`test_cloud_accounts.py` 20/20、`test_auth_cross_module_security.py` 4/4、`test_admin_account_security.py` 32/32；Node 64/64、上传页浏览器回归 320/390/768/1440px、语法检查和 diff-check 通过；模拟 Drive，未写生产数据 | Codex |
| codex/self-running-integration | 管理任务接口返回模型/提示词版本、后台暂停状态、任务/队列/模型并发与 token 门禁；任务页展示门禁、版本和可恢复检查点；依赖 auto-writing-orchestration 的长文预算与快照 | Python jobs 2/2；编排边界 2/2；Node 全量 60/60；JS 语法与 diff-check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/auto-writing-observability | 任务错误详情与事件日志脱敏展示；预算/暂停/取消/恢复事件结构化记录；长文 checkpoint 仅审计模型/提示词版本与上下文长度，不返回提示词、正文或密钥 | Python jobs 4/4；恢复/诊断 12/12；Node 恢复与轮询 6/6；JS 语法与 diff-check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/observability-load-tests | 新增后台高并发写作压力回归：有界队列超载拒绝、排队取消、失败恢复、Drive/后台计数释放；新增前端多轮询器 200 次刷新压力、单飞、4999/5000ms 尾延迟和取消清理回归 | Python observability load 1/1；Node 压力/轮询 6/6；Node 语法、Python 定向测试与 diff-check 通过；仅测试改动，未修改版本元数据、Release 或标签 | Codex |
| codex/auto-writing-observability-docs | 新增自动写作监控与容量边界文档：后台任务/队列/模型/token 上限、日志保留与脱敏、轮询尾延迟、取消/暂停/恢复和 uncertain 边界；链接恢复诊断与性能报告 | 文档变更；引用的压力回归已由 codex/observability-load-tests 验证 Python 1/1、Node 6/6；diff-check 通过；未修改版本元数据、Release 或标签 | Codex |
| codex/human-ai-evolution-regression | 公共真人片段服务端盲测人工 AI 模式（隐藏来源和提炼提示、失败重试与未确认调用保护）；长上下文擂台扩展六种策略并记录压缩/记忆/检索/伏笔/矛盾/延迟/token 指标；补充验收矩阵和回归夹具 | `test_human_ai` 9/9、`test_api` 17/17、`test_cloud_accounts` 20/20、长上下文/剧情/自进化/集成专项 9/9；Node 64/64；`python -B tools/evolution_release_gate.py` 通过；`git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
| codex/human-ai-protocol-fix | `/api/human-ai` 强制公共书库随机盲测；拒绝用户正文及来源字段，Drive 仅筛选读者上传，来源元数据仅留服务端审计；前端移除粘贴入口并脱敏盲测说明 | Python `test_human_ai.py` 4/4、`test_cloud.py` 30/30；Node `human-ai-arena.test.cjs` 6/6；py_compile 与 `git diff --check` 通过；模拟 Drive/模型，未写生产数据 | Codex |
| codex/plot-logic-leaderboard | 新增公共书库随机盲测协议、服务端隐藏提示提炼与模型快照审计；新增剧情与逻辑榜单及管理员 API，四项 0–5 逻辑评分，公开读取去除来源和内部提示 | plot_logic 模块 smoke 通过；Python 全量语法检查、git diff --check 通过；旧人工 AI 测试仍发送已禁止的用户正文，按新协议返回 400，需总控合并后更新测试夹具 | Codex |
| codex/long-context-arena | 长篇生成擂台研究版：固定模型快照、三种有界上下文压缩策略、多轮续写、逐轮上下文/提示/结果快照，失败后从已保存轮次恢复；与公开擂台分离 | 长上下文专项 2 通过；Node 全量待总控合并后验证；diff-check 通过；未改版本/Release/main | Codex |
| codex/auth-cross-module-security-regression | 公共云端书库改为已登录用户共享只读；普通用户目录、上传回执和章节/片段接口脱敏，管理员目录保留上传者审计信息；补充跨用户、个人密钥、分页、Drive 文件类型/篡改、导出和前端回归 | Python `test_user_uploads.py` 18/18、`test_auth_integration_regression.py` 9/9、`test_cloud.py` 30/30、`test_cloud_accounts.py` 20/20、`test_auth_cross_module_security.py` 4/4、`test_admin_account_security.py` 32/32；Node 64/64、上传页浏览器回归 320/390/768/1440px、语法检查和 diff-check 通过；模拟 Drive，未写生产数据 | Codex |


| codex/integration-security-audit | 02bdd51：离线 self_evolution 三表与生产 evolution schema 隔离，旧库完整性校验及原子重命名迁移；4520c68：可选旧研究路由兼容补丁，供集成人员选择；详见 docs/INTEGRATION_SCHEMA_AUDIT.md。按最新分工仅在功能分支登记 | 迁移 6/6、离线/生产安全 4/4、HTTP/Drive 合约 3/3；扩展 25 项 24 通过（长上下文缺 compression_ratio）；账户安全 61 项 60 通过（人工 AI 错误文案断言不匹配）；编译及 diff-check 通过。未改版本元数据/Release/标签，未推 main | Codex |

| codex/integration-security-audit | 安全收尾：bce8013 稳定主管理员身份（集成已采用为 2fd530e）；815e238 严格设置类型与关闭邀请后的共享阅读修复；9c83622 隔离测试站点 HTTP 配额且保留真实限流。详见 docs/INTEGRATION_SECURITY_AUDIT.md；按收尾分工仅提交功能分支 | 分支混合 HTTP/Drive/账号/任务回归 96/96、管理员 41/41、Node 74/74；固定候选 2fd530e 原始仍缺 815e238，候选加该补丁的相关 HTTP 5/5；未冻结最终候选，未声称全量集成通过；语法和 diff-check 通过；未改版本/标签/Release/main | Codex |

| codex/integration-security-audit | 29fd821 最终候选只读复核：815e238→fe853c0、9c83622→14ea698 补丁内容完全一致；用途隔离及权限已复核，本范围无未修复代码级发布阻断；详细证据与范围见 docs/INTEGRATION_SECURITY_AUDIT.md | 固定候选混合 137 项：136 通过、1 次 WinError 10053 连接中止；故障救援单独复跑 5/5，用途隔离/长篇权限与恢复 11/11；不将混合运行称为全通过，最终全量门禁及后续写作差异待总控；仅文档、未改集成目录/版本/标签/Release/main | Codex |

| codex/integration-security-audit | 49dbdaa 新增三项发布阻断复现与交接：跨模块留出进入长篇训练反馈、回滚后排队演进仍调用、普通管理员通过通用状态接口重新启用回滚写法；仅新增独立只读审查脚本与精确 HTTP/SQL 前置文档，修复归写作负责人 | 原有演进定向 16/16；新增隔离脚本在 49dbdaa 上稳定复现 3 个失败（分别泄漏留出文本、新增 4 次模型调用、HTTP 200 后可再次生成）；修复前不予发布；未写集成目录/版本/main | Codex |

| codex/integration-security-audit | b766cdc 原样固定提交安全复验：原三项演进阻断全部关闭，新增两项未回滚正常功能对照；脚本 b6c4990，详细证据见 docs/CONTINUOUS_EVOLUTION_SECURITY_REVIEW.md；未合入或重复应用依赖父提交 | 独立三项复现＋两项正常对照 5/5；相关演进/反馈/撤销/预算回归 23/23；回滚后 0 新调用、重启用 HTTP 403、留出不进入提议，正常写法 HTTP 200 且生成和排队演进成功；仅审查脚本/文档，未改集成目录/版本/main | Codex |

| codex/automatic-tasks-acceptance | 自动任务精简独立验收：两任务共享预算、未知调用隔离、暂停发送边界；新具名任务及库存可移植验收脚本；仅测试/文档，f15e063 ci-storage-fixtures 继续待合入 | 旧自动化新增3项2过1失败：等待模型名额期间暂停仍发1次；复用高风险6/6；实现方提交前隔离快照长篇4/4、库存2/2，非最终提交通过；待writing修停止边界及固定候选复验，详见 docs/AUTOMATIC_TASK_ACCEPTANCE.md；未改业务/版本/main | Codex |

| codex/automatic-tasks-acceptance | 固定 22f161da374bb6b63809b20ce4d5d77b72353707 人工 AI 库存独立验收：账号隔离及脱敏、跨账号并发预算与重启、ready 后留出阻断、主管理员会话/CSRF/明确确认未知调用；本范围可合并，无新增实质阻塞，详见 docs/AUTOMATIC_TASK_ACCEPTANCE.md | 独立 4/4（7.434 秒），临时库及模拟 Drive/模型；未重复作者全套，不替代最终发布验收；旧 automation 停止边界另待修复，f15e063 ci-storage-fixtures 继续待合入；仅测试/文档，未改版本/标签/Release/main | Codex |

| codex/global-resource-governance | 基于 b1c489c 并同步 92c88d0 的下一批横向治理：统一模型调用/token 持久预留、步骤/账号范围与未知结果保护、3:1 有界队列、取消 Future 释放容量、主管理员网页预算与确认；公共契约 docs/RESOURCE_GOVERNANCE_CONTRACT.md；不属于 2.6.8 | 阶段治理/自动化/时段/救援 33/33，协议及 HTTP 12/12（有重叠），嵌套范围专项通过，Node 8/8；全量及 arena 独立验收待后续；模拟模型/Drive，未改版本/标签/Release/main | Codex |

| codex/global-resource-governance | 固定 arena 84bfca4 独立验收：新 run/票证据绑定、evaluation 不训练、撤销来源、HTTP 权限/CSRF/主管理员确认通过；发现同一本公共书不同片段跨 evaluation/training 未拦截，交 arena 修复，详见 docs/LONG_SUPPLY_INDEPENDENT_REVIEW.md | 独立 4 项 3 过 1 失败；正常无关书训练对照通过；只增加验收脚本/文档，不改 arena/总控目录；不属于 2.6.8 | Codex |

| codex/global-resource-governance | 收尾交接：419e24c 统一模型调用/token 持久预算、公平队列、取消与未知结果保护、网页预算管理；612d1db 长篇独立验收。同步 origin/main；未实施 Drive 自动恢复；完整待办见 docs/RESOURCE_GOVERNANCE_CONTRACT.md；当前不可标为可合并 | 固定 58734c1：Python 全量 621 项，614 通过、5 失败、1 错误、1 跳过（重试/调用状态、槽位测试兼容、Drive 保存次数）；Node 93/93。arena 84bfca4 独立 3/4，实现方未固定树 4/4 仅交接，待新 SHA 复验。未改版本/标签/Release；main 仅追加本协调行 | Codex |

| codex/global-resource-governance | 独立固定复验：resource 58734c1 + writing 1c273e5 + arena 最终 6ffef3d；原整书隔离问题关闭，真实槽位/回调/双层未知确认通过，保留 request_external 锁外读取及全部 schema/路由；679e954 页面解析失败已由 6ffef3d 修复，详见 LONG_SUPPLY_INDEPENDENT_REVIEW.md | 原脚本 4/4；原样后端组合 28/28、独立 2/2；最终新增 HTTP 后台流程 2/2、页面 3/3 及内联初始化/记忆引用探针通过。未重复无关全量；resource 原全量 5 失败/1 错误仍未修，统一 Drive 自动恢复尚未交付，不能宣布整体可发布；仅脚本/文档、未改版本/标签/Release/main | Codex |

| codex/global-resource-governance | 按总控固定 resource 58734c1 + writing 8ea834a + arena 6ffef3d，再建原样组合（树 5877212）；与此前组合的业务/页面/测试无差异，未适配 callback。引用实现方桌面/390×844 投票和库存 JSON，记录文件 SHA256、预制正文/合成模型/临时本地库边界，未重跑浏览器 | 接入 17/17、零跳过，23.787 秒；保留既有后端和页面证据，不使用临时 42/42 放行。resource 原全量 5 失败/1 错误仍未关闭；统一 Drive 自动恢复无实现/固定提交。仅文档、未改版本/标签/Release/main | Codex |
| codex/global-resource-governance | 71fde45：有界单飞、可取消的 Drive 自动恢复与网页状态，未知写入先核对且不重发；b7623dd：固定 resource 58734c1 + writing 8ea834a + arena 80fb083 / 385ab77 的独立增量验收及 unknown 取消契约。详见 DRIVE_AUTOMATIC_RECOVERY.md 与 LONG_SUPPLY_INDEPENDENT_REVIEW.md | Drive 原有 74/74、新增恢复及离线 HTTP 16/16、Node 95/95；arena 80fb083 独立 3/3+2/2、页面13/13，385ab77 独立1/1、页面5/5，均模拟模型/Drive。原全量5失败/1错误仍未关闭；新候选浏览器、多计划固定SHA待验。未改版本/标签/Release；main仅追加本行 | Codex |

| codex/long-arena-supply | 80fb083 长篇阶段/诊断/安全重试/管理员正文；385ab77 库存配置与冻结说明；7457c08 独立人工 AI 多计划：两模型选择、原子迁移、修订并发保护、独立启停预算、冲突归属、归档留账及未知取消不换身份。契约与边界见 HUMAN_AI_MULTI_PLANS.md | 长篇 Python20/20、Node13/13；多计划11/11（最终强化未知取消/重启/并发另1/1）、已有人工AI/任务/用户链34/34、库存7/7、治理适配与远端守卫5/5、库存页面9/9。合成模型；完整浏览器及全站资源组合待验，未称可发布；本次未改版本/标签/Release；按总控最新要求仅在功能分支登记、未推main | Codex |
| codex/global-resource-governance | d1e2fdd：固定 resource 71fde45（含 Drive 自动恢复）+ writing 8ea834a + arena 7457c08 原样组合，树3df0093；多计划真实全站一次额度、嵌套scope计费身份、unknown取消占用与双层恢复、真实槽位后停用独立验收，详见 LONG_SUPPLY_INDEPENDENT_REVIEW.md | 独立多计划3/3、Drive交叉3/3、页面9/9；只模拟最终传输，未替换scope/slot/guard。本范围无新增接入阻塞；原全量5失败/1错误及完整浏览器缺口仍保留，非整仓发布通过。未改版本/标签/Release；main仅追加本行 | Codex |

| codex/global-resource-governance | bcdbfbb：关闭指定三项旧资源失败，仅将slot替身改真实队列并精确验证模型测试必要的Drive预算/结果写；8965b25：真实schema工作台独立验收。固定resource bcdbfbb + writing 8ea834a + arena 7457c08 + workspace 1b8bdd3，树d5febe7，详见 RESOURCE_BLOCKERS_REVIEW.md | 原样指定3项2失败1错误；修复后三相关模块36/36，工作台真实Drive快照/HTTP独立3/3，单页5/5，零跳过。默认计划子集/去重/状态/权限/路由与故障不伪零通过；另3项auto_generation归writing待纳入，完整浏览器和最终全量仍待总控。未改业务保护/版本/标签/Release；main仅追加本行 | Codex |
| codex/workspace-inventory | 7d1139c：工作台与任务页分列普通 AI 文章/配对、人工 AI 未领取准备库存、长篇实验组/版本/累计章节；新增只读快照统计与会话个人范围，未知/待来源核验不报零；新增人工 vs AI 库存计划入口 /human-ai-inventory#inventoryForm（全站单例，普通管理员只读/主管理员配置）。基于 main 5ebe419 并包含 arena 6ffef3d 依赖；建议先合 arena，再挑取本功能提交；详见 docs/WORKSPACE_INVENTORY.md | Python 相关回归 51/51（含新增 9）；Node 99/99；工作台及任务页 320/390/768/1440px、SPA、未保存表单保留、错误/空数据、库存管理及长篇/普通擂台入口浏览器通过；只读临时库/模拟服务，无付费或生产写入。未改版本/标签/Release，待总控发布及线上验收；仅功能分支登记 | Codex |

| codex/workspace-inventory | 对齐 arena 固定 80fb083（替代此前 6ffef3d 依赖）；三类数量功能仍为 7d1139c。本补丁明确长篇卡片是已保存状态，将实时进度/错误/正文/重试引向既有 /jobs#long-tasks 与 arena 组件；人工 AI 保留 /human-ai-inventory#inventoryForm 全站单例，未接入未实现的多计划 API；没有修改 long-tasks.js 或长篇业务后端 | 对齐后 Python 定向 29/29（44.585秒，库存/进度/任务/worker用户链）、Node全量103/103；两页四屏宽/SPA/编辑保护/错误空态和库存入口浏览器复验通过，追加工作台→长篇任务→已保存正文点击及 execution阶段显示（浏览器接口为合成，不称真实worker/线上验收）；无本范围兼容阻塞，未改版本/标签/Release/main | Codex |

| codex/workspace-inventory | 对齐 arena 固定 385ab77（父80fb083）；核心三类数量修复7d1139c、进度入口对齐832b734保持。本补丁拆分人工 AI 全站未领取库存为单例计划 plan_prepared 与其他预热 other_prepared，按实际计划关联去重，不取最近50任务数；入口仍 /human-ai-inventory#inventoryForm 单例，不修改库存页或long-tasks.js，不声称多计划已完成 | Python 定向18/18（16.097秒，含库存/worker链及新增51份库存去重专项）、Node全量106/106；两页四屏宽/SPA/编辑/错误空态/三类入口浏览器通过，追加385ab77只读落点及单计划/提炼模型说明（合成API，不替代真实保存与无人warm全链或生产验收）；无本范围阻塞，待总控发布和线上验收，未改版本/标签/Release/main | Codex |

| codex/global-resource-governance | 71fde45：有界单飞、可取消的 Drive 自动恢复与网页状态，未知写入先核对且不重发；b7623dd：固定 resource 58734c1 + writing 8ea834a + arena 80fb083 / 385ab77 的独立增量验收及 unknown 取消契约。详见 DRIVE_AUTOMATIC_RECOVERY.md 与 LONG_SUPPLY_INDEPENDENT_REVIEW.md | Drive 原有 74/74、新增恢复及离线 HTTP 16/16、Node 95/95；arena 80fb083 独立 3/3+2/2、页面13/13，385ab77 独立1/1、页面5/5，均模拟模型/Drive。原全量5失败/1错误仍未关闭；新候选浏览器、多计划固定SHA待验。未改版本/标签/Release；main仅追加本行 | Codex |

| codex/workspace-inventory | 对齐 arena 固定7457c08独立多计划（已同步main f2390ff）；工作台/任务入口去除硬编码单例，人工AI按唯一task_id及human_ai_plan_tasks汇总全部计划、默认计划子集及其他预热，不按目标账号或最近50项重复计数；旧schema显示单例、部分迁移/缺能力显示待核验，详见WORKSPACE_INVENTORY.md。保留7d1139c三类计数及832b734长篇入口；未修改arena库存页/long-tasks.js | Python组合30/30（35.041秒），补充部分schema保护后库存专项11/11；Node全量111/111；两页四屏宽/SPA/表单/错误空态/三类入口及多计划列表、指定计划深链、管理员只读/主管理员新增未保存草稿浏览器通过（合成API，零旧inventory请求，未提交真实计划或付费调用）。无本范围阻塞，最终组合/发布/生产验收归总控，未改版本/标签/Release/main | Codex |

| codex/auto-generation-governance-repair | 指定 resource71fde45 + writing8ea834a + arena7457c08 原样复现并关闭三项 auto_generation 阻塞；经授权最小修缺 usage 保存、最后一次预留重复拒绝、校验拒绝缓存及发送前错误误记 unknown；真实主管理员 HTTP 全站确认、原预算/结果保留。浏览器独立补丁仍为 2764c79，见 docs/AUTO_GENERATION_GOVERNANCE_REPAIR.md | 定向 47 个不同测试分批最终通过、零跳过：44项首轮42通过/2旧文案失败；固定基底同样复现后修测试兼容，两项+Drive三项5/5。原三项和正常对照通过；未跑全量、无生产模型/Drive；未改 schema/路由/前端/版本/标签/Release/main | Codex |
| codex/evolution-human-loop | 真实隔离浏览器验收后补齐已有独立演进计划入口、新票等待原因、独立启停和主管理员明确批准/启用；旧连续研究列表排除计划运行；提交幂等及单飞保护。保留旧固定提交，详见 docs/EVOLUTION_USER_ACCEPTANCE.md | Python 连续演进 11/11；Node 定向 12/12；浏览器创建甲乙、甲暂停恢复、甲 3/3 新票批准但未启用、乙仍 0/3、普通管理员只读通过，console error 为空；合成模型/临时库，未验生产；语法及 diff-check 通过，未改 schema/路由/版本/标签/Release/main | Codex |

| codex/long-arena-supply | 纯证据补充：总控在固定 ab071e2 独立 IAB 完成双模型/多计划正常、冲突、独立启停、双页409保留编辑、归档、unknown取消可查；本对话保存最终脱敏审计并关闭临时站点，见 HUMAN_AI_BROWSER_ACCEPTANCE_AB071E2.md 与 evidence/human-ai-browser-ab071e2.json | 实际本机模型请求3次（成功2/未知1）；39.28秒双采样及关停记录一致，未知取消后约196秒无新发送；A2次5945、B0、C1次3849，原task/case/全站operation保留。631源文件hash未变；无新测试/功能/生产调用；同步总控main70a4e4a，不自行发版 | Codex |
| codex/account-management-ui | 账户管理侧栏入口、前置管理区、搜索/角色/状态筛选；保留唯一主管理员角色授权与普通管理员读者启停边界；修复 settings 身份 Promise 拒绝/超时、侧栏空白、登录维护入口和 SPA 错误响应跳转。仅前端及测试，未触碰后端或其他工作区草稿。见 ACCOUNT_MANAGEMENT_UI.md | Node 136/136；Python 账户权限41/41、维护5/5；原样独立浏览器28b3c6b六场景40/40；其Python11项仍6过5红（52子断言，后端页面壳/账户锁待组合修复）；本地四宽度检查、语法与diff-check通过；无生产操作/版本/标签/Release/main | Codex |
| codex/account-management-ui | 589731b 后续：侧栏身份重试复用失败设置页的身份核验与面板加载流程；明确身份验证阶段，避免只更新侧栏。新增固定 e7fdc74 真实 HTTP 验收记录，后端问题仍明确标红；不改后端 | Node137/137，合成API浏览器6场景40/40；原样真实HTTP工具4场景1过3红（根页503/身份锁待后端组合），不以VM通过替代完整恢复链；语法与diff-check通过；未改版本/标签/Release/main | Codex |

| codex/google-outage-acceptance | 独立基线32adf0a故障验收：根页JSON、登录回根页/冷进程重启、账户锁有界性、Google网络/token失败、业务拒绝与主admin授予权限；完整设置页浏览器复现sessionReady拒绝后无限验证，见GOOGLE_OUTAGE_ACCEPTANCE.md。只测试/报告，待后端/UI固定SHA | Python11项：6通过、5项红（52失败子断言、0错误/跳过）；浏览器6场景4过2红、32/40检查。故障明确复现，非发布通过；真实loopback/合成Google与UI API、无模型/生产写入；未改版本/main/标签/Release | Codex 独立验收 |

| codex/google-outage-acceptance | 28b3c6b基线验收补充：加入整页浏览器→真实loopback HTTP→临时持久账号/真实Store恢复链，只有Drive传输合成；为后端/UI固定SHA组合准备，无应用实现修改 | main32adf0a真实浏览器4场景1过3红：根页匿名/登录后JSON、身份锁忙无重试；实际admin暂停/重连前半链及读者拒绝通过。保留原11项Python断言，不重复无关测试；临时站点/凭据已清理，无生产/模型/版本/main/tag/Release | Codex 独立验收 |
| codex/drive-outage-account-access | Google 故障紧急后端：受保护页面先验独立账户，保留角色/改密/旧链接规则；账户锁有界503且不清Cookie；身份库故障页面提供恢复入口；公共配置/救援状态不等待业务快照锁；普通冷启动后台连接Google，HTTP身份与救援可用。账号角色API审计无新增缺口；前端验证错误由UI分支修，见 DRIVE_OUTAGE_ACCOUNT_ACCESS.md | Python3.12相关158/158；总控固定28b3c6b独立HTTP验收原样11/11（断网/令牌/冷进程/账户锁/权限及恢复链），新测试7项包含真实run.py阻塞Google期间账户与暂停恢复。语法及diff-check通过；模拟Drive/模型，未做生产或组合浏览器验证；按本次紧急范围仅功能分支登记，未改版本/标签/Release/main | Codex |

| codex/google-outage-acceptance | 固定后端c95dad4 + UI589731b原样组合f082a4c独立故障/权限验收；Google断网/token失败、根页HTML、账户锁有界、重启、主admin授予权限、业务拒绝与真实浏览器锁解除→重试→面板→暂停/重连全部完成。见GOOGLE_OUTAGE_ACCEPTANCE.md与evidence/google-outage-combined-f082a4c.json | 组合Python18/18（77秒）、Node136/136、原合成API浏览器40/40、真实HTTP浏览器4/4；工具从旧文案匹配加强为必须观察真实503后放锁，未改应用或原11项断言；侧栏错误态挤压已单列反馈。临时服务/凭据清理，无生产/真实模型/版本/main/tag/Release；非全量发布门禁 | Codex 独立验收 |

| codex/account-management-complete | 基于50fe0ec仅修早拒绝测试：真实业务PUT /api/admin/variants/2严格401/API密钥头重复；账户/accounts/2与/users/2分别严格403/此操作仅允许账户登录会话；不改应用dispatch或任何应用代码 | test_http_rejection_body 6/6（3.596秒）：三个端点各10次延迟小body、缺失1GiB body小于1秒、Connection close与worker释放，body/read_body/change/legacy admin/identity均零调用；本地与Drive账户凭据/CSRF回归2/2（7.875秒）。应用与50fe0ec无差异；未重跑全仓，未改版本/标签/Release/main | Codex |

| codex/desktop-prompt-sync | 复用网站账号的设备码+PKCE S256浏览器明确授权；独立prompts:read限时令牌绑定批准会话，可撤销且改密/禁用/重置失效；仅active正式公开发布提示词的有界revision/replace快照与原始UTF8 SHA256；授权页复用现有网站样式，fanqie原项目零修改。契约DESKTOP_PROMPT_SYNC.md已与客户端负责人对齐 | 新增本地/Drive真实HTTP21/21（84.044秒），原登录/页面/早拒绝19/19（51.493秒），原前端13/13；真实浏览器登录→填码明确授权→兑换→授权列表→撤销通过，控制台0错误；跨项目真实HttpClient联调待固定提交后补证据。仅临时身份/合成提示词，无生产/模型调用；未改版本/标签/Release/main | Codex |

| codex/desktop-prompt-sync | 固定应用a9d1f11986db67cab0d3d8f4b4c6770548bfd4f1后跨项目真实HttpClient联调完成；本次追加只含文档与原始脱敏报告，服务器代码保持不变 | 客户端实际调用临时Python服务器19/19：网站登录/CSRF/PKCE/me/首快照/unchanged/替换/回滚/停用/管理越权拒绝/退出隐藏缓存/撤销401；报告docs/evidence/client-prompt-contract-a9d1f11.json（客户端原始文件SHA256 07B8489F7D3825B1A0E65BA4D8716ECB191014348A7F1585C11AA6092DE7E5D6）。最终Drive故障和旧个人key兼容3/3；非全仓、无生产或版本/main/标签/Release操作 | Codex |

| codex/desktop-prompt-sync | 最终收尾仅追加890c1abe的跨项目复验报告；服务器应用/测试/fixture保持a9d1f11不变。契约与限制见DESKTOP_PROMPT_SYNC.md，客户端最终本地SHA由其负责人另交 | 真实HttpClient→临时Python服务器再次19/19，docs/evidence/client-prompt-contract-890c1abe.json；客户端报告云模块37/37、UI23/23及原文件哈希不变。服务器关键安全专项21/21、原回归19/19+3/3、前端13/13保持原证据；未新增运行全仓或实机打包，未改版本/main/标签/Release | Codex |
| claude/program-reading-745317 | 任务确认重试同步确认全站账本（长篇/人工AI/生成/自动导入卡死修复）；模型快速配置、手动模型ID、就绪检查；云盘写入核对重试；管理员API密钥等同主管理员；截断正文续写；拆分admin路由；系统健康；文档索引。用户在本对话明确要求发布 2.6.12 | 本机 Node 150/150；拆分前后 Python 802 项结果一致（3 项 Windows 控制台编码失败，UTF-8 下通过）；新增与改动相关测试全部通过；全量以标签触发的 Linux CI 为准 | Claude |
| claude/program-reading-745317 | server-v2.6.12 标签 Linux 校验失败（4 项测试断言旧的账本确认与管理员密钥规则），未发 Release，标签保留；更新测试为新规则后以 2.6.13 发布 | 失败的 4 项本机通过；以 server-v2.6.13 标签的 Linux CI 为准 | Claude |
| codex/quick-setup-safety | 基于028b6bb：快速配置先测试后切默认，首次失败不激活路由；快照/分组/路由修订复核防并发覆盖，复用绑定保留参数与启停；两阶段页面复用group_id并清除已保存密钥，更换凭据隔离候选；见QUICK_SETUP_SAFETY.md | 总控原样后端/UI复现各通过；Python定向45/45、最终多绑定强化1/1，Node全量152/152；真实本地HTTP+合成模型/Drive，未跑全仓Python或生产/视觉验收。独立工作区，未改版本/标签/Release/main，仅功能分支登记 | Codex |

| codex/drive-create-idempotency | 069d8465eefbf22349b8dfc35df7bb4655b2d079：新建文件先预分配Google文件ID并以目录If-Match在云盘记录，重试/重启沿用原ID；原主库永久编号、连续不可见保留unknown、末次应答核对、不同上传不覆盖未确认槽位；不新增本地业务状态。首次安装目录metadata-only创建另属旧路径未解决，见DRIVE_CREATE_IDEMPOTENCY.md | 固定功能候选相关Python101/101、零跳过；独立8032260 DelayedDriveCreate原样1/1（database/raw两场景），测试hash见交接；语法及diff-check通过。合成Google/模型、未生产或全量发布；未改版本/tag/Release/main | Codex |
| codex/release-audit-regressions | 固定权限实现17e5821d70663776aafb929b9cda4e2afeb4b6df（父028b6bb）隔离独立复验；原样8032260权限/账本3项与735672b密钥13项，补页面白名单/故障壳、延后撤销及恢复前轮换；见ADMIN_KEY_INDEPENDENT_MATRIX.md | 原样16/16（61.656秒），补充3/3（10.373秒）；归档693文件逐字节不变，固定测试blob一致。首次解压未就绪的导入错误单独保留；仅后端专项通过，前端组合/全仓待验；仅测试证据文档，无真实外部/版本/标签/Release/main操作 | Codex 独立验收 |

| codex/truncated-writing-continuation | 安全测试独立小补丁：仅给 settings/ops 模型测试正常成功模拟 choice 补 finish_reason=stop，原 78 处断言不变；核对本分支及953cb2d组合全部协议/结果夹具，未发现其他成功结束标记遗漏，保留缺标记/断流/截断反例。详见 TRUNCATED_WRITING_CONTINUATION.md；不改业务和文档索引 | 原 server_safety 13 + API 17 + 协议5 + 续写17共52/52（131.003秒）；原样87561f2独立相关4/4（12.884秒）；零跳过。模拟模型/Drive、无生产；最终组合全量交独立验收。未改版本/标签/Release/main | Codex 写作 |

| codex/combination-audit-evidence | 四方组合独立验收报告、原始日志与两份临时HTTP/VM工具；最终组合分支codex/release-combination-recheck固定6a00e2f（树2926b5b），原应用/static/独立测试不变，包含负责人夹具4d22ad9、48a25c6及获准索引33f3a59；见RELEASE_COMBINATION_ACCEPTANCE.md | 最终Linux CI38125087805成功：Python920/920（521.198秒）、Node171/171、精确归档与无凭据启动通过；Windows安全/索引15/15、自进化48项及其余门禁通过。原浏览器跨页/预算/失败配置通过，原生确认工具阻断；补充VM+无Cookie真实HTTP7/7，非完整浏览器通过。保留两轮旧失败、命令/Windows异常；无真实服务/生产/版本/标签/Release/main操作 | Codex 独立验收 |

| codex/public-stock-acceptance | 公共库存独立验收标准与基线工具；固定main8ef9a51，书库共享/脱敏、人工AI公共复用、长篇双读者、旧7ready+3failed+1uncertain及北京17–21边界。详见PUBLIC_STOCK_ACCEPTANCE.md；只测试/报告，后端/前端固定SHA及契约待交 | 首轮11项9过2失败（56.562秒，零错误/跳过）：B无法复用A成品而新建202队列；旧账号占位导致容量12仍不补库。长篇同组双读者、原书库5项、登录CSRF、同版本重复初始化与窗口helper通过；不替代新迁移/真实预算并发/浏览器组合，未改业务/版本/标签/Release/main | Codex 独立验收 |

| codex/public-stock-acceptance | 独立追加全站最后一次额度双worker真实HTTP测试、不可变旧库捕获工具和脱敏证据；旧main真实scheduler生成7ready/3failed/1uncertain及真实claim变体，数据库只留本地忽略目录；见PUBLIC_STOCK_ACCEPTANCE.md。后端/前端固定SHA与迁移契约仍待交 | 新增1项失败：发送/额度各1、账本重试不变及无泄漏通过，但两task均failed应budget_wait；累计14个不同发送方法分批10过4红，非单轮。两份旧快照hash已固定，尚未新候选迁移；原8项/13项断言保留。仅测试/工具/报告，无业务/版本/main/标签/Release操作 | Codex 独立验收 |

| codex/public-stock-acceptance | 固定公共组合866b9f8（后端66ec40e+前端8c68ee4）独立22项、旧SQLite副本迁移3份、权限与模型失效领取、双源预算重试、去重与20次上限、unknown保全；新增3工具与原始失败/最终证据，见PUBLIC_STOCK_ACCEPTANCE.md。三份DB只留忽略outputs | 22/22（73.790秒）及Node180/180；真实HTTP控制器/双账号与CUA三页四尺寸通过，业务hash前后相同。保留原14项13过1权限错误、admin-only单源失败及字数夹具首失败；适配不改原工具/断言。最终含writing全量/包待固定SHA；无业务/版本/main/标签/Release或生产操作 | Codex 独立验收 |
| codex/fragment-quota-acceptance | aea7077c93497b19aaef228a123c3caa33140b6a：下一阶段片段去重、模型题材配额、只读预检独立验收标准与契约快照；覆盖legacy整书锁/unknown、跨计划原子目标、紧急停用、冻结模型身份、公开信息脱敏及旧计划迁移。仅测试/证据/文档，见FRAGMENT_QUOTA_ACCEPTANCE.md；不修改487dbfc发布组合 | 固定旧业务66ec40e归档6/6（10.703秒），含真实loopback HTTP；首轮5/6为单轮非阻塞tick假设，改多轮后通过并保留证据。同书另一片段仍被拒绝是旧基线限制；新功能/浏览器/全仓待实现固定SHA，未称通过。零真实模型/Google/生产；未改版本/标签/Release，main仅追加本行 | Codex 独立验收 |

| codex/public-stock-acceptance | 固定最终487dbfc含writing的独立验收与CI38920279764原始失败/包证据；新增确定性tick后续补齐及不超目标检查；索引修复5dd9692仅两行，见PUBLIC_STOCK_ACCEPTANCE.md及final-487dbfc/FAILURE_ANALYSIS.md | Linux Python936项930过6失败（469.765秒），Node180/180、精确825文件包与无凭据启动成功，整体不放行。独立22/22、writing17/17、书库5/5、长篇1/1、演进48项门禁通过；tick1/1、索引覆盖2/2。后端/writing已接修复，等待固定SHA；不改业务/原测试/版本/标签/Release/main，不混新优化 | Codex 独立验收 |

| codex/public-stock-acceptance | 最终固定候选1442a57（ca2b8cc+5dd9692+4c4a517三项测试/索引修复，业务tree保持a0b4e1b）独立验收完成，原487dbfc六失败保留42ccb63；完整证据见PUBLIC_STOCK_ACCEPTANCE.md及evidence/public-stock/final-1442a57 | Linux CI38924246130成功：Python936/936（504.701秒）、Node180/180、830文件精确包及无凭据启动通过；独立22/22、相关36/36、确定性tick1/1、演进48门禁全过。包SHA256 d3bfefcbaa30f6c8a67d05b12d0a9c36906d48939cb8abb88ffcd643110c6872；模型/Drive合成，无生产/版本/标签/Release/main操作，不混新优化，交总控发版 | Codex 独立验收 |

## 已合并功能记录

| 分支 | 功能提交 / 主线合并 | 内容 | 总控验证 |
|------|-------------------|------|----------|
| codex/network-checkpoint | e9c99f5 + 9b875d9 / da0b712 | 已确认快照读取、缩短 Drive 锁占用、公平可取消排队、统计释放锁、轮询去重；补修恢复前备份失败且主文件未变时的读取状态；替代旧 codex/server-v2.5.003-network 功能交付 | Python 完整 309 项：308 通过、1 个 Windows 符号链接用例跳过；Node 30 项通过；diff --check 通过。模拟 Drive/模型请求，未验证生产吞吐。 |
| codex/human-ai-arena | ea3415b / 4f6f4ef | 人工片段提炼提示后生成 AI 对照，支持投票揭晓、连续对战和失败重试；私有样本与普通擂台、排行榜、反馈、训练集及公开导出隔离 | 与网络并发主线合并后 Python 完整 317 项：316 通过、1 个 Windows 符号链接用例跳过；Node 34 项通过；diff --check 通过。模型调用及 Drive 使用模拟数据。 |

| codex/high-load-runtime | 6dd65af / 35b93d0 + 导入冲突修正 | 有界 HTTP/后台任务、独立救援 supervisor | 已包含于 2.6.4；高阶负载尾延迟仍未达目标，详见性能报告 |

账号云端 ready() 锁忙误判与独立账户方案已包含于 2.6.4。首轮 Linux 测试模拟重连遇到后台占用释放竞态，完整重跑通过；测试稳定性后续由诊断负责人修复，不绕过运行时保护。

## 发版记录

| 版本 | 提交 | 包含分支 | 日期 |
|------|------|----------|------|
| 2.6.14 | 3c4cd1b | 权限17e5821、前端749608a、续写ea157ec、Drive96e2582、独立测试87561f2及夹具/索引修复；组合6a00e2f。正式发布CI38125727679成功：Python920/920、Node171/171、归档及无凭据启动通过；Release和安装包/校验文件已上传。安装包SHA256 6b69b0462010b1e1bb94588e30d7d5e535bae8d83717d1d3281bb8ede46628dd。独立证据c4b58a7；已知限制见发布说明，未执行生产部署。 | 2026-10-11 |
| 2.6.11 | 7acf0b1 | codex/desktop-prompt-sync（b60e4fe）、只验证CI及测试异常清理/邮箱策略隔离。正式Linux802/802、Node145/145、归档启动通过，流水线38068694911。配套Fanqie便携与完整源码75e01de已上传；服务器SHA256 f906da875534f92bc87f93cffae1e5c5434e2b4ff38746c98d408dbf9de747e0，客户端1e9715706b2d67e4c36381dfef29bf5b058ad91b7265aaac64bd322253e2d498，源码ade19f6b493f5800ed1207572f6ef8e958560d0de4d1f53c9352908a4e9ef6a6。未部署生产或覆盖现有客户端。 | 2026-10-11 |
| 2.6.10 | 96496cc | 云盘故障访问 c95dad4、前端恢复 efbcd4a、账户管理 3a4238b 与页面修复 ade2da4、布局 9442626、独立验收 2760d15、HTTP测试契约89ac0cf。Linux流水线38058740468成功：Python772/772、Node145/145、归档及无凭据启动通过；独立浏览器40/40+10/10。安装包SHA256 a97c03fee8acec443d09815e903aed57a738c02df81047c9897e89f4b5ac2722。Release及两个附件已发布，未执行生产升级。 | 2026-10-10 |
| 2.6.9 | 70a4e4a | 总控合并资源治理/Drive恢复（bcdbfbb及71fde45）、自进化真人闭环（8ea834a及2764c79）、擂台/人工AI多计划（7457c08）、工作台统计（1b8bdd3）和自动供稿阻塞修复（8b8ba2e）。Linux流水线37597169203成功：Python718/718、Node122/122、归档与无凭据启动校验通过；总控固定ab071e2隔离浏览器验收与3次合成调用审计见HUMAN_AI_BROWSER_ACCEPTANCE_AB071E2.md。Release安装包SHA256：604419a653382aa1dd9a12b1c0b5ac55153c05863360a789458a4103a8c4dbba。未执行生产升级，下载扩展另批。 | 2026-10-07 |
| 2.6.8 | 92c88d0 | codex/human-ai-ready-pool、codex/named-automatic-tasks、codex/automatic-task-ui、codex/automatic-tasks-acceptance，另合入 f15e063 测试夹具：长篇自动题材与多任务管理、人工 AI 后台预热、暂停发送边界。Linux 流水线 37575800545 成功，Python 602、Node 90 全通过，归档与无凭据启动校验通过，Release 与两个附件已发布；安装包 SHA256：58d2f68fd3617f5e3470b7a62b1624c9ca86bd002e53a735c3b940aab4f4d394。Windows 首轮连接/时限失败，同候选复跑 601 通过、1 跳过；未执行生产升级。 | 2026-10-07 |
| 2.6.2 | 9041cb8 | 总控紧急修复：管理员故障维护登录（f278ef4 + 99821d5）；云端完整回归、页面测试、打包及启动校验通过 | 2026-10-06 |
| 2.6.3 | d6c89e2 | 总控发布：云盘上传期间只读响应、并发队列与恢复边界；人工 AI 擂台及私有样本隔离；包含 2.6.2 管理员维护能力 | 2026-10-06 |
| 2.6.4 | a000185 | codex/web-loading-performance、codex/novel-blind-eval-cloud-ui、codex/high-load-runtime、codex/recovery-diagnostics；跨页登录、故障账户、加载优化、有界运行时、救援与恢复日志 | 2026-10-06 |
| 2.6.5 | 4de587e | 已推送标签但 Linux 发布流水线两次因自动生成清理竞态失败，未生成 GitHub Release；标签保留不移动 | 2026-10-07 |
| 2.6.6 | 7aaa873 | 自动生成清理竞态修复；等待 Drive 与后台池全部释放后再重连；Linux 归档、无凭据启动校验、校验文件和 GitHub Release 全部通过 | 2026-10-07 |
| 2.6.7 | fe52425 | 总控合并 codex/release-2.6.7：账号稳定身份与邀请设置、公共书库与盲测、七策略长篇逐章盲评、持续演进与三项安全修复、自动恢复、发现运维与番茄仅榜单、HTTP 早拒绝连接修复；原标签经修复后的工作流完整验证并发布，服务器包 SHA256 为 4b269a9c90ea9b32ed8b24e7a23f195f77d699896cf7319c69880e833c93e3a8 | 2026-10-07 |


## 2.6.4 功能交付记录

| 分支 | 内容 | 分支验证 | 提交者 |
|------|------|----------|--------|
| codex/web-loading-performance | d496941（含 e3945b7、f1217e6）：跨页会话暂时故障保留、初次 auth/me 503 不清空用户、资源缓存/压缩/轮询限流和浏览器测量 | Node 47 通过；Python 321 通过、1 跳过；探针 3 通过；Linux CI 通过 | Codex |
| codex/novel-blind-eval-cloud-ui | 3a960bd：Drive 故障期间独立账户库、跨页会话/CSRF 保持、管理员救援和账户恢复 | Python 338 通过、1 Windows 跳过；账户救援 37 通过；Node 35 通过；敏感信息扫描和 diff-check 通过 | Codex |
| codex/recovery-diagnostics | b9a9738：一键恢复、结构化详细错误、管理员运行日志筛选/分页/脱敏导出；恢复只处理可核验补缺并保留历史 | Python 全量 368 通过、1 跳过；Node 52 通过；恢复专项 12、页面专项 4、diff-check 通过 | Codex |
| codex/evolution-release-gates | ceb839c：增加模型自进化发布前综合门禁：剧情逻辑、长上下文、成本/敏感信息扫描、批准回滚演练，以及只读 CI 工作流和操作说明；恢复三类合并功能的 schema/API | `python -B tools/evolution_release_gate.py`、Python 全量 388 项（1 跳过）、Node 64 项、`git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |



| codex/evolution-release-gates | ceb839c：增加模型自进化发布前综合门禁：剧情逻辑、长上下文、成本/敏感信息扫描、批准回滚演练，以及只读 CI 工作流和操作说明；恢复三类合并功能的 schema/API | `python -B tools/evolution_release_gate.py`、Python 全量 388 项（1 跳过）、Node 64 项、`git diff --check` 通过；未改版本元数据、Release 或标签 | Codex |
