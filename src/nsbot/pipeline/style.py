"""风格画像、样本检索与生成上下文（帖子正文 + 前两页回复）。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig, load_persona
from ..models import Comment, Post, StyleProfile, StyleSample
from ..parsers import extract_sticker_codes, markdown_for_prompt, markdown_to_plain, post_url
from ..util import utcnow_naive

# ---------- style.py ----------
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


# ---------- context.py ----------
@dataclass
class CommentCtx:
    floor: int
    author: str
    text: str
    stickers: list[str] = field(default_factory=list)
    is_op: bool = False


@dataclass
class PostContext:
    post_id: int
    title: str
    category: str
    url: str
    content: str
    author: str
    comments: list[CommentCtx] = field(default_factory=list)
    comment_count: int = 0
    page_count: int = 1
    floor_count: int = 0

    def comment_texts(self) -> list[str]:
        return [c.text for c in self.comments if c.text]

def build_post_context(
    session: Session,
    cfg: AppConfig,
    post: Post,
    *,
    max_comments: int | None = None,
    max_content_chars: int = 1600,
    max_comment_chars: int = 200,
) -> PostContext:
    max_comments = max_comments or cfg.screening.max_context_comments
    rows = (
        session.execute(
            select(Comment)
            .where(Comment.post_id == post.id)
            .where(Comment.floor_index > 0)
            .order_by(Comment.floor_index.asc()).limit(max_comments)
        )
        .scalars()
        .all()
    )
    comments: list[CommentCtx] = []
    # 优先保留最早的楼层（1F–12F 等早期语境），超过上限时截断尾部
    for c in rows:
        txt = (c.text or "").strip()
        if not txt:
            # 纯表情/图片回复也保留一个占位，让模型知道语气
            txt = "[纯表情]" if c.stickers else "[图片/空]"
        if len(txt) > max_comment_chars:
            txt = txt[:max_comment_chars] + "…"
        comments.append(
            CommentCtx(
                floor=c.floor_index,
                author=c.author or "",
                text=txt,
                stickers=list(c.stickers or []),
                is_op=bool(c.is_op),
            )
        )
    content = markdown_for_prompt(post.content_md or "")
    if len(content) > max_content_chars:
        content = content[:max_content_chars] + "\n…（正文过长已截断）"
    url = post.url or post_url(cfg.site.base_url, post.id, 1)
    return PostContext(
        post_id=post.id,
        title=post.title or "",
        category=post.category or "",
        url=url,
        content=content,
        author=post.author or "",
        comments=comments,
        comment_count=post.comment_count or 0,
        page_count=post.page_count or 1,
        floor_count=post.floor_count or 0,
    )


def render_context_text(ctx: PostContext, max_comments: int | None = None) -> str:
    lines: list[str] = []
    lines.append(f"【帖子标题】{ctx.title}")
    lines.append(f"【板块】{ctx.category or '未知'}    楼主：{ctx.author or '未知'}")
    lines.append("【正文】")
    lines.append(ctx.content or "（无正文）")
    lines.append("")
    lines.append(f"【已有回复（共 {ctx.comment_count} 条，评论已进入第 {ctx.page_count} 页）】")
    comments = ctx.comments if max_comments is None else ctx.comments[:max_comments]
    if not comments:
        lines.append("（暂无回复）")
    for c in comments:
        tag = " 楼主" if c.is_op else ""
        lines.append(f"#{c.floor} {c.author}{tag}：{c.text}")
    return "\n".join(lines)
