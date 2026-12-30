"""备选回复生成：站内表情/颜文字挑选与本地短评词库。"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import GenerationCfg, ROOT, load_feedback_rules, load_persona, read_yaml
from ..models import Sticker

# ---------- emoji.py ----------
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


# ---------- quick_replies.py ----------
QUICK_CONFIG_PATH = ROOT / "config" / "quick_replies.yaml"


@dataclass
class QuickReply:
    text: str
    word: str
    group: str
    group_name: str
    sticker: str = ""
    confidence: float = 0.0
    scores: dict[str, float] = field(default_factory=dict)
    high_confidence: bool = False
    fallback_reason: str = ""


def load_quick_config(path: str | Path | None = None) -> dict[str, Any]:
    return read_yaml(Path(path) if path else QUICK_CONFIG_PATH)


def classify_group(
    title: str,
    content: str,
    category: str = "",
    comments: Iterable[str] = (),
    config: dict[str, Any] | None = None,
) -> tuple[str, float, dict[str, float], bool, str]:
    """本地规则分类：返回 (group_id, top_score, scores, high_confidence, reason)。"""
    cfg = config if config is not None else load_quick_config()
    groups = cfg.get("groups") or {}
    clf = cfg.get("classifier") or {}
    tw = float(clf.get("title_weight", 2.0))
    cw = float(clf.get("content_weight", 1.0))
    catw = float(clf.get("category_weight", 1.5))
    cmw = float(clf.get("comment_weight", 0.25))
    min_score = float(clf.get("min_score", 2.5))
    min_margin = float(clf.get("min_margin", 1.2))
    default_group = str(clf.get("default_group") or "confused")

    t = str(title or "")
    c = str(content or "")
    cat = str(category or "")
    cm = " ".join(str(x) for x in (comments or ()) if x)

    scores: dict[str, float] = {}
    for gid, g in groups.items():
        sc = 0.0
        for term, weight in ((g or {}).get("keywords") or {}).items():
            term, weight = str(term), float(weight)
            if not term:
                continue
            if term in t:
                sc += weight * tw
            if term in c:
                sc += weight * cw
            if term in cat:
                sc += weight * catw
            if cm and term in cm:
                sc += weight * cmw
        scores[gid] = round(sc, 2)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if ranked:
        top_g, top_s = ranked[0]
        second_s = ranked[1][1] if len(ranked) > 1 else 0.0
    else:
        top_g, top_s, second_s = default_group, 0.0, 0.0

    if groups and top_g in groups and top_s >= min_score and (top_s - second_s) >= min_margin:
        return top_g, top_s, scores, True, f"score:{top_g}={top_s}"

    # 疑问/求助类帖子：走“提醒/汗/慎入”组的兜底中性短语，避免“何意味/服了”乱配
    qre = str(clf.get("question_regex") or "")
    blob = f"{t}\n{c}"
    is_question = bool(qre and re.search(qre, blob)) or t.rstrip().endswith(("？", "?"))
    if is_question and "warn" in groups:
        return "warn", top_s, scores, False, "question_fallback"

    # 板块兜底
    fb = clf.get("fallback_by_category") or {}
    if cat in fb and str(fb[cat]) in groups:
        return str(fb[cat]), top_s, scores, False, f"category_fallback:{cat}"
    if default_group not in groups:
        default_group = next(iter(groups), "confused")
    return default_group, top_s, scores, False, "default_fallback"


def generate_quick_reply(
    *,
    title: str,
    content: str,
    category: str = "",
    comments: Iterable[str] = (),
    recent_texts: Iterable[str] = (),
    exclude_texts: Iterable[str] = (),
    rng: random.Random | None = None,
    config: dict[str, Any] | None = None,
    sticker_probability: float | None = None,
    avoid_words: Iterable[str] | None = None,
) -> QuickReply | None:
    """按帖子语境本地生成一条短评（词 + 25% 概率随机站内表情，不含颜文字）。"""
    cfg = config if config is not None else load_quick_config()
    if not cfg or not cfg.get("enabled", True):
        return None
    groups = cfg.get("groups") or {}
    if not groups:
        return None

    gid, top_s, scores, high_conf, reason = classify_group(title, content, category, comments, cfg)
    group = groups.get(gid)
    if group is None:
        return None
    phrases = (None if high_conf else group.get("fallback_phrases")) or group.get("phrases") or []
    pool = [str(p) for p in phrases if str(p).strip()]
    if not pool:
        return None

    recent = [str(x) for x in (recent_texts or ()) if x]
    exclude = [str(x) for x in (exclude_texts or ()) if x]
    blocked = recent + exclude
    if avoid_words is None:
        avoid_words = load_feedback_rules().get("avoid") or []
    avoid = [str(x) for x in avoid_words if str(x).strip()]

    def blocked_by_rule(p: str) -> bool:
        if any(a and (p in a) for a in avoid):
            return True
        return any(p in txt for txt in blocked)

    fresh = [p for p in pool if not blocked_by_rule(p)]
    if not fresh:
        # 放宽：只排除与当前草稿主文案/备选完全相同的词与避用规则，保证备选第三条始终有内容
        exclude_set = {e.strip() for e in exclude if e.strip()}
        fresh = [p for p in pool if p not in exclude_set and not any(a and (p in a) for a in avoid)]
    if not fresh:
        fresh = [p for p in pool if not any(a and (p in a) for a in avoid)]
    if not fresh:
        fresh = pool

    rng = rng or random.Random()
    fresh = list(fresh)
    rng.shuffle(fresh)
    word = fresh[0]

    stickers = [str(s) for s in group.get("stickers") or [] if str(s).strip()]
    prob = float(cfg.get("sticker_probability", 0.25) if sticker_probability is None else sticker_probability)
    sticker = ""
    if stickers and rng.random() < prob:
        recent_blob = " ".join((recent + exclude)[-30:])
        unused = [s for s in stickers if s not in recent_blob]
        sticker = rng.choice(unused or stickers)
    text = f"{word} {sticker}".strip()
    return QuickReply(
        text=text,
        word=word,
        group=gid,
        group_name=str(group.get("name") or gid),
        sticker=sticker,
        confidence=top_s,
        scores=scores,
        high_confidence=high_conf,
        fallback_reason=reason,
    )
