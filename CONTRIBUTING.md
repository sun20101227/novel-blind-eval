# 参与改进

欢迎任何形式的参与：

- **读文章打分：** 打开网站读就行。读的人越多，结论越可靠。
- **提交写法：** 在网站的"提交写法"页提交你觉得能写得更像人的调教方法，或者在已有写法的基础上改一改。
- **分析数据：** 从排行榜页下载公开数据，发现了规律，欢迎写成文章或提 issue 分享。
- **改代码：** 提 issue 或 pull request。

## 代码结构

```
run.py              启动入口和命令（serve / import / export-train / backup / export / info）
start.sh, START.bat 启动脚本（Linux / Windows）
novel_blind_eval/
  config.py         配置（全部来自环境变量 / .env）
  db.py             数据库表结构和工具函数
  server.py         网站本体：请求分发、登录会话、读者接口
  admin_http.py     管理接口 /api/admin/*，按业务分组
  cloud.py          Drive 存储：内存数据库，每次写入经云盘确认
  health.py         系统健康总览（容量、保存耗时、任务、预算、错误）
  llm.py            调用大模型、后台生成任务、起草 / 总结写法
  stats.py          排行榜、统计、读者偏好汇总
  textutil.py       文本清理、截取片段、禁用词
  novel.py          把小说导入成续写情境
  trainset.py       导出训练数据（SFT / DPO）
  seed.py           初始的情境和写法
static/             前端页面（纯 HTML + JS，没有构建步骤）
train/              训练脚本（在 GPU 机器上跑，需要 unsloth / trl；网站本身不需要）
docs/README.md      文档索引（使用与运维 / 设计与契约 / 验收记录）
docs/TRAINING.md    训练方法
tests/              测试（只用标准库，自带一个假的大模型接口）
```

## 约定

- 不引入第三方依赖，除非确实必要。这样任何人都能直接部署。
- 改动后跑一遍全部测试（需要 Python 3.12+ 和 Node 18+）：
  - Python：`python3 -B -m unittest discover -s tests`（Windows 用 `py -B -m unittest discover -s tests`）
  - 页面：`node --test tests/*.test.cjs`
  - 模型自进化发布门槛：`python3 -B tools/evolution_release_gate.py`
- 新增文档请登记到 `docs/README.md`，测试会检查。
- 界面文字用简体中文，说大白话。

## 下一步可以做的

- 用和真人判断最一致的 AI 评审先做初筛，减少需要真人读的文章数量
- 长篇测试：同一种写法连续写多章，看会不会慢慢变回 AI 腔
- 按题材、人称拆开看排行榜
- 判断质量控制：混入已知答案的文章，检查读者是否在认真读
