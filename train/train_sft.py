"""第一步：SFT（监督微调），学真人的文笔，并把优化好的提示词“蒸馏”进模型。在租的 GPU 上跑。

  pip install -r train/requirements.txt
  python train/train_sft.py --model <基座模型的 HF 仓库名或本地目录> --data <数据目录>/train/<时间>/sft.jsonl

数据来自 python run.py export-train。只想用某一种来源时加 --origin book（真人章节）或 --origin distill（高分 AI 文章）。
显存参考：27B 左右 + QLoRA(4bit) + 序列 10K，建议 80G（A100/H100）；48G 卡把 --max-len 降到 6144。先用 7B～14B 跑通流程。
上线前先确认：
  1. 模型能用 unsloth 的 FastLanguageModel 加载（多模态 checkpoint 可能要换成 FastModel，以 unsloth 文档为准）。
  2. 聊天模板不插入思考段落（<think>）；如插入，在模板里关掉思考（参数名以模型卡为准）。
训练完的 LoRA 在 <out>/lora。接着做 DPO 前，先用 merge_lora.py 合并成完整模型。
"""
import argparse

from unsloth import FastLanguageModel  # 必须在 trl/transformers 之前导入
from datasets import load_dataset
from trl import SFTConfig, SFTTrainer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", required=True, help="export-train 导出的 sft.jsonl")
    ap.add_argument("--origin", default="", help="只用这几种来源，逗号分隔：book,distill；默认全用")
    ap.add_argument("--out", default="outputs/sft")
    ap.add_argument("--max-len", type=int, default=10240)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--rank", type=int, default=32)
    args = ap.parse_args()

    model, tokenizer = FastLanguageModel.from_pretrained(
        args.model, max_seq_length=args.max_len, load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model, r=args.rank, lora_alpha=args.rank, lora_dropout=0.0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    ds = load_dataset("json", data_files=args.data, split="train")
    if args.origin:
        keep = set(args.origin.split(","))
        ds = ds.filter(lambda r: r["origin"] in keep)
    # prompt/completion 格式：TRL 只在 completion（正文）上算 loss
    ds = ds.select_columns(["prompt", "completion"])
    n_eval = min(200, len(ds) // 20)
    split = ds.train_test_split(test_size=n_eval, seed=42) if n_eval else {"train": ds, "test": None}
    print(f"训练 {len(split['train'])} 条，验证 {n_eval} 条")

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=split["train"],
        eval_dataset=split["test"],
        args=SFTConfig(
            output_dir=args.out,
            max_length=args.max_len,
            num_train_epochs=args.epochs,
            learning_rate=args.lr,
            lr_scheduler_type="cosine",
            warmup_ratio=0.03,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=16,
            bf16=True,
            logging_steps=10,
            eval_strategy="steps" if n_eval else "no",
            eval_steps=200,
            save_steps=200,
            save_total_limit=3,
            report_to="none",
        ),
    )
    trainer.train()
    model.save_pretrained(f"{args.out}/lora")
    tokenizer.save_pretrained(f"{args.out}/lora")
    print(f"LoRA 已保存到 {args.out}/lora")


if __name__ == "__main__":
    main()
