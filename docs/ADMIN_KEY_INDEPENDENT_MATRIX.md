# 管理员 API 密钥独立验收

遵循用户新增授权：有效管理员 API 密钥具有全部网站管理权限，不依赖 Cookie/CSRF；业务确认、revision、来源检查及重复计费保护继续有效。旧安装口令和个人上传 key 不升级为主管理员；独立 loopback 救援凭据不纳入网站 key。

基线仍为 `028b6bbf85c35149f13a8fcdfab9731341e8ff47`。本补充仅新增 `tests/test_release_admin_key_matrix.py` 和 `tests/release-admin-key-api.test.cjs`，没有修改权限实现、前端实现或既有测试。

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

## 固定候选复验

先合入权限负责人 `codex/uncertain-confirmation-authority` 和设置/前端负责人固定补丁，再在候选根目录执行：

```text
python -B -m unittest discover -s tests -p test_release_admin_key_matrix.py -v
node --test tests/release-admin-key-api.test.cjs
```

同时保留 [原独立审查](RELEASE_AUDIT_REGRESSIONS.md) 的五类回归。结果必须绑定应用候选 SHA 与测试提交 SHA，不能因扩大 key 权限而删除副作用/隔离断言。
