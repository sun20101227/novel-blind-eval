# 热门来源发现：配置、运维与实际支持范围

外部授权来源的发现协议和公共入库链路已经实现。另已接入 [番茄公开榜单（仅发现）](FANQIE-PUBLIC-RANK.md)，真实 JSON 结构已捕获验证，但没有番茄正文下载后端。以下外部 JSON 配置不代表番茄全自动下载；未准备好正文来源时，可通过 `/uploads` 上传 TXT 到公共原文池。

## 源码与公开页面核查（2026-10-07）

| 核查对象 | 证据 | 能证明什么 |
| --- | --- | --- |
| 固定 So Novel `76150dbd2827b4de97cde83cffb3ee367bc9be3a` | [main.json](https://github.com/freeok/so-novel/blob/76150dbd2827b4de97cde83cffb3ee367bc9be3a/bundle/rules/main.json) 含 11 条规则，SHA-256 `431bf37c10fc5309c246d98218acfc8eae37aaba96977464a7a27e3b0609a785`；另查 `no-search.json` 的 3 条和 `proxy-required.json` 的 4 条，均无 fanqie 域名 | 有按书链接下载规则；规则存在不等于书源在线、授权成立或章节下载已验收 |
| So Novel 规则模型 | [Rule.java](https://github.com/freeok/so-novel/blob/76150dbd2827b4de97cde83cffb3ee367bc9be3a/src/main/java/com/pcdd/sonovel/model/Rule.java) 定义 Search、Book、Toc、Chapter、Crawl，没有榜单解析器 | 不能把搜索接口或某站排行榜网页当成现有 `/discover` JSON 接口 |
| 用户提供的 `FanqieNovelDownloader-recovered.zip` | 压缩包 SHA-256 `6028272fbd49fe18de1cf0c704a5273ccaec1ea0154b0942d3fba35703eba8af`；README 第 63–66 行说明 `fanqie_fetch.py <book_id>`；README 的接口表、`fanqie_fetch.py` 未提供热榜发现实现 | 包含按书籍编号获取的恢复源码，未接入本服务器采集镜像；其设备、移动端及内容处理实现不等于经过验证的公开榜单适配器 |
| [番茄公开首页](https://fanqienovel.com/) | 此次只读 GET 返回 200；HTML 含男频/女频排行榜区域，未发现直接的榜单链接 | 官方存在公开榜单展示，但这不是 `items` JSON 协议，也不能证明完整文本下载可用。未探测私有接口、下载真实小说或规避访问限制 |

结论：上表记录初次核查；后续已确认原生公开榜单 JSON 可用，见 [真实探测与适配](FANQIE-PUBLIC-RANK.md)。目前仍未完成任何真实热门书源的正文下载验收。外部 JSON 模式需要部署者提供最终 URL、类别定义、访问凭据和授权范围；番茄正文仍缺独立验证过的下载后端。当前镜像添加白名单只允许网络访问，不会新增下载规则。

## 一次配置后如何运行

1. 准备已获授权的榜单 JSON 服务与受 So Novel 固定规则支持的书源。下面全是占位值，不能直接用于番茄。

   ```dotenv
   NOVEL_COLLECTOR_TOKEN=replace-with-random-collector-token-at-least-24-chars
   COLLECTOR_ALLOWED_HOSTS=authorized-books.example
   COLLECTOR_DISCOVERY_URL=https://authorized-ranking.example/books
   COLLECTOR_DISCOVERY_TOKEN=replace-with-separate-ranking-token-at-least-24-chars
   COLLECTOR_DISCOVERY_ALLOWED_HOSTS=authorized-ranking.example
   NOVEL_DOWNLOAD_INTERVAL_SECONDS=10
   ```

   两个令牌彼此独立：前者用于平台访问采集器，后者由采集器传给榜单服务。白名单为精确域名；书籍、章节与封面主机逐项配置。当前仅支持公开 IP 的 HTTP(S) 80/443 目标；推荐 HTTPS。榜单地址不能含账号、查询参数或片段，不跟随重定向，保留最终路径的尾斜线。

2. 在服务器项目目录加载 `.env` 并部署：

   ```sh
   docker compose -f docker-compose.yml -f docker-compose.downloads.yml up -d --build
   docker compose -f docker-compose.yml -f docker-compose.downloads.yml ps
   ```

   扩展 Compose 自动配置平台的 `NOVEL_COLLECTOR_URL=http://novel-collector:8787`。采集器不暴露宿主机端口，临时下载仅在 tmpfs。正式 TXT 与队列在 Drive；不要输出含真实凭据的 `docker compose config`。

3. 平台连接 Drive 后打开 `/settings#downloads`，点击 **检查采集服务**。下载服务就绪与榜单配置有效是两项状态。`discovery.state=configured` 只证明本机配置完整，`upstream_verified` 固定为 false；健康检查不访问榜单或外部 DNS。旧镜像显示 `unsupported`，应更新采集器。

4. 在 **发现来源任务** 点 **新增来源**，填写名称、榜单类别、授权范围、发现间隔与每次上限。初次建议每次 1 本、间隔 3600 秒，先取消 **定期检查同一链接的更新章节**，自动重试保留 0。保存当前来源并启用，确认下载开关开启、定时任务未暂停。多个来源可逐个编辑，保存不会覆盖其他来源；并行编辑冲突会提示刷新。复制生成停用配置，归档保留原文/任务与编号，不能重用已归档编号。

5. 点击 **立即发现一次**（只运行已到期来源）。成功入队后由后台逐本下载、验证 UTF-8/纯文本及大小、保存 Drive 并读回验摘要；下载与保存阶段不调用模型。检查一份 TXT 的章节和末尾，再逐步增加限额。该步骤成功后才算该上游完成一次真实验收。

6. 合格 TXT 与所有用户及管理员上传共用公共原文池。读者进入人工 AI 模式时，服务器按同一规则为该账号后台准备一份对战，领取后补一份；下载本身不会自动付费生成。任务、费用与恢复见[准备任务说明](HUMAN_AI_PREPARATION.md)。身份和来源审计只在管理员接口显示。留出、明确私有/AI 来源与坏文件不会进入真人池，详见 [共享和个人 API 权限](USER-UPLOADS.md)。

后台每轮检查到期来源，无需页面常开。每来源间隔为 300–86400 秒、每轮 1–50 本，总待处理任务最多 100 本；下载串行，单本 600 秒、16 MiB 上限。下载检查间隔、每来源发现间隔、两本请求间隔分别控制领取队列、刷新书单、请求限速。这里只是有界队列，不承诺几万本一次收完或万本吞吐；上游书单需要自行分批/换类别。

## 榜单服务协议

采集器发送 `POST COLLECTOR_DISCOVERY_URL`，请求头 `Authorization: Bearer <COLLECTOR_DISCOVERY_TOKEN>`，正文：

```json
{"category":"服务提供者定义的类别","limit":1}
```

响应必须为 `application/json`，不超过 512 KiB，条目数不超过请求 `limit`：

```json
{"items":[{"item_id":"stable-book-001","title":"合成示例书","url":"https://authorized-books.example/book/001"}]}
```

只接受这三个条目字段；`item_id` 为 1–120 字符无空白字符串，`title` 为 1–160 字符，URL 还要通过书源白名单及公网地址检查。HTML 排行榜、搜索结果、带额外字段的其他协议都需要外部适配器转换，不能直接填写到 URL 中。平台和采集器之间也使用这个 JSON 结构，接口为 `POST /discover`，使用采集器令牌而非榜单令牌。

## 故障与恢复

| 状态 / 错误类别 | 处理 |
| --- | --- |
| `discovery_unconfigured` / `discovery_config` | 补齐采集器三项 DISCOVERY 配置，核对 URL 和白名单后重建；平台来源配置不能替代它们 |
| `discovery_auth` | 榜单上游 401/403；核对独立榜单令牌和权限，不要更换普通用户 API 密钥 |
| `discovery_redirect` | 301/302/303/307/308；配置最终地址，凭据不会发到跳转目标 |
| `discovery_protocol` | 404、错误 MIME/JSON、超限或条目不兼容；按上面协议修正适配器 |
| `discovery_rate_limited` / `discovery_unavailable` | 上游 429、5xx 或网络故障；增加发现间隔，检查服务状态后等待到期再试 |
| `paused` / `disabled` / `busy` | 恢复定时任务、开启下载或等待当前发现请求；禁止并发重复发现 |
| `storage_unavailable` | 先恢复 Drive 并核对云端权威状态；不建立本地业务库兜底 |

自动追更仅重新排队 **已保存** 的同 URL 任务。榜单定时器不会重排失败/取消/中断/不确定任务。可以在外部来源显式设置 `auto_retry_limit` 为 1–3：仅该配置下新排队的任务，在 collector 阶段遇到 `collector_unavailable/collector_busy/collector_timeout` 时，按 60、120、240 秒退避重试。默认 0；最多初次加 3 次，不自动反复重置次数。错误响应、校验错误、写入/提交失败不在此范围；更改来源配置清除旧配置的待自动重试。来源归档取消尚未领取的任务和所有待自动重试，正在运行的一本允许完成。暂停/排空期间不领取新任务。

页面分别显示最近发现成功和最近入库成功，任务卡显示最近成功与预计重试时刻。到期时间表示最早可重试时间，队列与全局限速仍可能延后。用 **取消排队/自动重试** 停止尚未领取的重试；其他问题从 **处理建议**、**任务日志**、**恢复任务** 处理。检查点记录已到达的阶段；恢复会重新采集整本，不是章节级续传。相同内容使用现有 Drive 摘要去重；更新正文保存为新原文件。Drive 写入结果不确定时先核对原文库，一键恢复不会越过这一步。API、归档和编辑版本字段见 [集成契约](DOWNLOAD-INGESTION-CONTRACT.md)。

暂停定时任务和 supervisor 的暂停/排空也停止新发现。已经发出的榜单请求可完成，但暂停后不会继续入队；正在下载的一本仍等待完成或超时。发现占用运行时活动计数，安全重启会等待它结束。

## 崩溃抢救沿用现有入口

网页仍可用：先暂停下载和定时发现，记录错误编号，到 `/settings` 重连 Drive，核对已保存文件，再显式恢复任务。网页登录故障使用既有管理员维护入口；不要清空凭据卷或覆盖业务备份。

网页不可用但 SSH 正常：沿用 [README 分层抢救](../README.md#故障抢救按还能访问的入口处理) 和 [supervisor 救援部署](RUNTIME_RESCUE.md)。现有 `tools/rescue.py` 支持 `status/pause/restart/resume`；救援须预先配置 `RESCUE_PORT` 与令牌文件，未启用时不能靠网页开启。Docker 采集器状态先检查：

```sh
docker compose -f docker-compose.yml -f docker-compose.downloads.yml ps
docker compose -f docker-compose.yml -f docker-compose.downloads.yml logs --tail=50 novel-collector
```

日志仅在受控终端核对。业务进程、supervisor 或整台主机失联时用 SSH/云平台控制台排查；不创建另一套救援服务，不在公网暴露采集器或救援端口。强制重启可能留下未确认结果，恢复仍需先对账。

## 本次验证边界

`tests/test_shared_download_pool.py` 运行真实本地 HTTP：合成榜单服务器 → 受控代理 → collector `/discover` → 平台发现接口 → 下载队列 → collector `/download` → 模拟 Drive → 平台 `/api/human-ai`。Java 成品、Drive 和模型均为模拟；验证来源审计、公共抽取、重复请求幂等和错误脱敏，覆盖上游 401/403/404/429/503 与五类重定向。`test_discovery_operations.py` 覆盖暂停、排空、并发发现、云盘重连互斥及失败任务不自动重试。

未构建/部署本轮 Docker 镜像到真实服务器，未调用付费模型，未下载真实小说，本批运维回归未验收番茄正文与万本容量；后续原生榜单元数据验证另见 FANQIE-PUBLIC-RANK.md。公共首页可访问与配置健康通过均不能代替这些验收。
