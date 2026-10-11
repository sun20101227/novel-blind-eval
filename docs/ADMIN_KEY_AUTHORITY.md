# 管理员 API 密钥与未知结果确认

本补丁基于 `028b6bb`，只修改后端授权入口、HTTP 测试及交付文档。有效 `X-API-Key` 是主管理员凭据，管理请求不需要 Cookie 或 CSRF；跨站 Origin 检查、业务显式确认、revision、任务归属、在途请求和累计预算检查仍然有效。个人上传 key、自动导入 Bearer token、旧 `X-Admin-Token` 沿用各自较窄的能力。

## 初次生成、轮换、撤销

- `GET /api/admin/system/admin-api-key` 只提供是否配置、掩码和创建时间，不返回原密钥。
- `POST /api/admin/system/admin-api-key/regenerate` 与 `DELETE /api/admin/system/admin-api-key` 仅接受当前主管理员会话或当前有效管理员 API 密钥。次级管理员及旧安装口令不能通过生命周期接口升级权限。
- 首次 Drive 安装尚无主机账户库时，可用已有安装口令调用 `/api/admin/system/oauth/start`、`/reconnect` 完成存储初始化；这会建立既有主管理员身份。之后主管理员登录，再生成第一个 API 密钥。旧安装口令直接生成密钥返回 403，不要求先有密钥才能连接 Drive。本地模式使用既有主管理员登录链。
- 生成和轮换只在成功响应里展示新密钥一次；主机文件保存摘要与掩码，密钥不进入业务快照。轮换使旧密钥立即失效，撤销后由主管理员会话重新生成。现有密钥可自行轮换、撤销；调用方须保存新响应，不能继续使用旧密钥。
- 无效、重复、已轮换或已撤销的 `X-API-Key` 不回退 Cookie。即使个人上传 key 所属账号是主管理员，也不能据此获得网站管理权限。

## 任务与设置覆盖

下表区分 HTTP 授权/业务状态验证与需要真实外部环境的执行。动态测试使用真实 loopback HTTP、临时账户库和模拟 Drive；危险或联网执行终点被替换，不代表已运行真实模型、Google、SMTP、下载、更新或生产恢复。

| 类别 | 管理入口及覆盖 | 仍需满足的前置条件 |
|---|---|---|
| 普通供稿、生成任务、计划 | jobs、generation-schedules、model-groups；任务 resume 实际更新本地/全站未知账本，启动生成替身；取消及计划管理沿用管理员入口 | 有效写法、情境、模型配置、授权窗口和预算；resume 的 `confirm_retry=true` 是主管理员级确认 |
| 长篇研究 | long-context/runs 的 retry、resume 实际确认指定记录；独立测试同时覆盖两条入口 | `acknowledge_uncertain=true` 只给主管理员/API key；运行中任务、具名任务归属仍检查 |
| 长篇具名任务、复评 | tasks/retry、reviews/resume，包括具名任务联动两臂复评；全站账本和其他任务隔离 | 配置、归属及状态有效；累计调用/token 不因确认清零 |
| 人工 AI 库存、多计划 | inventory 真实配置写入；多计划创建、修改、旧 revision 冲突、归档；人工 AI task retry 授权和显式确认 | 目标账号有效，启用前明确 owners；有效模型/来源和 revision；执行 worker 替身 |
| 自动导入 | automation/settings、texts/retry；管理员 key 可确认，外部自动化 token 不可确认；无确认的常规重试/暂停权限保留 | Drive 模式、冻结配置有效、未知调用明确确认；外部 token 使用原 `/api/automation/v1/` 范围 |
| 提示词演进 | evolution/plans、runs/retry 等使用既有 super 管理入口；API key 的审计身份不被附带 Cookie 替换 | 候选状态、发布证据、重试确认等既有契约；执行终点替身 |
| 剧情评测生成 | admin/plot-logic/runs 可由纯 key 创建，任务绑定固定主管理员 participant | 主机主管理员身份存在；候选、请求键、模型配置有效；不开放公共读者 API |
| 全站预算、未知确认 | model-governance GET/PUT/acknowledge；实际预算写入、指定任务确认及其他 unknown 保留 | 显式确认；在途请求不可确认；保留已发生费用与累计预算 |
| 网站批量恢复、运行日志 | recovery、runtime-logs；带 `confirm_retry` 的恢复仅给 super；Drive 故障时先验主机身份/API key | 恢复检查与执行需要存储恢复成功；测试替换恢复 worker；普通无确认恢复保持原权限 |
| 账号管理 | accounts 与 users 别名；真实角色/停用/重置事务，confirm 和 revision 校验 | 固定主账号不可降权/接管等既有约束；密钥在正文读取和密码哈希后、事务执行前重新验证 |
| 站点、注册、邀请、邮件 | settings 和 system/settings，临时邀请/站点设置真实写入；沿用同一管理员入口 | 类型校验、邮件配置有效；真实 SMTP 未测试 |
| 模型配置 | model-groups/profiles/routing/setup 管理入口，分组真实写入、发现启动替身 | 凭据/绑定及配置契约；模型探测、默认路由安全由配置专项验证 |
| Drive、主机凭据 | system、credentials、oauth/start、reconnect、recovery/cancel、restore、books | OAuth 必须完成既有 Google 交互；恢复需“恢复”确认；远端备份读完后再次验钥；未执行生产恢复 |
| 下载、更新 | system/downloads 启停、system/update/install/rollback；缺少业务确认不执行 | Drive、下载配置、待安装 SHA、更新/回滚确认；测试使用危险动作替身 |
| 本地运维 | ops 与 update 既有管理员入口，API key 可通过需管理密码的授权检查 | 必须显式 local；空闲/备份文件/受监督部署等原条件不变；未执行本机安装或重启 |

