# 跨子系统资源治理契约

治理分支：`codex/global-resource-governance`，起点 `b1c489c`。不修改冻结候选或发布版本。

## 业务接入（公共接口已固定，实现随本分支后续提交交付）

所有付费生成，包括正文、摘要、人物/事件记忆、反馈改进、演进和连接测试，都经过 `llm.chat`。目录发现不属于生成调用。业务自己的篇数、窗口、每日上限继续生效，但不能替代全站总账。

```python
with generation_control.request_scope(
    subsystem='long_context',       # generation / automation / evolution / long_context / human_ai / analysis / manual
    task_id=str(task_id),           # 服务端持久任务 ID
    operation_id=f'{run_id}:{turn}:character-memory',  # 稳定的步骤 ID；不能用当前时间或每次重试的新随机数
    owner_id=str(participant_id),   # 来自已验证会话/持久任务；共享管理任务可省略
    priority='background',          # interactive / background；人工点击不自动授权提高优先级
    check=check_current_request,    # 无参数：复查启用、取消、身份资格、留出及模型配置；不通过就抛 Paused
):
    text = llm.chat(messages, ep=endpoint, max_tokens=output_cap, attempts=1)
```

- 新增额外模型步骤必须给不同 `operation_id`；同一步重试沿用 ID，改变请求内容/模型参数必须创建新的方案/步骤版本。
- `check` 不得持有业务写锁等待模型槽位；使用已确认的只读快照。回调在排队期间、取得名额后和预算持久确认后的发送边界运行。全站暂停/排空保护叠加执行。
- `owner_id` 是隔离命名空间，不是权限证明。业务仍负责认证、CSRF、账号状态、任务归属、来源与留出隔离；不得直接采用读者提交的 ID/priority/check。
- 已有 generation/evolution/automation/long_task/human_ai 上下文由兼容层识别。新功能应显式使用上述 scope，不能只依靠兼容推断步骤。
- 不修改 `llm.chat` 内部计费，也不直接调用 transport；测试的模拟传输放在协议边界，避免绕过治理层。

## 统一预算与恢复

`model_governance` 独占全站配置和 `site_model_calls` 账本。配置、预留、结果和用量均在业务数据库中；Drive 模式只经现有确认写入机制，不创建本地业务副本。每个实际发送尝试（含允许的服务端重试）原子占用同一个 UTC 日期的调用次数和 token 预留额度，子系统不能分别获得一份总额度。

预留量采用输入 UTF-8 字节、协议开销和最大输出量的保守计量。它是平台预留上限，不宣称跨供应商 tokenizer/隐藏推理收费的精确账单上限。返回可信用量可记录实际值；缺用量、失败及未知结果保留预留，不能通过重启、失败或切换子系统释放额度。

相同 scope 和请求的已确认结果可复用；正在发送/未知结果不能自动重放。scope 中的账号范围参与身份计算；相同步骤的请求配置发生变化时拒绝复用。未确认保存不能报告成功。业务自己的断点和发布资格检查继续有效，结果缓存不直接进入阅读池。

全站管理员接口提供限额、暂停、脱敏账本和未知结果确认。只允许主管理员会话与 CSRF 写操作；确认必须显式说明可能重复计费，并记录操作者。业务的未知调用记录也要通过其原有恢复流程确认，单独确认一层不绕过另一层保护。不得清零账本以恢复额度。

## 队列与救援

全站模型槽位保持容量有界；互动与后台采用加权轮转，同类 FIFO，后台不会被不断到来的互动任务饿死。不抢占已发送请求；取消/暂停的等待项退出并释放容量。服务端库存预热属于 background，用户立即等待的生成属于 interactive。

独立救援 supervisor 保持独立 HTTP 容量，不查询业务写锁或模型队列；主业务拥塞时仍可查看状态、暂停、按既有确认规则恢复。暂停不阻止已返回结果的持久保存。

## 分工与验收

本分支拥有 `generation_control`、`models.slot`、`llm.chat`、新 `model_governance` 及必要的横向管理入口。arena/writing/download 不应编辑这些实现；其业务模块只接入 scope。schema 通过 `generation_control.SCHEMA` 带入，避免争改各业务 schema。

分阶段验证：跨不同子系统的同一总额竞争、每次重试计数、UTC 换日与重启、未知结果拒绝重放、确认结果复用、账号命名空间、等待后撤销/留出复查、队列公平及取消、Drive 失败不发送/不发布、主业务堵塞时救援可用。所有失败路径配正常任务对照，不通过禁用业务取得通过。

当前文档是接入契约，不代表上述实现和验收已经完成。最终通过范围与提交另行登记。
