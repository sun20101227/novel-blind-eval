# 小说盲评 + Qwen3.8 专训

用“真人原文 vs AI 续写”的盲评，衡量 AI 离真人还有多远（识破率），并把评审结果变成训练数据（SFT → DPO）。

```
data/raw/*.txt ──01_prepare──▶ 切章，按书划分 train / eval
                                   │
             ┌─────────────────────┴──────────────────────┐
         train 书                                      eval 书（考卷，永不训练）
             │                                            │
  02_generate --beats-only                     02_generate --split eval
  02_generate --split train                               │
             │                                    serve_eval.py（群友盲评）
             │                                            │
             │                                    03_judge.py（识破率 / LLM 评审一致率）
             └──────────────▶ 04_export.py ◀──────────────┘
                                   │
                    train_sft.py ──▶ train_dpo.py（租 GPU）
                                   │
                新模型加入 config 的 generators ──▶ 下一轮盲评
```

## 文本来源

把小说放进 `data/raw/`，一本一个 txt，文件名就是书名。本项目**不包含任何爬取代码**。
- 优先用群友自己**纯手写**的作品（有 AI 参与写的章节不能当“真人样本”）。
- 用他人作品时，只在本地做研究，**数据集和模型都不要公开或商用**。
- 最少需要：评测书 3–5 本；训练书一种文风 300 万–1000 万字。

## 运行

本机只需要 Python 3.10+，不依赖第三方包。生成和评审都走 OpenAI 兼容 API。

```bash
cp config.example.json config.json      # 填模型名；API Key 放环境变量
python scripts/01_prepare.py --eval-ratio 0.2
python scripts/02_generate.py --split eval --n 100
python scripts/serve_eval.py            # 群友打开 http://<本机IP>:8765 盲评
python scripts/03_judge.py              # LLM 评审 + 报告：识破率、一致率、禁用词候选
python scripts/02_generate.py --split train --beats-only
python scripts/02_generate.py --split train --n 2000
python scripts/04_export.py             # → data/train/sft.jsonl, dpo.jsonl
```

在租的 GPU 上：

```bash
pip install -U unsloth trl datasets
python train/train_sft.py --model <Qwen3.8-27B 仓库名>
python train/train_dpo.py --model outputs/sft/lora
```

训练完用 vLLM 部署，把它作为新的 generator 写进 `config.json`，再用**新的评测位置**跑一轮盲评（`02_generate.py --split eval --n 200` 会在已有位置之外追加新位置），看识破率有没有下降。

## 需要人工确认的点

- **`config.json` 里的模型名**：DeepSeek 的当前模型名以官方文档为准；Qwen3.8 关闭思考模式的参数，以模型卡和 vLLM 文档为准。
- **Qwen3.8-27B 的 HF 仓库名和 unsloth 加载类**：见 `train/train_sft.py` 顶部说明。
- **章节切分正则**（`01_prepare.py` 的 `CHAPTER_RE`）：遇到不按“第X章”分章的书要改。
- **评测集污染**：盲评中“AI vs AI”的配对会进入 DPO 训练，这些位置在下一轮里不要再拿来算识破率。

## 盲评数据怎么用

| 数据 | 去处 |
|---|---|
| 识破率、更爱真人比例 | 每一轮的考核指标，比较不同提示词和模型 |
| AI vs AI 的人工偏好 | DPO（`origin=ai_vs_ai_human_pref`），最有价值 |
| 训练书的真人原文 vs AI | DPO（`origin=human_vs_ai`），量大、免人工 |
| 标记的露馅片段 | `03_judge.py` 汇总为禁用词候选，用来改提示词 |
| LLM 评审与人工一致率 | ≥75% 后，评审可以接管“生成 N 篇选 1 篇”和自动造配对 |
