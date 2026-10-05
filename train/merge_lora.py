"""把 LoRA 合并进基座，存成完整的 16 位模型：给 DPO 接着训练，或者给 vLLM 起服务。

  python train/merge_lora.py --lora models/sft-lora --out outputs/sft-merged

合并时按 16 位加载基座，显存 / 内存大约要 参数量 × 2 GB（27B 约 54G）。
合并成果自动上传 Google Drive，校验后清理本地文件；仍需要一次完整合并的临时空间。
"""
import argparse

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lora", required=True, help="train_sft.py / train_dpo.py 输出的 LoRA 目录")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-len", type=int, default=10240)
    args = ap.parse_args()
    from cloud import prepare
    cloud = prepare(args.out)
    from unsloth import FastLanguageModel
    model, tokenizer = FastLanguageModel.from_pretrained(args.lora, max_seq_length=args.max_len, load_in_4bit=False)
    model.save_pretrained_merged(args.out, tokenizer, save_method="merged_16bit")
    print("合并模型已保存到 Google Drive：", cloud.publish(cloud.root))


if __name__ == "__main__":
    main()
