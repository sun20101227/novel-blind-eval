"""公开试用和共创权益：把一次体验接到评价、上传和后续迭代上。"""
import hashlib

from . import config, db, llm, textutil


VERSION = "condition-v1"

SYSTEM = """你是小说编辑和改写作者，负责把一段 AI 初稿改成适合真人阅读的小说正文。
你的目标不是把文字写得华丽，而是让人物有具体反应，让对话像人在当下说话，让细节来自眼前的处境，
让节奏有快慢。保留原文的故事事实、人物关系、叙事视角和大致长度，不要凭空添加关键剧情。

请主动检查并改掉常见的 AI 痕迹：抽象总结代替现场、连续解释情绪、整齐的排比、空泛的环境描写、
没有信息量的动作、人物说话过于完整，以及“眼中闪过一丝”“不禁”“仿佛”等套话。
不要输出标题、说明、修改记录或“以下是正文”，只输出改写后的小说正文。"""


def build_messages(source, genre=""):
    genre_line = f"题材提示：{genre}\n\n" if genre else ""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": (
            genre_line + "请按上面的条件改写下面这段原文。先在脑中完成检查，直接输出最终正文。"
            "\n\n【原文开始】\n" + source + "\n【原文结束】"
        )},
    ]


def transform(source, genre=""):
    """执行初版条件算法。完整稿保存在试用记录里，前端只按权益展示。"""
    out = textutil.clean(llm.chat(
        build_messages(source, genre),
        temperature=0.65,
        max_tokens=max(1200, int(config.TRIAL_OUTPUT_CHARS * 1.8)),
    ))
    if textutil.nchars(out) < 80:
        raise llm.LLMError("模型返回的内容太短，请换一段文字再试")
    return out


def reward(c, participant_id):
    """权益只由可审计的行为计算，避免在浏览器里保存或伪造解锁状态。"""
    ratings = c.execute(
        "SELECT COUNT(*) n FROM judgments j JOIN texts t ON t.id=j.text_id "
        "JOIN variants v ON v.id=t.variant_id WHERE j.participant_id=? AND j.fast=0 AND t.archived=0 AND " + db.pool(c),
        (participant_id,)
    ).fetchone()["n"]
    uploads = c.execute(
        "SELECT COUNT(*) n FROM contributions WHERE participant_id=? AND status!='rejected'",
        (participant_id,),
    ).fetchone()["n"]
    trial_count = c.execute(
        "SELECT COUNT(*) n FROM trial_runs WHERE participant_id=? AND created_at>=?",
        (participant_id, db.now()[:10]),
    ).fetchone()["n"]
    by_rating = ratings >= config.TRIAL_RATINGS_REQUIRED
    by_upload = uploads > 0
    return {
        "unlocked": by_rating or by_upload,
        "ratings": ratings,
        "ratings_required": config.TRIAL_RATINGS_REQUIRED,
        "uploads": uploads,
        "trial_count_today": trial_count,
        "trial_limit_per_day": config.TRIAL_LIMIT_PER_DAY,
        "unlock_by_rating": by_rating,
        "unlock_by_upload": by_upload,
    }


def algorithm_card():
    """给完成权益条件的用户看的完整可执行说明；不暴露服务端密钥或管理数据。"""
    template = SYSTEM + "\n\n请按上面的条件改写下面这段原文。保留题材和叙事视角，直接输出最终正文。\n\n【原文开始】\n{原文}\n【原文结束】"
    return {
        "version": VERSION,
        "title": "条件式人味调教 · 初版",
        "summary": "保留故事事实和人物关系，先检查现场反应与对话，再删掉解释性套话，最后按真人阅读节奏复读一遍。",
        "steps": [
            "锁定原文的事实、视角、人物关系和情节顺序，不为了变自然而换故事。",
            "把抽象的情绪说明改成当下能看见、听见或感受到的反应，给人物留下不完整和有偏差的地方。",
            "逐句检查对话：删掉替读者解释潜台词的句子，让人物用自己的习惯说话。",
            "清理套话、整齐排比、空泛比喻和重复动作，再通读一遍，让句子有自然的长短变化。",
        ],
        "checks": ["故事事实没有被擅自改写", "人物说话能区分", "情绪由现场反应呈现", "没有为了像人而堆砌口语"],
        "prompt_template": template,
        "settings": {"temperature": 0.65, "input_limit": config.TRIAL_MAX_CHARS,
                      "recommended_output_chars": config.TRIAL_OUTPUT_CHARS},
    }


def input_hash(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()