全站未知记录确认统一限制到主管理员会话或有效管理员 key，不能再从普通 jobs/resume、长篇具名任务/研究、自动导入或批量恢复绕过直接确认接口。内部执行器的计费、模型、Drive 实现未改。

## 敏感执行前复验

账户管理不再把“一度有效的 key”换成永久有效的标记；内部凭据对象每次验证操作者时都重查原实际密钥，包含写事务中的复查。正文读取后撤销、密码哈希期间轮换均应返回 401，账户状态和重置票不改变。

延后执行的 HTTP 管理动作在释放数据库范围后、实际启动前再次验钥。被拒动作也释放已登记的 Drive 活跃任务，包括管理资源的嵌套包装。远端恢复文件读取后、应用备份前再验钥。已合法提交的状态或已经发出的外部请求不会因后续撤销而被回滚。

## 纯密钥管理页面契约

`GET /api/admin/page?path=/jobs` 只返回现有静态管理 HTML，不返回业务数据。必须恰好一个 `path` 参数，不能附加其他查询字段。有效密钥无需 Cookie/CSRF；也接受现有管理员会话。

白名单为 `/human-ai-inventory`、`/admin`、`/workspace`、`/jobs`、`/library`、`/update`、`/settings`、`/integrations`、`/operations`、`/experiments`、`/automation`、`/model-evolution`、`/long-context`、`/users`，以及这些页面已有的 `/static/*.html` 别名。用户页、脚本、任意文件路径、外站 URL、片段或嵌套查询不在白名单内。

成功响应为 `text/html`、`Cache-Control: no-store`，保留 app-revision meta 与 `X-App-Revision`，始终通过 `X-Page-Target` 返回最终页面地址。`/integrations` 指向 `/settings#mail`；Drive 模式下 `/update`、`/operations` 分别指向 `/settings#updates`、`/settings#files`。Drive 不可用时，密钥仍可获取页面壳，页面随后请求业务 API 会如实得到存储不可用。

密钥仍只发送到同源 `/api/admin/`。普通 `/jobs`、`/static/jobs.html`、用户接口携带管理员 key 仍被拒绝；前端跨页导航/保存/退出由独立设置分支接线，本补丁不改 static。

## 故障恢复与救援边界

已有 API key 在 Drive 故障时仍能管理主机账号、密钥、日志、非业务凭据、重连及恢复控制。需要 Drive 的业务写入继续返回不可用，不绕过存储一致性限制。主机身份或密钥文件损坏需恢复原凭据卷，不能据旧快照重建高权限身份。

`rescue.py` 是 supervisor 独立端口，只监听 `127.0.0.1`，要求其自己的救援 Bearer token 并拒绝 Origin。它需要本机访问与既有 supervisor 配置；不接受网站 API key，本补丁未改监听、救援凭据或进程控制。

## 固定测试与验证边界

- 本分支：`test_uncertain_confirmation_http.py`、`test_admin_key_entrypoints.py`、`test_system_admin_keys.py`、`test_settings_http_security.py`。覆盖未知确认权限、页面白名单、执行前撤销、资源释放、最高密钥正例与原业务保护。
- 独立测试 `8032260b307e5473e1d5c7c20b70331049b4e472`：`RetryAuthority` 两方法，以及 `GenerationAccounting.test_unknown_charge_survives_reconnect_and_confirmed_retry_counts_all_steps`。
- 独立测试 `735672bf6327466ad8cb6c37ceff42996ee55aa4`：`test_release_admin_key_matrix.py` 全部 13 方法，依赖上面的固定独立文件。包括 18 类读取、72 个读取负例、48 个写入负例、生命周期、初装、账户 TOCTOU 和 Drive 故障链。
- 独立测试从对应 Git blob 原样复制到忽略的 `outputs/independent-admin-key/`，不修改其断言，不提交重复测试。候选 SHA、测试 SHA、最终结果由交付消息与本地日志明确绑定。
- 本机仅运行上述定向 HTTP/账本测试，未跑全仓或重型复现。未调用真实模型、Google、SMTP、采集、安装/回滚、生产服务；未改版本、标签、Release 或 main。
