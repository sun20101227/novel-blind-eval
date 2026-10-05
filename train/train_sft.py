"""第一阶段：SFT 学文风（在租的 GPU 上跑）。

  pip install -U unsloth trl datasets
  python train/train_sft.py --model <Qwen3.8-27B 的 HF 仓库名> --data data/train/sft.jsonl

显存参考：27B + QLoRA(4bit) + 序列 10K，建议 80G（A100/H100）；48G 卡把 --max-len 降到 6144。
上线前先确认：
  1. 模型仓库名和 unsloth 加载类：以 unsloth 文档的 Qwen3.8 页面为准，若是多模态
     checkpoint 可能要用 FastModel / FastVisionModel 替代 FastLanguageModel。
  2. 聊天模板不插入思考段落；如插入，在 apply_chat_template 里关闭思考（参数名以模型卡为准）。
"""
import argparse

from unsloth import FastLanguageModel  # 必须在 trl/transformers 之前导入
from datasets import load_dataset
from trl import SFTConfig, SFTTrainer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default="data/train/sft.jsonl")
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
    split = ds.train_test_split(test_size=min(200, len(ds) // 20), seed=42)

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
            eval_strategy="steps",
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
