# 平台内批量下载（So Novel / 番茄适配器）

入口：**系统设置 → 批量下载**（`/settings#downloads`），仅管理员、仅 Drive 模式。

这一版支持“多本链接 → 排队下载 → 校验 TXT → 保存云盘 → 预览 → 设置参数导入盲评”。
不是只监听本地文件夹：下载任务在平台创建、查看、取消排队和重试。
下载本身不调用大模型，不自动发布原文，也不自动开启提示词学习迭代。
导入前需确认作品为适合真人对照的内容；AI 作品请使用原有自动导入页明确标记来源。

## 首次部署

平台依然只用 Python 标准库。Java 21、So Novel 与可选的番茄实验适配器运行于独立采集容器；不把它们装进平台。番茄适配器使用容器系统包 `python3-cryptography`，不自行实现 AES。

1. 在 `.env` 中增加以下配置。两端必须使用同一个至少 24 位随机 ASCII 令牌；不要提交真实值。

   ```dotenv
   NOVEL_COLLECTOR_TOKEN=replace-with-at-least-24-random-ascii-characters
   COLLECTOR_ALLOWED_HOSTS=your-authorized-source.example
   COLLECTOR_ENABLE_FANQIE=0
   ```

   `COLLECTOR_ALLOWED_HOSTS` 填你已确认有权访问、且 So Novel `main.json` 支持的**精确域名**，逗号分隔。
   示例域名只是占位符，不是可用书源。不支持通配符；重定向、章节域名和封面 CDN 若不同，需逐一审核添加。
   书源支持列表以固定版本 `/opt/sonovel/rules/main.json` 为准。

   如需在同一下载页面提交番茄详情页（`https://fanqienovel.com/page/<数字>`），再设置
   `COLLECTOR_ENABLE_FANQIE=1`，并将以下三个域名全部加入精确白名单：

   ```dotenv
   COLLECTOR_ALLOWED_HOSTS=fanqienovel.com,api5-normal-sinfonlinec.fqnovel.com,log.snssdk.com
   ```

   提交 `www.fanqienovel.com` 链接时再加该域名；保留你原有的 So Novel 书源域名。
   适配器使用设备注册、书籍详情、目录、内容密钥与章节接口，不调用特权注入、登录绕过、排行榜搜索或付费解锁接口。
   **该适配器来自重建的 Python 客户端，注册协议未通过真实验收。** 2026-10-06 的有限请求在设备注册阶段失败，未取得小说；默认关闭。需要可用的番茄成品 TXT 时，继续使用已有的 [目录桥接](FANQIE-BRIDGE.md)。详见 [源码核验记录](FANQIE-ADAPTER.md)。

2. 在仓库根目录启动：

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.downloads.yml up -d --build
   ```

   首次构建需访问 GitHub、Maven Central 和系统软件源。现有默认 Compose 不受影响；不启用扩展文件时不会部署下载器。
   镜像从固定上游提交 `76150dbd2827b4de97cde83cffb3ee367bc9be3a` 构建，**不自动更新**。
   上游 v1.11.0 Release 与同版本号的 main 源码接口不完全一致，不能随意换成 Release JAR。
   修改采集器代码后必须重建 `novel-collector` 容器；只更新网站发布包不会更新采集器。

3. 在平台连接 Drive 后，进入“批量下载”，点击“检查采集服务”。页面显示连通状态与允许域名。
4. 每行粘贴一条书籍详情页链接，或 `书名 | https://域名/书籍详情页`。勾选下载与使用授权后提交。
5. 等到“已存云盘”，先预览。点击“设置导入参数”进入小说库（`/library`），填写抽取章节数及题材，再确认调用模型导入。
   跳转和预览不会调用模型；后续导入进度在“生成任务”（`/jobs`）中查看。

非 Docker 的平台也可连接远端采集器：平台进程设置 `NOVEL_COLLECTOR_URL=https://collector.example` 和令牌。
采集端用标准 Docker 配置，入口通过私网或带 TLS 的反向代理暴露；**禁止在公网直接暴露 HTTP 8787**。
平台不跟随采集 API 的重定向，也不使用系统代理，避免将专用令牌转发给其他地址。

## 存储与安全边界

- 平台：任务表进入原有内存 SQLite / Drive 主库；TXT 经内存直接写入 Drive，沿用 SHA-256 去重及读回校验。
- 采集器：只读根文件系统，无平台磁盘挂载、云盘授权和模型密钥；So Novel 每次任务的章节、配置和日志均在独立 tmpfs 目录，成功/失败/超时后清理。番茄适配器的设备信息、内容密钥和 TXT 仅在进程内存中，不建立设备或章节缓存文件。
- `/work` 限制 256 MiB，JVM 堆 384 MiB，容器总内存 1 GiB，禁用容器 swap 和 core dump；tmpfs 需允许执行上游 Javet 原生库。宿主机仍应禁用交换分区与休眠快照。
- 采集器启动默认检查 tmpfs，避免误把正文写盘。`COLLECTOR_ALLOW_DISK=1` **只用于合成测试开发**，会取消这一保证，生产不可使用。
- 服务使用 Bearer 令牌；服务端只接收书籍 URL，不接收 shell 命令、任意配置路径或 Java 参数。
- 入口 URL 精确域名白名单，拒绝私网/回环/链路本地地址。So Novel HTTP 客户端经 loopback 代理，每次请求/CONNECT 都重新验证目标并固定 DNS 解析所得的公共 IP 后连接，避免二次解析指向内网。
- 番茄适配器只接受 HTTPS `/page/数字`，不接收账号信息、查询参数、片段或自定义端口；官方 API 主机同时受代码白名单和部署白名单约束。直连已检查的公共 IP，TLS 校验原主机名；不使用系统代理，不跟随重定向。DNS、TLS、响应头和正文共享单次 30 秒期限，单本累计 600 秒，迟到的 DNS 结果不能发起请求。
- 运行时规则副本统一标记 `needProxy=true`，关闭跨站自动搜索替代封面；规则内并发/间隔覆盖为保守值，避免单站规则覆盖全局限速。原始上游源码与规则仍保留在镜像中。
- 这些检查不是恶意 Java/书源脚本的完整沙箱。上游代码和规则属于**管理员信任的部署代码**，不要加载未经审核的规则；高风险部署应额外用宿主机网络策略阻断采集容器对内网、云元数据及其他服务的出站访问。
- 页面/API 不向普通读者开放。只下载你有权保存的作品；网站可访问不等于获得转载、训练或公开评测授权。

