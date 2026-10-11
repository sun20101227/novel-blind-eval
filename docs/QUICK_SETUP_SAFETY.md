# 快速配置：测试通过后切换默认、两阶段复用分组

基线：`origin/main` 的 `028b6bb`（2.6.13）。功能分支：`codex/quick-setup-safety`。本次不修改版本、标签、Release 或主线；原工作区未提交文件不动。

## 修复行为

- 快速配置先保存候选绑定，在数据库锁外测试，成功后才更新默认用途。首次绑定也不会提前设置生成路由或启用模型注册表。失败保留原默认用途，候选仍可在模型服务中检查、重试或删除。
- 测试前后及最终路由写入前复核模型快照、分组修订、启停/删除和目录资格；过期测试不写成成功。默认用途使用持久修订号检测并发编辑，包括先改动再恢复原值的情况。发生冲突时明确提示重试，不覆盖另一请求。
- 同分组、模型和协议的已有绑定直接复用，优先保留当前生成默认；不重写名称、参数、版本或启停状态。两个并发配置可共用同一绑定，只有一个请求完成路由切换。各请求仍可能各发一次人工触发的测试调用，本次未增加跨请求模型调用去重。
- 复用相同地址和密钥不轮换凭据或另建分组。显式更换密钥、地址或协议时保存为独立候选分组，失败不会破坏正在使用的旧分组；新地址必须重新提供密钥，不能携带旧地址的已保存密钥。普通模型管理页的分组编辑行为保持原有契约。
- 快速配置自己同步取得目录，不再同时启动一次冗余的后台发现任务。
- 页面第二次及后续提交始终发送已保存的 `group_id`。服务器确认保存分组后清除本次密钥输入；请求期间新输入的值保留。成功后保留分组身份，重复点击复用现有配置。页面结构、CSS 和风格不改，仅调整步骤说明与状态处理。

## 验证

所有凭据、模型返回和 Drive 均为合成数据；HTTP 验收只连接本机临时服务。

1. 总控原样 `audit_2612_probes.py` 的 `Audit.test_failed_quick_setup_keeps_working_generation_route`、`audit_2612_ui.cjs` 均复现失败；修复后各自通过。Python 用 `runpy.run_path` 执行外部脚本，以当前功能工作区为 import 根，避免误导入总控工作区。原脚本只读，未修改。
2. Python 定向四模块共 **45/45**，零跳过，53.817 秒：`test_quick_setup_safety`、`test_setup_and_recovery`、`test_model_groups`、`test_model_http_safety`。新增安全测试 14 项，包括真实两阶段 HTTP、测试中另一线程修改路由、同分组并发配置、参数/凭据/停用/删除/目录变更和首次失败。
3. 最后补充“同模型多绑定优先复用当前默认”后，强化的参数与复用测试 **1/1** 再次通过；不重复无关传输测试。
4. Node 全部 **152/152**，零跳过。其中快速配置 **5/5**，测试表单值会随第一步清空及第二步选模型真实变化，覆盖两次提交、成功后重复、失败改密钥、异步编辑保护与连续点击，不只检查第一步请求。
5. `git diff --check`、JavaScript/Python 语法检查通过。无 schema 变更；新路由修订写入现有 meta 表。

可复验命令（仓库根目录；先将根目录和 `tests` 加入 `PYTHONPATH`）：

```text
python -m unittest test_quick_setup_safety test_setup_and_recovery test_model_groups test_model_http_safety -v
node --test tests/*.test.cjs
```

原始本地日志：`outputs/quick-setup-regression.log`、`outputs/quick-setup-node.log`。前端状态测试使用 VM 和表单替身，另有后端真实本地 HTTP；没有把它们宣称为完整浏览器视觉验收。未跑整仓 Python 发布门禁、真实模型或生产服务；最终组合、发布及部署由总控负责。

## 固定独立验收

快速配置候选 **63e883d1b7a9b4fc29c6c08e28bca4138add9497**，独立验收 **8032260b307e5473e1d5c7c20b70331049b4e472**（`codex/release-audit-regressions`）。原样导出并运行 `WireAndSetup.test_failed_quick_setup_keeps_all_working_routes`：Python **1/1**；`release-audit-setup.test.cjs`：Node **1/1**。没有修改独立断言，测试仅使用合成模型和临时 HTTP。

后续管理员网页密钥接入独立记录在 [ADMIN_KEY_WEB_ACCESS.md](ADMIN_KEY_WEB_ACCESS.md)，不改变本提交的模型测试和路由安全行为。
