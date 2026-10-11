"""文本清理与截取：去掉 AI 回复里的客套话和格式痕迹、统一标点，并在句末截取片段。"""
import re

PREAMBLE = re.compile(r"^(好的|以下是|下面是|这是一篇|当然|根据(你|您)的(设定|要求|情境))")
POSTAMBLE = re.compile(r"^[（(]?(完|全文完|未完待续|待续|本章完)[)）]?$|^(希望|如果(你|您)|——完)")
END_PUNCT = "。！？…”」』）!?."


def nchars(t):
    return len(re.sub(r"\s", "", t or ""))


def strip_reasoning(text):
    """去掉推理模型的思考过程；被篇幅上限截断、没写完的 <think> 也去掉。"""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    return re.sub(r"<think>.*\Z", "", text, flags=re.S)


def clean(text):
    text = strip_reasoning(text)
    out = []
    for l in text.replace("\r\n", "\n").split("\n"):
        l = l.strip()
        l = re.sub(r"^#+\s*", "", l)
        l = re.sub(r"\*\*(.+?)\*\*", r"\1", l)
        if re.fullmatch(r"[-*_=\s]{3,}", l):
            continue
        if l:
            out.append(l)
    while out and PREAMBLE.search(out[0]):
        out.pop(0)
    while out and POSTAMBLE.search(out[-1]):
        out.pop()
    if len(out) > 1 and len(out[0]) <= 20 and not out[0].endswith(tuple(END_PUNCT)):
        out.pop(0)                                   # 去掉像标题的第一行
    return normalize("\n\n".join(out))


def normalize(t):
    """统一标点写法，避免读者靠半角标点、省略号写法这类表面差异认出来源。"""
    t = re.sub(r"\.{3,}|。{3,}", "……", t)
    t = re.sub(r"…+", "……", t)
    cjk = r"(?<=[\u4e00-\u9fff”’）])"
    for a, b in ((",", "，"), ("?", "？"), ("!", "！"), (":", "："), (";", "；")):
        t = re.sub(cjk + re.escape(a), b, t)
    t = re.sub(r"(?<=[\u4e00-\u9fff])[ \t\u3000]+(?=[\u4e00-\u9fff])", "", t)
    paras = []
    for p in t.split("\n\n"):
        k = [0]

        def q(_):
            k[0] += 1
            return "“" if k[0] % 2 else "”"
        paras.append(re.sub(r'"', q, p))
    return "\n\n".join(paras)


def excerpt(t, target):
    """按段落截取到大约 target 字，必要时在句末截断。"""
    out, n = [], 0
    for p in t.split("\n\n"):
        if n >= target * 0.9:
            break
        if n + nchars(p) > target * 1.2:
            cuts = [m.end() for m in re.finditer(r"[。！？…]+[”』」]?", p) if n + nchars(p[:m.end()]) <= target * 1.1]
            if cuts:
                out.append(p[:cuts[-1]])
            break
        out.append(p)
        n += nchars(p)
    return "\n\n".join(out)


def cut(t, limit):
    """从开头取不超过 limit 字，尽量在段落边界断开；第一段就超长时在句末断开。"""
    if nchars(t) <= limit:
        return t
    out, n = [], 0
    for p in t.split("\n\n"):
        k = nchars(p)
        if n + k > limit:
            if not out:
                cuts = [m.end() for m in re.finditer(r"[。！？…]+[”』」]?", p) if nchars(p[:m.end()]) <= limit]
                out.append(p[:cuts[-1]] if cuts else p[:limit])
            break
        out.append(p)
        n += k
    return "\n\n".join(out)


def tail_chars(text, n):
    """取末尾约 n 字，尽量从一段的开头起。"""
    if len(text) <= n:
        return text
    cut = text[-n:]
    i = cut.find("\n\n")
    return cut[i + 2:] if 0 <= i < len(cut) // 3 else cut


def find_quote(text, quote):
    """划线的句子必须真的在原文里。"""
    quote = (quote or "").strip()
    return bool(quote) and quote in text


# ---------- 禁用词（AI 套话）----------
# 词表存在 <数据目录>/banned_words.txt，一行一个，# 后面是注释。管理页面可以直接改。
# 写进提示词里的 {banned_words} 会被替换成这张表；排行榜会统计每种写法的禁用词密度。

DEFAULT_BANNED = """# 常见 AI 套话。一行一个；管理页面「禁用词」里可以改，也可以把读者常划的句子加进来。
眼中闪过一丝
嘴角勾起一抹
嘴角微微上扬
深吸一口气
不禁
仿佛
宛如
心中暗道
心中一凛
这一刻
与此同时
不由得
一丝不易察觉
倒吸一口凉气
空气仿佛凝固
注定
"""


def load_banned(path):
    from . import config
    if config.STORAGE_BACKEND == "drive":
        from . import db
        with db.connect() as c:
            text = db.get_meta(c, "banned_words")
        return parse_banned(DEFAULT_BANNED if text is None else text)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = DEFAULT_BANNED
    return parse_banned(text)


def parse_banned(text):
    words = []
    for line in text.splitlines():
        w = line.split("#", 1)[0].strip()
        if w and w not in words:
            words.append(w)
    return words


def banned_hits(text, words):
    return sum(text.count(w) for w in words)
