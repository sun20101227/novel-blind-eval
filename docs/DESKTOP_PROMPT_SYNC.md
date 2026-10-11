# 桌面账号授权与正式提示词同步 v1

基线 `863d65c`（2.6.10），分支 `codex/desktop-prompt-sync`。fanqie 客户端只同步和预览独立云端缓存，绝不修改原提示词。

## 身份授权

复用网站现有登录、邮箱验证、强制改密和会话撤销。客户端不接收网站密码、Cookie、验证码或管理员密钥。现有个人投稿密钥权限过宽且无独立期限，不扩权、不复用。桌面令牌仅 `prompts:read`，不继承 admin 角色。

正式站固定 `https://novel.yachiyo8000.cn`。部署必须配置 HTTPS PUBLIC_URL；开发仅允许明确的 loopback HTTP。客户端禁止携凭据重定向；Windows 用 CurrentUser DPAPI 按 origin/账号保存令牌，不进入前端持久存储、URL、日志、导出或诊断包。

1. 客户端随机生成 32 字节以上 PKCE verifier（43–128 位 base64url），计算 S256 challenge。
2. POST `/api/client/v1/auth/device` JSON `{client_name:"Fanqie Studio",code_challenge:"<base64url SHA256>",code_challenge_method:"S256"}`，无认证。返回 `{device_code,user_code,verification_uri,expires_in:600,interval:5,scope:"prompts:read"}`。device_code 是秘密，user_code 为 XXXX-XXXX；verification_uri 固定为站点 `/desktop-connect`，没有查询参数。
3. 用户主动在浏览器打开 verification_uri，网站登录后手动填入桌面显示的 user_code 并明确同意只读授权。网页 POST `/api/client/v1/auth/approve` `{user_code,approve:true}`（false 表示拒绝），使用 Cookie、X-CSRF-Token，不绕过现有验证。无回调 URL、无自动批准。
4. 客户端每隔至少 interval 秒 POST `/api/client/v1/auth/token` `{device_code,code_verifier}`。等待 HTTP400 `{error:"authorization_pending"}`；过快 HTTP400 `slow_down`（客户端加5秒）；拒绝400 `access_denied`；过期/已使用400 `expired_token`；错误proof400 `invalid_grant`。HTTP429遵守 Retry-After。
5. 成功200 `{access_token,token_type:"Bearer",scope:"prompts:read",expires_in,expires_at,account:{id,username}}`。仅一次返回原始令牌，服务器仅存哈希。最多30天且不超过批准网站会话到期时间，无refresh token，到期重新授权。expires_at 为 UTC ISO8601 字符串。
6. GET `/api/client/v1/me` 返回 `{account:{id,username},scope,expires_at}`；POST `/api/client/v1/auth/revoke` JSON `{}` 返回 `{ok:true}`。仅接受 Authorization Bearer。网页 GET `/api/client/v1/grants` 列本人有效授权，POST `/api/client/v1/grants/revoke` `{id}` 撤销；仅网站会话，写操作要CSRF。

批准会话退出/撤销、改密/管理员重置、停用、强制改密或邮箱资格失效会使令牌立即失效。401 `invalid_token` 清令牌并重新授权；403 `access_denied` 停止同步；账户库/Drive暂时故障503保留加密令牌等待重试。其他业务/管理端点拒绝桌面凭据，不能搭配Cookie或其他凭据降级。

## 正式提示词只读快照

GET `/api/client/v1/prompts[?revision=<64位SHA256>]`，Bearer桌面令牌。私有部署还需 X-Access-Token 读者口令，不给予管理员豁免。

返回 `{protocol:1,account_id,scope:"prompts:read",revision,unchanged:false,mode:"replace",items:[...]}`。

每个 item 为 `{id:"evolution-release:42",version:"evolution-...",title,content,content_sha256,published_at,updated_at,source:{kind:"evolution_release",release_id:42,variant_id:123},format:"nbe-prompt-v1"}`。content 是 JSON 字符串，明确字段仅 system_prompt、pre_steps（字符串数组）、final_prefix、post_steps（字符串数组）；content_sha256 是 content 原始 UTF8 字节的 SHA256。客户端按源字符串校验，不重新序列化后校验。

只读取 active evolution_releases 且关联 variant 为 prompt/approved/internal=0；普通 approved 候选不算正式发布。读取资格与网站公开写法一致，每次重新验证。白名单不含模型配置、工作流、API key、候选检查点、草稿、留出数据或审计。

revision 相同返回 unchanged:true、items:[]，客户端保留缓存；不同时返回完整 replace 快照，全部哈希校验后原子替换独立云端缓存。缺失旧id表示已回滚/停用/取代/不可见，应删除旧云端条目；回滚恢复旧发布时稳定id可重现。版本不是单调序号，不按大小拒绝回滚。明确不使用分页游标或增量墓碑：有界完整快照提供同样的撤回语义，避免游标过期和跨页竞争。

最多128条、每条content 64KiB、整个JSON 1MiB；超限503 `sync_unavailable`，不截断、不覆盖缓存。发布内容/可见性/回滚变化都会改变revision。updated_at取发布或最近相关回滚时间，内容变化以哈希为准。503/网络故障不能当作空列表。一次只读数据库快照，返回前再验证授权。

