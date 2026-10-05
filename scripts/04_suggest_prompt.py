"""根据盲评反馈，让 LLM 起草下一版写作提示词（只起草，由人决定用不用）。

  python nbe.py suggest --generator ds-v2

做的事：
  1. 收集该生成器在盲评中被划出的露馅句和点评，以及它输掉的对局；
  2. 把当前提示词 + 这些反馈 + 互评中赢过它的生成器的提示词交给 LLM，让它改写；
  3. 新提示词存为 prompts/write/<原名>_r<N>.md，不覆盖原文件；
  4. 列出还不在禁用词表里的高频露馅片段，供人工挑选加入 prompts/banned_words.txt。

之后：在 config.json 的 generators 里加一条用新提示词的生成器 → generate → 盲评 → report 看胜率。
"""
import argparse
import re
from collections import Counter

from common import (
    DATA, PROMPTS, chat, load_banned_words, load_config, read_jsonl,
)

SUGGEST_PROMPT = """你是提示词工程师，负责优化一个“续写网络小说章节”的提示词。目标：让 AI 写的章节在盲评中更难被认出、读者更想读。

【当前提示词文件】
{current}

【盲评中读者对这个提示词产出的文字划出的问题（引用 + 点评）】
{tells}

【在直接对比中赢过它的另一版提示词（供参考，可借鉴其做法）】
{rival}

请输出修改后的完整提示词文件，要求：
- 保持同样的文件格式：第一行是 <!-- 说明本版改了什么 --> 注释，然后是 “### system” 和 “### user” 两段。
- 必须保留占位符 {{context}} {{beats}} {{target_chars}} {{banned_words}}，原样写出，不要填内容。
- 针对上面反馈里反复出现的问题做具体修改，不要堆砌空泛的要求（“文笔优美”“生动形象”这类没用）。
- 提示词总长度不要超过当前版本的 1.5 倍。
只输出文件内容，不要任何解释。"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--generator", required=True, help="config 里 generators 的 name")
    ap.add_argument("--max-tells", type=int, default=60)
    args = ap.parse_args()

    cfg = load_config()
    gens = {g["name"]: g for g in cfg["generators"]}
    if args.generator not in gens:
        raise SystemExit(f"config 里没有生成器 {args.generator}，可选: {', '.join(gens)}")
    g = gens[args.generator]
    prompt_name = g.get("prompt", "v1_baseline")
    current = (PROMPTS / "write" / f"{prompt_name}.md").read_text(encoding="utf-8")

    judgments = read_jsonl(DATA / "eval" / "judgments.jsonl")
    tells, quotes = [], Counter()
    rival_wins = Counter()
    for j in judgments:
        sides = {"A": j["a_source"], "B": j["b_source"]}
        if args.generator not in sides.values():
            continue
        for t in j.get("tells", []):
            if sides.get(t.get("side")) == args.generator:
                q = t.get("quote", "").strip()
                tells.append(f"- “{q[:80]}” {t.get('comment', '')}".rstrip())
                if 2 <= len(q) <= 20:
                    quotes[q] += 1
        if j.get("comment"):
            tells.append(f"- （总体点评）{j['comment']}")
        w = sides.get(j.get("prefer"))
        if w and w != args.generator and w != "human":
            rival_wins[w] += 1
    if not tells:
        raise SystemExit(f"{args.generator} 还没有收到任何划句或点评，先多评一些")

    rival = "（暂无）"
    if rival_wins:
        best = rival_wins.most_common(1)[0][0]
        rp = gens.get(best, {}).get("prompt")
        if rp and (PROMPTS / "write" / f"{rp}.md").exists():
            rival = f"生成器 {best}（赢了 {rival_wins[best]} 次）：\n" + \
                    (PROMPTS / "write" / f"{rp}.md").read_text(encoding="utf-8")

    ep = cfg["endpoints"][cfg["judge_model"]]
    reply = chat(ep, [{"role": "user", "content": SUGGEST_PROMPT.format(
        current=current, tells="\n".join(tells[-args.max_tells:]), rival=rival)}],
        temperature=0.4, max_tokens=3000)
    reply = re.sub(r"^```\w*\n|\n```$", "", reply.strip())

    missing = [p for p in ("{context}", "{beats}", "{target_chars}") if p not in reply]
    base = re.sub(r"_r\d+$", "", prompt_name)
    n = 1
    while (PROMPTS / "write" / f"{base}_r{n}.md").exists():
        n += 1
    out = PROMPTS / "write" / f"{base}_r{n}.md"
    out.write_text(reply + "\n", encoding="utf-8")

    print(f"新提示词已保存: {out}")
    if missing:
        print(f"⚠ 新提示词缺少占位符 {missing}，请手动补上再用")
    print(f"\n加进 config.json 的 generators 试一试：\n"
          f'  {{"name": "{g["endpoint"]}-{base}_r{n}", "endpoint": "{g["endpoint"]}", '
          f'"prompt": "{base}_r{n}", "versions": 1}}')

    known = set(load_banned_words())
    cand = [(q, c) for q, c in quotes.most_common(30) if q not in known and c >= 2]
    if cand:
        print("\n禁用词候选（被划 ≥2 次、还不在 banned_words.txt 里）：")
        for q, c in cand:
            print(f"  {c:3d}  {q}")


if __name__ == "__main__":
    main()
