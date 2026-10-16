# 487dbfc 全量失败归因

固定候选 `487dbfc2a1cd447b3ffee7c0bfb17b821395a661`，Linux CI [38920279764](https://github.com/sun20101227/novel-blind-eval/actions/runs/38920279764)：Python **936项，930通过、6失败，469.765秒，零错误/跳过**。Node、打包和无凭据启动分别成功，不能据此称候选通过。所有失败保留，未重新运行 CI 求绿，未修改原测试断言。

下面的最小选择命令在该候选根目录执行，Linux 使用 `PYTHONPATH=tests python -B -m unittest -v <测试名>`；PowerShell 先设置 `$env:PYTHONPATH='tests'`、`$env:PYTHONUTF8='1'`。这是缩小范围的入口，不保证能复现由整轮调度时序触发的失败。全量原命令为 `python -X faulthandler -B -m unittest discover -s tests -v`。

| 测试选择器 | 原始断言与责任文件 | 归因及交接 |
|---|---|---|
| `test_arena_remote_guard.RemoteGuardTest.test_metadata_read_does_not_hold_db_lock_and_cancellation_blocks_send` | `tests/test_arena_remote_guard.py:60`：`running != cancelled` | **旧权限契约夹具。** 取消线程在该测试第55行调用 `tasks.control` 未传 `admin=True`；原CI日志明确记录 `human_ai_tasks.py:217` 的公共任务维护403异常。线程退出并不等于取消成功。后端负责保留读者拒绝、明确合法管理员取消、远端metadata不持DB锁及零发送断言。当前失败不是证明远端锁泄漏。 |
| `test_arena_user_journeys.InventoryJourney.test_primary_configuration_no_browser_preparation_claim_and_bounded_refill` | `tests/test_arena_user_journeys.py:113→91`：`server scheduler did not prepare the inventory` | **旧个人库存旅程契约。** 第86行只查 `owner=self.client.pid`；新 `human_ai_plans.py:252` 为 `stock.SERVER_OWNER` 入队。其后领取即补一份、只剩一条ready及停用取消ready等逻辑也属于旧契约，尚未执行，不能视为已覆盖。后端负责改为共享组、个人历史与健康目标缺口的完整旅程；本日志没有记录所有内部状态，不能单凭超时认定唯一根因或生产补库失效。 |
| `test_public_server_inventory.PublicInventoryTest.test_multiple_plans_atomically_share_global_target_and_source_reservation` | `tests/test_public_server_inventory.py:133`：任务数 `1 != 2` | **并发测试的时序假设。** `human_ai_plans.py:225` 非阻塞取锁，争用者退出；每次成功tick最多入队一次（第259行）。同一波8次调用不保证至少两次取得锁。原方法在相同固定归档仅单独运行一次为1/1、2.430秒，保留该结果但不抵消CI失败。独立确定性交错检查证明下一次tick补足2且以后不超额，见下文。后端负责修复测试的等待/观察方式，不能把期望直接降为1。 |
| `test_readme_version.ReadmeVersionTest.test_docs_index_lists_every_document` | `tests/test_readme_version.py:23`：缺 `PUBLIC_INVENTORY_UI.md`、`PUBLIC_SERVER_INVENTORY.md` | **文档集成遗漏。** 责任文件 `docs/README.md`。独立验收按总控授权仅加两行索引，固定提交 `5dd9692`；在487dbfc的临时文档副本仅覆盖该索引，原两项测试2/2、0.005秒，见 `final-487dbfc-index-overlay.txt`。这不是修改原失败候选。 |
| `test_shared_download_pool.SharedPool.test_holdout_private_ai_nontext_and_corrupt_files_are_excluded` | `tests/test_shared_download_pool.py:200`：取消返回 `403 != 200` | **旧权限契约夹具。** Alice普通读者请求取消公共任务，新规则正确拒绝；前面的留出来源失败/零调用断言已执行，后面的private/AI/nontext/corrupt反例尚未运行，不能称整个来源隔离测试通过。后端负责保留拒绝与合法管理员维护，并完成全部来源反例。 |
| `test_writing_continuation_transport.ContinuationTransport.test_human_ai_worker_reaches_ready_with_real_transport_and_daily_cap` | `tests/test_writing_continuation_transport.py:381`：`budget_wait != failed` | **旧预算暂停状态契约。** 已确认提炼和首片段后预算不足，应保留 `budget_wait`；该测试仍期望failed。第385行普通reader重试也与公共维护权限冲突，尚未执行。writing负责人修复夹具，必须保留两次额度、零提前发布、旧片段、管理员恢复、最终仅第三次请求及重复process不重发等保护。 |

目前没有证据把这6项归为 CI 基础设施故障，也没有据这些失败确认新的业务回归。4项能从新旧契约和原堆栈明确定位，另1项为并发时序依赖，1项为文档集成遗漏。修复仍须固定 SHA 后独立复验和完整 CI，不能直接豁免。

## 确定性锁争用与后续补齐

新增独立工具 `tools/review_public_stock_tick.py`，不改业务、原测试或锁实现。仅在真实scheduler取得锁后的 `settings` 观察点等待事件，其他guard、入队、账本和目标逻辑原样执行：

1. 第一个tick持真实锁，7个竞争tick均返回False；释放观察点后只产生1条预留。
2. 下一次无争用tick必须成功，达到2条预留并分属2个计划；首条逐字段保留。
3. 将两计划再次置为到期，8次并发tick均不能新增第三条；全部任务逐行不变，模型调用0。

结果 **1/1、1.405秒**，825个归档文件运行前后与固定候选匹配。该检查没有将原期望2放宽为1，也没有宣称观察了生产吞吐。原测试单跑与此新增检查是两个不同的诊断证据。

```powershell
python -B tools/review_public_stock_tick.py --application outputs/public-final-487dbfc --candidate 487dbfc2a1cd447b3ffee7c0bfb17b821395a661 --output outputs/final-487dbfc-tick-liveness.json
```

原artifact下载遇到网络缓慢，保留已完成CI，下载通过HTTP Range继续并最终以GitHub artifact digest校验。下载问题不计为测试失败，也不触发CI重跑。原ZIP和服务器包只存本地忽略outputs目录；可审查日志、manifest和失败堆栈入Git，数据库不入Git。
