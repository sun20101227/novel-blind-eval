# Google 故障时的页面、账户与救援入口

2026-10-10；功能分支 `codex/drive-outage-account-access`，基于 `origin/main` 的
`32adf0a1925b52e698ef53e8276c23709c587604`。本交付仅后端；前端由另一负责人处理。

## 根因与范围

1. 原 `_dispatch` 将 `/`、`/read` 等页面先送入 `db.read()`，然后才验证会话、返回静态
   HTML。Drive 错误先抛出，所以未登录入口和登录后的返回地址都变成 503 JSON。
2. 独立账户库已经存在，但 `accounts.connect` 无限等待进程锁，SQLite 又可等待 15 秒。
   `ready`、`session`、`policy` 共用此入口；其锁争用会阻塞账户和公共配置接口。
3. `/api/config` 的可选模型状态、`/api/admin/system` 的可选业务设置需要业务快照锁。
   此处补的是快照读锁等待；已有 Drive writer 锁隔离本来就正常，不作相反归因。
4. 普通 `run.py` 冷启动同步连接 Google，连接等待结束前尚未接受网页请求。
5. 设置页 `sessionReady` 的 rejection 未被页面处理，错误/超时后仍显示验证中。
   已确认源码根因，本分支不修改 `static/`；须与 UI 修复组合验收。

这些故障通过本地注入复现，不声称已确定生产服务器当时的具体锁持有者。

## 实现

- Drive 模式的受保护 HTML 只从独立账户库验证有效会话，再走共用页面角色规则、
  强制改密及旧地址跳转。包括直接 `/static/*.html` 和 SPA 页面请求。
- 匿名仍跳登录；读者仍不能打开管理页；维护 Cookie 只转系统设置，不能当普通账号
  查看其他页面。业务 API、角色授予、CSRF 与 Origin 校验路径保持原规则。
- 账户进程锁和 SQLite busy timeout 各为 1 秒。忙时返回 503，保留 Cookie；不用缓存
  身份放行，也不把读失败当成匿名成功。缺失/损坏账户库仍不能从旧云盘重建密码。
- 账户验证失败的页面返回 503 HTML，显示重试、登录、系统设置链接；API 仍返回
  对应 503 JSON。失败页面没有受保护内容或动态账号信息。
- 为 `Store.read` 增加可选 timeout；默认业务读语义不变。公共配置与救援状态使用
  非阻塞尝试：模型状态不可读时为 false；救援接口继续返回真实 storage 状态，
  可选 settings 为 null，并用 `settings_error` 说明不可读原因。不把忙锁改成掉线，
  不修改 confirmed/unknown、读池或写入确认规则。
- 普通冷启动先开放 HTTP，后台运行原有 bootstrap/单飞连接核对。未确认前业务及
  调度仍暂停，健康状态仍不报告 ready。停止服务器时取消仍在进行的启动核对。
  显式 `NOVEL_BLIND_EVAL_RECOVER_BACKUP` 代码回滚路径保留同步恢复，防止与网页
  重连争抢指定恢复点；不以这次修复改动回滚事务边界。

前端配合：处理 sessionReady 的失败并提供重新验证和登录入口；不能清 Cookie 或
展示已通过鉴权。`/api/admin/system` 的 `settings_error` 是可选业务设置错误，
不能遮住已认证管理员的存储状态、取消恢复或重新连接入口，也不能拿空设置填默认值保存。

## 账号管理审计

main 已有账户页、`/api/admin/users` 和角色变更 API，无需重复实现。授予/撤销 admin
要求固定主账号 `(id, participant_id)` 的活跃会话，并在写入前复核；主账号受保护。
普通管理员、安装口令、维护会话、个人/管理员 API key 均不能借主账号 Cookie 提权。
角色更新撤销目标会话，并写账户审计；恢复旧业务库不恢复已撤销的凭据。

## 验证

使用 Python 3.12.14、`STORAGE_BACKEND=local`、`PYTHONPATH=tests`；各云端用例自带
临时凭据卷及模拟 Drive。所有模型/Google 传输均为合成，未访问生产或真实模型。

- 新增 HTTP/冷进程回归 `test_drive_page_access`：7 项通过。最初 6 项在旧代码全部
  失败（3 个断言失败、3 个锁等待超时）。含 Google 请求仍阻塞时真实运行 `run.py`，
  旧管理员 Cookie 可读会话/首页/配置/救援状态并成功暂停恢复；另测完整重连及 CSRF。
- `test_cloud test_storage_recovery test_runtime test_server_safety test_static_assets
  test_drive_page_access`：83/83，103.375 秒，零跳过。
- `test_cloud_accounts test_maintenance test_admin_account_security test_auth`：
  75/75，225.984 秒，零跳过。两批本分支相关回归共 158 项。
- 总控固定验收 `codex/google-outage-acceptance` 的
  `28b3c6b4ddd4e2b7b15bf72b91b694db5205ed6e`：原样取出
  `test_google_outage_acceptance.py` 与 `test_cloud.py` 到临时目录，11/11，
  48.428 秒。未改断言、未加 expectedFailure。包含两个故障类型、真实新进程、
  身份锁、缺失/损坏账户库、业务拒绝、完整权限矩阵、取消/重连链路。
- 初轮使用本机 Python 3.11 时，76 项云端/运行时回归中的 launcher 用例被项目
  “Python 3.12 或以上”检查拒绝；切换支持的 3.12 后上述完整 83 项通过。

未进行整仓发布门禁或本分支浏览器验收。独立测试只验证后端；设置页 UI 修复与
后端固定提交组合后，仍需运行 `tools/review_google_outage_ui.cjs` 并复核浏览器恢复链。
本交付不修改版本、标签、Release 或生产。main 合并、完整验证和发布由总控负责。
