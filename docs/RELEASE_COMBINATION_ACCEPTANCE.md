# 四方组合独立验收（2026-10-11）

最终组合分支为 `codex/release-combination-recheck`，固定提交 **`6a00e2f9ec679f55f8835980dded37188cdcaad3`**，树 **`2926b5b733d4748f0ecbac96bb143ed5bbaef1e7`**。完整 Linux Python **920/920**、Node **171/171**、精确归档与无凭据启动均通过；本机安全与文档 15/15、自进化门禁已通过。原生浏览器确认框仍有未完成项，不能称完整浏览器验收通过。

本报告及额外验收工具在 `codex/combination-audit-evidence` 单独提交，保持组合分支停在已测提交。没有调用真实模型、Google、SMTP、采集器或生产服务，没有改应用实现、版本号、发布说明或标签，没有创建 Release 或推送 main。

收尾时总控已将该候选合入主线，另以 `3c4cd1bc2f0974328295b8f011602fb35c9a4c0c` 更新 2.6.14 发布元数据、根 README 和发布说明，并推送标签。证据分支按协作规则同步该主线提交；这些版本改动由总控完成，本验收提交仅含工具、报告与证据。正式标签流水线与 Release 状态由总控跟进，本报告不把候选成功替代正式发布结果。

## 候选来源与修复

| 输入 | 固定提交 |
|---|---|
| 主线 | `028b6bbf85c35149f13a8fcdfab9731341e8ff47` |
| 后端管理员权限 | `17e5821d70663776aafb929b9cda4e2afeb4b6df` |
| 快速配置与管理员密钥前端 | `749608afceb8a6d3daebaf24ce40647373cda34a` |
| 截断续写 | `ea157ece4338a14d5e5770b2ae882991f5642acd`，功能 `5e7bbf7374961c46bb28a34513472f36124ae2f0` |
| Drive 幂等创建 | `96e25821844e58ee78ca70193c9f32af6412a067`，功能 `069d8465eefbf22349b8dfc35df7bb4655b2d079` |
| 独立测试 | `87561f2d26011277f2981bad399141038e3d1719` |

按以上顺序合并，只有协调板冲突，保留双方记录；没有功能冲突。后续修复均有独立提交：

- 续写负责人 `4d22ad93d24d883b7fa5ffac88be894023ee8b5b`：给 `test_api` 正常模拟回复补明确的 `finish_reason=stop`，空输出改为已完成的空正文；保留原 API 断言，并新增真实 JSON/SSE、native/legacy 协议缺终止标记仍 unknown、完成空正文为已知失败的回归。
- 经总控授权，独立验收提交 `33f3a594aecb588e7c32a7cd3c0809c5784c6ff7`：仅在 `docs/README.md` 登记缺少的 7 份文档，不改索引测试。
- 续写负责人 `48a25c650695e8ed0e9b2bedb046a7bdc0f771af`：给 `test_server_safety` 正常回复补一行 `finish_reason=stop`，保留权限、正文、次数、账本断言；另含交接文档。

| 候选 | Git 树 | 组成 |
|---|---|---|
| `dddf1e9f5c6689f8fb27c3c481fa77e6e2b853b5` | `149ad0cbcb778f2f9a51a782ed26c18e71527b0f` | 首次原样组合 |
| `953cb2d738a0d0b6804662a3c5d0bb88b84e5114` | `9b3f47488a382cf419d8d2aab00532fb6728084a` | 加入 `4d22ad9` |
| `6a00e2f9ec679f55f8835980dded37188cdcaad3` | `2926b5b733d4748f0ecbac96bb143ed5bbaef1e7` | 再加入 `33f3a59` 和 `48a25c6` |

三者的 `novel_blind_eval/` 与 `static/` 完全相同。五份原独立 Python/Node 测试与 `87561f2` 的 Git blob 始终相同，记录见各候选的 `candidate.json` 和 `tree.txt`。验收对话没有改应用或旧夹具来获得通过。

