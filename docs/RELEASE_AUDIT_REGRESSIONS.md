# 2.6.12 / 2.6.13 独立回归与契约迁移审查

本分支 `codex/release-audit-regressions` 仅新增独立测试、证据和本文，不改功能、版本或既有测试。测试不使用 `expectedFailure` 或跳过标记：缺少修复的候选必须报红。提交者为独立验收对话，最终集成和发版仍由总控负责。

## 固定基线与证据

- 总控基线：`5d6ef0765bad718f5182f4b9d526ce445267de53`（2.6.12）。
- 本轮基线：`028b6bbf85c35149f13a8fcdfab9731341e8ff47`（2.6.13）；本工作树已合并此提交，应用代码与该提交一致。
- `git diff 5d6ef07 028b6bb -- novel_blind_eval static` 为空；差异仅为三份既有测试、README、协调板、发布说明和版本元数据。因此 2.6.13 发布流水线成功不说明下面五个功能问题已修复。
- 总控 Linux 日志：833 个测试方法，24 个失败记录，413.476 秒；运行 [38119582155](https://github.com/sun20101227/novel-blind-eval/actions/runs/38119582155)。本轮只读日志，没有重跑全量。
- 总控提供的 2.6.13 正式流水线 [38120088095](https://github.com/sun20101227/novel-blind-eval/actions/runs/38120088095) 成功；该结论来自总控，不是本分支独立执行结果。

只读输入均来自总控工作树 `release-integration-266`，未修改该目录：

| 输入 | SHA256 |
|---|---|
| audit_2612_probes.py | 588120e95dd6e1b47de0251ac7a10775e4bb102035c15a70ad6f1fed8745d84e |
| audit_2612_ui.cjs | c8744e9827c2552a01d79d6af56e3f9b938ee49cfc88dcabf51e29715c8a893d |
| audit-2612-linux-failed.log | 917ab17c3cc8061e8bc988eface334f1a0cb4ae4ef549ccf17c34a7dc08da42c |

## 24 个旧失败的迁移判断

| Linux 失败记录 | 判断 | 必须保留的保护 |
|---|---|---|
| 两个账户路由的延迟 body，各 10 次，合计 20 项 | 重复无效 API key 从旧会话专属策略的 403 改成 401 合理；有效管理员 API key 已有主管理员权限的产品政策不能回退 | 仍须提前拒绝、关闭连接、不解析正文、不调用账户写入或身份库，不占住 worker |
| 两个账户路由的大 body 缺失，合计 2 项 | 同上，401 合理 | 保留小于 1 秒返回、无正文读取、无业务副作用 |
| 长篇 `test_business_ack_alone_cannot_bypass_unknown_site_call`，1 项 | 经授权的一次显式确认可以同时更新业务和全站账本，无须强制用户确认两次 | HTTP 入口须校验主管理员/允许的管理员 API key；保留显式确认、其他任务 unknown 不变、在途请求不确认、预算不退回 |
| 自动生成 `test_uncertain_result_requires_explicit_retry`，1 项 | 显式确认后能继续是合理新契约 | 2.6.13 新增 `return` 导致后续 HTTP 确认/CSRF、Drive 重连、全站和窗口预算、3 步调用数断言不可达，不能据此称这些保护已验收 |

因此不是 24 个独立产品问题，而是 4 个测试方法产生 24 个失败记录。两份 HTTP 测试仅迁移状态码和文案，原防慢正文断言仍执行，本轮原样复跑通过。长篇内部函数迁移测试也通过，但它没有 HTTP 身份，不能替代入口权限测试。独立文件恢复原 `return` 后仍有效的保护，不删除既有测试，不把不确定调用免费化。

## 独立用例及 028b6bb 结果

Python：`tests/test_release_audit_regressions.py`，8 个方法；其中 2 个通过、6 个未通过。`unittest` 的失败总数包括子测试，见原始日志。

| 用例/范围 | 结果 | 判断 |
|---|---|---|
| RetryAuthority：次级管理员研究 retry 和 resume | 两个子测试均失败：200 | 直接确认接口是 403，但任务入口放行；独立比较账本且禁止启动 worker |
| RetryAuthority：直接确认的显式确认/CSRF/Origin/角色、任务隔离、额度与重连 | 通过 | 有效保护仍需保留 |
| GenerationAccounting：unknown 不自动重发、重连不退费、合法确认、3 次新请求/4 次总计费/3 checkpoint | 通过 | 独立恢复旧用例被 return 跳过的安全覆盖；确认本身不发送模型请求 |
| GenerationAccounting：真实 transport 的 prepare → 截断 draft → 续写 → revise | 失败 | 基线在截断 draft 后结束，未完成文章 |
| WireAndSetup：registered 与 legacy 真实响应解码 | 两项均因截断提前抛 LLMError | 不 mock chat/complete；通过 open_request 返回合法 JSON。修复后还要验证同一显式 scope 下的独立续写操作和重放不新发请求 |
| WireAndSetup：测试失败仍保留全部旧路由 | 失败 | generation 路由被失败的新模型替换 |
| DelayedDriveCreate：database/raw、查询持续不可见、新 Client、晚完成 | 两个子测试均失败 | 基线一次调用创建 3 个不同远端记录；空列表不是未接收写入的证据 |
| Node：目录选择后第二次提交原分组 | 失败 | 第二次 body 没有 group_id |

另原样复跑迁移相关 HTTP 两方法和长篇内部确认一方法：**3/3 通过**。原始输出在 [evidence/release-audit-regressions](evidence/release-audit-regressions/)；未运行真实 Google、真实模型、生产服务或 Windows 全量。

## 对原探针的必要调整

- UI 的 FormData 从模拟 input 节点取值，而不是恒定外部字典。这样正确的“清空密钥后复用分组”实现能被准确测试，仍必须实际调用 `quick()` 两次。
- Drive 容许安全的 unknown 异常；不要求结果不明时强行成功。模拟器区分 Google 预分配文件 ID（同 ID 重复 POST 返回 409）和普通 appProperties 标签（没有唯一约束），包括目录 If-Match、重启后重查及最终可见后的无新建恢复。必须保证远端只接收一个文件身份。
- 模型模拟低层 HTTP 响应，兼容 open_request 的位置/关键字 timeout，不 mock chat 隐藏解码错误。正文从半句续接，同一业务 scope 下每片段独立预算/幂等身份，并重复调用证明确认结果可复用。
- 嵌套夹具清理在 setUp 前登记；HTTP socket 先登记 close，线程启动后登记 shutdown，异常路径也释放资源。

## 与四个功能负责人的依赖

| 负责人对话 | 功能分支 | 本分支验收入口 | 合并前需提供 |
|---|---|---|---|
| 账号/服务端 `01a125d4-71a7-7080-89df-9509ba69fd35` | codex/uncertain-confirmation-authority | RetryAuthority；GenerationAccounting 的 unknown 账本方法 | 固定 SHA；jobs/resume、研究/具名长篇/复评、自动导入、批量恢复的 HTTP 权限矩阵及有效管理员 API key 对照 |
| 写作 `01a110a3-975c-7803-baee-b41766670a09` | codex/truncated-writing-continuation | WireAndSetup 两种真实 transport；GenerationAccounting checkpoint | 固定 SHA；长篇/人工 AI、暂停/预算/unknown、跨重启不重复计费覆盖；不能只改低层截断报错 |
| Drive `01a10f00-e701-71d1-b2d8-54c0fae281e3` | codex/drive-create-idempotency | DelayedDriveCreate | 固定 SHA；持久文件身份、重启、最后应答丢失、If-Match 未削弱的证据 |
| 配置 `01a10f41-0e4c-76b0-ac69-cde7dd8d9546` | codex/quick-setup-safety | WireAndSetup 失败路由；release-audit-setup.test.cjs | 固定 SHA；首绑定失败不激活默认、并发修改与已有参数复用、目录选择两阶段 UI |

独立测试不修改上述功能文件，也不覆盖他们自己的测试。当前基线红灯是待合入修复的验收门槛；只有在固定合并候选上原样运行通过后才能关闭。本轮不声称全量绿灯，不解释此前 Windows 原生 stack overflow。

## 在合并候选运行

从候选仓库根目录执行，包含本分支的测试和四个功能修复：

```text
python -B -m unittest discover -s tests -p test_release_audit_regressions.py -v
node --test tests/release-audit-setup.test.cjs
```

仅权限复核可在 `PYTHONPATH` 包含根目录和 `tests` 时执行：

```text
python -B -m unittest test_release_audit_regressions.RetryAuthority -v
python -B -m unittest test_release_audit_regressions.GenerationAccounting.test_unknown_charge_survives_reconnect_and_confirmed_retry_counts_all_steps -v
```

本机使用 Codex bundled Python，Node 使用本机安装版本。测试仅使用合成内容/凭据、内存模型响应、模拟 Drive 和 127.0.0.1 HTTP，禁止真实模型请求的默认补丁会在意外请求时直接报错。

## Drive 固定候选独立复验

实现提交 **`069d8465eefbf22349b8dfc35df7bb4655b2d079`**，唯一父提交为 **`028b6bbf85c35149f13a8fcdfab9731341e8ff47`**。该提交相对基线仅改 `drive.py`、模拟 Cloud/Drive 测试和 Drive 交接文档，不依赖另外三组功能修复。

本对话通过 `git archive` 导出隔离目录，不在负责人或总控工作树运行/修改文件。先运行独立测试提交 **`8032260b307e5473e1d5c7c20b70331049b4e472`** 的原样 `DelayedDriveCreate`：**1/1 通过，0.016 秒**。测试复制前后 SHA256 均为 `7d3caf725db577ff8171134b734fe496d7934ddbcd22cee2a70507bd1165bc24`。这是真正的本对话复跑，不引用作者自测作为通过依据。

随后新增 `PrimaryDriveCAS` 两个独立用例，与上述类在同一固定实现快照运行：**3/3 通过，0.030 秒**。该次测试文件复制前后 SHA256 均为 `96013c39f2b554bb2e334d2aaf538720097f5370ee9c2536e5fae9fbefe9f77f`；两条原始日志为 `drive-fixed-069d846.txt`、`drive-fixed-cas-069d846.txt`。

已独立验证的边界：

- database/raw 的首 POST 已被接受但不可见；连续查询为空且应答丢失时保留 unknown，远端仅有一个文件身份。
- 丢弃 Client 对象并新建 Client 后复用远端持久身份；原写入最终可见后返回原文件，不再 POST。此处是客户端内存重建，不冒充新的 Python 进程测试。
- 主库 PUT 携带原 `If-Match`；丢回应但内容已应用时更新 ETag 且不重发；若核对时已经被其他 writer 修改，抛 Conflict，不能覆盖或接受另一写入。

范围内未发现未关闭阻断；**首次安装“工作目录本身”的不确定创建不在本修复范围**，其 metadata-only POST 路径仍需另行处理。未验证真实 Google 时序、权限、配额或生产数据。权限/续写/快速配置/UI 在仅含 Drive 修复的候选上仍有已知其他分支依赖，本次未混跑或修改这些功能，原基线红灯记录保留。最终整合候选和 Linux 全量仍交总控。