## 队列行为与限制

- 每批最多 20 本，最多 100 个待处理任务；服务逐本下载，单本最长 600 秒；平台请求超时 660 秒。
- 相同规范化 URL 返回已有任务，不重复下载；失败、中断、取消的任务需点击“重新下载”。已存云盘任务不自动追更。
- 页面展示最近 100 条记录和所有状态的数量，5 秒刷新一次；后台进程不依赖页面是否打开。
- 已运行任务不支持强制取消；只能取消尚未开始的任务。运行中任务会完成或超时。
- 重启/恢复时将运行中任务标为“已中断”，不盲目重放；原有排队任务继续。Drive 不可用时暂停，重新连接后恢复检查。
- 云盘响应不确定时沿用现有锁库机制，不提前报告成功；重连可能发现实际已保存。重试前可先检查小说库，内容去重可避免重复原文文件。
- 16 MiB 单本上限；内存目录用满、章节报错、没有生成唯一成品 TXT、空文本、错误编码、验证码 HTML 都不会报告正常入库。
- 番茄每次最多请求 20 章、每本最多 5000 章；请求至少间隔 0.5 秒，响应及解压后最多 8 MiB、单章最多 1 MiB。目录顺序决定输出顺序；重复/未知编号、空正文和解密失败使整本失败。批次缺章可单章补请求一次，仍缺则失败，不保存残缺 TXT。
- 限流、拒绝访问、重定向和网络失败后立即停止，不自动切换主机、重复注册或刷新密钥。任务失败后需管理员明确重试。
- So Novel 完整性判断依赖上游错误日志和输出检查；番茄适配器检查目录与响应编号一致性。这些检查不能证明每一章与源站完全一致；保存后仍需预览抽查。
- 有效章节计数沿用平台规则：章标题格式且正文至少 800 字。短篇/非标准章标题可能显示 0；“续写情境”导入通常要求至少 5 章。下载入库不等于符合盲评导入条件。
- 这一版按链接下载，不提供自动搜书、排行榜抓取、付费解锁、验证码绕过或跨站自动找替代源。番茄适配器依赖官方接口当前仍接受的客户端参数，未在 CI 或生产环境进行真实请求验收；接口策略变化时任务会失败并保留为可重试状态。

## API

所有平台接口均沿用管理员登录/管理口令、CSRF 与同源写入校验。

| 接口 | 用途 |
|---|---|
| `GET /api/admin/system/downloads` | 配置状态、计数与最近任务（不返回令牌） |
| `POST /api/admin/system/downloads/check` | 连接检查和域名白名单 |
| `POST /api/admin/system/downloads` | `{ "books": [{ "url": "https://...", "title": "可选" }], "rights_confirmed": true }` |
| `POST /api/admin/system/downloads/{id}/retry` | 失败/中断/已取消任务重新排队 |
| `POST /api/admin/system/downloads/{id}/cancel` | 取消未开始任务 |

采集器协议：认证的 `GET /health` 返回 protocol=1、`engines` 和番茄适配器状态。`fanqie_enabled` 表示显式启用，`fanqie_ready` 只检查依赖和白名单，`fanqie_verified` 当前固定为 `false`，连通检查不会下载小说，不能据此判定真实源站可用。`POST /download` 接收 `{ "url": "..." }`，成功返回有界 UTF-8 `text/plain`。同一个接口按精确域名选择 So Novel 或番茄适配器。
协议可用于替换采集后端，但平台不会把下载内容交给模型，除非管理员另行导入。

## 上游和许可证

[freeok/so-novel](https://github.com/freeok/so-novel) 使用 AGPL-3.0。平台没有复制其实现；容器通过独立进程调用。
镜像保留 `/opt/sonovel-source` 中的固定版本完整源码和 LICENSE。发布采集镜像或提供网络服务时，应保留许可与归属、向使用者提供对应源码获取方式；修改上游时应提供相应修改的源码。独立服务不意味着可以忽略 AGPL 义务。

## 验证

```bash
python -B -m unittest discover -s tests -p 'test_downloads.py' -v
python -B -m unittest discover -s tests -p 'test_collector.py' -v
python -B -m unittest discover -s tests -p 'test_collector_net.py' -v
python -B -m unittest discover -s tests -p 'test_fanqie.py' -v
node --check static/settings.js
```

单元测试使用合成小说、模拟 Drive、模拟 Java 进程和本地 HTTP 服务。番茄解密测试需要 `cryptography`；未安装时会明确跳过，不能算解密通过。GitHub Actions 另外构建镜像，在 `--network none` 容器内用真实 Java 下载器读取本地合成章节，检查 TXT 内容和临时目录清理；并用镜像内密码库跑合成加密章节与网络边界测试，不访问真实书站或调用真实模型。
上线前还需构建采集镜像，并用一部已获授权的作品验证实际书源与网络环境。
