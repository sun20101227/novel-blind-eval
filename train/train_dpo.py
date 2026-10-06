"""第二步：DPO（偏好训练），学读者的选择：同一情境下，读者觉得更像人、更想读的那篇是 chosen。

  python train/merge_lora.py --lora outputs/sft/lora --out outputs/sft-merged
  python train/train_dpo.py --model outputs/sft-merged --data <数据目录>/train/<时间>/dpo.jsonl

为什么先合并：DPO 要拿一个“参考模型”做对照，防止越训越偏。在合并后的 SFT 模型上新加一层 LoRA 来训，
参考模型就是“关掉这层 LoRA 的 SFT 模型”，正是我们想要的。（直接接着 SFT 的 LoRA 训，参考模型会变成原始基座。）
没做 SFT 也可以直接在基座上做 DPO：--model 填基座。

DPO 比 SFT 更吃显存（要同时算 chosen 和 rejected），序列长度通常比 SFT 低一档。
学习率比 SFT 小两个数量级；beta 越大越保守（越不偏离 SFT 模型）。
数据只有几百对时 1 个 epoch 就够，多了容易学成少数几位读者的个人口味。
"""
import argparse

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="合并后的 SFT 模型目录（或基座）")
    ap.add_argument("--data", required=True, help="export-train 导出的 dpo.jsonl")
    ap.add_argument("--out", default="outputs/dpo")
    ap.add_argument("--max-len", type=int, default=6144)
    ap.add_argument("--max-prompt-len", type=int, default=4096)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--beta", type=float, default=0.1)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--rank", type=int, default=16)
    args = ap.parse_args()

    from cloud import prepare, callback
    cloud = prepare(args.out)
    from unsloth import FastLanguageModel, PatchDPOTrainer
    from datasets import load_dataset
    from trl import DPOConfig, DPOTrainer
    PatchDPOTrainer()

    model, tokenizer = FastLanguageModel.from_pretrained(
        args.model, max_seq_length=args.max_len, load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model, r=args.rank, lora_alpha=args.rank, lora_dropout=0.0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    ds = load_dataset("json", data_files=args.data, split="train").select_columns(["prompt", "chosen", "rejected"])
    print(f"偏好对 {len(ds)} 条")

    trainer = DPOTrainer(
        model=model,
        ref_model=None,                     # 用关掉 LoRA 的模型（也就是 SFT 模型）做参考
        processing_class=tokenizer,
        train_dataset=ds,
        callbacks=[callback(cloud)],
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
            save_total_limit=1,
            save_only_model=True,
            report_to="none",
        ),
    )
    trainer.train()
    model.save_pretrained(f"{args.out}/lora")
    tokenizer.save_pretrained(f"{args.out}/lora")
    print("训练成果已保存到 Google Drive：", cloud.publish(cloud.root))


if __name__ == "__main__":
    main()
