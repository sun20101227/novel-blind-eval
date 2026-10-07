# 长上下文生成擂台（研究版）

研究接口只供管理员使用，和公开擂台、排行榜及真人偏好分开。创建 `POST /api/admin/long-context/runs` 时固定 `model_snapshot`、轮数、任务和压缩策略（`tail`、`rolling_summary`、`hierarchical`、`character_memory`、`event_memory` 或 `retrieval`）。源文本最多 20,000 字，每轮发给模型的上下文快照最多 8,000 字，输出最多 5,000 字，不会把整本书无界发送。

每轮保存原始上下文快照、实际压缩结果、完整提示词、模型返回、模型调用元数据和透明的连续性提示指标。结果还记录压缩比例、字符/事件记忆与检索命中提示、伏笔词重现提示、矛盾标记、延迟和 token 计数；这些是可解释的研究信号，不是自动质量结论。结果用于比较长上下文、多轮续写和压缩策略对一致性的影响；这些指标不是公开排名，也不把文风或真人偏好混入结论。固定相同请求后可重复运行并追溯模型配置与实验参数。

任务按轮次落盘。某轮失败时，已成功的前轮不会重跑；管理员用 `POST /api/admin/long-context/runs/<id>/retry` 明确恢复，未确认的模型请求仍遵守现有模型调用保护。任务失败不会自动宣布某个模型更好。

示例请求：

```json
{"name":"压缩策略对照","source":"前文……","turns":3,"strategy":"hierarchical","task":"接着前文写下一段并保持人物、伏笔和时间线一致","model_snapshot":{"group_id":"…","profile_id":"…","model":"…","base_url":"…","protocol":"openai"}}
```
