# 下载与公共入库：集成契约

来源管理原始基线：`b1c489c`，原分支 `codex/download-ingestion-loop`。后续原文恢复分支 `codex/download-body-recovery` 基于冻结候选 `ab071e2`，已同步发布主线 `70a4e4a`。下载扩展不属于 2.6.9，由总控下一批合并与发布。

## 来源任务接口

统一前缀 `/api/admin/system/downloads`，沿用管理员鉴权、CSRF、来源检查及限流。个人密钥、自动上传令牌不能调用。以下写操作不触发模型。

| 方法 / 后缀 | 请求 | 结果 |
| --- | --- | --- |
| GET `/discovery` | 无 | `state,sources`；包括归档来源，活动最多 20 个，最近归档最多 100 个 |
| POST `/discovery/sources` | 来源配置（含客户端生成的 `id`） | 创建来源；同编号同配置重复请求复用，不同配置返回 409 |
| PUT `/discovery/sources/{id}` | 完整可编辑配置与 `revision` | 仅修改该来源；版本冲突返回 409，不覆盖其他来源 |
| POST `/discovery/sources/{id}/copy` | `id,name,revision` | 复制为新来源，默认停用；同目标编号可安全重试 |
| POST `/discovery/sources/{id}/archive` | `revision` | 停止发现及后续原文保存，取消排队/运行/中断任务；保留来源、文件和任务审计；重复归档幂等 |
| POST `/discovery/run` | 无 | 沿用每次一个到期来源；暂停/排空/未到期时不强行绕过 |

配置字段：`id,name,adapter,enabled,rights_scope,category,interval_seconds,max_batch,update_existing,auto_retry_limit`。`auto_retry_limit` 默认 0，允许 0–3，只有受支持外部来源采集阶段的明确暂时错误可用。番茄适配器保持仅发现。

来源响应增加：`revision,archived_at,rights_scope,last_success_at,last_import_at,last_discovered,last_queued,last_skipped,job_counts,last_error_summary,last_error_hint`。成功发现与成功入库分别展示，零条发现也算接口成功，不能据此称正文已验收。错误文案来自固定目录，不回显上游响应。

兼容旧 PUT `/discovery` 批量配置；遗漏来源改为归档保留审计。新界面必须使用单来源接口，不应构造仅含第一条来源的批量请求。

## 页面约定

设置页下载区域列出所有来源，提供新增、编辑、复制（停用）、归档。编辑表单保存时携带其加载的 revision；轮询不得更新未保存输入或该 revision。归档不删除云盘文件；采集器已发出的请求可能完成，但其返回正文不再续存，已发出的云盘写入仍保留审计。

原有书籍队列按 URL 去重，复制来源不会重复创建同 URL 的任务。书籍列表增加最近成功与下次自动重试时间；失败详情及日志沿用现有入口。追更只针对已保存任务，修改内容会保存新的云端原文件，相同字节沿用既有摘要去重；不是章节级续传。

## TXT 桥接

`tools/fanqie_bridge.py --mode library` 使用 `NOVEL_USER_API_KEY` 和可选的 `NOVEL_ACCESS_TOKEN` 调用 POST `/api/user/texts`，只发送 `name,text`，账号归属由服务器记录；仅接收声明为 human 的原文。不会发送伪造的上传者或来源权限字段，不启动模型。

旧 `--mode learn`（默认，兼容已有命令）继续使用 `NOVEL_UPLOAD_TOKEN` 和自动文本学习接口，可启动付费处理。两种模式的令牌不能混用。library 模式重启靠云端内容去重复核，响应不确定时暂停该文件，核对后重启桥接；服务端仍执行每账号每小时 20 次上传限制。

## 原文保存恢复（下一批）

新增 `download_jobs.body_attempt` 与 `download_originals` 审计表，按任务及随机尝试令牌记录摘要、大小、章节数、文件名、来源快照、Drive 工作区/主库身份、写入意图和核验次数。业务正文不进入该表，也不在主机落盘；旧编号、原文文件和历史尝试保留。

下载 worker 进程内最多保留一本文本、16 MiB。元数据提交失败也保留已采集正文。等待期间释放 Store 活动任务计数，由现有 `storage_recovery.Coordinator` 重连；不另建重连线程或修改其预算。确认同一云盘主库后，原下载 worker 续存，不重新调用 collector。普通请求、任务列表查询不触发续存。

原文操作与普通上传共用上传锁；Drive 元数据/正文读取在业务数据库锁外。真正创建文件前，必须确认写入意图已经提交，再检查暂停、取消、授权时间、来源版本及云盘身份。已保存的追更旧版本 `file_id` 不得代替本次新摘要。

写入回执丢失时，只按摘要及完整上传归属查找，并核验文件类型、目录、大小和读回摘要。查空不能说明写入未发生，不会自动再次创建。同进程明确尚未发送 create 的正文可以续存；重启后失去正文/发送状态，则仅核验远端，查不到时需要人工处理。任务成功回执丢失时，以重连后的已确认 `saved` 状态为准。

同一尝试在每个已确认 Store epoch 最多主动核验一次，首次加自动恢复总计最多三次；管理员每次显式核验增加一次机会。仍待核验的任务阻止领取下一本，避免积压正文；可以取消后续处理，保留文件与未知写入审计。取消不撤回已发送的网络请求，也不删除远端原文；当前版本不提供“清空未知写入意图并重新下载”的操作。

| 方法 / 后缀 | 请求 | 结果 |
| --- | --- | --- |
| POST `/{job_id}/reconcile` | 空请求体 | 管理员安排一次原文核验，不采集、不调用模型；暂停/撤销授权/身份变化返回 409 |
| GET `/` | 无 | 待核验任务增加 `original_recovery: {state, retained, checks}`；不返回正文、租约或 Drive 身份 |
| POST `/{job_id}/cancel` | 空请求体 | 取消排队、运行或待核验任务的后续处理，释放保留正文 |
| POST `/{job_id}/retry` 或 `/resume` | 空请求体 | 有原文检查点或保留正文时返回 409，不能绕过核验重新采集 |

管理员网页显示“核验原文”和当前进程是否暂存正文；待核验任务隐藏普通重新下载按钮。沿用管理员鉴权、CSRF、来源检查及限流，个人密钥和自动上传令牌没有这些权限。运行中的 source 修改/停用/归档及全局暂停都不能被续存绕过。

```sh
curl -X POST "https://你的站点/api/admin/system/downloads/任务编号/reconcile" \
  -H "X-API-Key: $NBE_ADMIN_API_KEY"
```

新增恢复专项和必要下载/来源/共享库/统一恢复回归使用合成正文及模拟 Drive。没有真实书源/生产 Drive/吞吐结论；本轮未重跑 2.6.9 全量或新增发布包。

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
