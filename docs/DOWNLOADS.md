# 平台内批量下载（So Novel）

入口：**系统设置 → 批量下载**（`/settings#downloads`），仅管理员、仅 Drive 模式。

热门来源的一次配置流程、固定上游源码证据、健康状态和抢救路径见 [热门来源配置与运维](DOWNLOAD-DISCOVERY.md)。`/discover` 保留外部授权 JSON 模式；另新增 [番茄公开榜单（仅发现）](FANQIE-PUBLIC-RANK.md)，尚无番茄正文下载后端。

这一版支持“多本链接 → 排队下载 → 校验 TXT → 保存云盘 → 预览 → 设置参数导入盲评”，也支持书单 dry-run、管理员停用/启用和进程内限速。
不是只监听本地文件夹：下载任务在平台创建、查看、取消排队和重试。
下载本身不调用模型，也不自动开启提示词学习迭代。保存后的合格 TXT 进入公共原文书库，供获准访问的登录用户阅读及人工 AI 擂台随机抽样；来源和上传者身份仅管理员可见。共享不授予普通用户删除、修改或管理员接口权限，留出、明确私有/AI 来源及不合格文件仍被排除。
导入前需确认作品为适合真人对照的内容；AI 作品请使用原有自动导入页明确标记来源。

## 首次部署

平台依然只用 Python 标准库。Java 21、So Novel 运行于独立可选采集容器；不把它们装进平台。

1. 在 `.env` 中增加以下配置。两端必须使用同一个至少 24 位随机 ASCII 令牌；不要提交真实值。

   ```dotenv
   NOVEL_COLLECTOR_TOKEN=replace-with-at-least-24-random-ascii-characters
   COLLECTOR_ALLOWED_HOSTS=your-authorized-source.example
   # 可选：外部授权 JSON 榜单服务；番茄仅发现模式另见 FANQIE-PUBLIC-RANK.md
   COLLECTOR_DISCOVERY_URL=https://ranking.example/api/books
   COLLECTOR_DISCOVERY_TOKEN=replace-with-at-least-24-random-ascii-characters
   COLLECTOR_DISCOVERY_ALLOWED_HOSTS=ranking.example
   ```

   `COLLECTOR_ALLOWED_HOSTS` 填你已确认有权访问、且 So Novel `main.json` 支持的**精确域名**，逗号分隔。
   示例域名只是占位符，不是可用书源。不支持通配符；重定向、章节域名和封面 CDN 若不同，需逐一审核添加。
   书源支持列表以固定版本 `/opt/sonovel/rules/main.json` 为准。
   `COLLECTOR_DISCOVERY_URL` 必须是部署者已经获得授权的最终 JSON 接口地址；令牌至少 24 位，仅保存于部署环境。`COLLECTOR_DISCOVERY_ALLOWED_HOSTS` 只允许该接口的精确域名，不能写通配符。榜单接口和书源可以是不同域名。

2. 在仓库根目录启动：

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.downloads.yml up -d --build
   ```

   首次构建需访问 GitHub、Maven Central 和系统软件源。现有默认 Compose 不受影响；不启用扩展文件时不会部署下载器。
   镜像从固定上游提交 `76150dbd2827b4de97cde83cffb3ee367bc9be3a` 构建，**不自动更新**。
   上游 v1.11.0 Release 与同版本号的 main 源码接口不完全一致，不能随意换成 Release JAR。

3. 在平台连接 Drive 后，进入“批量下载”，点击“检查采集服务”。页面显示连通状态与允许域名。
4. 每行粘贴一条书籍详情页链接，或 `书名 | https://域名/书籍详情页`。勾选下载与使用授权后提交。
5. 等到“已存云盘”，先预览。点击“设置导入参数”进入小说库（`/library`），填写抽取章节数及题材，再确认调用模型导入。
   跳转和预览不会调用模型；后续导入进度在“生成任务”（`/jobs`）中查看。

非 Docker 的平台也可连接远端采集器：平台进程设置 `NOVEL_COLLECTOR_URL=https://collector.example` 和令牌。
采集端用标准 Docker 配置，入口通过私网或带 TLS 的反向代理暴露；**禁止在公网直接暴露 HTTP 8787**。
平台不跟随采集 API 的重定向，也不使用系统代理，避免将专用令牌转发给其他地址。

## 存储与安全边界

