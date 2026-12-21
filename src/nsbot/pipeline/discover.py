"""发现：轮询“新评论”(replyTime) 列表，把出现在列表里的帖子写入 watching（默认只监测新评论）。

- 新评论 tab：?sortBy=replyTime（帖子收到新评论时会被顶上来；目标帖子本身就要求已有 ≥10 条评论）
- 已有帖子只更新标题/评论数等字段，不重置状态：已评论(replied/drafted)、已跳过(skipped)的帖子不会被重新生成。
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.client import NodeSeekClient
from ..store.models import Post
from ..store.repo import audit
from ..timeutil import utcnow_naive


@dataclass
class DiscoverResult:
    fetched: int = 0
    new_posts: int = 0
    updated: int = 0
    error: str = ""


def discover_feed(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    page: int = 1,
    max_pages: int = 1,
    sorts: list[str] | tuple[str, ...] | None = None,
) -> DiscoverResult:
    """抓取监测列表（默认只抓“新评论”）并增量入库/更新。异常向上抛，由 runner 捕获。"""
    total = DiscoverResult()
    now = utcnow_naive()
    seen_ids: set[int] = set()
    feed_sorts = list(sorts) if sorts is not None else list(cfg.monitor.feed_tabs or ["replyTime"])
    # 先把所有列表页网络请求做完，再开数据库写事务（避免持锁等待网络阻塞控制台）
    batches: list[tuple[str, int, list]] = []
    for sort in feed_sorts:
        for p in range(page, page + max_pages):
            feed = client.fetch_feed(p, sort=sort)
            batches.append((sort, p, feed))
            total.fetched += len(feed)

    for sort, p, feed in batches:
        for item in feed:
            seen_ids.add(item.post_id)
            post = session.get(Post, item.post_id)
            if post is None:
                post = Post(
                    id=item.post_id,
                    url=item.url,
                    title=item.title,
                    author=item.author,
                    author_uid=item.author_uid,
                    category=item.category,
                    category_key=item.category_key,
                    views=item.views,
                    comment_count=item.comment_count,
                    discovered_at=now,
                    last_observed_at=now,
                    status="watching",
                    pinned=item.pinned,
                    locked=item.locked,
                    source_tab=sort,
                    raw_json={"href": item.href, "feed_page": p, "sort": sort},
                )
                session.add(post)
                total.new_posts += 1
            else:
                changed = False
                for attr, val in (
                    ("title", item.title),
                    ("author", item.author),
                    ("author_uid", item.author_uid),
                    ("category", item.category),
                    ("category_key", item.category_key),
                    ("views", item.views),
                    ("comment_count", item.comment_count),
                    ("pinned", item.pinned),
                    ("locked", item.locked),
                    ("url", item.url),
                ):
                    if val not in (None, "") and getattr(post, attr) != val:
                        setattr(post, attr, val)
                        changed = True
                post.last_observed_at = now
                if changed:
                    total.updated += 1
    audit(
        session,
        "discover_poll",
        fetched=total.fetched,
        new=total.new_posts,
        updated=total.updated,
        seen=len(seen_ids),
        sorts=feed_sorts,
    )
    logger.info(
        "discover feed: fetched={} new={} updated={} sorts={}",
        total.fetched,
        total.new_posts,
        total.updated,
        ",".join(feed_sorts),
    )
    return total
