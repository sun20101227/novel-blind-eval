# Drive 新建文件的不确定结果与幂等恢复

2026-10-11；分支 `codex/drive-create-idempotency`，开发基线
`028b6bbf85c35149f13a8fcdfab9731341e8ff47`。仅修改 Drive 新建及相关验证，不修改版本或发布。

## 问题与协议依据

原 `Client.create` 在 POST 超时后按随机 `upload_id` 查询。空列表可能只是索引延迟，
第一次 POST 仍会晚完成；再次不指定文件 ID 的 POST 会创建第二个文件。
总控原样探针 `audit_2612_probes.py` 在基线上复现：预期 1 个远端身份，实际 2 个。
未修改总控工作树；输入 SHA256 为
`588120e95dd6e1b47de0251ac7a10775e4bb102035c15a70ad6f1fed8745d84e`。

采用 Google 文档明确提供的协议：
[预生成文件 ID](https://developers.google.com/workspace/drive/api/guides/create-file#use_a_pre-generated_id_to_upload_files)。
先用 `files.generateIds` 分配 ID，再把它放入 `files.create` 的 `id` 字段。
重复同一 ID 的成功创建会得到 409，不会创建另一份文件。`upload_id` 仅作元数据，
不能充当服务端唯一性约束。409 本身也不作内容已确认的证明。

## 实现与持久状态

- 正文发送前，将预留 ID 和操作签名写入**现有云盘工作目录的私有 properties**。
  写入使用目录 ETag 的 `If-Match`；未收到可核验确认时不发送正文。
- 主数据库编号单独永久保留。`open()` 发现预留编号时直接按 ID 核对；列表为空或
  404 都不能返回“空库待初始化”。仍不可见就保持 unknown，禁止建立另一个主库。
- 普通文件保留最近操作的预留 ID、签名及确认编号。签名覆盖名称、类型、正文 SHA256
  和来源属性；排除重传时变化的 `uploaded_at`。这些状态全部在 Drive，无服务器业务副本。
- 同一未确认操作重试或新进程读取相同目录时复用原 ID。不同操作不能替换未确认槽位，
  必须先重试原上传完成核对。成功标记持久化后，才允许下一操作使用该槽位；正常删除
  已确认旧文件不会永久阻断无关的新上传。
- POST 重试最多 3 次且每次 ID 相同。每次不确定响应（包含最后一次）、409、无法解析
  的成功响应都会按 ID 核对所属目录、删除状态、操作签名和实际 MD5。
  内容或身份冲突立即停止；核对断网或仍不可见则保留 unknown，不假报成功。
- **既有主数据库 PUT 的 `If-Match`、ETag 串行锁和冲突处理未改**。原主库写入核对
  与 Store 的 confirmed/pending-write、暂停读写、自动恢复规则继续使用。

目录私有属性只增加四项：`nbe_database_id`、`nbe_create_id`、`nbe_create_sig`、
`nbe_create_done`。文件增加创建签名和内容指纹。未引入数据库 schema、本地 journal、
外部运行依赖或后台清理策略。

## 验证范围

`tests/test_drive_create_idempotency.py` 使用具有 ID 唯一性、目录 CAS、待处理请求和
持续不可见状态的合成 Google；列表始终可以为空，不用“空列表=未接收”简化假设。
覆盖首请求晚完成、同 ID 的 409、持续不可见、最后一次应答丢失、最后应答在重启后
恢复、目录预留应答丢失、目录并发冲突、内容/来源/目录错误、不相关请求禁止覆盖、
完成后删除、明确权限拒绝，以及真实新 Python 进程无客户端内存恢复。

另在真实 `Store.attach` / `db.init` / 账户迁移链路验证第一次主库上传未确认：
原上传晚完成前重连仍拒绝，完成后复用同一主文件，并检查无本地业务文件。

执行环境为 Python 3.12.14，`STORAGE_BACKEND=local`、`PYTHONPATH=tests`；每项云端测试
自行建立隔离夹具。真实 Google/模型、生产数据、整仓发布门禁及线上恢复未执行。

### 固定候选结果

功能候选：`069d8465eefbf22349b8dfc35df7bb4655b2d079`。
下列记录的后续提交只增加文档及协调行，不改变候选的功能/测试文件。

```text
python -B -m unittest test_drive_create_idempotency test_drive_write_reconcile test_cloud test_storage_recovery test_network_concurrency test_server_workflows -q
```

101/101，92.452 秒，零跳过。其中新建专项 17 项；已有主库 If-Match/不覆盖其他实例、
Drive 未确认暂停、自动恢复、原文上传及并发回归一并通过。语法及 `git diff --check` 通过。

独立验收提交：`8032260b307e5473e1d5c7c20b70331049b4e472`，原样取其
`tests/test_release_audit_regressions.py` 到临时目录，在上述精确候选运行：

```text
python -B <临时目录>/test_release_audit_regressions.py DelayedDriveCreate -v
```

1/1（database、raw 两个子场景），0.017 秒。覆盖连续不可见、两次新 Client、
晚完成恢复无新增 POST、远端始终只有一个文件身份。测试文件 SHA256：
`7d3caf725db577ff8171134b734fe496d7934ddbcd22cee2a70507bd1165bc24`。
未修改独立测试、断言或加跳过；其他负责人的模型/权限/配置范围未越界执行或修补。

## 边界与交接

- 本次保证的是 `Client.create` 的二进制文件（含主库、原文和恢复文件）在**已识别的
  工作目录**中的请求重试与未确认状态恢复。`open()` 里首次创建工作目录自身的
  metadata-only POST 是旧有独立路径，本次未宣称已解决其跨进程不确定创建；首次
  安装的目录创建丢包仍需单独设计持久锚点，不能靠一次目录列表为空证明不存在。
- 同一未确认普通上传必须以原名称、正文和来源属性重试。若原内容已无法重新提供，
  保守保留未确认状态，不提供自动放弃/换 ID 按钮。主库预留后永远不可见时也不擅自
  初始化空库；需要管理员核对原云盘身份/权限或恢复流程。
- 已向调用方确认完成的任意历史请求不由这个单槽位实现无限期去重；正常原文的内容
  去重仍由既有上传层负责。没有承诺在旧版本并发写入或人工修改私有恢复属性时保证幂等。
- 新增目录读写会增加创建请求数；正常主库更新仍走原 PUT。真实 Google 延迟与配额
  未在生产测量。总控集成时应结合本次独立固定验收，不用旧发布流水线的绿灯替代。
