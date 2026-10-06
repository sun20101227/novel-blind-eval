"""第一步：SFT（监督微调），学真人的文笔，并把优化好的提示词“蒸馏”进模型。在租的 GPU 上跑。

  pip install -r train/requirements.txt
  python train/train_sft.py --model <基座模型的 HF 仓库名或本地目录> --data <数据目录>/train/<时间>/sft.jsonl

数据来自 python run.py export-train。只想用某一种来源时加 --origin book（真人章节）或 --origin distill（高分 AI 文章）。
验证集按书整本留出（见 holdout.py），同一本书不会一半训练一半验证；只有一本书时没有独立的验证集，
可以用 --eval-data 另给一本书导出的 sft.jsonl。验证 loss 只是训练过程的参考，写得好不好以擂台盲测为准。
显存参考：27B 左右 + QLoRA(4bit) + 序列 10K，建议 80G（A100/H100）；48G 卡把 --max-len 降到 6144。先用 7B～14B 跑通流程。
上线前先确认：
  1. 模型能用 unsloth 的 FastLanguageModel 加载（多模态 checkpoint 可能要换成 FastModel，以 unsloth 文档为准）。
  2. 聊天模板不插入思考段落（<think>）；如插入，在模板里关掉思考（参数名以模型卡为准）。
训练检查点和最终 LoRA 自动上传 Google Drive，校验后清理本地文件。先配置 DRIVE_*，见 docs/ACCOUNTS-CLOUD.md。
接着做 DPO 前，用 python -m novel_blind_eval.drive_backup 下载 LoRA，再用 merge_lora.py 合并成完整模型。
"""
import argparse
from collections import Counter

from holdout import eval_groups, group_of


def _groups(ds):
    cols = [c for c in ("group", "source") if c in ds.column_names]
    return [group_of(r) for r in ds.select_columns(cols)]


def split_by_book(ds, ev, max_eval):
    """返回 (训练集, 验证集)。ev 是另给的验证数据，没给就从 ds 里整本书留出。
    验证集里出现的书一条也不进训练（留出的书里没抽进验证集的那些也不进）。没有独立验证集时验证集是 None。"""
    groups = _groups(ds)
    if ev is not None:
        held = set(_groups(ev))
    else:
        held = eval_groups(Counter(groups))
        if not held:
            print("只有一个来源组（一本书），没有独立的验证集：验证 loss 只能说明这本书里的章节学得怎样，"
                  "说明不了换一本书会不会写。要看这一点，用 --eval-data 另给一本书导出的数据。")
            return ds, None
        ev = ds.select([i for i, g in enumerate(groups) if g in held])
    ds = ds.select([i for i, g in enumerate(groups) if g not in held])
    if len(ev) > max_eval:
        ev = ev.shuffle(seed=42).select(range(max_eval))
    print(f"验证集：{'、'.join(sorted(held))}，共 {len(ev)} 条（这些书不进训练）")
    return ds, ev


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", required=True, help="export-train 导出的 sft.jsonl")
    ap.add_argument("--origin", default="", help="只用这几种来源，逗号分隔：book,distill；默认全用")
    ap.add_argument("--eval-data", default="", help="另给的验证数据（比如单独留出的一本书导出的 sft.jsonl）；不给就从 --data 里按书留出")
    ap.add_argument("--max-eval", type=int, default=200, help="验证集最多几条")
    ap.add_argument("--out", default="outputs/sft")
    ap.add_argument("--max-len", type=int, default=10240)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--rank", type=int, default=32)
    args = ap.parse_args()

    from cloud import prepare, callback
    cloud = prepare(args.out)
    from unsloth import FastLanguageModel  # 必须在 trl/transformers 之前导入
    from datasets import load_dataset
    from trl import SFTConfig, SFTTrainer

    model, tokenizer = FastLanguageModel.from_pretrained(
        args.model, max_seq_length=args.max_len, load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model, r=args.rank, lora_alpha=args.rank, lora_dropout=0.0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    keep = set(args.origin.split(",")) if args.origin else None

    def load(f):
        d = load_dataset("json", data_files=f, split="train")
        return d.filter(lambda r: r["origin"] in keep) if keep else d
    train_ds, eval_ds = split_by_book(load(args.data), load(args.eval_data) if args.eval_data else None, args.max_eval)
    # prompt/completion 格式：TRL 只在 completion（正文）上算 loss
    train_ds = train_ds.select_columns(["prompt", "completion"])
    eval_ds = eval_ds.select_columns(["prompt", "completion"]) if eval_ds is not None else None
    n_eval = len(eval_ds) if eval_ds is not None else 0
    print(f"训练 {len(train_ds)} 条，验证 {n_eval} 条")

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=train_ds,
        eval_dataset=eval_ds,
        callbacks=[callback(cloud)],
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
