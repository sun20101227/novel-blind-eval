# 长上下文评分仪表盘

管理员可在 `/long-context` 查看 `tail`、`rolling_summary` 和 `hierarchical` 三种压缩策略的聚合研究指标。仪表盘按策略展示：

- 剧情逻辑四维分数：因果性、人物动机、伏笔回收、时间线与设定，均为 0–5 的人工评分平均值；
- 前后文一致性：已完成轮次中的连续性提示比例和不重复比例；
- 失败恢复：重试运行数、恢复完成数和恢复率；已成功保存的轮次不会因为重试重新计入模型调用。

管理员可以为已完成的每一轮补录四维整数评分。评分写入 `long_context_scores`，只改变研究账本，不改变生产写法、模型路由或公开排行榜。

## 脱敏边界

`GET /api/admin/long-context/dashboard` 和 `GET /api/admin/long-context/runs/<id>/dashboard` 只返回策略、状态、轮次编号和聚合指标。响应不包含小说正文、上下文快照、提示词、模型输出、来源哈希、模型快照、模型调用元数据或错误原文。服务端仍保留完整研究记录供明确授权的后台恢复流程使用；仪表盘页面不会读取这些字段。

保存评分使用：

```text
POST /api/admin/long-context/runs/<id>/steps/<turn>/score
```

请求只接受 `causality`、`motivation`、`foreshadowing`、`timeline` 四个 0–5 整数。评分前必须先确认对应轮次已经成功落盘。

## 固定种子校准

发布前可以运行离线校准，使用临时 SQLite 和模拟模型覆盖三种策略。每种策略固定相同 seed，模拟模型在第二轮故障一次，然后通过已保存的第一轮检查点恢复；校准不会访问真实模型、Drive 或生产数据库：

```bash
python -B tools/calibrate_long_context.py --seed 17
```

输出包含每种策略的四维平均分、连续性、不重复率、模型调用次数、重试/恢复计数和可重复性 fingerprint。相同 seed 必须得到相同 fingerprint；seed 只能是 32 位有符号整数。校准失败或 fingerprint 改变时，先检查压缩策略和检查点恢复逻辑，再提交代码。

校准矩阵同时覆盖带 OpenAI 协议地址的快照、带分组/配置档 ID 的快照和只含模型/版本的旧式快照。仪表盘会把重试状态脱敏成 `retry_recovered` 或 `retry_pending` 告警，不展示模型错误、请求正文或凭据。
