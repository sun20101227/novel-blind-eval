# 离线策略候选评测

离线策略评测把剧情逻辑证据和人类反馈冻结成一份可追溯输入，再比较候选提示策略。评测不会调用模型，也不会写入生产 `variants`、模型路由或默认提示词。

每次运行固定基础写法、基础策略版本、提示词版本、上下文策略和目标模型快照。候选只保存在 `evolution_candidates`：它包含策略 JSON、版本指纹、四项剧情逻辑快照、人类反馈快照、估算分数和预计调用成本。综合分为人类反馈 55% 与剧情逻辑平均分 45%，范围为 0–5。

创建运行时必须给出成本上限（最大调用次数和最大 token 数），所有候选的预计成本之和不得超过上限。批准和回滚只改变评测状态并写入审计事件；批准候选也不会替换生产提示词。管理员可以在确认离线结果后另行创建正式写法版本。

管理员接口：

- `POST /api/admin/self-evolution/runs` 创建并执行一次离线候选评测。
- `GET /api/admin/self-evolution` 或 `/runs` 查看运行列表。
- `GET /api/admin/self-evolution/runs/<id>` 查看版本、候选分数和审计事件。
- `POST /api/admin/self-evolution/runs/<id>/approve/<candidate_id>` 批准候选进入评测账本。
- `POST /api/admin/self-evolution/runs/<id>/rollback/<candidate_id>` 回滚已批准候选。
