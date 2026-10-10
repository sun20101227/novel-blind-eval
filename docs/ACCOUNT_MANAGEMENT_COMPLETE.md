# 账户管理与安全恢复

日期：2026-10-10。功能分支：`codex/account-management-complete`。

## 工作边界与固定依赖

起点是 `origin/main@32adf0a1925b52e698ef53e8276c23709c587604`。首先只读检查主工作区和其他工作树，未覆盖、stash、提交或清理他人改动，未让主工作区切分支；在本对话管理的独立 worktree 开发，未开子代理。

先形成方案并新增独立模块、页面和测试；发现故障修复已推送固定提交后，在**本分支**顺序合入：

- 后端 `c95dad4ec997e6d1ad1a8a179af25d2fdd3ed19a`（账户锁忙、页面壳与启动修复）。
- 前端 `efbcd4ac24ac31df83c6bed2dab5feba364f557b`（身份失败、设置重试、邀请输入、管理入口）。

没有读取或合入后续未提交 CSS。接线仅修改自己的隔离副本：`server.py` 优先分发账户请求，删除旧账户写入实现以避免旁路；`app.js` 增加 `/users` 导航及 SPA 路由；`account.html` 保留个人功能和最近 25 人快捷入口，写请求也使用确认/修订号。不重写故障处理、登录、邀请设置或账户同步。

## 功能矩阵与证据

| 功能 | 基线证据 | 本轮结果 |
| --- | --- | --- |
| 管理入口 | `static/account.html` 已有管理区，前端固定提交增加侧栏入口 | 侧栏直达独立 `/users`，个人页仍有完整管理链接 |
| 搜索、分页、角色/状态筛选 | `Handler.admin` 仅 `ORDER BY id DESC LIMIT 500`，前端只在已加载数据筛选 | 全部账户服务端搜索；每页 25，最多 100；固定 ID 降序，包含待验证和需要改密筛选 |
| 账户详情 | 列表中只有基本信息 | 安全字段、有效会话数量、服务器计算的可用操作、邮箱状态与修订号 |
| 启停读者 | 已有，但事务内无会话复核、无状态审计 | 会话/CSRF/目标权限/修订号在 `BEGIN IMMEDIATE` 内复核，与撤销及审计原子提交 |
| 授撤管理员 | `auth.is_primary_account` 固定 `(id, participant_id)`，已有角色审计 | 复用固定身份；每次改角色强制确认/CAS；主账号、本人、API key 与安装口令不能借此提权 |
| 管理员密码重置 | 仅有本人邮件找回 `recovery.route` | 一次性 15 分钟链接；邮件或明确手动交付；旧密码立即失效；用户自行设置新密码 |
| 强制下次改密 | 已有 `must_change_password` 和页面/API 门禁 | 新增管理员强制改密动作，撤销会话及待用验证码；下一次原密码登录只允许本人改密 |
| 撤销会话 | 改密/停用/改角色附带撤销 | 独立动作，撤销所有会话与待用恢复链接，密码及个人 API key 保持有效；疑似凭据泄漏应使用重置 |
| 邮箱验证 | 已有注册验证和本人邮箱绑定 | 详情只读展示状态；不新增“管理员替用户验证邮箱”或替换邮箱 |
| 邀请注册 | `INVITE_REQUIRED`、`ACCESS_TOKEN`、`invitation_code` 已有后端；固定 UI 提交已补输入 | 复用既有设置/注册页，回归开关、口令和默认迁移；不再造邀请系统 |
| 用户名唯一、用户名/邮箱登录 | `identity_key` NFKC/casefold、唯一索引、`auth.route(login)` 已实现 | 保留原实现，回归大小写/全角/并发与双标识登录 |
| 脱敏审计 | 仅角色变更内部表 | 分页查询成功变更/重置完成/邮件发送失败；主账号可读全站，其他管理员仅读本人记录 |
| 删除用户、查看密码、任意凭据编辑 | 不适用 | 未开放；不返回密码哈希、会话 token、验证码、个人密钥或 SMTP 配置 |

## 明确权限