- 平台：任务表进入原有内存 SQLite / Drive 主库；TXT 经内存直接写入 Drive，沿用 SHA-256 去重及读回校验。
- 采集器：只读根文件系统，无平台磁盘挂载、云盘授权和模型密钥；每次任务的章节、配置和日志均在独立 tmpfs 目录，成功/失败/超时后清理。
- `/work` 限制 256 MiB，JVM 堆 384 MiB，容器总内存 1 GiB，禁用容器 swap 和 core dump；tmpfs 需允许执行上游 Javet 原生库。宿主机仍应禁用交换分区与休眠快照。
- 采集器启动默认检查 tmpfs，避免误把正文写盘。`COLLECTOR_ALLOW_DISK=1` **只用于合成测试开发**，会取消这一保证，生产不可使用。
- 服务使用 Bearer 令牌；服务端只接收书籍 URL，不接收 shell 命令、任意配置路径或 Java 参数。
- 入口 URL 精确域名白名单，拒绝私网/回环/链路本地地址。So Novel HTTP 客户端经 loopback 代理；每次 HTTP 请求及 HTTPS CONNECT 都重查域名和 DNS，并连接校验过的 IP，降低重定向与 DNS 重绑定风险。
- 运行时规则副本统一标记 `needProxy=true`，关闭跨站自动搜索替代封面；规则内并发/间隔覆盖为保守值，避免单站规则覆盖全局限速。原始上游源码与规则仍保留在镜像中。
- 这些检查不是恶意 Java/书源脚本的完整沙箱。上游代码和规则属于**管理员信任的部署代码**，不要加载未经审核的规则；高风险部署应额外用宿主机网络策略阻断采集容器对内网、云元数据及其他服务的出站访问。
- 页面/API 不向普通读者开放。只下载你有权保存的作品；网站可访问不等于获得转载、训练或公开评测授权。

## 队列行为与限制

