# 独立演进计划页面验收

日期：2026-10-07。分支：`codex/evolution-human-loop`。

## 范围与最小修复

真实浏览器访问 `/model-evolution` 时，原页面只有旧连续研究配置，没有多计划创建、新票证据和独立启停入口。本次在该页增加已有计划 API 的操作面板，不新增 schema、路由或研究功能，不修改 arena/resource 拥有的生产文件。

- 创建名称、基础写法、两个独立留出集、轮数与启动选项；直接显示表单。
- 分别查看、暂停、恢复计划；显示正文生成/完整成对新票的等待原因。
- 只有本轮 selected、证据 ready 且 eligible 时显示可批准状态；批准与正式启用分开确认。普通管理员只读。
- 创建请求使用幂等键，响应不明时保留键；读取单飞，等待读取期间连点提交也只发送一次；证据读取失败移除旧批准控件，提议尚无候选时不请求无效候选地址。
- 旧连续研究状态返回 checkpoint 已有的 `plan_id`，旧列表排除计划运行，避免重复展示脱离新票证据的候选操作。

## 隔离环境

使用资源固定 `58734c174b098d826ae5b87689d7abd073e192c9`、writing 固定 `1c273e5b47bf3a39a42747b71c1405ee10db36dc` 与本次页面补丁、arena 生产接线组合；静态资源对齐 arena 固定 `6ffef3d75274011998812855b14d8d4ad23617cd`。临时副本只合并双方既有 schema 注册，不改各负责人工作树。旧固定提交和此前 17/17 组合夹具结论保留，本次不重写它们。

以 `tests/test_evolution_plans.py` 的 `HumanEvolution.setUp()` 建立临时 SQLite 和合成留出，后台运行真实 evolution/long-context worker、HTTP、认证、预算、arena hook。仅模型传输边界 `_legacy_chat` 使用该测试类的 `wire_reply`。两个模拟管理员分别绑定主管理员和普通管理员身份。浏览器地址为隔离域名 `evolution-fixture.localhost:12502`，不会与其他 localhost 验收共享主机 cookie。

所有正文、账号及票均为合成测试数据；没有生产数据、真实模型请求或实际质量提升结论。新票由隔离夹具调用真实 `next_pair/vote` 产生，不直接写评分表，也不把这一步记作浏览器人工投票。

## 浏览器操作与结果

| 操作 | 观察结果 |
| --- | --- |
| 主管理员在页面创建甲、乙，分别授权 1 轮并启动 | 两个独立计划，候选 #1/#2；各有独立对照组，长篇 run 分别为 1/2、3/4 |
| 分别查看候选新票 | 均为 0/3，显示“等待双方全部章节的新票”，批准禁用 |
| 暂停甲 | 甲“已暂停/未启用”；乙仍“等待真人完成新票/已启用” |
| 恢复甲 | 甲恢复启用；原候选及调用累计保留 |
| 只为甲加入新票 | 3 个独立测试读者各完成双方 2 章，共 6 份配对投票；甲 3/3，成对差值 0.800，cycle selected |
| 页面批准甲并确认 | 显示“候选已批准，尚待明确启用”；未点击启用，数据库 `evolution_releases` 仍为 0 |
| 切到乙 | 乙仍 0/3、等待新票，批准禁用；没有复用甲的证据 |
| 退出并登录普通管理员 | 可查看甲 3/3 与两个计划；创建、启停、批准和正式启用均禁用 |
| 浏览器控制台 | error 列表为空 |

甲计划 ID：`fd825e07f841467c892c447f2478499d`，对照组 `dd6c8488f623455496f18c589dcd3c49`。乙计划 ID：`0d37d46514f54557b7c407bdacaab9b3`，对照组 `ea9d653cd4574583ae155da6d5afb4c7`。只读数据库核对：甲轮次 selected、乙 awaiting_readers；只有甲对照组有 3 位读者的 6 份新票。

计划状态仍可能在下次调度前显示“等待反馈或下一轮”；批准资格根据已选中轮次及新票证据判断，不改调度行为。此验收覆盖桌面页面和正常流程；不替代全仓发布门禁、生产 Drive/模型验证或已有后端权限安全回归。

## 自动回归

- `python -B -m unittest discover -s tests -p test_continuous_evolution.py`：11/11，通过，12.440 秒。包含旧运行没有 plan_id、计划运行能返回所属计划的兼容检查。
- `node --test tests/evolution-plans.test.cjs tests/continuous-evolution.test.cjs`：8/8，通过，含新票门槛、明确确认、只读权限、幂等提交、连点去重、单计划暂停、失败时移除旧控件、无候选时不请求、旧列表过滤。
- `node --test tests/model-evolution-admin.test.cjs tests/model-evolution-ops-docs.test.cjs`：4/4，通过。
- JS 语法和 `git diff --check`：通过。

## 截图

主管理员批准后仍需明确启用：

![甲已批准但未启用](evidence/evolution-plans/primary-approved.jpg)

乙仍等待自己的新票：

![乙零票](evidence/evolution-plans/second-plan-zero-votes.jpg)

普通管理员只读：

![普通管理员只读](evidence/evolution-plans/secondary-readonly.jpg)
