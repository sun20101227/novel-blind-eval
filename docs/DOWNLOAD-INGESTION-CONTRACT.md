# 下载与公共入库：集成契约

基线：`b1c489c`。功能分支：`codex/download-ingestion-loop`。本轮只修改下载、来源管理和 TXT 桥接，不修改写作与擂台业务；由总控合并与发布。

## 来源任务接口

统一前缀 `/api/admin/system/downloads`，沿用管理员鉴权、CSRF、来源检查及限流。个人密钥、自动上传令牌不能调用。以下写操作不触发模型。

| 方法 / 后缀 | 请求 | 结果 |
| --- | --- | --- |
| GET `/discovery` | 无 | `state,sources`；包括归档来源，活动最多 20 个，最近归档最多 100 个 |
| POST `/discovery/sources` | 来源配置（含客户端生成的 `id`） | 创建来源；同编号同配置重复请求复用，不同配置返回 409 |
| PUT `/discovery/sources/{id}` | 完整可编辑配置与 `revision` | 仅修改该来源；版本冲突返回 409，不覆盖其他来源 |
| POST `/discovery/sources/{id}/copy` | `id,name,revision` | 复制为新来源，默认停用；同目标编号可安全重试 |
| POST `/discovery/sources/{id}/archive` | `revision` | 停止发现，取消尚未领取的下载与自动重试；保留来源、文件和任务审计；重复归档幂等 |
| POST `/discovery/run` | 无 | 沿用每次一个到期来源；暂停/排空/未到期时不强行绕过 |

配置字段：`id,name,adapter,enabled,rights_scope,category,interval_seconds,max_batch,update_existing,auto_retry_limit`。`auto_retry_limit` 默认 0，允许 0–3，只有受支持外部来源采集阶段的明确暂时错误可用。番茄适配器保持仅发现。

来源响应增加：`revision,archived_at,rights_scope,last_success_at,last_import_at,last_discovered,last_queued,last_skipped,job_counts,last_error_summary,last_error_hint`。成功发现与成功入库分别展示，零条发现也算接口成功，不能据此称正文已验收。错误文案来自固定目录，不回显上游响应。

兼容旧 PUT `/discovery` 批量配置；遗漏来源改为归档保留审计。新界面必须使用单来源接口，不应构造仅含第一条来源的批量请求。

## 页面约定

设置页下载区域列出所有来源，提供新增、编辑、复制（停用）、归档。编辑表单保存时携带其加载的 revision；轮询不得更新未保存输入或该 revision。归档不可删除云盘文件，已在运行的一本允许完成，后续调度停止。

原有书籍队列按 URL 去重，复制来源不会重复创建同 URL 的任务。书籍列表增加最近成功与下次自动重试时间；失败详情及日志沿用现有入口。追更只针对已保存任务，修改内容会保存新的云端原文件，相同字节沿用既有摘要去重；不是章节级续传。

## TXT 桥接

`tools/fanqie_bridge.py --mode library` 使用 `NOVEL_USER_API_KEY` 和可选的 `NOVEL_ACCESS_TOKEN` 调用 POST `/api/user/texts`，只发送 `name,text`，账号归属由服务器记录；仅接收声明为 human 的原文。不会发送伪造的上传者或来源权限字段，不启动模型。

旧 `--mode learn`（默认，兼容已有命令）继续使用 `NOVEL_UPLOAD_TOKEN` 和自动文本学习接口，可启动付费处理。两种模式的令牌不能混用。library 模式重启靠云端内容去重复核，响应不确定时暂停该文件，核对后重启桥接；服务端仍执行每账号每小时 20 次上传限制。

## 能力边界与验收

番茄公开榜单可发现书目，但没有已经验证的授权正文后端。最低外部依赖是：可用的授权正文获取方式、明确认证与完整 TXT 响应协议、一本书的完整成功样例及更新语义。单纯新增 token、白名单或选择任意书籍不能补齐此依赖。

可用替代是受当前 So Novel 规则支持且已获授权的来源，或导出完成的 TXT。回归使用合成书单/正文与模拟 Drive；真实来源、服务器部署与万本吞吐另行验收。

## 本轮交付状态（2026-10-07）

- 已实现：单来源管理、版本冲突检查、归档保留、增量摘要去重、显式有界重试、来源与任务进度、library 桥接、操作文档。collector 另修复提前拒绝小正文请求偶发连接重置；先发送 401，再做最多 8 KiB / 100 ms 的清理，不会启动采集。
- 本地验证：Python 下载/发现/采集器/番茄元数据/公共池/个人上传/桥接 80 项及 84 个子测试通过；Node 全量 94/94；浏览器下载页 320/390/768/1440px、单来源编辑/复制/归档、取消/重试/预览/显式导入、错误转义及无横向溢出通过。截图由 `tests/downloads_ui.cjs` 生成到忽略目录 `outputs/download-ui/`。旧库迁移重复执行保持编号、任务和原文。
- 联调方式：真实本地 HTTP + 合成 TXT + 模拟 Drive；个人密钥上传后其他用户可读，审计身份仅管理员可见，个人密钥不能访问新增管理接口；零模型调用。没有用线上小说作为夹具。
- 已同步总控 `92c88d0`；功能在独立分支等待集成，未纳入 `server-v2.6.8`。本功能的 Linux 全量、镜像构建、生产部署和真实来源验收由总控安排，不因该版主线测试通过而声称本功能已在线验收。

可复查命令：

```sh
python -B -m pytest -q tests/test_download_ingestion.py tests/test_downloads.py tests/test_discovery_operations.py tests/test_shared_download_pool.py tests/test_fanqie_bridge.py tests/test_collector.py tests/test_fanqie_rank.py tests/test_user_uploads.py
node --test tests/*.test.cjs
node tests/downloads_ui.cjs
git diff --check
```

浏览器脚本需要可用的 Playwright 和 Chrome。主 Python 套件最初触发了 collector 提前拒绝时的 Win10053；修复后上述完整专项重跑通过，未把失败的第一次运行算作通过。
