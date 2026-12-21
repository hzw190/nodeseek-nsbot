"""本地短评候选池：完全本地规则分类 + 随机短语 + 随机站内表情（不调用大模型）。

- 配置：config/quick_replies.yaml（情绪组、短语、表情、分类关键词，可随时本地增删）
- 规则：7 个情绪组（迷惑/无语/笑/认可/吃瓜/提醒/吐槽），关键词加权打分 + 疑问句/板块兜底
- 格式：一个短句（词库短语本身无标点），25% 概率在词后追加一个随机站内表情；不使用颜文字
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..config import ROOT, load_feedback_rules, read_yaml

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
