"""AI 味检测：规则特征打分 + 可选 LLM judge。

分数范围 0–1；越高越像 AI。默认 >= 0.55 淘汰，>= 0.35 需要改写/降权。
目标：短、口语、一句话、随手敲出来的论坛回帖；拒绝书面/客服/总结/教程腔。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..config import GenerationCfg, load_persona

# 强 AI/客服/书面标记（出现在任何位置都扣）
STRONG_PHRASES = [
    "总的来说",
    "综上所述",
    "总而言之",
    "由此可见",
    "不难发现",
    "不难看出",
    "值得注意的是",
    "值得一提的是",
    "需要指出的是",
    "需要注意的是",
    "希望对你有所帮助",
    "希望这些建议",
    "希望这些信息",
    "如果你有任何问题",
    "如果你还有其他问题",
    "欢迎随时",
    "祝你学习",
    "祝你生活",
    "作为一个AI",
    "作为AI",
    "作为人工智能",
    "语言模型",
    "需要综合考虑",
    "简而言之",
    "换句话说",
    "也就是说",
    "具体来说",
]

# 开头套话
OPENER_RE = re.compile(r"^\s*(首先|其次|最后|第一|第二|第三|总之|综上|总体来看|整体来看)\s*[，,、：:]?")

# 建议/教程腔
SOFT_PHRASES = [
    "建议你",
    "可以考虑",
    "可以选择",
    "不妨尝试",
    "推荐你",
    "有助于",
    "能够有效",
    "进而",
    "从而",
    "值得尝试",
    "整体来说",
    "总体而言",
    "因人而异",
    "见仁见智",
]

# 对称/排比结构
PARALLEL_RE = re.compile(r"(既.{1,12}又|不仅.{1,12}(而且|还)|无论.{1,12}都|不是.{1,12}而是|一方面.{1,12}另一方面)")

MARKDOWN_PATTERNS = [
    (re.compile(r"\*\*[^*]+\*\*"), "markdown_bold"),
    (re.compile(r"__[^_]+__"), "markdown_bold"),
    (re.compile(r"`[^`]+`"), "markdown_code"),
    (re.compile(r"(?m)^\s{0,3}#{1,6}\s+"), "markdown_heading"),
    (re.compile(r"(?m)^\s*[-*•]\s+"), "markdown_list"),
    (re.compile(r"(?m)^\s*\d+[.、)]\s+"), "markdown_numberlist"),
    (re.compile(r"\|[^|\n]+\|[^|\n]+\|"), "markdown_table"),
    (re.compile(r"\[[^\]]+\]\((https?://[^)]+)\)"), "markdown_link"),
]

URL_RE = re.compile(r"https?://[^\s]+|www\.[^\s]+")
# 回帖只允许一个短句、不带任何标点；检查前先去掉站内表情代码 :xhj024: 里的冒号
_STICKER_STRIP_RE = re.compile(r":[a-z]{1,8}\d{1,5}:")
PUNCT_RE = re.compile(r"[，,。.；;！!？?、…~～:：()（）\[\]【】「」『』\"'“”‘’]")
UNICODE_EMOJI_RE = re.compile(
    "[" "\U0001F300-\U0001FAFF" "\U00002600-\U000027BF" "\U0001F000-\U0001F02F" "]"
)

PARTICLES = set("吧啊了呗呢哈嘛呀哦咯哒哇嘎")
HUMAN_SLANG = [
    "草",
    "笑死",
    "离谱",
    "好家伙",
    "确实",
    "还行",
    "凑合",
    "不香",
    "灵车",
    "折腾",
    "完事",
    "就行",
    "够用",
    "得了",
    "什么鬼",
    "咋",
    "啥",
    "整",
    "嫖",
    "白嫖",
    "冲",
]

_SENTENCE_END_RE = re.compile(r"[。！？!?…]+")


@dataclass
class TasteResult:
    score: float
    flags: list[dict[str, Any]] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)
    needs_rewrite: bool = False
    rejected: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "flags": self.flags,
            "blocking": self.blocking,
            "needs_rewrite": self.needs_rewrite,
            "rejected": self.rejected,
        }


def _count_chars(text: str) -> int:
    """按可见字符数计长度（不含空白）。"""
    return len(re.sub(r"\s+", "", text))


def score_ai_taste(
    text: str,
    cfg: GenerationCfg | None = None,
    persona: dict[str, Any] | None = None,
) -> TasteResult:
    """对单条候选回复做 AI 味打分。"""
    cfg = cfg or GenerationCfg()
    persona = persona if persona is not None else load_persona()
    s = (text or "").strip()
    flags: list[dict[str, Any]] = []
    blocking: list[str] = []
    score = 0.0
    if not s:
        return TasteResult(score=1.0, blocking=["empty"], rejected=True, needs_rewrite=True)

    low = s.lower()

    # 1) 明确禁用词（persona.avoid_words）
    avoid_words = [str(w) for w in (persona.get("avoid_words") or []) if w]
    for w in avoid_words:
        if w and w in s:
            flags.append({"k": "avoid_word", "v": w, "s": 0.40})
            score += 0.40

    # 2) 强 AI 短语
    for w in STRONG_PHRASES:
        if w in s:
            flags.append({"k": "ai_phrase", "v": w, "s": 0.30})
            score += 0.30

    # 3) 套话开头
    m = OPENER_RE.search(s)
    if m:
        flags.append({"k": "opener", "v": m.group(1), "s": 0.30})
        score += 0.30

    # 4) 建议/教程腔
    for w in SOFT_PHRASES:
        if w in s:
            flags.append({"k": "soft_phrase", "v": w, "s": 0.12})
            score += 0.12

    # 5) 排比/对称句（多处对称结构非常像 AI，累加计分）
    pms = list(PARALLEL_RE.finditer(s))
    if pms:
        add = min(0.56, 0.28 * len(pms))
        flags.append({"k": "parallel", "v": pms[0].group(0)[:20], "count": len(pms), "s": round(add, 2)})
        score += add

    # 6) Markdown 标记（直接阻断）
    for pat, name in MARKDOWN_PATTERNS:
        if pat.search(s):
            flags.append({"k": "markdown", "v": name, "s": 0.35})
            score += 0.35
            blocking.append(name)

    # 7) 链接（回复里不该有）
    if URL_RE.search(s):
        flags.append({"k": "url", "s": 0.45})
        score += 0.45
        blocking.append("url")

    # 8) Unicode emoji（应使用站内表情代码/颜文字）
    if UNICODE_EMOJI_RE.search(s):
        flags.append({"k": "unicode_emoji", "s": 0.20})
        score += 0.20

    # 9) 长度（只允许一个短句；超过上限直接阻断）
    n = _count_chars(s)
    if n > cfg.max_length_chars:
        flags.append({"k": "too_long", "v": n, "s": 0.35})
        score += 0.35
        blocking.append("too_long")

    # 9.5) 标点符号：只要一个短句，不要逗号/句号/问号等任何标点，不要“XXX，XXX”两句结构
    punct_target = _STICKER_STRIP_RE.sub("", s)
    if PUNCT_RE.search(punct_target):
        flags.append({"k": "punctuation", "v": PUNCT_RE.findall(punct_target)[:3], "s": 0.40})
        score += 0.40
        blocking.append("punctuation")

    # 10) 多句/换行
    if "\n" in s:
        flags.append({"k": "multiline", "s": 0.20})
        score += 0.20
    enders = len(_SENTENCE_END_RE.findall(s))
    if enders >= 2:
        flags.append({"k": "multi_sentence", "v": enders, "s": 0.15})
        score += 0.15
    if s.endswith("。"):
        flags.append({"k": "period_end", "s": 0.06})
        score += 0.06

    # 11) 解释性标点
    if "；" in s or ";" in s:
        flags.append({"k": "semicolon", "s": 0.12})
        score += 0.12
    if "：" in s or ":" in s:
        # 只看中文冒号，且排除时间/表情代码
        plain = re.sub(r":[a-z]+\d+:", "", s)
        if "：" in plain and len(plain) > 8:
            flags.append({"k": "colon_explain", "s": 0.10})
            score += 0.10

    # 12) 人类信号（减分）
    human = 0.0
    if s[-1] in PARTICLES:
        human -= 0.07
    for w in HUMAN_SLANG:
        if w in low:
            human -= 0.05
            break
    if re.search(r"[？?]", s):
        human -= 0.03
    if n <= cfg.short_reply_max_chars:
        human -= 0.05
    human = max(human, -0.20)
    if human:
        flags.append({"k": "human_signal", "s": round(human, 3)})
        score += human

    score = max(0.0, min(1.0, round(score, 3)))
    rejected = score >= cfg.ai_taste_threshold or bool(blocking)
    needs_rewrite = score >= cfg.ai_taste_soft_threshold or bool(blocking)
    return TasteResult(
        score=score,
        flags=flags,
        blocking=blocking,
        needs_rewrite=needs_rewrite,
        rejected=rejected,
    )


AI_JUDGE_SYSTEM = (
    "你是一个严格的论坛回帖评审。判断给定回帖像不像真实中国网友随手敲的一句话，还是像 AI/客服/教程/总结。"
    "只输出 JSON：{\"ai_score\": 0到1的小数, \"reason\": \"不超过30字\"}。"
)


def llm_judge(llm, text: str, post_context: str = "") -> tuple[float, str]:
    """可选：调用 LLM 对候选做 AI 味评审。失败返回 (0, 'judge_failed')。"""
    try:
        data, _res = llm.chat_json(
            AI_JUDGE_SYSTEM,
            f"帖子上下文：{post_context[:500]}\n待评回帖：{text}\n只输出 JSON。",
            temperature=0.0,
            max_tokens=300,
        )
        score = float(data.get("ai_score", 0.5)) if isinstance(data, dict) else 0.5
        score = max(0.0, min(1.0, score))
        reason = str(data.get("reason", "")) if isinstance(data, dict) else ""
        return score, reason
    except Exception:  # noqa: BLE001
        return 0.0, "judge_failed"
