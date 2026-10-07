# 49dbdaa 后续：三项 P0 修复

本补丁只修复安全审查的三个阻断，并修正公共盲测生成模型归因。`49dbdaa` 保持原样；候选真人复测关联未包含。开发基线 `d9c9498` 是 `49dbdaa` 与固定集成候选 `29fd821` 的依赖对齐合并；集成已有这些代码时，只 cherry-pick 本文对应的安全修复提交，不重复合入整个分支或依赖合并。

- 留出：长篇开发反馈与演进/实验已封存书籍、案例和源内容交叉核验 digest；包含封存内容的 source/task/context/response 也排除。发送提议前再次核对持久化反馈，防止排队后新封存的内容被发送。涵盖嵌套 JSON 编码的多段文本；不声称检测语义近重复。
- 回滚：每个演进请求核验候选和基础写法的现状与回滚账本；等待模型并发槽位后、调用传输前再次核验。撤销标记为 `revoked`，不进入自动重试。已经发送到上游的请求无法撤回，但后续请求被阻止。
- 通用管理：已回滚版本不能通过状态、编辑、复制或模型方案入口恢复；生成计划同时核验发布账本，不能仅靠 `variants.status='approved'` 放行。
- 归因：公共盲测优先读取冻结 `blind_cases.target`，旧无 target 才回退 generator。未冻结开发 split 的旧票继续不训练。

## 独立审查脚本

从 `2bbbbf1:tools/review_continuous_evolution_security.py` 原样读取字节保存到临时目录，未修改脚本。SHA256 为 `716f376857aa41957338396fc1280d07124141bac9dff8aca32de32962f7d835`。

```powershell
python -B "$env:TEMP/review_continuous_evolution_security-2bbbbf1.py" --checkout "C:/Users/ronfu/.codex/worktrees/168d/novel xunlian" -v
```

三项通过，实际输出：

```text
cross-channel-holdout: training_records=0, proposal_sent=false, holdout_in_proposal=false
rollback-queued: new_model_calls=0, run_status=failed
rollback-reactivation: http=403, release_status=rolled_back, generation_items=0
```

仓库门禁增加 `test_evolution_revocation.py`：除三项原始行为外，覆盖模型槽位等待期间撤销、旧提议重查、错误 approved 标志、嵌套多段 JSON 留出材料。沿用临时数据库和模拟模型，未访问生产模型或数据。

定向执行 `python -B -m unittest test_evolution_revocation test_evolution_feedback test_continuous_evolution test_prompt_evolution_safety`（`PYTHONPATH=tests`），23/23 通过；HTTP 权限模块 `test_auth_integration_regression` 9/9 通过；语法与 diff-check 通过。完整集成全量仍由集成负责人在合入精确提交后复核。
