# 长篇真人复评独立验收

固定候选：`84bfca4`（`codex/long-arena-supply`），原样导出到本工作区 ignored `outputs/arena-supply-84bfca4`。未修改 arena 或总控工作区，不属于已发布 2.6.8。

## 结论

独立 4 项：**3 通过，1 项按书隔离失败，暂不作可合并结论**。测试使用临时数据库、合成短文和模拟模型；不访问真实书源、Drive 或付费服务。

通过：

- 新对照只统计绑定的新 run、新章节票和整体票；旧对照的票不计入；evaluation 即使达到读者门槛仍 `usable_for_training=false`。
- 公共文本停用后不能再次发放、不能提交此前发出的新票。
- 读者、缺 CSRF、缺授权声明均被拒绝；未知结果确认要求主管理员会话，普通管理员和管理口令不可替代。

失败：`test_public_book_evaluation_isolates_other_fragments_from_training`。同一合成公共书内两个不同片段，第一个已进入 evaluation，第二个通过同一服务端 `text_id` 仍被接纳为 training。测试同时验证另一部独立书的正常 training 可创建，避免以禁用所有训练伪装修复。

静态原因：`long_context_supply.source_gate` 派生了 `book_keys` 但只用于当次检查；请求保存的 `source_evidence` 仍只有 `text_id`。`long_context_tasks.safe_source` 对已有长篇 evaluation 的关联来源检查只覆盖 `file_id/source_hash`，而 `evolution_feedback.holdout_material` 对此来源只收录被选中的片段。因此未重合的同书片段不在保护范围。应由 arena 在服务端持久化规范化书籍来源，创建、发送、发放、投票和证据消费使用同一按书边界；不能信任调用方自报的书名/hash 代替核对。

尚需静态复核的相邻边界：Drive `remote_source` 在 `process` 进入生成前执行，等待模型槽位时的 `supply.check_request/source_gate` 不重新读取远端公共资格。后续治理 scope 的发送复查需明确覆盖远端来源变更，或有等价的已确认来源版本约束。此项未在本轮四项中动态验收，不将其声称为已复现缺陷。

## 重跑

```powershell
$env:STORAGE_BACKEND='local'
$env:PYTHONIOENCODING='utf-8'
python -B tools/review_long_supply.py --checkout outputs/arena-supply-84bfca4
```

日志：`outputs/arena-supply-84bfca4-review.log`，4 项耗时 6.375 秒。修复后在新固定提交原样复跑本脚本；不要写入实现方数据库。
