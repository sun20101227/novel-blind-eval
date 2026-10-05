"""第二阶段：在 SFT 的 LoRA 基础上做 DPO，用盲评配对修细节。

  python train/train_dpo.py --model outputs/sft/lora --data data/train/dpo.jsonl

DPO 比 SFT 更吃显存（要同时算 chosen/rejected 两条），序列长度通常要比 SFT 再降一档。
学习率比 SFT 小两个数量级，beta 越大越保守（越不偏离 SFT 模型）。
"""
import argparse

from unsloth import FastLanguageModel, PatchDPOTrainer
from datasets import load_dataset
from trl import DPOConfig, DPOTrainer

PatchDPOTrainer()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="SFT 输出的 LoRA 目录")
    ap.add_argument("--data", default="data/train/dpo.jsonl")
    ap.add_argument("--out", default="outputs/dpo")
    ap.add_argument("--max-len", type=int, default=8192)
    ap.add_argument("--max-prompt-len", type=int, default=4096)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--beta", type=float, default=0.1)
    ap.add_argument("--epochs", type=float, default=1.0)
    args = ap.parse_args()

    # 从 SFT 的 LoRA 继续训练；ref_model=None 时以关掉 LoRA 的模型作参考
    model, tokenizer = FastLanguageModel.from_pretrained(
        args.model, max_seq_length=args.max_len, load_in_4bit=True,
    )

    ds = load_dataset("json", data_files=args.data, split="train").remove_columns(["origin"])

    trainer = DPOTrainer(
        model=model,
        ref_model=None,
        processing_class=tokenizer,
        train_dataset=ds,
        args=DPOConfig(
            output_dir=args.out,
            beta=args.beta,
            max_length=args.max_len,
            max_prompt_length=args.max_prompt_len,
            num_train_epochs=args.epochs,
            learning_rate=args.lr,
            lr_scheduler_type="cosine",
            warmup_ratio=0.05,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=16,
            bf16=True,
            logging_steps=10,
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
