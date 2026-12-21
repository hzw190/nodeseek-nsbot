"""社区语料与风格画像：低频采集公开早期回复，统计长度/表情/句式习惯。"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.client import NodeSeekClient
from ..site.parsers import CommentData, PostDetail, extract_sticker_codes, markdown_to_plain
from ..store.models import Post, StyleSample
from ..timeutil import utcnow_naive
from .stickers import sticker_usage_from_texts

_MIN_LEN = 2
_MAX_LEN = 100


def _core_length(text: str) -> int:
    return len(re.sub(r"\s+", "", (text or "").replace("[图片]", "")))


def add_style_sample(
    session: Session,
    *,
    source: str,
    post_id: int | None,
    comment_id: int | None,
    md: str,
    category: str = "",
    created_at=None,
) -> bool:
    """写入一条风格样本；已存在或质量不合适返回 False。"""
    plain = markdown_to_plain(md or "")
    if plain in ("", "[图片]"):
        return False
    length = _core_length(plain)
    if length < _MIN_LEN or length > _MAX_LEN:
        return False
    if "http" in plain.lower():
        return False
    if comment_id is not None:
        exists = session.execute(
            select(StyleSample.id)
            .where(StyleSample.source == source)
            .where(StyleSample.comment_id == comment_id)
            .limit(1)
        ).scalar_one_or_none()
        if exists:
            return False
    else:
        exists = session.execute(
            select(StyleSample.id)
            .where(StyleSample.source == source)
            .where(StyleSample.text == plain)
            .limit(1)
        ).scalar_one_or_none()
        if exists:
            return False
    stickers = extract_sticker_codes(md or "")
    session.add(
        StyleSample(
            source=source,
            post_id=post_id,
            comment_id=comment_id,
            text=plain,
            length=length,
            has_kaomoji=bool(stickers),
            sticker_code=stickers[0] if stickers else "",
            category=category or "",
            created_at=created_at or utcnow_naive(),
            meta={"raw_md": md or "", "stickers": stickers},
        )
    )
    return True


def ingest_comments(
    session: Session,
    post: Post,
    comments: list[CommentData],
    *,
    source: str = "community",
) -> int:
    added = 0
    for c in comments:
        if c.floor_index <= 0 or c.is_own:
            continue
        if c.is_op:
            continue
        if add_style_sample(
            session,
            source=source,
            post_id=post.id,
            comment_id=c.comment_id,
            md=c.content_md,
            category=post.category,
            created_at=c.created_at,
        ):
            added += 1
    return added


def rebuild_profiles(session: Session) -> dict[str, Any]:
    from ..pipeline.style import compute_style_profile, save_style_profile

    rows = session.execute(select(StyleSample)).scalars().all()
    own = [r for r in rows if r.source == "own"]
    community = [r for r in rows if r.source == "community"]

    def to_samples(rs: list[StyleSample]) -> list[dict[str, Any]]:
        return [
            {
                "text": r.text,
                "length": r.length,
                "stickers": list((r.meta or {}).get("stickers") or []) if isinstance(r.meta, dict) else [],
            }
            for r in rs
            if r.text
        ]

    own_profile = compute_style_profile(to_samples(own))
    comm_profile = compute_style_profile(to_samples(community))

    sticker_counter: dict[str, int] = {}
    for r in rows:
        for code in extract_sticker_codes((r.meta or {}).get("raw_md", "") if isinstance(r.meta, dict) else ""):
            sticker_counter[code] = sticker_counter.get(code, 0) + 1
    top_stickers = sorted(sticker_counter.items(), key=lambda x: -x[1])[:30]
    for prof in (own_profile, comm_profile):
        prof["sticker_freq"] = dict(top_stickers)

    # default 画像：本人历史足够多（>=10）时优先本人，否则用社区
    if own_profile.get("count", 0) >= 10:
        default_profile = dict(own_profile)
        default_profile["basis"] = "own"
    elif comm_profile.get("count", 0) > 0:
        default_profile = dict(comm_profile)
        default_profile["basis"] = "community"
    else:
        default_profile = dict(own_profile if own_profile.get("count", 0) else comm_profile)
        default_profile["basis"] = "none"
    default_profile["sticker_freq"] = dict(top_stickers)

    save_style_profile(session, "own", own_profile)
    save_style_profile(session, "community", comm_profile)
    save_style_profile(session, "default", default_profile)
    return {"own": own_profile, "community": comm_profile, "default": default_profile}


def learn_community(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    max_posts: int = 25,
    max_pages: int = 2,
    post_ids: list[int] | None = None,
) -> dict[str, Any]:
    """从已入库的公开帖子/已有回复语料中学习（不再额外抓首页，仅补抓详情）。"""
    if post_ids:
        posts = [p for p in (session.get(Post, pid) for pid in post_ids) if p is not None]
    else:
        posts = list(
            session.execute(
                select(Post)
                .where(Post.comment_count > 0)
                .order_by(Post.discovered_at.desc())
                .limit(max_posts)
            )
            .scalars()
            .all()
        )
    stats = {"posts": 0, "added": 0, "errors": 0, "error_samples": []}
    consecutive_errors = 0
    for post in posts:
        try:
            first = client.fetch_post(post.id, 1)
            pages = [first]
            for pg in range(2, min(first.page_count, max_pages) + 1):
                pages.append(client.fetch_post(post.id, pg))
            all_comments: list[CommentData] = []
            for d in pages:
                all_comments.extend(d.comments)
            added = ingest_comments(session, post, all_comments, source="community")
            stats["posts"] += 1
            stats["added"] += added
            consecutive_errors = 0
            session.flush()
        except Exception as e:  # noqa: BLE001
            consecutive_errors += 1
            stats["errors"] += 1
            stats["error_samples"].append(f"{post.id}: {type(e).__name__}: {str(e)[:120]}")
            logger.warning("learn community post {} failed: {}", post.id, e)
            if consecutive_errors >= 3:
                stats["error_samples"].append("连续失败 3 次，已停止本轮抓取")
                break
    profiles = rebuild_profiles(session)
    stats["profile"] = {
        "own": profiles["own"].get("count", 0),
        "community": profiles["community"].get("count", 0),
        "default_basis": profiles["default"].get("basis"),
        "default_median": (profiles["default"].get("length") or {}).get("median"),
        "default_sticker_rate": profiles["default"].get("sticker_rate"),
    }
    return stats
