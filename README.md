# 小说盲评平台

把真人原文和不同提示词写出的 AI 续写混在一起盲评，用数据回答“哪版提示词更好、AI 哪里露馅”，再据此迭代提示词。

**当前阶段：提示词优化。** 模型训练暂缓，相关代码保留在 `train/` 和 `nbe.py export`。

- 纯 Python 标准库，**Windows 和 Linux 通用**，不用装任何依赖（Python 3.10+）。
- 所有数据（切好的书、生成结果、盲评结果、报告）都存在**一个可指定的数据目录**里。

## 提示词优化循环

```
          ┌──────────────────────────────────────────────────────┐
          ▼                                                      │
prompts/write/*.md ──generate──▶ 同一位置：真人 + 各版提示词的 AI 续写      │
                                         │                       │
                                   serve（群友盲评）              │
                                         │                       │
                                   report：识破率 / 互评胜率 / 露馅句   │
                                         │                       │
                                   suggest：LLM 起草下一版提示词 ───┘
                                   （人看过、改过，再加进 config）
```

## 快速开始

```bash
cp config.example.json config.json   # Windows: copy config.example.json config.json
```

编辑 `config.json`：`data_dir` 设成数据目录，`eval_token` 设一个评审口令，再填上模型名。API Key 放在环境变量里：

```bash
# Linux
export DEEPSEEK_API_KEY=sk-xxx
# Windows（设置后重开终端生效）
setx DEEPSEEK_API_KEY sk-xxx
```

把小说 txt 放进 `<数据目录>/raw/`（一本一个文件，文件名就是书名），然后：

```bash
python nbe.py info                         # 确认数据目录和生成器
python nbe.py prepare --eval-ratio 0.2     # 切章，划出评测书
python nbe.py generate --split eval --n 100
python nbe.py serve                        # 群友打开 http://<IP>:8765 盲评
python nbe.py report                       # 看各提示词的胜率、识破率、露馅句
python nbe.py suggest --generator ds-v2    # 起草下一版提示词
```

## 数据目录

优先级：环境变量 `NOVEL_DATA_DIR` > `config.json` 的 `data_dir` > 项目下的 `data/`。相对路径按项目根目录解析。

```
<数据目录>/
├── raw/                 放小说 txt（自己准备）
├── books/               切好的章节 + index.json（训练/评测划分）
├── beats/               每章反推出的剧情要点（缓存）
├── gen/eval.jsonl       评测集：每个位置的真人原文 + 各生成器版本
├── eval/judgments.jsonl 盲评结果（每次提交一行，追加写入）
├── eval/llm_judgments.jsonl   LLM 评审结果（report --llm）
└── reports/             每次 report 生成的 Markdown 报告
```

备份只需要拷贝整个数据目录。数据目录在 `.gitignore` 里，不会进仓库。

## 怎么改提示词

- **写作提示词**：`prompts/write/*.md`，用 `### system` 和 `### user` 两个标题分段。可用占位符：`{context}` `{beats}` `{target_chars}` `{banned_words}`。
- **润色提示词**：`prompts/polish/*.md`，写完初稿后再改一遍文字。可用占位符：`{context}` `{draft}` `{banned_words}`。
- **禁用词表**：`prompts/banned_words.txt`。生成时会填进提示词；`report` 会统计每个生成器的禁用词密度。

**不要直接改已经评过的提示词文件**，否则旧的评审数据就对不上了。复制一份改名再改，然后在 `config.json` 的 `generators` 里加一条：

```json
{"name": "ds-v3", "endpoint": "deepseek", "prompt": "v3_xxx", "polish_prompt": "p1_deai", "max_banned": 3, "versions": 1}
```

再运行一次 `generate`，**已有的评测位置会自动补上新版本**。服务器不用重启，新的配对会自动加入盲评。

## 盲评配对

| 类型 | 内容 | 用途 |
|---|---|---|
| human_vs_ai | 真人 vs 某版提示词 | 识破率、“更爱真人”比例 |
| cross | 提示词 A vs 提示词 B | **互评胜率：比较两版提示词最直接的指标** |

每对最多由 3 个人评，同一个人不会重复评同一对。

## 部署

**Windows 本地**：双击 `start_eval.bat`，或者运行 `start_eval.bat --port 8765`。

**Linux 服务器**：

```bash
git clone https://github.com/sun20101227/novel-blind-eval.git /opt/novel-blind-eval
cd /opt/novel-blind-eval && cp config.example.json config.json && vi config.json
./start_eval.sh --port 8765              # 前台试运行
# 开机自启：见 deploy/nbe-eval.service 顶部说明
```

服务器只需要 `gen/eval.jsonl` 就能提供盲评。生成可以在本地做，再把数据目录同步到服务器；也可以直接在服务器上生成。记得在防火墙或安全组里开放端口，**并且一定要设置 `eval_token`**。

## 文本来源

本项目**不包含任何爬取代码**。优先用群友自己纯手写的作品；用他人作品时只在本地做研究，不公开数据集。
