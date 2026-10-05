"""公共工具：路径、jsonl 读写、OpenAI 兼容接口调用、提示词模板、文本规范化。

只依赖标准库，Windows / Linux 通用。

数据目录（所有生成结果、盲评结果都存这里），优先级：
  环境变量 NOVEL_DATA_DIR  >  config.json 的 "data_dir"  >  项目下的 data/
相对路径按项目根目录解析。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
PROMPTS = ROOT / "prompts"


def _resolve_data_dir():
    d = os.environ.get("NOVEL_DATA_DIR")
    if not d and CONFIG_PATH.exists():
        d = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("data_dir")
    p = Path(d).expanduser() if d else ROOT / "data"
    return p if p.is_absolute() else (ROOT / p).resolve()


DATA = _resolve_data_dir()


# ---------- 配置 / IO ----------

def load_config():
    if not CONFIG_PATH.exists():
        raise SystemExit("缺少 config.json：复制 config.example.json 为 config.json 并填写")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path, rows):
    """先写临时文件再替换，避免写到一半中断导致数据损坏。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def append_jsonl(path, row):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------- LLM 调用（OpenAI 兼容：DeepSeek / vLLM / 其他） ----------

def chat(endpoint, messages, temperature=0.8, max_tokens=4096, retries=4):
    """endpoint: config 里的一个模型条目 {base_url, api_key_env, model, extra?}"""
    key = os.environ.get(endpoint.get("api_key_env", ""), "") or endpoint.get("api_key", "")
    body = {
        "model": endpoint["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    body.update(endpoint.get("extra", {}))
    req = urllib.request.Request(
        endpoint["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    last = None
    for i in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()
        except (urllib.error.URLError, KeyError, json.JSONDecodeError) as e:
            last = e
            time.sleep(2 ** i)
    raise RuntimeError(f"LLM 调用失败 {endpoint['model']}: {last}")


def parse_json_reply(text):
    """从模型回复里抠出 JSON（容忍 ```json 包裹）。"""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"回复里没有 JSON: {text[:200]}")
    return json.loads(m.group(0))


# ---------- 提示词模板（prompts/ 目录下的 .md 文件） ----------
# 文件格式：用 “### system” 和 “### user” 两个标题分段；占位符写成 {context} 这种形式。
# 写作提示词 prompts/write/*.md   可用占位符：{context} {beats} {target_chars} {banned_words}
# 润色提示词 prompts/polish/*.md  可用占位符：{context} {draft} {banned_words}

DEFAULT_WRITE_PROMPT = "v1_baseline"


def load_prompt(kind, name):
    path = PROMPTS / kind / f"{name}.md"
    if not path.exists():
        raise SystemExit(f"找不到提示词文件 {path}")
    text = path.read_text(encoding="utf-8")
    parts = re.split(r"^###\s*(system|user)\s*$", text, flags=re.M | re.I)
    sections = {parts[i].lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "user" not in sections:
        raise SystemExit(f"{path} 缺少 “### user” 段")
    return sections


def fill(template, **values):
    for k, v in values.items():
        template = template.replace("{" + k + "}", str(v))
    return template


def render_prompt(kind, name, **values):
    sec = load_prompt(kind, name)
    msgs = []
    if sec.get("system"):
        msgs.append({"role": "system", "content": fill(sec["system"], **values)})
    msgs.append({"role": "user", "content": fill(sec["user"], **values)})
    return msgs


def load_banned_words():
    path = PROMPTS / "banned_words.txt"
    if not path.exists():
        return []
    words = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            words.append(line)
    return words


def banned_hits(text, words):
    return {w: text.count(w) for w in words if w in text}


def build_write_messages(context, beats, target_chars, prompt=DEFAULT_WRITE_PROMPT):
    return render_prompt("write", prompt, context=context, beats=beats, target_chars=target_chars,
                         banned_words="、".join(load_banned_words()))


def build_polish_messages(context, draft, prompt):
    return render_prompt("polish", prompt, context=context, draft=draft,
                         banned_words="、".join(load_banned_words()))


BEATS_PROMPT = """下面是一部小说的某一章。请用 3-5 条简短要点概括本章发生了什么（谁、做了什么、结果），
只写剧情事实，不写文风、不写评价，每条不超过 30 字。只输出要点列表，每行以“- ”开头。

【章节】
{chapter}"""


def build_beats_messages(chapter_text):
    return [{"role": "user", "content": BEATS_PROMPT.format(chapter=chapter_text)}]


JUDGE_PROMPT = """你是资深网文编辑。下面是同一段前文之后的两个续写版本 A 和 B，其中可能有真人写的，也可能有 AI 写的。

【前文（节选）】
{context}

【版本 A】
{a}

【版本 B】
{b}

请判断并只输出 JSON：
{{
  "ai_guess": "A" 或 "B" 或 "both" 或 "neither",   // 你认为哪篇是 AI 写的
  "prefer": "A" 或 "B" 或 "tie",                   // 作为读者更想继续读哪篇
  "tells": [{{"side": "A|B", "quote": "原文片段", "why": "为什么像 AI / 为什么差"}}],
  "reason": "一句话总结"
}}"""


def build_judge_messages(context, a, b):
    return [{"role": "user", "content": JUDGE_PROMPT.format(context=context, a=a, b=b)}]


# ---------- 文本规范化 ----------
# 盲评时两篇必须格式一致，否则评审看的是格式而不是文笔。

_HALF2FULL = {",": "，", "?": "？", "!": "！", ":": "：", ";": "；"}
_CJK = r"[一-鿿]"
_NOISE_LINES = re.compile(
    r"(求月票|求推荐|求收藏|求订阅|月票|推荐票|作者的话|PS[:：]|ps[:：]|本章完|未完待续|加更|打赏|"
    r"请假|更新时间|字数[:：])"
)


def normalize_text(text):
    text = text.replace("\r\n", "\n").replace("　", " ")
    for h, f in _HALF2FULL.items():
        text = re.sub(f"(?<={_CJK}){re.escape(h)}|{re.escape(h)}(?={_CJK})", f, text)
    text = re.sub(r'"([^"\n]*)"', r"“\1”", text)
    paras = [p.strip() for p in text.split("\n")]
    paras = [p for p in paras if p and not _NOISE_LINES.search(p)]
    return "\n".join(paras)


def trim_to_chars(text, limit):
    """在段落边界截断到不超过 limit 字（至少保留一段）。"""
    out, n = [], 0
    for p in text.split("\n"):
        if out and n + len(p) > limit:
            break
        out.append(p)
        n += len(p)
    return "\n".join(out)


def tail_chars(text, n):
    """取末尾约 n 字，从段落开头起。"""
    if len(text) <= n:
        return text
    cut = text[-n:]
    i = cut.find("\n")
    return cut[i + 1:] if 0 <= i < len(cut) // 3 else cut
