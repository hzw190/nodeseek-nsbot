"""站内表情/颜文字：按情绪从站内表情库或本地颜文字库挑 0–1 个附在回复后。

- 站内图片表情：Markdown 写作 :<group><num>:（如 :xhj024:），需要 Sticker 表里有带 tags 的条目。
- 本地颜文字：常见 ASCII 颜文字，按情绪分组，作为站内表情库尚未标注/不可用时的 fallback 与补充。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import GenerationCfg, load_persona
from ..store.models import Sticker

MOODS = [
    "none",
    "happy",
    "speechless",
    "melon",
    "shocked",
    "agree",
    "sweat",
    "confused",
    "sigh",
    "proud",
    "shy",
    "thanks",
    "roast",
]

KAOMOJI_BANK: dict[str, list[str]] = {
    "happy": ["(≧▽≦)", "(๑•̀ㅂ•́)و✧", "(´▽`)", "(￣▽￣)／", "(*´∀`)~♥", "ヾ(≧▽≦*)ゝ"],
    "speechless": ["(ー_ー)!!", "(￣_￣)", "(-_-)", "(；一_一)", "┐(￣ヘ￣)┌"],
    "melon": ["(￣y▽￣)╭", "(ˊ_>ˋ)", "(・_・)ノ", "( ´ω`)", "(￣▽￣)~*"],
    "shocked": ["(⊙_⊙)", "(°ロ°)!", "(ﾟДﾟ≡ﾟдﾟ)", "(⊙x⊙;)", "Σ(°△°|||)"],
    "agree": ["(•̀ᴗ•́)و", "(°∀°)ﾉ", "b(￣▽￣)d", "(￣▽￣)b", "(๑•̀ㅂ•́)و"],
    "sweat": ["(￣^￣)ゞ", "(；´Д`)", "(-_-;)", "(￣▽￣;)", "(*￣m￣)"],
    "confused": ["(・_・;)", "(°ー°〃)", "(⊙_⊙)?", "(＠_＠;)", "(? _ ?)"],
    "sigh": ["(´･_･`)", "(；´д｀)", "(－_－) zzZ", "(´-ω-`)", "(；ω；)"],
    "proud": ["(￣^￣)", "(￣ω￣)", "(⌐■_■)", "(￣▽￣)~*", "(￣ー￣)"],
    "shy": ["(*/ω＼*)", "(/ω＼)", "(⸝⸝•ᴗ•⸝⸝)", "(⁄ ⁄•⁄ω⁄•⁄ ⁄)", "(*/▽＼*)"],
    "thanks": ["(｡･ω･｡)ﾉ♡", "m(_ _)m", "(人´∀｀)", "(๑´ㅂ`๑)"],
    "roast": ["(¬_¬)", "(¬‿¬)", "→_→", "←_←", "(￣▽￣)＠", "(￢_￢)"],
}

# 情绪 -> 文本线索（用于 LLM 未给出/给出 none 时推断）
MOOD_HINTS: dict[str, list[str]] = {
    "speechless": ["无语", "离谱", "服了", "什么鬼", "裂开", "麻了", "真是的", "吐了", "笑不出来"],
    "happy": ["哈哈", "笑死", "乐", "草", "好耶", "不错", "舒服", "开心", "美滋滋", "爽"],
    "melon": ["吃瓜", "围观", "看看", "坐等", "搬凳子", "看戏"],
    "shocked": ["震惊", "居然", "竟然", "卧槽", "我靠", "啊这", "不会吧", "真的假的"],
    "agree": ["确实", "同意", "有道理", "是这样的", "没毛病", "对的", "有理"],
    "sweat": ["汗", "尴尬", "难绷", "emmm", "这…", "这...", "呃"],
    "confused": ["?", "？", "为什么", "怎么", "啥", "不懂", "疑惑", "问号"],
    "sigh": ["算了", "摆烂", "累了", "叹气", "唉", "躺平", "无所谓"],
    "proud": ["稳", "冲", "拿下", "简单", "小问题", "轻松", "手到擒来"],
    "shy": ["害羞", "不好意思", "嘿嘿", "脸红"],
    "thanks": ["谢谢", "感谢", "多谢", "学到了", "受教"],
    "roast": ["就这", "呵", "懒得", "笑", "差点", "指望", "怕不是", "又来"],
}


@dataclass
class EmojiChoice:
    appendix: str = ""
    kind: str = "none"  # none | kaomoji | sticker
    mood: str = "none"
    sticker_id: str = ""

    @property
    def is_site_sticker(self) -> bool:
        return self.kind == "sticker"


def infer_mood(text: str, archetype: str = "", mood_hint: str = "") -> str:
    if mood_hint and mood_hint in MOODS and mood_hint != "none":
        return mood_hint
    t = text or ""
    for mood, hints in MOOD_HINTS.items():
        for h in hints:
            if h in t:
                return mood
    mapping = {
        "quip": "roast",
        "joke": "happy",
        "agree": "agree",
        "warn": "sweat",
        "ask": "confused",
        "experience": "happy",
        "add_point": "agree",
    }
    return mapping.get(archetype, "none")


def _site_stickers_for_mood(session: Session | None, mood: str) -> list[Sticker]:
    if session is None or mood == "none":
        return []
    try:
        rows = session.execute(
            select(Sticker).where(Sticker.enabled == True)  # noqa: E712
        ).scalars().all()
        out = []
        for st in rows:
            tags = st.tags or []
            if mood in tags or "any" in tags:
                out.append(st)
        return out
    except Exception:  # noqa: BLE001
        return []


def choose_emoji(
    text: str,
    *,
    archetype: str = "",
    mood_hint: str = "",
    cfg: GenerationCfg | None = None,
    persona: dict[str, Any] | None = None,
    session: Session | None = None,
    recent_used: Iterable[str] = (),
    rng: random.Random | None = None,
    force_probability: float | None = None,
) -> EmojiChoice:
    cfg = cfg or GenerationCfg()
    persona = persona if persona is not None else load_persona()
    kcfg = persona.get("kaomoji") or {}
    if not kcfg.get("enabled", True):
        return EmojiChoice()
    rng = rng or random.Random()
    prob = cfg.kaomoji_probability if force_probability is None else force_probability
    if rng.random() > max(0.0, min(1.0, prob)):
        return EmojiChoice()

    mood = infer_mood(text, archetype, mood_hint)
    # 有时 "none"/无情绪但想加表情：降回一个温和情绪
    if mood == "none":
        return EmojiChoice()
    recent = list(recent_used)
    style = str(kcfg.get("style") or "site")

    def _recently_used(candidate: str) -> bool:
        return any(candidate and candidate in r for r in recent)

    # 1) 优先站内表情（已标注 tags 的）
    if style in ("site", "mixed"):
        candidates = _site_stickers_for_mood(session, mood)
        fresh = [s for s in candidates if not _recently_used(s.code)]
        if fresh:
            pick = rng.choice(fresh)
            return EmojiChoice(appendix=pick.code, kind="sticker", mood=mood, sticker_id=pick.id)

    # 2) 本地颜文字
    if style in ("ascii", "mixed", "site"):
        bank = KAOMOJI_BANK.get(mood) or []
        fresh = [k for k in bank if not _recently_used(k)]
        if fresh:
            return EmojiChoice(appendix=rng.choice(fresh), kind="kaomoji", mood=mood)
    return EmojiChoice()


def compose_reply(text: str, appendix: str = "") -> str:
    t = (text or "").strip()
    a = (appendix or "").strip()
    if not a:
        return t
    if not t:
        return a
    # 站内表情代码与文字之间留一个空格；颜文字也留一个空格，符合常见回帖习惯
    return f"{t} {a}"


def split_reply(full: str, appendix: str = "") -> tuple[str, str]:
    """把 final_text 拆回正文与附加表情（用于编辑场景）。"""
    full = (full or "").strip()
    a = (appendix or "").strip()
    if a and full.endswith(a):
        return full[: -len(a)].rstrip(), a
    return full, ""
