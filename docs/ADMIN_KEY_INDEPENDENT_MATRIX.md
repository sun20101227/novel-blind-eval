# 管理员 API 密钥独立验收

遵循用户新增授权：有效管理员 API 密钥具有全部网站管理权限，不依赖 Cookie/CSRF；业务确认、revision、来源检查及重复计费保护继续有效。旧安装口令和个人上传 key 不升级为主管理员；独立 loopback 救援凭据不纳入网站 key。

基线为 `028b6bbf85c35149f13a8fcdfab9731341e8ff47`，保留以下失败记录。后端固定修复 `17e5821d70663776aafb929b9cda4e2afeb4b6df` 已完成独立复验：原样测试 16/16、新增边界测试 3/3 通过，详见后文。本分支仅增加独立测试、证据和文档，没有修改权限实现、前端实现或既有测试。

## 端点矩阵

HTTP 请求使用新建连接；有效 key 正例只发送 `X-API-Key`，不发送 Cookie/CSRF。负例故意同时带主管理员 Cookie/CSRF，验证显式凭据不能回退。

| 类别 | 端点/操作 | 验证层次 |
|---|---|---|
| 普通生成 | jobs、generation-schedules；jobs/42/resume | 真实读取和确认校验，最终 retry 替身 |
| 长篇 | long-context、tasks、reviews；runs/{id}/retry | 真实读取、真实业务/全站 unknown 确认，仅启动 worker 替身；其他任务与累计预算不变 |
| 人工 AI | human-ai/inventory、plans；tasks/{id}/retry | 真实读取、super/确认校验，最终 control 替身 |
| 自动导入 | automation/settings；texts/{id}/retry | 真实读取与 HTTP 授权，最终 action 替身 |
| 演进 | evolution/plans；runs/{id}/retry | 真实读取与 super 校验，retry/唤醒替身 |
| 预算 | model-governance GET/PUT | 实际写入 17，跨 Origin 修改拒绝且保持原值 |
| 网站恢复 | recovery GET/POST、runtime-logs | 真实鉴权和读取，启动恢复批次替身；与独立救援端口分开 |
| 账号 | accounts GET/PUT | 实际停用临时账号；缺 confirm 400、旧 revision 409；请求中撤销/轮换必须 401 且无修改 |
| 邀请/站点 | settings GET/PUT | 实际写入临时邀请设置 |
| 模型 | model-groups GET/POST | 临时凭据与分组真实保存，发现后台入口替身 |
| 云盘 | system、books、credentials、reconnect、recovery/cancel、restore | 模拟 Drive、真实临时凭据；重连/恢复终点替身，缺“恢复”确认不调用恢复 |
| 下载 | system/downloads GET、check、pause、resume | 读取与启停真实本地状态，采集器健康检查替身 |
| 更新 | system/update/install、rollback | 真实确认校验；缺确认不调用安装/回滚，仅对应危险动作替身 |
| 密钥生命周期 | admin-api-key GET、regenerate、DELETE | 真实临时主机凭据；一次展示、轮换旧 key 失效、撤销、无明文落入业务库；次级/旧口令写入须拒绝且凭据保持 |

18 类 GET 分别验证无 Cookie 正例；每类各验证无效、重复、已轮换失效、主管理员个人上传 key 四种凭据，共 **72 个负例**。另 12 类写操作各做同样四种凭据组合，共 **48 个写入负例**，并阻断可能启动后台或访问第三方的终点。旧口令/个人 key 不能管理预算、人工 AI 未知确认、演进重试，另有 6 个负例。

此矩阵覆盖管理类别和关键边界，不把终点替身称为真实模型/下载/更新功能验收，也不声称枚举了每一个资源路由。未知确认 HTTP 全路径矩阵仍依赖权限负责人的 `test_uncertain_confirmation_http.py`；长篇/人工 AI 实际生成依赖写作专项。

## 028b6bb 结果

Python 共 13 个独立方法，分批执行。首批 11 方法中，6 通过、4 个缺陷方法失败、1 个测试自身的响应层级错误；修正 `limits.daily_calls` 读取后该方法通过，新补的两个负例方法也通过。最终覆盖 **9 个方法通过、4 个缺陷方法未通过**，不称单轮全绿。

| 未通过项目 | 基线实际行为 |
|---|---|
| 次级管理员/旧口令生成、轮换、撤销最高 key | 四组返回 200；应为 403 且状态不变 |
| 账户读取正文后 key 撤销 | 返回 200；应事务前拒绝且账户不变 |
| 重置密码哈希期间 key 轮换 | 返回 200；应事务前拒绝且账户不变 |
| 首次安装旧口令 → 连接 Drive → 主会话初次 key | 基线在第一步“旧口令不能直接生成 key”即失败，后续链待固定修复候选验证 |

Node 公共请求层 **1/3 通过、2/3 失败**：普通 Cookie 写入仍等待会话正确；显式管理员 key 写入也等待失败的 `refreshSession()`，所以有效 key 无法发送、无效 key 的 401 也没有被正确转交。测试覆盖 12 类写 URL 的 header 传递及一次发送，不依赖 DOM 外观。设置页输入、跨页保存/退出、轮换后更新 key 的真实 UI 状态联调依赖前端负责人的固定候选，尚未独立完成。

原始基线日志与修正后增量日志在 [evidence/release-audit-regressions](evidence/release-audit-regressions/)；发布到仓库的日志仅去掉行尾空格并遮盖临时测试生成的 key/reset token，原始本机输出留在 `outputs/release-audit-regressions`。没有调用真实 Google/模型/SMTP/采集器、没有执行安装回滚或生产写入。

## 故障恢复与初装前置条件

