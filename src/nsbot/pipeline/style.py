"""风格画像、风格样本检索与提示词片段。"""

from __future__ import annotations

import re
from collections import Counter
from statistics import median
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_persona
from ..site.parsers import extract_sticker_codes, markdown_to_plain
from ..store.models import StyleProfile, StyleSample
from ..timeutil import utcnow_naive

_SENT_END_RE = re.compile(r"[。！？!?…]+")


def _text_metrics(text: str) -> dict[str, Any]:
    plain = markdown_to_plain(text)
    stickers = extract_sticker_codes(text)
    # 去掉图片占位后计长度
    core = plain.replace("[图片]", "").strip()
    length = len(re.sub(r"\s+", "", core))
    enders = len(_SENT_END_RE.findall(core))
    return {
        "text": plain,
        "length": length,
        "stickers": stickers,
        "enders": enders,
        "has_question": ("?" in core) or ("？" in core),
        "has_exclaim": ("!" in core) or ("！" in core),
    }


def compute_style_profile(samples: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """从样本列表统计风格画像；每个样本至少含 text，可选 length/stickers。"""
    rows: list[dict[str, Any]] = []
    for s in samples:
        text = str(s.get("text") or "")
        if not text.strip():
            continue
        m = _text_metrics(text)
        if s.get("length") is not None:
            m["length"] = int(s["length"])
        if s.get("stickers"):
            m["stickers"] = list(s["stickers"])
        rows.append(m)
    if not rows:
        return {"count": 0, "updated_at": utcnow_naive().isoformat()}

    lengths = sorted(r["length"] for r in rows)
    n = len(rows)
    endings = Counter()
    for r in rows:
        core = r["text"].strip()
        if core:
            endings[core[-1]] += 1
    sticker_rate = sum(1 for r in rows if r["stickers"]) / n
    short_ratio = sum(1 for r in rows if r["length"] <= 25) / n
    ultra_short_ratio = sum(1 for r in rows if r["length"] <= 8) / n
    single_sentence_ratio = sum(1 for r in rows if r["enders"] <= 1) / n
    question_ratio = sum(1 for r in rows if r["has_question"]) / n

    def pct(p: float) -> int:
        idx = min(len(lengths) - 1, max(0, int(round((len(lengths) - 1) * p))))
        return lengths[idx]

    return {
        "count": n,
        "length": {
            "mean": round(sum(lengths) / n, 2),
            "median": median(lengths),
            "p25": pct(0.25),
            "p75": pct(0.75),
            "p90": pct(0.9),
            "max": lengths[-1],
        },
        "short_ratio": round(short_ratio, 3),
        "ultra_short_ratio": round(ultra_short_ratio, 3),
        "single_sentence_ratio": round(single_sentence_ratio, 3),
        "question_ratio": round(question_ratio, 3),
        "sticker_rate": round(sticker_rate, 3),
        "top_endings": endings.most_common(12),
        "updated_at": utcnow_naive().isoformat(),
    }


def save_style_profile(session: Session, key: str, payload: dict[str, Any]) -> None:
    row = session.get(StyleProfile, key)
    if row is None:
        session.add(StyleProfile(key=key, payload=payload, updated_at=utcnow_naive()))
    else:
        row.payload = payload
        row.updated_at = utcnow_naive()


def load_style_profile(session: Session, key: str = "default") -> dict[str, Any]:
    row = session.get(StyleProfile, key)
    return dict(row.payload) if row and row.payload else {}


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s or "")
    if len(s) <= 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _overlap_score(a: str, b: str) -> float:
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    inter = len(ba & bb)
    return inter / max(1, min(len(ba), len(bb)))