| 操作者 | 普通读者目标 | 其他管理员目标 | 固定主管理员/本人 |
| --- | --- | --- | --- |
| 普通管理员有效 Cookie 会话 | 启停、撤销会话、强制改密、重置密码 | 只读 | 只读；本人走原本人账户/找回链路 |
| 固定主管理员有效 Cookie 会话 | 上述操作及授予管理员 | 撤销管理员、撤销会话、强制改密、重置密码；不能直接停用管理员 | 同上，管理接口不能重置/停用/降级主账号 |
| 普通用户、维护会话、个人/管理员 API key、安装口令 | 禁止管理 | 禁止管理 | 禁止管理 |

即使同时携带主管理员 Cookie，只要有 `X-API-Key`、`X-Admin-Token` 或 `Authorization`，本管理接口拒绝请求。旧 `/api/admin/users` 是同一契约的别名，不能携带旧的裸 `{role:...}` 或 `{disabled:...}` 绕过确认与并发校验。只接受明确字段，没有批量赋值。

## 重置状态与凭据生命周期

1. 管理员读取详情，看到 `revision` 和 `actions`。确认重置影响，选择 `email` 或 `manual`；默认优先邮件，邮件必须已验证且 SMTP 已配置。手动交付用于无 SMTP 或无法邮件交付场景，管理员需通过可信渠道交给本人。
2. 在同一 SQLite 写事务中重新验证操作者有效会话、CSRF、强制改密标记、固定主身份、目标权限和修订号。将旧密码替换为随机不可知密码的 scrypt 哈希，标记必须改密，撤销所有会话、注册/恢复验证码和旧重置链接，再保存新 ticket 的 SHA-256 摘要及到期时间。事务同时记录审计。个人 API key 已绑定旧密码哈希摘要，因此立即失效，完成新密码后也不能复活。
3. ticket 使用 256 位随机数，最长 15 分钟，只能消费一次。邮件在释放账户锁后发送；原始 ticket 不落数据库、审计、日志或浏览器存储。手动模式仅本次响应提供完整链接；关闭/离开/到期清除页面内存字段。
4. 链接 token 放在 URL fragment；页面加载立即用 `history.replaceState` 清除地址栏 fragment，`no-referrer`，POST 请求体交付 token，`credentials: omit`。新密码仅在此提交中使用，不展示给管理员。
5. 用户设置新密码时再次检查 ticket 有效性、账户未停用、发行者仍有相应权限。原子保存新密码、清除强制改密、删除 ticket/会话/验证码、记录完成。该步骤即完成强制改密，不需要再无意义地修改第二次。
6. 旧本人改密/找回、角色/邮箱/状态等真实变更触发数据库 trigger，使待用重置 ticket 失效；同一 token 并发消费只有一次成功。重新发起会使旧 ticket 失效，恢复旧业务 Drive 备份不会覆盖主机账户或恢复旧密码。
7. 邮件发送失败：撤销本次 ticket，保留已撤销的旧凭据，响应 `502`、`changed: true` 和明确说明；不会自动回滚为旧密码，也不自动重发。管理员刷新后可重新发起。审计只记录 `reset.delivery_failed`，不返回底层 SMTP 异常。

`force_password` 与重置不同：保留原密码用于进入本人改密流程；若密码疑似泄露，必须用重置。启用被停用用户不会恢复已撤销的登录会话，但原密码及未因改密撤销的个人 key 可恢复使用，界面不承诺永久撤销它们。

## HTTP 契约

- `GET /api/admin/accounts?q=&role=&state=&page=1&page_size=25` → `users,total,page,page_size,can_manage_roles,is_primary_admin`。
- `GET /api/admin/accounts/{id}` → `user`（安全字段、`revision,actions,active_sessions,reset_email_available`）。
- `GET /api/admin/accounts/audit?user_id=&page=1&page_size=25` → `events,total,page,page_size`。不回传旧审计的自由文本 details 或用户名。
- `PUT /api/admin/accounts/{id}` → `{action,revision,confirm:true}`，`role/disabled` 另需 `value`，`reset_password` 另需 `delivery`。
- `POST /api/auth/admin-reset` → `{token,password}`；成功后回到正常登录，不自动建立会话。
- `GET /users` 及 `/static/user-management.html` 需管理员会话；`GET /reset-password` 及其静态别名为无身份信息的公开表单。