## 最终候选结果

最终 [Linux CI 38125087805](https://github.com/sun20101227/novel-blind-eval/actions/runs/38125087805) 的 `headSha` 为 `6a00e2f9ec679f55f8835980dded37188cdcaad3`，使用干净 checkout，于 2026-10-11 08:40:10 UTC 完成，状态 `success`。该 workflow 只验证，不发布；[状态快照](evidence/release-combination/6a00e2f/ci-status.json) 记录每个步骤。

| 检查 | 最终候选结果 | 证据 |
|---|---|---|
| Linux 完整 Python | 920/920，521.198 秒，无失败/错误/跳过 | [python.log](evidence/release-combination/6a00e2f/linux/python.log) |
| Linux 完整 Node | 171/171，2.466 秒，无失败/跳过 | [node.log](evidence/release-combination/6a00e2f/linux/node.log) |
| 精确提交归档、校验、无凭据启动 | 提交、资源、bootstrap、权限及无本地业务库检查通过 | [package.log](evidence/release-combination/6a00e2f/linux/package.log)、[verify.log](evidence/release-combination/6a00e2f/linux/verify.log) |
| Windows `test_server_safety` + `test_readme_version` | 15/15，27.039 秒 | [affected-python.txt](evidence/release-combination/6a00e2f/affected-python.txt) |
| Windows 自进化 gate | 11 模块共 48 项、确定性七策略校准、策略限制、敏感信息扫描通过，exit 0 | [evolution-gate.txt](evidence/release-combination/6a00e2f/evolution-gate.txt) |

全量以最终 Linux 提交结果为准，不用中间候选专项替代。未再重复约 30 分钟的 Windows 全量；旧 Windows 全量结果如实保留在下节。

CI 环境为 Python 3.12.15、Node 22.23.3，详见 [environment.log](evidence/release-combination/6a00e2f/linux/environment.log)。候选归档（不是正式发布包）的 SHA256 为 `3e80a65a3e56ac4e3d672e9500ebdd3b4c702f70a3e0809b41f0f6a6c4e0f2ed`，见 [CANDIDATE_SHA256SUMS.txt](evidence/release-combination/6a00e2f/linux/CANDIDATE_SHA256SUMS.txt)；下载后本机重新计算一致。

## 历史失败与复验

| 候选与环境 | 结果 | 证据 |
|---|---|---|
| `dddf1e9` 原样独立 Python / Node | 26/26，74.122 秒；4/4 | [Python](evidence/release-combination/dddf1e9/independent-python.txt)、[Node](evidence/release-combination/dddf1e9/independent-node.txt) |
| `dddf1e9` 全部 Node、自进化 gate | 171/171；48 项及其余门禁通过 | [Node](evidence/release-combination/dddf1e9/full-node.txt)、[gate](evidence/release-combination/dddf1e9/evolution-gate.txt) |
| `dddf1e9` Linux 全量 | 918 项，505.806 秒，13 failures + 1 error；Node 171/171，归档/启动通过 | [Python](evidence/release-combination/dddf1e9/linux/python.log)、[归档校验](evidence/release-combination/dddf1e9/linux/verify.log)、[CI 38124010694](https://github.com/sun20101227/novel-blind-eval/actions/runs/38124010694) |
| `dddf1e9` Windows 全量 | 918 项，1817.360 秒，13 failures + 1 error + 1 skip | [full-python.txt](evidence/release-combination/dddf1e9/full-python.txt) |
| `dddf1e9` 单独原样 `test_api` | 17 项，9 failures + 1 error，14.568 秒 | [api-isolated.txt](evidence/release-combination/dddf1e9/api-isolated.txt) |
| 精确主线 archive 对照 `028b6bb` | 相同模块 17/17，46.839 秒 | [api-baseline-028b6bb.txt](evidence/release-combination/dddf1e9/api-baseline-028b6bb.txt) |
| `953cb2d` Linux 全量 | 920 项，512.100 秒，4 failures、无 error；Node 171/171，归档/启动通过 | [失败日志](evidence/release-combination/953cb2d/linux-failed.txt)、[CI 38124322304](https://github.com/sun20101227/novel-blind-eval/actions/runs/38124322304) |
| `953cb2d` API/协议/续写定向复验 | 39/39，92.842 秒 | [affected-python.txt](evidence/release-combination/953cb2d/affected-python.txt) |
| `953cb2d` 独立 Python、全部 Node、自进化 gate | 26/26，72.991 秒；171/171；48 项及其余门禁通过 | [Python](evidence/release-combination/953cb2d/independent-python.txt)、[Node](evidence/release-combination/953cb2d/full-node.txt)、[gate](evidence/release-combination/953cb2d/evolution-gate.txt) |

首候选的 `test_api.MockLLM` 正常 JSON 回复没有 `finish_reason`，空输出返回 `choices: []`。新的传输契约将缺结束标记归为 unknown，普通生成、人工 AI 提炼及小说导入因此中断，后续擂台和导出断言连锁失败。典型证据是 `test_9d_summarize_and_models` 返回 502、“模型未确认输出结束，结果未确认”，以及普通生成完成数 0 而非 3。单独模块复现、精确主线对照通过后交续写负责人修复。

`953cb2d` 的原 9 failures + 1 error 已消失，剩余四次失败来自文档索引 1 次以及 `server_safety` 同一方法的两个子测试和整体账本断言 3 次。后者同样缺正常回复结束标记，已由 `48a25c6` 修复；原账本及权限断言没有放宽。

验收过程中的问题也保留：

- 旧 Windows 全量执行期间，曾临时把本报告草稿放入 `docs/`，使索引失败多报这份报告，共 8 个缺项。已移回忽略目录；干净旧 Linux 的 7 个缺项才是候选自身的准确结果。该次 Windows 执行不能称全程目录完全不变；tracked 应用和测试始终未改。Windows 另有 1 项符号链接跳过。
- 中间候选首轮命令误写不存在的 `test_model_transport`，产生 1 个导入错误；同轮还发生一次本地模拟连接中断，完成数 7/8 导致 3 次断言失败，35 项、93.673 秒。保留 [affected-initial-windows.txt](evidence/release-combination/953cb2d/affected-initial-windows.txt)。未改代码或断言，纠正为 `test_protocols` 后原样 39/39；不将首轮计为通过。
- 文档索引单项 1/1、0.002 秒是在 `953cb2d` 上加索引修复后运行，随后独立固定为 `33f3a59`；[该日志](evidence/release-combination/953cb2d/docs-index.txt) 不代表原始 `953cb2d` 的索引通过。

## 实际浏览器与补充 HTTP 分层

以下证据实际绑定首候选 `dddf1e9`。最终候选应用与静态文件的 Git blob 相同，因此可以关联，但没有声称在最终 SHA 上重跑浏览器。

[`tools/review_release_combination_fixture.py`](../tools/review_release_combination_fixture.py) 使用真实 Handler、临时账户、一次性 key、FakeDrive，拦截外部 socket 并禁止真实模型 transport。预置一个合成的已测试模型，后续快速配置两次模型调用均明确合成失败。

实际浏览器通过了设置页配置密钥、生成任务 → 人工 AI 库存 → 设置站内导航、库存保存控件可用，以及全站预算保存为 987 后重新读取。快速配置先获取目录、再选择模型，两次失败都保留原 analysis/generation/improvement 路由。服务端记录三个请求复用同一候选 group_id，总共 2 个分组、2 个绑定，重复失败未新增。

浏览器无已登录账户，但携带先前同源 Cookie，**不能称完全无 Cookie**。严格无 Cookie 由原独立 HTTP 矩阵及下述 VM/HTTP 验证。

原生“重置密钥”确认框触发后，IAB 控制接口 `Input.dispatchMouseEvent` / `Emulation.setFocusEmulationEnabled` 超时，服务器未收到轮换写入。之后浏览器清除、刷新和错误 key 提交未完整执行，均不计通过。该情况属于工具受阻，不能据此认定应用出错；没有替换浏览器 confirm 来制造通过结果。

截图中侧栏底部登录/注册文字存在挤压，未进一步定位或修改；本轮没有作出整体视觉通过的结论。

[`tools/review_release_key_http.cjs`](../tools/review_release_key_http.cjs) 将原始 `app.js` 凭据/请求函数与 `admin-key.js` 编辑器放入小型 DOM VM，通过真实 loopback HTTP 完成 **7/7**：无 Cookie 配置、预算实际保存读取、轮换后接续新 key 且旧 key 401、clear 去 key 且 401、错误 key 仅发送一次、pagehide/新上下文无持久密钥、revoke 清状态且新 key 401。此层 confirm 为明确同意替身，不覆盖原生对话框。

证据：[浏览器结果](evidence/release-combination/dddf1e9/browser/result.json)、[脱敏请求与路由前后状态](evidence/release-combination/dddf1e9/browser/state.json)、[VM/HTTP](evidence/release-combination/dddf1e9/browser/key-http.json)、[停止记录](evidence/release-combination/dddf1e9/browser/shutdown.json)。夹具已停止、临时 key 已撤销、明文 ready 文件已删除。

![快速配置合成失败后仍保留原路由](evidence/release-combination/dddf1e9/browser/quick-failure.jpg)

## 复现与证据保存

固定候选根目录执行以下命令。Windows 设置 UTF-8；存储默认 local，各 Drive 测试显式使用模拟后端。

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONUTF8='1'
$env:PYTHONUNBUFFERED='1'
$env:PYTHONPATH='.;tests'
python -X faulthandler -B -m unittest test_release_audit_regressions test_release_admin_key_matrix test_release_admin_key_boundaries -v
node --test tests/release-audit-setup.test.cjs tests/release-admin-key-api.test.cjs
python -X faulthandler -B -m unittest discover -s tests -v
node --test tests/*.test.cjs
python -B tools/evolution_release_gate.py
```

补充联调先运行 `python -B tools/review_release_combination_fixture.py --output outputs/combination-ui`，从本地一次性 `ready.json` 获得地址和密钥；浏览器操作后，在另一终端运行 `node tools/review_release_key_http.cjs outputs/combination-ui/ready.json`。向同目录 `control.json` 写入 `{"id":"inspect-1","action":"inspect"}` 采集状态，写入 `{"id":"stop-1","action":"stop"}` 停止并清理。不要提交 ready 文件。夹具最迟 40 分钟自行停止。

可归档记录位于 [evidence/release-combination](evidence/release-combination/manifest.json)。manifest 逐文件记录源 SHA256、归档 SHA256 和脱敏次数；文本统一 UTF-8/LF、去行尾空格，截图逐字节保留。没有提交服务器归档大文件。最终候选的归档身份与启动结果由 CI 留存。

证据分支同步总控 `3c4cd1b` 后，文档索引与版本一致性原测试 2/2（0.005 秒）、两份新工具语法、全部 41 份证据哈希、报告本地链接、敏感信息扫描及 `git diff --check` 通过。该次验证只针对证据提交，不把正式发布提交称为已经重跑完整测试。

真实服务商协议兼容性、付费输出质量、Google/SMTP 实际连通性、生产吞吐、首次安装工作目录创建，以及浏览器原生轮换确认仍未覆盖。Drive 文件幂等修复不代表首次安装目录创建路径已解决；此边界沿用 [DRIVE_CREATE_IDEMPOTENCY.md](DRIVE_CREATE_IDEMPOTENCY.md)。