def retrieve_examples(
    session: Session,
    *,
    post_title: str,
    post_text: str,
    exclude_texts: Iterable[str] = (),
    k: int = 8,
    max_scan: int = 800,
) -> list[dict[str, Any]]:
    """从风格语料里检索与当前帖子语境相近的真人短回复（仅作风格示例，不照抄）。"""
    rows = session.execute(
        select(StyleSample).order_by(StyleSample.source.desc(), StyleSample.id.desc()).limit(max_scan)
    ).scalars().all()
    if not rows:
        return []
    excluded = [markdown_to_plain(t) for t in exclude_texts if t]
    excluded_norm = {re.sub(r"\s+", "", e) for e in excluded if e}
    query = f"{post_title} {post_text}"
    scored: list[tuple[float, StyleSample]] = []
    seen_norm: set[str] = set()
    for row in rows:
        txt = (row.text or "").strip()
        if not txt or len(txt) > 80:
            continue
        norm = re.sub(r"\s+", "", txt)
        if norm in seen_norm or norm in excluded_norm:
            continue
        # 不允许与当前帖正文/已有回复高度相似（防止照抄当前帖评论）
        if any(_overlap_score(txt, e) > 0.75 for e in excluded[:30]):
            continue
        seen_norm.add(norm)
        score = _overlap_score(txt, query)
        if row.length and row.length <= 25:
            score += 0.10
        if row.source == "own":
            score += 0.18
        if row.has_kaomoji:
            score += 0.02
        scored.append((score, row))
    scored.sort(key=lambda x: x[0], reverse=True)
    picked: list[dict[str, Any]] = []
    for score, row in scored:
        if len(picked) >= k:
            break
        # 避免挑到彼此太像的示例
        if any(_overlap_score(row.text, p["text"]) > 0.8 for p in picked):
            continue
        picked.append(
            {
                "text": row.text,
                "source": row.source,
                "category": row.category or "",
                "score": round(score, 3),
                "has_kaomoji": bool(row.has_kaomoji),
                "stickers": extract_sticker_codes(
                    (row.meta or {}).get("raw_md", row.text) if isinstance(row.meta, dict) else row.text
                ),
            }
        )
    return picked


def persona_block(persona: dict[str, Any] | None = None, profile: dict[str, Any] | None = None) -> str:
    persona = persona if persona is not None else load_persona()
    lines: list[str] = ["【你的身份和人设】"]
    if persona.get("identity"):
        lines.append(str(persona["identity"]))
    for b in persona.get("background") or []:
        lines.append(f"- {b}")
    tones = persona.get("tone") or []
    if tones:
        lines.append("【说话方式】")
        for t in tones:
            lines.append(f"- {t}")
    endings = persona.get("sentence_endings") or []
    if endings:
        lines.append("常用语气词：" + "、".join(str(x) for x in endings[:10]))
    fav = persona.get("favorite_words") or []
    if fav:
        lines.append("常用词（自然使用，不要每条都塞）：" + "、".join(str(x) for x in fav[:12]))
    avoid = persona.get("avoid_words") or []
    if avoid:
        lines.append("绝对不要出现的词：" + "、".join(str(x) for x in avoid[:20]))
    for s in persona.get("avoid_styles") or []:
        lines.append(f"- {s}")
    lp = persona.get("length_preference") or {}
    if lp:
        lines.append(
            "篇幅偏好：约 {:.0%} 是一句 4–25 字的短句，{:.0%} 是 2–8 字超短句，{:.0%} 是两个短分句（≤45 字），"
            "{:.0%} 纯表情/颜文字。".format(
                float(lp.get("short", 0.72)),
                float(lp.get("ultra_short", 0.18)),
                float(lp.get("two_clause", 0.08)),
                float(lp.get("emoji_only", 0.02)),
            )
        )
    if profile and profile.get("count", 0) > 0:
        length = profile.get("length") or {}
        lines.append(
            "【从真实回帖学到的风格统计】样本 {} 条：字数中位数 {}、P25 {}、P75 {}；≤25 字短句占 {:.0%}，"
            "单句占 {:.0%}，带站内表情/颜文字占 {:.0%}。".format(
                profile.get("count", 0),
                length.get("median", "?"),
                length.get("p25", "?"),
                length.get("p75", "?"),
                float(profile.get("short_ratio", 0)),
                float(profile.get("single_sentence_ratio", 0)),
                float(profile.get("sticker_rate", 0)),
            )
        )
    return "\n".join(lines)


def examples_block(examples: list[dict[str, Any]]) -> str:
    if not examples:
        return "（暂无风格示例；按上面的口语要求自然发挥。）"
    lines = ["【真人短回帖示例（只学语气和长度，禁止照抄句子或意思）】"]
    for ex in examples:
        src = "本人历史" if ex.get("source") == "own" else "社区"
        lines.append(f"- {ex['text']}  （{src}）")
    return "\n".join(lines)
