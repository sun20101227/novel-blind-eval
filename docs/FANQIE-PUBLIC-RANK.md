# 番茄公开榜单适配：已实现发现，尚未实现正文下载

`fanqie-public-rank-v1` 读取番茄官网公开阅读榜/新书榜的第一页，返回最多 10 个稳定书籍编号和原站链接。默认关闭；它不下载章节、不建立下载任务、不调用模型。原有 `collector-discover-v1` 的授权来源发现、下载、Drive 入库链路继续保留。

## 实源证据（2026-10-07）

本次使用普通 GET，无登录、Cookie、设备注册、签名伪造或访问限制绕过。没有下载小说正文。

| 入口 | 实际响应与限制 |
| --- | --- |
| `https://fanqienovel.com/` | 200，HTML 164126 字节；榜单容器为空，不能把首页推荐书目当热榜 |
| `https://fanqienovel.com/rank` | 200，HTML 83546 字节；`window.__INITIAL_STATE__.rank.book_list` 有 10 项，类别 1139；部分书名为私用区字形 |
| `https://fanqienovel.com/api/config/list?config_key=serial_rank_category_list_common` | 200，JSON 2082 字节，`code=0`；`data.list` 提供 `group/name/id`。1139 是女频古风世情；此配置接口没有正文 |
| [实际榜单请求](https://fanqienovel.com/api/rank/category/list?app_id=2503&rank_list_type=3&offset=0&limit=10&category_id=1139&rank_version=&gender=0&rankMold=2) | 200，`application/json; charset=utf-8`，19274 字节，`code=0`，10 项；`data.book_list` 的 `bookId/bookName/currentPos/curent_category_id` 可解析，`total_num=100` 不代表适配器会翻页抓取 100 项 |

榜单 JSON 原始 SHA-256：`06531557cf27b20385df179965714ef4c42aced089f8a301915434b3bf374c6e`。回归夹具 [fanqie-rank-20261007.json](../tests/fixtures/fanqie-rank-20261007.json) 保留响应结构、10 条公开编号、书名、位置和类别；去掉简介、作者、章节信息、带签名的封面地址及请求日志编号。不是人工编造的书单，也不是完整响应归档。

参数来源为官方页面加载的公开脚本 [muye_5f7ec5dd.js](https://lf-fe.fqnovelstatic.com/obj/novel-fanqie-fe/toutiao/muye/js/muye_5f7ec5dd.js)，SHA-256 `a3cd6e055b1f495194b9c9555d8d67bf2ab5b0fa01c9093f7a04823f9b2155bc`。适配器不执行该脚本：固定 HTTPS 主机和接口路径、`app_id=2503`、`rank_list_type=3`、`offset=0`、`limit=10`，只接受数字类别参数。

字体混淆不做解码，出现私用区/控制字符的书名显示为“番茄作品 编号（书名请在原站查看）”。不推断原书名，不以混淆文本作为标题训练数据。403、429、跳转、验证码/非 JSON、错误业务码、缺字段或错类别都停止此次发现，保留原有错误诊断和调度间隔。

## 配置与运行

采集器环境增加或合并这些设置，已有域名不要删掉：

```dotenv
COLLECTOR_FANQIE_RANK_ENABLED=1
COLLECTOR_ALLOWED_HOSTS=fanqienovel.com
COLLECTOR_DISCOVERY_ALLOWED_HOSTS=fanqienovel.com
```

沿用已有 `NOVEL_COLLECTOR_TOKEN` 和 Compose。番茄原生发现不需要 `COLLECTOR_DISCOVERY_URL/TOKEN`，这些仍供外部 JSON 适配器使用。榜单请求不发送这两类令牌。重建采集器：

```sh
docker compose -f docker-compose.yml -f docker-compose.downloads.yml up -d --build
```

在 `/settings#downloads` 选择 **番茄公开榜单（仅发现）**，来源编号 `fanqie-female-read`，类别 `0_2_1139`，上限 1，间隔 3600 秒，授权范围填写本次公开元数据用途，启用并保存；点击 **立即发现一次**。返回“发现 1 本，未排队、未入库”与书籍原站链接。手动运行只处理到期来源；若已有多个来源，请检查返回的 `source_id`。启用的来源之后按间隔仅刷新元数据；刷新页面不会永久保存上次返回书单，最近运行时间仍持久保存。

类别格式：`gender_rankMold_categoryId`。`gender` 为女频 0/男频 1，`rankMold` 为新书榜 1/阅读榜 2，类别编号从上面的官方分类接口核对；本次真实探测只验收了 `0_2_1139`，其他类别仅通过参数构造测试。每次最多 10 本，不翻页、无限滚动或绕开站点限制。

管理员 API：`PUT /api/admin/system/downloads/discovery`：

```json
{"sources":[{"id":"fanqie-female-read","name":"番茄女频阅读榜","adapter":"fanqie-public-rank-v1","enabled":true,"rights_scope":"仅核对公开榜单元数据，不下载正文","category":"0_2_1139","interval_seconds":3600,"max_batch":1,"update_existing":false}]}
```

该 PUT 替换来源配置集合；已有其他来源时应一并保留。之后 `POST /api/admin/system/downloads/discovery/run`。成功响应 `state=discovery_only`、`download_ready=false`、`queued=0`，`items` 含编号/展示标题/原站链接。仍需管理员会话或管理员 API 密钥，个人 API 密钥无权访问。

采集器内部新增 `POST /discover/fanqie`，正文 `{"category":"0_2_1139","limit":1}`，使用已有采集器 Bearer 令牌。`GET /health` 增加 `fanqie_ranking.configured`；`download_ready` 和 `upstream_verified` 固定 false，健康检查不请求官网。平台不根据书单结果自动下载；采集器 `/download` 对番茄链接直接说明后端未配置，不启动 Java。

## 正文自动下载的硬阻断

1. 固定 So Novel `76150dbd2827b4de97cde83cffb3ee367bc9be3a` 的 18 条规则没有番茄。当前 Docker 镜像的 `/download` 仅调用该引擎，榜单编号不会自动变成 TXT。
2. 用户恢复包 `FanqieNovelDownloader-recovered.zip` 的 `fanqie_fetch.py` 是另一套移动端协议：设备注册、目录、`registerkey`、批量/单章正文及解密。包内 README 125–142 行明确写着没有真实服务请求验证，四个签名头为空，设备注册请求体和默认画像是推断值。此次未执行这些流程；不能据离线往返测试认定线上可用。
3. 本仓库尚无已验收的授权番茄正文后端地址、认证方式和完整 TXT 成功样例，也没有将该后端接入 collector 的实现。**不存在填一个“番茄下载 token”便能开启的现成设置。**

后续若提供经过授权、验证的正文服务，需要确定：最终服务 URL、鉴权机制（密钥通过服务器凭据配置，不贴聊天）、书籍编号到完整 UTF-8 TXT 的协议、允许访问域名、限速/失败/完成信号及公共评测使用范围，再实现相应后端路由和健康能力登记。当前 `NOVEL_COLLECTOR_URL/TOKEN` 是平台到兼容 collector 的地址/令牌；`COLLECTOR_DISCOVERY_URL/TOKEN` 只是外部榜单，不能充当正文后端。总控可以先发布本补丁，无需为“仅发现”索取用户账户或设备凭据。

可立即执行的替代路径：继续用固定规则已支持且已获授权的书源完成下载→Drive→盲测；番茄作品则在已有合法导出环境取得完整 TXT 后，通过 `/uploads` 或 [fanqie_bridge.py](../tools/fanqie_bridge.py) 的现有导入桥上传。桥只接收已完成的 TXT，不宣称实现番茄下载；网站业务正文仍写 Drive。具体桥参数及完成标记见 [下载与导入说明](DOWNLOADS.md)。

## 验证边界

真实官网探测确认公开元数据当前可访问；回归测试离线重放真实结构，另用模拟 Drive/采集器验证“仅发现绝不入队”和原外部来源路径仍可用。未验收真实番茄正文、生产服务器或 Docker 新镜像。自动测试没有网络书源请求和付费调用。发布说明应写“新增番茄公开榜单发现”，不能写“完成番茄全自动下载”。
