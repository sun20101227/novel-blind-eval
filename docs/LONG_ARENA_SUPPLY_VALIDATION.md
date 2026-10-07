# 自动供评、模型记忆与人工 AI 库存验证

功能分支 `codex/long-arena-supply`，基底 `b1c489c`。本批没有修改版本号、增加发布说明、操作标签或 Release，也未推送 main。

## 分支验证

- Python 相关回归 99/99：`test_arena_governance test_arena_remote_guard test_long_context_supply test_long_context_memory test_long_context_http test_long_context_tasks test_long_context_execution test_long_context_score_dashboard test_long_context_arena test_long_context_calibration test_human_ai_inventory test_human_ai_tasks test_human_ai test_shared_download_pool test_static_assets`。
- 随后补齐双向整书隔离与公共接口错误类型，重跑 `test_long_context_supply test_long_context_tasks test_long_context_memory` 29/29；强化 DB 锁外取消断言后 `test_arena_remote_guard` 2/2。以上数字有重叠，不相加作为全量数。
- 页面：`node --test tests/automatic-tasks.test.cjs tests/long-arena.test.cjs tests/human-ai-inventory.test.cjs tests/human-ai-arena.test.cjs tests/long-context-score-dashboard.test.cjs`，23/23。
- 资源负责人原样 `tools/review_long_supply.py`：工作树 4/4。固定提交仍需负责人独立复核；不把工作树结果冒充固定提交验收。
- Python 编译、修改的独立 JS 文件语法检查与 `git diff --check` 通过；这批检查没有提取 HTML 内联脚本。

后续用户操作验收发现 679e954 的长篇管理页内联脚本有模板字符串语法错误，必须包含后续一行修复和页面执行测试才能交付 UI。完整记录与保留缺口见 [ARENA_USER_ACCEPTANCE.md](ARENA_USER_ACCEPTANCE.md)，不能把上述静态文案测试解释为页面已可执行。

Python 环境：`STORAGE_BACKEND=local`、`PYTHONPATH=tests`、`PYTHONUTF8=1`，使用 `python -B -m unittest`。Drive 用例显式切换到模拟 Drive；所有模型均为合成返回，无真实付费调用、真实小说质量结论、生产压力或服务器部署验证。

## 固定依赖的隔离组合诊断

资源依赖：`58734c174b098d826ae5b87689d7abd073e192c9`（`codex/global-resource-governance`）。writing 依赖：`716896a51cdf0fdf54b9dc89ea2a17baec930617`（`codex/evolution-human-loop`，含共同参考章节全局封存）。依赖未合入本功能分支；组合副本位于忽略的 outputs 下，未修改其他工作树。

把上述资源实现、writing 的 evolution 模块及测试和本批擂台实现组合；公共 db/server 合并保留双方 schema/路由，并采用本批 `request_external` 在 DB 锁外核验 Drive。writing 分支携带的旧擂台文件由本批拥有的实现替代。

组合运行：`test_arena_resource_integration test_arena_remote_guard test_evolution_holdout_history test_evolution_plans test_long_context_supply test_long_context_memory test_human_ai_inventory`，42/42。

**这不是原样固定组合验收。** writing 该 SHA 的测试夹具仍重复注入旧版擂台回调，不能传 `sending`，两个 slot 替身也不接受资源接口的 `priority/check`。仅在隔离副本移除那段重复回调注入，使用真实 production hook，并让两个 slot 替身接受关键字参数；其余断言未放宽，暂停后零发送、正常恢复及预算断言都保留。原样首轮 41 项有 5 项未过，其中另两项是本批新增测试漏填模型快照（已在本分支修正）；后续测试预算夹具已允许完整未知确认链。writing 负责人已收到夹具问题，待其固定新 SHA 后再原样组合复验。

两项新增资源组合测试使用真实 `llm.chat`、`request_scope` 与持久全站账本，仅模拟最终传输：嵌套 scope 下记忆和正文分别一笔、完成后复用不重发；仅确认擂台未知记录无法绕过全站未知结果，两个账本都确认后才可重发。`test_arena_resource_integration` 在不含治理模块的旧基线上明确 skip，不能计为该基线通过。

## 合并与运行限制

全站资源治理模块存在却初始化或接口失败时停止模型发送，不能静默回退。Drive 统一自动恢复尚由资源负责人交付，本分支没有独立重试线程。发送前远端资格检查位于 DB 锁外，使用既有有界网络读取；取消在返回后复查，不宣称能够强制中止底层在途请求。保持元数据不变的远端字节更改不会在每次排队检查中被重新下载验证；生成推进和读者访问入口会核验完整来源指纹。