- 网站已有 `/api/admin/system/*`、`/api/admin/recovery*`、`/api/admin/runtime-logs` 使用网站鉴权。有效 key 在 Drive 故障时仍能访问主机侧账号、密钥、日志、凭据与重连；测试通过把 `db.connect` 设为失败证明这条主机管理链不依赖业务数据库。
- 首次安装没有主账号时，旧安装口令仅连接模拟 Drive 以建立主身份，然后主账号登录会话生成第一个最高 key。旧安装口令直接生成 key 必须被拒绝。
- `novel_blind_eval/rescue.py` 是 supervisor 独立服务，只监听 `127.0.0.1`，检查自己生成的 `Authorization: Bearer ...` 并拒绝 Origin。它要求本机及 supervisor 救援凭据；本轮只读确认此边界，没有更改监听地址或将网站 API key 接入救援端口，也未启动该服务。

## 后端固定候选独立复验（2026-10-11）

应用候选为 `17e5821d70663776aafb929b9cda4e2afeb4b6df`，父提交恰为 `028b6bbf85c35149f13a8fcdfab9731341e8ff47`，不混入其他功能修复。由本独立验收对话导出 Git archive 至忽略目录 `outputs/release-audit-regressions/auth-17e5821` 并运行，以下结果不是引用权限负责人的测试结果。

| 测试来源 | 原样运行范围 | 独立结果 |
|---|---|---|
| `8032260b307e5473e1d5c7c20b70331049b4e472` | `RetryAuthority` 两方法；`GenerationAccounting.test_unknown_charge_survives_reconnect_and_confirmed_retry_counts_all_steps` | 与下一行合并单轮 **16/16，61.656 秒** |
| `735672bf6327466ad8cb6c37ceff42996ee55aa4` | `test_release_admin_key_matrix.py` 全部 13 方法 | 同上；包括基线四个缺陷方法及初装完整链 |
| 本次新增 `tests/test_release_admin_key_boundaries.py` | 页面白名单与故障壳、延后执行撤销、读取备份期间轮换 | 独立一轮 **3/3，10.373 秒** |

上述两份固定测试文件逐字节不变，Git blob 分别为 `d87b92ca0b266af733c302abf3d208406d7dd367` 和 `0ebbd22f31e7a768b2e1d2a31c0be35cc5f251c6`。补充测试的本地 SHA256 为 `3e1fd2ebd74f4fb2c087aee0fb498a3a5b95ead1565372322c11104bee477144`，与实际执行副本一致。复验后将应用归档全部 **693 个文件** 与重新从固定提交导出的 archive 逐字节比较，零缺失、零修改；原记录 archive 也一致。新增的三份独立测试文件是唯一有意加入的测试输入，不改候选原文件。

补充测试使用真实本机 HTTP 和模拟 Drive：

- Drive 故障时禁止 `db.connect` 和 `db.read`，纯 key 仍获取 `/jobs`、静态别名、`/users` 及三个设置别名页面。验证 HTML、`no-store`、revision、最终目标地址，以及正文不含 key；任意文件、路径穿越、外站、嵌套查询、重复参数均拒绝。撤销 key 后即使附主管理员 Cookie 也返回 401。
- 在 `Handler.admin` 分派返回后、Deferred 实际执行前撤销 key，普通任务 resume 和模型分组保存均返回 401，执行终点零调用；Drive `active_tasks` 恢复原值。
- 读取远端备份过程中轮换 key，读取结束后返回 401，实际 restore 零调用。

源码审阅覆盖候选相对父提交的完整差异及 `docs/ADMIN_KEY_AUTHORITY.md`，在本次范围内未发现阻塞。次级管理员/旧口令不能升级最高 key，账户事务前重验、延后动作重验及资源释放、恢复前重验、Cookie 与显式 key 的身份优先级符合本次契约。网站 key 未接入独立 loopback 救援端口。

复现命令（候选根目录；先从上表固定提交导出两份独立测试，再复制本次补充文件）：

```powershell
$env:PYTHONPATH='.;tests'
python -B -m unittest test_release_audit_regressions.RetryAuthority test_release_audit_regressions.GenerationAccounting.test_unknown_charge_survives_reconnect_and_confirmed_retry_counts_all_steps test_release_admin_key_matrix -v
python -B -m unittest test_release_admin_key_boundaries -v
```

证据为 [16 项原样复验](evidence/release-audit-regressions/auth-fixed-17e5821.txt)、[3 项边界补充](evidence/release-audit-regressions/auth-boundaries-17e5821.txt) 及 [归档和测试完整性](evidence/release-audit-regressions/auth-integrity-17e5821.json)。第一次启动早于归档解压完成，只产生 3 个测试模块导入错误，没有执行应用测试；保留于 [准备阶段日志](evidence/release-audit-regressions/auth-import-before-ready-17e5821.txt)，不计为应用失败或通过。

结论仅为此固定后端提交的独立专项通过。模型、Google、SMTP、采集器及危险运维执行均未真实调用；没有执行生产恢复、安装或回滚。此提交没有前端修改，基线 Node 失败和跨页 key 状态尚待前端固定提交独立复验；其他四类修复及合并候选的全仓门禁仍由总控组织。本次不修改版本、标签、Release 或 main。

## 前后端组合待验

先合入权限负责人 `codex/uncertain-confirmation-authority` 和设置/前端负责人固定补丁，再在候选根目录执行：

```text
python -B -m unittest discover -s tests -p test_release_admin_key_matrix.py -v
node --test tests/release-admin-key-api.test.cjs
```

同时保留 [原独立审查](RELEASE_AUDIT_REGRESSIONS.md) 的五类回归。结果必须绑定应用候选 SHA 与测试提交 SHA，不能因扩大 key 权限而删除副作用/隔离断言。