## 验证记录

- 新增 `test_client_prompt_sync.py` 本地/模拟 Drive 21/21（84.044秒）。真实 HTTP 覆盖 PKCE错误/重放、待批准/slow_down/拒绝/过期、并发一次性兑换、CSRF/Origin、本人授权隔离、真实禁用/重新启用/管理员重置/网站退出失效、令牌期限、管理员角色不扩权、私有口令、大小上限、中文/引号/换行的原始UTF8哈希、无变化/替换/回滚/停用、读取时撤销和Drive故障。
- 原网站登录、账号页、HTTP早拒绝19/19（51.493秒）；原登录/个人密钥前端13/13。最后补充的Drive故障脱敏和旧个人密钥拒绝/轮换/撤销/保存失败专项3/3（10.064秒），其中Drive故障用例重复验证最终异常边界。
- 临时 loopback 服务器的真实浏览器验证：匿名提示、原登录页跳回、明确勾选填码、一次性令牌兑换及 `/me`、授权列表、网页撤销；控制台0错误/警告。页面只用已有app.css/侧栏/卡片/按钮；未改原登录流程。截图存于工作区 `outputs/client-sync-browser/authorized.png`。
- 服务器应用固定提交 `a9d1f11986db67cab0d3d8f4b4c6770548bfd4f1`。客户端负责人以真实.NET HttpClient调用该提交启动的loopback服务器，19项跨项目检查全部通过：[原始报告](evidence/client-prompt-contract-a9d1f11.json)。客户端原始Windows文件SHA256 `07B8489F7D3825B1A0E65BA4D8716ECB191014348A7F1585C11AA6092DE7E5D6`；Git将CRLF归一化为LF，仓库blob SHA256为 `9556da8f17667e17329b364eb0028db80710a67f2868d55671bb633c953019dd`，JSON内容一致。覆盖网站真实登录/CSRF批准/PKCE、me、首快照、unchanged、新版本替换、回滚旧id/content/hash、停用空快照、管理端点拒绝、客户端退出隐藏缓存与服务器撤销。
- 在客户端隔离副本运行：`dotnet run --project tools/CloudVerification -- contract "C:/Users/ronfu/.codex/worktrees/account-management-complete/novel xunlian" a9d1f11986db67cab0d3d8f4b4c6770548bfd4f1`。驱动仅将固定正式origin转送loopback，无mock响应、不跟随重定向。联调时只修正驱动使用显式Content-Length和允许回滚updated_at前进；没有改变两端应用契约或服务器代码。
- 客户端最终阶段再次以服务器固定 `890c1abe6c927756a818518e7c65008b2ecff035`（应用与a9d1f11相同，仅追加文档证据）完成真实HttpClient联调19/19：[最终复验报告](evidence/client-prompt-contract-890c1abe.json)，客户端原件为 `artifacts/cloud-verification-20261010-155031/contract.json`。本次收尾只保存该报告和说明，不改变应用、测试或fixture。
- 客户端负责人报告云模块37/37、UI23/23；已核对其 `docs/CLOUD_VERIFICATION.md` 和UI报告 `artifacts/cloud-verification-20261010-155215/ui.json`。其隔离记录显示原目录322个文件、原提示词/Agent资源12个、原页面/组件/样式47个哈希不变。客户端最终本地提交SHA由客户端负责人单独交付；这些客户端结果不冒充服务器全仓测试或Fanqie.exe打包验收。
- 没有生产部署、真实Google/模型调用或真实账号操作；非全仓发布门禁。原fanqie项目未被服务器任务修改。客户端跨平台安全存储与Fanqie.exe实机打包仍属于其交付限制；服务器私有站点读者口令、30天且受批准会话到期约束的令牌、128条/1MiB完整快照上限保持原契约。

## 真实 loopback 联调启动器

运行 `python -B tools/client_sync_fixture.py --control-dir <尚不存在的新目录>`，读取该目录 `base.json` 的 `base_url`。监听仅127.0.0.1随机端口，数据库/账号为临时数据。默认 PUBLIC_URL 为正式origin，仅作为协议字段，绝不外连；客户端测试用无重定向的HttpMessageHandler将正式origin转到该loopback，产品不开放任意URL。浏览器UI验证可加 `--loopback-origin`。

合成读者 `target-reader / old-reader-password`，合成管理员 `admin / admin`。测试通过实际 `/api/auth/login` 获得Cookie/CSRF，再在该会话 `/api/client/v1/auth/approve` 填设备码；Cookie绝不传给桌面token/me/prompts端点。不输出Cookie、device_code或access_token，只记录状态及哈希。

向控制目录写 `command.json`（UTF8无BOM或带BOM均可）`{"command":"replace"}`、`rollback`、`disable` 或 `stop`；`state.json.completed`确认前三项。replace生成正式新版本，rollback恢复旧id，disable使快照变空。每个控制指令只处理一次。stop关闭服务并清理临时数据库，30分钟也自动退出。控制文件仅测试脚本读取，不存在生产HTTP后门。
