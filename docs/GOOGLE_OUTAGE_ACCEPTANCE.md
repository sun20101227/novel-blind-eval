# Google 故障页面与权限独立验收

日期：2026-10-10（Asia/Taipei）。基线：`32adf0a1925b52e698ef53e8276c23709c587604`。
分支：`codex/google-outage-acceptance`。本提交只有验收测试、工具和报告，不修业务代码。

**最新结论：固定后端/UI 组合的本次故障与权限验收通过。** 下文保留旧基线红灯，不覆盖历史。
应用源码组合为 `f082a4c9af061a4788818f964db3a54c2669e624`：后端
`c95dad4ec997e6d1ad1a8a179af25d2fdd3ed19a` + UI `589731b36be255f1fc49c7f5d5fdbf799a2ed02a`。
两方应用文件均与其原固定提交相同；本分支只有合并和独立测试/证据改动。

## 固定组合验收（2026-10-10）

| 检查 | 独立实跑结果 |
| --- | --- |
| 原11项故障/权限验收 + 后端7项页面/冷启动回归 | Python 3.12.14：18/18，77.000秒，零错误/失败/跳过 |
| 全部现有 `tests/*.test.cjs` | Node 136/136，2.373秒，零失败/跳过 |
| 原样 `review_google_outage_ui.cjs` | 6场景40/40，503、真实15秒超时、config pending、admin恢复、读者/过期拒绝；无未处理pageerror |
| 真实HTTP `review_google_outage_live.cjs` | 4/4：匿名根页到登录、admin离线恢复、身份锁忙重试、读者拒绝 |

真实组合链中，浏览器必须先观察到 `/api/auth/me` 503 且 `settingsRecovery` 可见，才释放
账户锁；原 Cookie 保留，点击页面的“重新读取设置”后，真实会话重新验证成功、侧栏出现
admin、管理面板读取救援状态。暂停自动恢复与重新连接都通过真实鉴权/CSRF及Store恢复执行；
随后再注入故障，返回 `/` 仍为200 HTML且显示擂台壳，`/api/results` 仍为503。
所有子进程正常退出，临时HTTP服务和账户凭据卷清理完毕。

工具修正记录：初次组合真实浏览器为3/4，失败在旧文案等待条件和按钮文字正则。
新UI初始文案已改变，旧工具会提前放锁，初始身份请求直接成功，因而找不到重试按钮。
本次仅加强夹具：观察真实503及恢复区域后再放锁，点击实际 `#settingsRetry`；
没有改应用代码、原11项Python断言或原40项浏览器检查，未用跳过或expectedFailure放行。

机器可读证据：`docs/evidence/google-outage-combined-f082a4c.json`。截图在忽略目录，已人工查看
`outputs/google-outage-acceptance/auth-503.png` 和 `outputs/google-outage-live/admin-offline-recovery.png`：
设置页明确给出错误/登录/重新读取入口，根页故障仍显示完整页面壳和已认证侧栏。

非阻断排版问题已报告总控：503下侧栏 `accountNav` 的登录链接与恢复提示被flex挤压，
“登录/注册”逐字换行；设置页主区域的登录与重试入口正常，未影响本次实际恢复链路。
这是UI排版问题，不是权限放行或身份丢失。

验收范围限本次故障修复；未跑整仓Python发布门禁/部署包或生产验收，未访问真实Google、
模型或生产。不能据此声称已上线或确定生产当时具体锁持有者。总控决定合并和发布。

## 基线结论：未通过，必须修复后再验

Python 11 项：6 项通过，5 项包含失败，共 52 个失败子断言、0 错误、0 跳过，49.827 秒。
浏览器 6 个场景：4 个通过、2 个失败，32/40 检查通过。不是发布通过。

| 场景 | 基线实际结果 | 要求 |
| --- | --- | --- |
| Google 网络不可达、refresh token 返回 `invalid_grant` | 匿名 `/`、`/read`、`/static/arena.html` 先访问云盘，再返回 503 JSON | 保留登录入口及原页面权限，不能用 JSON 替代页面 |
| 故障期间读者、普通管理员、主 admin 登录后返回根页，含 SPA 请求 | 503 JSON；登录本身成功 | 已认证用户能收到 HTML 页面壳，业务另行显示故障 |
| 新 Python 进程、无内存业务库、沿用临时账户卷和原会话 | `/api/auth/me` 识别原账号；`/login`、`/account`、`/settings` HTML 正常；`/` 503 JSON | 重启不丢身份，根页可用，业务仍拒绝 |
| 本地账户库缺失或损坏 | 认证 503、安装口令救援可用；根页仍 JSON | 页面有恢复说明/入口，不恢复旧密码或凭据授予权限 |
| 账户 Python 锁或 SQLite 外部独占写锁 | `/api/auth/me`、`/api/config`、`/account` 均在持锁超过 3 秒后仍未响应 | 有界失败并保留 Cookie，锁解除后正常读取身份 |
| 单独占用 Drive writer 锁 | 上述身份请求及管理员救援状态均及时返回，保持 storage_ready=false | 不把 Drive 锁串入身份读取 |
| 设置页 `/api/auth/me` 返回 503 | 长期显示“正在验证管理员会话…”，账户栏空白，无重试入口，有未处理 Promise rejection | 明确错误、重试/登录入口，不清 Cookie，不开放管理面板 |
| 设置页 `/api/auth/me` 一直 pending | 等真实 15 秒读取时限后同上，错误为“读取超时” | 超时后退出验证态，可重新核验 |
| `/api/config` pending、身份成功 | 管理侧栏及救援面板正常，可点击暂停自动恢复 | 保持配置与身份独立；此路径当前通过 |