- 每批最多 20 本，最多 100 个待处理任务；服务逐本下载，单本最长 600 秒；平台请求超时 660 秒。
- 相同规范化 URL 返回已有任务，不重复下载；失败默认需点击“重新下载”，仅来源显式开启的暂时采集错误可有限自动重试。中断/取消仍须人工恢复。手工书单不会自动追更；外部授权发现来源启用“定期检查同一链接的更新章节”后，仅已保存任务可再次排队，番茄仅发现模式不下载或追更。dry-run 只校验、去重并返回预计变化，不入队、不调用采集器。停用下载会阻止新提交、重试、后台取队列和后续原文续存；已发出的采集请求可能完成，正文最多在当前进程暂存一本。
- 每个入队任务记录授权确认时间；授权只表示操作者已确认自己有权保存和使用作品，平台不会替操作者判断转载、训练或公开评测许可。
- 页面展示最近 100 条记录和所有状态的数量，5 秒刷新一次；后台进程不依赖页面是否打开。
- 管理员可在批量下载页设置自动检查间隔（0 表示每次后台唤醒都检查）并暂停/恢复定时任务；设置存入主数据库，重启后继续生效。队列停用与定时暂停是两层开关，恢复不会绕过来源白名单或授权确认。自动检查间隔只控制是否领取下一本，`NOVEL_DOWNLOAD_INTERVAL_SECONDS` 仍是采集请求之间的限速。
- 运维状态会统计队列、工作线程、最近成功/失败时间和连续失败次数。连续失败达到 3 次时激活脱敏告警；管理员确认告警后，下一次成功会清除连续失败状态。告警只保留错误类别（如 `collector_failure`、`drive_unavailable` 或 `http_502`），不保存异常正文、链接或令牌。
- 可以取消运行任务的后续处理；已发送的采集/云盘请求不能强制撤回。取消释放当前进程保留的正文，原文及未知写入审计不删除。
- 重启/恢复时将运行中任务标为“已中断”，不盲目重放；原有排队任务继续。Drive 不可用时暂停，重新连接后恢复检查。
- 中断时保留最近的采集/校验检查点并清除任务租约；管理员选择恢复后才重新排队，恢复计数和事件日志会保留，避免多个进程重复领取同一本。
- 失败默认由管理员显式重试；外部来源可选择最多 3 次的采集暂时错误重试，配置和限制见下文。中断、取消、租约过期与未确认云盘写入不自动重放。任务日志按任务保留最近 100 条、全局最多 5000 条状态事件，事件内容使用固定脱敏消息，不包含书籍正文、采集令牌、邮箱或完整上游响应。
- 下载任务的“处理建议”使用固定错误类别、阶段和一次性错误编号，不回显采集器异常正文、URL 或令牌。管理员可以先查看建议，再决定检查配置、重连云盘、核对小说库或单独重试；确定性配置/授权错误不会被后台自动重试。
- “一键恢复安全任务”需要请求编号且可重复点击。它只重新排队仍停在采集阶段、已记录授权且未进入云盘写入阶段的中断任务；已校验或云盘结果不确定的任务会保留为中断，必须先在小说库核对后手动处理。失败任务不会被批量盲重试。
- 主库响应不确定时沿用统一恢复与锁库机制，不提前报告成功。下载后的 TXT 最多保留一本、16 MiB，仅存内存；确认云盘恢复后核验或续存，避免重新采集。原文写入回执未知时只查找及读回校验，查空也不自动重传；重启无正文时需要人工核对。待核验任务阻止领取下一本，可取消后续处理。完整边界见 [下载入库契约](DOWNLOAD-INGESTION-CONTRACT.md#原文保存恢复下一批)。
- 16 MiB 单本上限；内存目录用满、章节报错、没有生成唯一成品 TXT、空文本、错误编码、验证码 HTML 都不会报告正常入库。
- 完整性判断依赖上游错误日志和输出检查，并不能证明每一章与源站完全一致；保存后仍需预览抽查。
- 有效章节计数沿用平台规则：章标题格式且正文至少 800 字。短篇/非标准章标题可能显示 0；“续写情境”导入通常要求至少 5 章。下载入库不等于符合盲评导入条件。
- 正文下载仅接受当前规则支持的书籍链接；榜单发现使用下述明确配置的适配器，不提供任意搜书、付费解锁、验证码绕过或跨站自动找替代源。

## 授权热门来源适配器

系统设置的“自动发现热门书”默认是**未配置**，不会猜测榜单或调用任意搜索接口。外部授权来源使用 `collector-discover-v1`，需先配置榜单接口及当前下载规则支持的书源，再填写类别、授权范围、间隔和限额。番茄使用独立的 `fanqie-public-rank-v1`，只返回公开书单，不排队、不下载、不入库，配置见 [番茄公开榜单](FANQIE-PUBLIC-RANK.md)。以下描述外部 JSON 协议：平台向已配置的 `NOVEL_COLLECTOR_URL` 发送 `POST /discover`，请求为 `{ "category": "...", "limit": 20 }`，采集服务返回有界 JSON `{ "items": [{ "item_id": "...", "title": "...", "url": "https://..." }] }`。采集器会通过受控代理访问榜单，禁止重定向，限制响应为 512 KiB，并再次按 `COLLECTOR_ALLOWED_HOSTS` 校验每本书的 URL。平台仍会执行 URL 校验、采集器来源白名单、授权确认、去重和队列上限；未配置或没有实现 `/discover` 的采集器会明确返回不可用/协议不兼容，不会伪造热门结果。

外部来源的下载任务按来源保存条目编号、来源名称、授权范围和最近错误；下载后的云端 TXT 使用 `upload_source=discovery` 及来源属性保留归属审计。合格 TXT 与普通用户、管理员上传共用公共原文池，保存后即可供人工 AI 擂台随机抽取，无需先导入情境；常规续写对战仍需管理员选择章节和题材导入。发现、下载和保存不会自动调用模型，人工 AI 擂台由用户显式开始。所有入口保留留出集隔离与原文校验，普通用户只读且看不到上传者身份，管理员保留来源审计。番茄原生适配器固定访问官网公开榜单接口，返回 `discovery_only` 且不建立下载任务；不绕过登录/验证码、字体混淆或付费解锁。正文后端仍需独立接入与验收，不能以榜单响应替代全文下载验收。

## API

所有平台接口均沿用管理员登录/管理口令、CSRF 与同源写入校验。

| 接口 | 用途 |
|---|---|
| `GET /api/admin/system/downloads` | 配置状态、计数与最近任务（不返回令牌） |
| `POST /api/admin/system/downloads/check` | 连接检查和域名白名单 |
| `POST /api/admin/system/downloads` | `{ "books": [{ "url": "https://...", "title": "可选" }], "rights_confirmed": true }`；加 `dry_run:true` 只预览、不入队 |
| `POST /api/admin/system/downloads/{id}/retry` | 失败/已取消任务重新排队 |
| `POST /api/admin/system/downloads/{id}/resume` | 管理员显式恢复中断任务；沿用检查点并重新领取采集任务 |
| `POST /api/admin/system/downloads/{id}/cancel` | 取消未开始任务 |
| `GET /api/admin/system/downloads/{id}/log` | 返回该任务最近 100 条脱敏状态事件 |
| `GET /api/admin/system/downloads/{id}/error` | 返回固定错误类别、阶段、错误编号和下一步建议；不返回上游异常正文 |
| `POST /api/admin/system/downloads/{id}/reconcile` | 空请求体，管理员安排一次原文核验；不会重新采集或调用模型，待核验任务的普通 retry/resume 返回 409 |
| `POST /api/admin/system/downloads/recover` | `{ "request_id": "客户端生成的 16–64 位编号" }`，幂等恢复可安全重新排队的中断任务 |
| `POST /api/admin/system/downloads/enable` / `/disable` | 持久化启用或停用下载队列 |
| `GET /api/admin/system/downloads/schedule` | 返回定时检查配置、暂停状态和最近运行时间 |
| `PUT /api/admin/system/downloads/schedule` | `{ "enabled": true, "interval_seconds": 300 }`，保存定时检查配置 |
| `POST /api/admin/system/downloads/pause` / `/resume` | 管理员暂停或恢复定时任务 |
| `GET /api/admin/system/downloads/ops` | 返回工作线程、队列计数、事件保留量和失败告警摘要，不返回 URL、租约或正文 |
| `POST /api/admin/system/downloads/ops/ack-alert` | 确认当前失败告警；不会重试或恢复任务 |
| `GET /api/admin/system/downloads/discovery` | 返回来源适配器的启用状态、类别、频率、限额和最近运行结果；不返回授权正文 |
| `PUT /api/admin/system/downloads/discovery` | 保存 `{ "sources": [{ "id", "name", "adapter": "collector-discover-v1 或 fanqie-public-rank-v1", "enabled", "rights_scope", "category", "interval_seconds", "max_batch" }] }` |
| `POST /api/admin/system/downloads/discovery/run` | 立即运行一个到期且已启用的来源；未配置或协议不兼容时返回明确状态/错误类别 |
| `POST /api/admin/system/downloads/discovery/sources` | 新增独立具名来源，重复同编号同配置幂等 |
| `PUT /api/admin/system/downloads/discovery/sources/{id}` | 修改单来源，携带 `revision`，不会覆盖其他来源 |
| `POST /api/admin/system/downloads/discovery/sources/{id}/copy` | `{ "id": "新编号", "name": "副本名称", "revision": 1 }`，副本默认停用 |
| `POST /api/admin/system/downloads/discovery/sources/{id}/archive` | `{ "revision": 1 }`，停用并取消后续采集/原文续存，保留历史与原文 |

完整字段、并行编辑冲突、增量去重与重试策略见 [下载入库契约](DOWNLOAD-INGESTION-CONTRACT.md)。旧批量 PUT 保持兼容，遗漏来源改为归档，不能借旧接口复活归档编号。`auto_retry_limit` 默认 0、上限 3；只重试明确发生在云盘上传之前的连接失败/限流/超时，等待 60、120、240 秒。云盘未确认结果先核对再显式恢复。最近发现成功与最近入库成功独立展示。

没有受支持正文来源时，可用 [TXT 桥接的 library 模式](FANQIE-BRIDGE.md) 持续上传到公共书库。它使用个人密钥及用户上传限额，不需要采集器、自动化令牌或模型配置。站点只保存 Drive 原文，桥接不会删除导出机器上的文件。

采集器协议：认证的 `GET /health` 返回 protocol=1 及 `discovery.configured/ready`；`POST /download` 接收 `{ "url": "..." }`，成功返回有界 UTF-8 `text/plain`；已配置榜单时 `POST /discover` 接收 `{ "category": "...", "limit": 20 }`，成功返回仅含 `items` 的 JSON，每项必须是 `item_id`、`title`、`url`。三个接口都使用采集器 Bearer 令牌，均禁止重定向。
协议可用于替换采集后端；保存阶段不调用模型，用户开始人工 AI 盲测或管理员另行导入时才发送必要片段。

## 上游和许可证

[freeok/so-novel](https://github.com/freeok/so-novel) 使用 AGPL-3.0。平台没有复制其实现；容器通过独立进程调用。
镜像保留 `/opt/sonovel-source` 中的固定版本完整源码和 LICENSE。发布采集镜像或提供网络服务时，应保留许可与归属、向使用者提供对应源码获取方式；修改上游时应提供相应修改的源码。独立服务不意味着可以忽略 AGPL 义务。

## 验证

```bash
python -B -m unittest discover -s tests -p 'test_downloads.py' -v
python -B -m unittest discover -s tests -p 'test_collector.py' -v
node --check static/settings.js
```

单元测试使用合成小说、模拟 Drive、模拟 Java 进程和本地 HTTP 服务。GitHub Actions 另外构建镜像，在 `--network none` 容器内用真实 Java 下载器读取本地合成章节，检查 TXT 内容和临时目录清理；不访问真实书站或调用真实模型。
上线前还需构建采集镜像，并用一部已获授权的作品验证实际书源与网络环境。
