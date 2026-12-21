"""观察与触发：监测“新评论”(replyTime) 列表里的帖子（也可通过 feed_tabs 扩展其他列表）。

触发条件（按用户要求）：
- 帖子盖到第 11 楼 = 评论进入第 2 页（postPageCount >= 2，即已有至少 11 条评论、#11 已出现）；
- 达到条件后额外随机等 0.5–3 分钟才生成草稿；
- 已评论过（页面里出现自己的回复）或已跳过的帖子不再生成；不限制评论数量。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.client import NodeSeekClient
from ..site.parsers import CommentData, PostDetail
from ..store.models import Comment, Post, PostSnapshot
from ..store.repo import audit
from ..timeutil import utcnow_naive
from .timing import parse_iso_naive, stable_jitter_seconds


@dataclass
class WatchResult:
    checked: int = 0
    triggered: list[int] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _raw(post: Post) -> dict[str, Any]:
    return dict(post.raw_json or {})


def upsert_comments(session: Session, post_id: int, comments: list[CommentData]) -> int:
    existing = {
        c.floor_index: c
        for c in session.execute(select(Comment).where(Comment.post_id == post_id)).scalars().all()
    }
    now = utcnow_naive()
    count = 0
    for cd in comments:
        row = existing.get(cd.floor_index)
        if row is None:
            row = Comment(post_id=post_id, floor_index=cd.floor_index, fetched_at=now)
            session.add(row)
        row.comment_id = cd.comment_id
        row.author = cd.author
        row.author_uid = cd.author_uid
        row.content_md = cd.content_md
        row.text = cd.text
        row.stickers = cd.stickers
        row.is_op = cd.is_op
        row.is_own = cd.is_own
        row.hot = cd.hot
        row.created_at = cd.created_at
        row.fetched_at = now
        count += 1
    return count


def _detail_near_threshold(cfg: AppConfig) -> int:
    # 新评论列表里的评论数已经是最新的；达到触发所需评论数（默认 11，即 #11 已出现）才值得抓详情
    return max(1, cfg.monitor.trigger_min_comments)


def _should_check_detail(post: Post, cfg: AppConfig, now: datetime) -> bool:
    raw = _raw(post)
    last = parse_iso_naive(raw.get("last_detail_check"))
    interval = sum(cfg.monitor.watch_interval_seconds) // 2
    if last and (now - last).total_seconds() < interval:
        return False
    return True


def _apply_detail(post: Post, detail: PostDetail, *, page2: PostDetail | None = None) -> None:
    if detail.title:
        post.title = detail.title
    if detail.category:
        post.category = detail.category
    if detail.category_key:
        post.category_key = detail.category_key
    if detail.author:
        post.author = detail.author
    if detail.author_uid:
        post.author_uid = detail.author_uid
    if detail.views:
        post.views = detail.views
    if detail.content_md:
        post.content_md = detail.content_md
        post.text = detail.text
        post.stickers = detail.stickers
    if detail.created_at:
        post.created_at = detail.created_at
    post.locked = bool(detail.locked)
    post.page_count = max(post.page_count or 1, detail.page_count)
    max_floor = detail.max_floor
    if page2 is not None:
        max_floor = max(max_floor, page2.max_floor)
    post.floor_count = max(post.floor_count or 0, max_floor)
    post.comment_count = max(post.comment_count or 0, post.floor_count)


def process_watch_candidates(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    max_checks: int = 16,
) -> WatchResult:
    """检查接近阈值的 watching 帖子；满足条件时置 eligible 并安排生成时间。

    为控制请求频率，每轮最多真正抓取 max_checks 个帖子的详情；优先最近发现的新帖。
    """
    now = now or utcnow_naive()
    result = WatchResult()
    max_watch = limit or cfg.monitor.max_watch_posts
    near_threshold = _detail_near_threshold(cfg)
    q = (
        select(Post)
        .where(Post.status == "watching")
        .where(Post.comment_count >= near_threshold)
        .order_by(Post.discovered_at.desc(), Post.comment_count.desc())
        .limit(max_watch)
    )
    posts = session.execute(q).scalars().all()
    checks_done = 0
    for post in posts:
        # 每轮先提交上一帖的写入，确保网络请求期间不持有 SQLite 写锁
        session.commit()
        # 置顶/锁定直接跳过
        if post.pinned:
            post.status = "skipped"
            post.skip_reason = "pinned"
            result.skipped.append((post.id, "pinned"))
            continue
        if post.locked:
            post.status = "skipped"
            post.skip_reason = "locked"
            result.skipped.append((post.id, "locked"))
            continue

        if not _should_check_detail(post, cfg, now):
            continue
        if checks_done >= max_checks:
            break
        checks_done += 1
        result.checked += 1
        try:
            detail = client.fetch_post(post.id, 1)
        except Exception as e:  # noqa: BLE001
            raw = _raw(post)
            raw["last_detail_check"] = now.isoformat()
            post.raw_json = raw
            result.errors.append(f"{post.id}: {type(e).__name__}: {e}")
            logger.warning("watch detail fetch failed post={}: {}", post.id, e)
            continue
        upsert_comments(session, post.id, detail.comments)
        page2: PostDetail | None = None
        if detail.page_count >= 2:
            try:
                page2 = client.fetch_post(post.id, 2)
                upsert_comments(session, post.id, page2.comments)
            except Exception as e:  # noqa: BLE001
                result.errors.append(f"{post.id}[p2]: {type(e).__name__}: {e}")
                logger.warning("watch page2 fetch failed post={}: {}", post.id, e)
        _apply_detail(post, detail, page2=page2)
        raw = _raw(post)
        raw["last_detail_check"] = now.isoformat()
        post.raw_json = raw

        session.add(
            PostSnapshot(
                post_id=post.id,
                comment_count=post.comment_count,
                page_count=post.page_count,
                floor_count=post.floor_count,
                views=post.views,
                captured_at=now,
            )
        )

        # 已经评论过（页面里出现自己的回复）/ 自己发的帖：不再生成
        all_comments = list(detail.comments) + (list(page2.comments) if page2 else [])
        own = next((c for c in all_comments if c.is_own), None)
        if own is not None:
            post.status = "skipped"
            post.skip_reason = "own_post" if own.floor_index == 0 else "already_commented"
            result.skipped.append((post.id, post.skip_reason))
            audit(session, "post_skipped", entity_type="post", entity_id=post.id, reason=post.skip_reason)
            continue

        # 触发：评论进入第 2 页（#11 已存在）
        if detail.page_count >= cfg.monitor.trigger_min_pages and max(detail.max_floor, 11) >= cfg.monitor.trigger_min_comments:
            jitter = stable_jitter_seconds(
                "trigger", post.id, bounds=cfg.monitor.trigger_jitter_seconds
            )
            post.status = "eligible"
            post.trigger_at = now
            post.eligible_at = now + timedelta(seconds=jitter)
            post.skip_reason = ""
            audit(
                session,
                "post_triggered",
                entity_type="post",
                entity_id=post.id,
                page_count=detail.page_count,
                max_floor=detail.max_floor,
                comment_count=post.comment_count,
                jitter_seconds=jitter,
                eligible_at=post.eligible_at.isoformat(),
            )
            result.triggered.append(post.id)
            logger.info(
                "post triggered id={} pages={} floor={} comments={} jitter={}s",
                post.id,
                detail.page_count,
                post.floor_count,
                post.comment_count,
                jitter,
            )
    return result