这证明本地故障链可以产生用户截图中的表象；未连接生产，不能据此断言生产 20 秒阻塞的锁持有者或其他唯一根因。

## 通过的安全与恢复对照

- 合成故障下三个登录角色的业务读写保持 503：结果、对战、书库、管理概览、投票、人工 AI、写入情境。模拟 Drive 内容/版本不变，本地业务文件不存在，模型调用为零。
- `/settings` 公共 HTML 不授予权限。匿名、读者不能读救援状态；普通管理员保留原有救援能力。
- 匿名、读者、普通管理员、维护会话、管理口令、管理员 API key、个人 key、无效 key，以及主 admin 的错误 CSRF/跨站 Origin 均不能授予角色。显式 key/token 不继承主 admin Cookie 的授予权限。
- 过期、撤销或必须改密的主 admin 会话不能授予角色。活跃主 admin 会话的合法角色操作成功且撤销目标用户会话；未放宽既有边界。
- 真实 HTTP 恢复链：未认证、读者、过期会话、缺 CSRF、跨站请求在执行前拒绝，恢复状态和 Drive 客户端调用次数不变；普通管理员可以执行既有“暂停自动恢复”；主 admin 可以从原模拟 Drive 重新连接，真实 Store/recovery 状态转为 ready。
- 浏览器整页加载真实 `app.js`、`settings.js` 及其依赖；管理员身份成功后可以看到侧栏、救援状态，并点击按钮发送带 CSRF 的请求、显示“已暂停”。读者/过期身份不显示管理面板、不发恢复写请求。

## 复跑

Python 标准库测试：

```text
python -B -m unittest discover -s tests -p test_google_outage_acceptance.py -v
```

设置 `STORAGE_BACKEND=local`、`ADMIN_TOKEN=test-token` 以隔离模块导入；每个测试再使用临时 Drive/账户夹具。重启子进程只读取该临时凭据卷。

可选浏览器测试（与仓库已有 Playwright 验收工具一致）：

```text
node tools/review_google_outage_ui.cjs
```

需 `NODE_PATH` 指向可解析 Playwright 的目录，Chrome 可用；可用 `PLAYWRIGHT_CHANNEL` 选择已安装浏览器。浏览器所有请求均由本地 route 接管，其他 origin 拒绝；截图及详细结果写入忽略目录 `outputs/google-outage-acceptance/`。已人工查看 `auth-503.png`，与“正在验证、空账户栏、无管理入口”的现象一致。

本次浏览器基线数据见 `docs/evidence/google-outage-ui-main32adf0a.json`。该浏览器结果使用合成 API，不能替代后端固定 SHA 的真实 HTTP 组合验收。

Python 的 3 秒持锁探针是本次有界可用性验收标准，要求锁未释放时就返回受控失败；不把测试主动释放锁后的成功当作通过。故障注入位于 `urllib.request.urlopen`，真实执行 token 刷新、错误分类和 Store.attach；Socket guard 阻止非 loopback 网络，未调用生产或真实模型。

测试没有 `expectedFailure`、跳过或修改断言来掩盖现状；目前故意为红，须与修复一起验收。待后端/UI 固定 SHA 到达后，在本分支组合原样补丁复跑，并追加结论；不改实现、不推 main、不改版本/标签/Release。

## 真实 HTTP 浏览器组合基线补充

`tools/review_google_outage_live.cjs` 启动测试模块的 `--browser-fixture` 模式。浏览器使用临时账号，通过真实登录页面和服务端接口访问；页面/API 不做 route mock，只有 Drive 传输是合成的。STDIN 控制临时身份锁和故障状态，不增加应用路由。恢复按钮走真实 CSRF、身份鉴权、Store 和 recovery，关停时关闭本机服务并清理临时凭据卷。

```text
node tools/review_google_outage_live.cjs
```

除了上述 `NODE_PATH`，还需把 `PYTHON` 设为可用 Python 可执行文件（默认 `python`）。夹具的 `PUBLIC_URL` 指向其随机本机端口，以保留真实 Origin 检查。

基线 4 场景：1 通过、3 失败。匿名根页 JSON；主 admin 登录、读救援状态、暂停与重连均成功，但重新注入故障后返回根页为 503 JSON；身份锁忙时无法在 5 秒内出现可重试界面；读者访问设置页时保持拒绝管理面板和管理导航。输出在 `outputs/google-outage-live/`，脱敏结果见 `docs/evidence/google-outage-live-main32adf0a.json`。三个失败与前述基线一致，未发现需要扩大权限的理由。修复后组合验收还必须走完“锁解除 → 点击重试 → 显示真实管理面板 → 点击恢复”的剩余链路。