`/api/admin/users` 别名同样走新权限/CAS契约；旧调用方缺确认/修订号会失败，必须更新。分页参数、重复参数、字段注入、ID 别名、DELETE 均严格拒绝。管理动作每操作者每小时 30 次，重置完成每 IP 每小时 20 次，另保留 HTTP 限流。

新表 `account_management_versions` / `account_password_resets` 只在主机身份库（本地模式为本地账户库）内使用。增量 trigger 追踪实际账户和会话变化，忽略无变化的身份键回填。读请求的 count/list 使用同一 SQLite 快照；写操作用应用锁加 `BEGIN IMMEDIATE`，跨进程也不能覆盖未确认变化。业务 Drive 快照不含 ticket/版本表。

## 开源参考：来源已核验，未引入代码或依赖

GitHub 仓库搜索返回 `Wei-Shaw/sub2api`；仓库 README 标题、自有 Trendshift 链接和仓库元信息一致。固定读取 SHA `3a6fd1c9db07203ca308aaba69e502bc1f35b307`，没有访问用户的 sub2api 站点或使用任何聊天凭据。

| 具体源码 | 读取内容与借鉴 | 本项目差异 |
| --- | --- | --- |
| [sub2api user_handler.go](https://github.com/Wei-Shaw/sub2api/blob/3a6fd1c9db07203ca308aaba69e502bc1f35b307/backend/internal/handler/admin/user_handler.go#L120) | 分页/筛选，创建/提升管理员有 step-up 门控，阻止自己降级 | 本项目固定主身份授权且禁止本人管理操作；不引入 2FA 依赖 |
| [sub2api admin_user.go](https://github.com/Wei-Shaw/sub2api/blob/3a6fd1c9db07203ca308aaba69e502bc1f35b307/backend/internal/service/admin_user.go#L213) | 禁止直接停用管理员；只更新请求指定字段；调用 SetPassword；角色变更记录 actor/target/前后角色 | 不允许管理员代填永久密码；使用限时一次性恢复链接和事务审计 |
| [sub2api admin_auth.go](https://github.com/Wei-Shaw/sub2api/blob/3a6fd1c9db07203ca308aaba69e502bc1f35b307/backend/internal/server/middleware/admin_auth.go#L193) | 验证 TokenVersion，使旧认证状态失效 | 本项目 SQLite 会话立即删除；个人 key 的密码绑定摘要永久失效 |
| [sub2api audit_log.go](https://github.com/Wei-Shaw/sub2api/blob/3a6fd1c9db07203ca308aaba69e502bc1f35b307/backend/internal/server/middleware/audit_log.go#L192) | 凭据请求体完全省略，其他内容脱敏 | 本项目只构造固定审计字段，不复制任何请求体/查询/邮件异常 |
| [Keycloak UserResource.java](https://github.com/keycloak/keycloak/blob/eb6d2ddecd161bfd4947077e6690b449c7ed988d/services/src/main/java/org/keycloak/services/resources/admin/UserResource.java#L795) | `requireResetPassword`、临时密码触发 `UPDATE_PASSWORD`、成功动作审计 | 本项目独立重置权限；主账号不能被其他管理员恢复；用户自行设置密码 |
| [Keycloak executeActionsEmail](https://github.com/keycloak/keycloak/blob/eb6d2ddecd161bfd4947077e6690b449c7ed988d/services/src/main/java/org/keycloak/services/resources/admin/UserResource.java#L1063) | `requireManage`、限时动作 token、邮件发送、成功审计 | 使用已有 SMTP；无 SMTP 明确手动交付；token 放 fragment 而非查询串；不允许任意回跳 URL |

Keycloak 源码固定 SHA 来自官方 `keycloak/keycloak` 的 HEAD。这里只借鉴责任边界，未复制第三方实现、导入依赖或声称两项目有相同权限模型。

## 验证记录

- 首轮独立候选：新增 Python 30/30（138.788 秒），本地与模拟 Drive 各覆盖 14 项共同边界，另有超过 500 人分页及旧备份恢复；当时使用测试内路由接线。
- 已接入固定依赖后的验证使用真实 `server.Handler._dispatch`，测试内接线已删除。测试数据、邮件、Drive 和模型均为临时/合成。
- 新增 Node 页面行为 8/8：服务端分页、确认/CAS、主账号无操作、409 后不自动重试、一次性链接清除、迟到响应、fragment 清除、密码错误处理；组合 Node 全量 145/145。
- 本轮前期已有实现回归：用户名 9/9、邀请 4/4、旧管理员安全 41/41；这些不等同最终组合验证。
- 最终组合 Python 首轮 133 项：131 通过、2 项旧注入夹具失败（433.062 秒）。旧夹具在新增迁移事务入口删除会话，触发 503，尚未进入被测的业务事务；已改为在真正写入事务的会话复核处注入撤销，并断言注入确实发生一次。保留原拒绝写入断言，本地/Drive 两项及新增对应对照共 4/4（12.260 秒）；严格 Origin 的拒绝与正常同源对照另 2/2（6.856 秒）。133 个不同测试最终覆盖通过，**不是同一轮全绿或全仓 Python 通过**。
- 浏览器在真实隔离 HTTP、临时账户、实际 `Handler` 下检查：主管理员登录、个人页至 `/users` SPA、搜索返回指定用户、详情及重置确认/取消、窄屏 353px 下列表不撑开文档、详情弹窗内部滚动。页面脚本异常为空。普通管理员同级账户只读检查、最终源文件哈希见 `docs/evidence/account-management-complete.json`。没有以合成 API 替代上述读链路；重置写链路由真实 HTTP 与 Node 控制器测试覆盖。
- 浏览器发现 SPA 跳转后“跳到主要内容”还指向上一页 ID，已让现有 header 更新跳转目标；Node 全量再次 145/145。

## 集成与验收

总控应按固定 SHA 合入整个功能分支；两个故障修复父提交已包含，不需重复挑取。不要把主工作区旧的按 `username == admin` 判定权限的未提交补丁混入本候选。

集成后仍需完成最终全仓 Python/归档启动门禁、最新固定 Google 故障独立验收和部署后真实 SMTP 送达验收。本轮只验证以上账号范围与 7 项故障页面回归，没有宣称整站故障独立验收或生产升级完成。

没有生产操作、真实 SMTP/Google/模型调用、密码或密钥展示、删除用户、版本号修改、发布说明/标签/Release/main 推送。最终全仓发布门禁、部署后验收和真实邮件送达由总控负责。浏览器重置提交以 HTTP/页面脚本测试验收，不声称代用户在生产浏览器更改过密码。

## 固定 6b46ad3 发布候选复核与页面阻塞修复

基于 `6b46ad38d0df8a299912b7d756d4a97f8cabdbf8`，仅修复 `/users` 与 `/static/user-management.html` 提前分发时将账户异常一律转为 JSON 的回归。页面现在使用既有 `Handler.page` 登录跳转/角色/必须改密边界，503 使用既有 `account_unavailable_page` 恢复 HTML，保留 Cookie；读取页面壳不再运行管理 schema 迁移。公开重置表单保持独立，API 仍按原有严格权限和 JSON 错误处理，重置逻辑未改动。

- 原样运行验收负责人 `tools/review_account_outage_candidate.py`：5/5，24.731 秒。两个原失败场景关闭，锁忙页面约 1 秒返回 503 HTML，API 503 JSON；匿名跳登录、普通用户拒绝、故障重置一次性及新旧 API 权限/CAS 保持。
- 新增 `test_account_management_pages.py`：4/4，19.670 秒，本地/Drive 页面别名、匿名、普通用户、显式 API 凭据、过期/撤销/必须改密会话，API 错误类型不变。
- 修改页面边界之前，固定 6b46ad3 的独立真实 HTTP 安全探针 6/6，34.411 秒（本地与模拟 Drive 各三场景）：SMTP 失败明确 502 且旧链接作废，重新明确手动交付可完成；旧个人 key 在发起/完成后均以真实 `/api/user/variants` 请求被拒绝；旧 SMTP 请求失败不误删更新的链接；主账号/本人/同级管理员保护、显式管理员 key 或安装口令不能借 Cookie 执行管理，旧端点不接受裸字段或过时修订号。源码审查无本范围额外发布阻塞。

上述仅合成 SMTP/Drive；真实 SMTP 送达没有验证，仍为部署限制。原全仓 Python/发布门禁由总控运行，不以本范围检查替代。
