from __future__ import annotations

from datetime import timedelta

from nsbot.pipeline.discover import discover_feed
from nsbot.pipeline.discover import process_watch_candidates
from nsbot.client import NotFoundError
from nsbot.parsers import CommentData, FeedPost, PostDetail
from nsbot.db import session_scope
from nsbot.models import Comment, Post
from nsbot.util import utcnow_naive

from .conftest import make_post


class FakeClient:
    def __init__(self, feed=None, details=None):
        self.feed = feed or []
        self.details = details or {}
        self.fetch_calls = []

    def fetch_feed(self, page=1, sort="postTime"):
        return self.feed

    def fetch_post(self, post_id, page=1):
        self.fetch_calls.append((post_id, page))
        detail = self.details[(post_id, page)]
        if isinstance(detail, Exception):
            raise detail
        return detail


def make_detail(
    post_id: int,
    *,
    page: int = 1,
    page_count: int = 2,
    floors: list[int] | None = None,
    created_minutes_ago: int = 20,
    title: str = "测试帖子",
    text: str = "帖子正文内容",
    category: str = "日常",
    author: str = "楼主",
    author_uid: int = 100,
) -> PostDetail:
    if floors is None:
        floors = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10] if page == 1 else [11, 12]
    comments: list[CommentData] = []
    created = utcnow_naive() - timedelta(minutes=created_minutes_ago)
    for fl in floors:
        md = text if fl == 0 else f"回复内容 {fl}"
        comments.append(
            CommentData(
                comment_id=5000 + fl,
                floor_index=fl,
                author=author if fl == 0 else f"u{fl}",
                author_uid=author_uid if fl == 0 else 800 + fl,
                content_md=md,
                text=md,
                created_at=created,
                is_op=fl == 0,
            )
        )
    return PostDetail(
        post_id=post_id,
        page=page,
        page_count=page_count,
        title=title,
        category=category,
        category_key="daily",
        views=123,
        author=author,
        author_uid=author_uid,
        created_at=created,
        content_md=text,
        text=text,
        comments=comments,
    )


def test_discover_inserts_and_updates(db, cfg):
    engine, factory = db
    feed = [
        FeedPost(post_id=101, url="https://www.nodeseek.com/post-101-1", title="新帖 A", author="a", author_uid=1,
                 category="日常", category_key="daily", views=5, comment_count=0, pinned=False),
        FeedPost(post_id=102, url="https://www.nodeseek.com/post-102-1", title="置顶", author="a", author_uid=1,
                 category="日常", category_key="daily", views=5, comment_count=500, pinned=True),
    ]
    client = FakeClient(feed=feed)
    with session_scope(factory) as s:
        res = discover_feed(s, cfg, client, sorts=("postTime",))
        assert res.new_posts == 2 and res.fetched == 2
    # 第二次：评论数更新 + 新增一条
    feed[0].comment_count = 11
    feed.append(FeedPost(post_id=103, url="https://www.nodeseek.com/post-103-1", title="新帖 B", author="b", author_uid=2,
                         category="技术", category_key="tech", views=1, comment_count=0))
    with session_scope(factory) as s:
        res2 = discover_feed(s, cfg, client, sorts=("postTime",))
        assert res2.new_posts == 1 and res2.updated == 1
        p = s.get(Post, 101)
        assert p.comment_count == 11 and p.status == "watching"
        assert s.get(Post, 102).pinned is True


def test_discover_reply_time_feed_new_and_existing_status_kept(db, cfg):
    """监测“新评论”列表：新帖入库为 watching(source_tab=replyTime)；已跳过/已回复帖子状态不被重置。"""
    engine, factory = db
    with session_scope(factory) as s:
        p_skip = make_post(s, post_id=902, status="skipped", comment_count=12)
        p_skip.skip_reason = "user_skip"
        p_replied = make_post(s, post_id=903, status="replied", comment_count=14)
        p_done_id = p_replied.id
        p_skip_id = p_skip.id
    item_new = FeedPost(post_id=901, url="https://www.nodeseek.com/post-901-1", title="老帖新评论", author="a", author_uid=1,
                        category="日常", category_key="daily", views=5, comment_count=12)
    item_skip = FeedPost(post_id=p_skip_id, url="https://www.nodeseek.com/post-902-1", title="已跳过的帖子", author="a", author_uid=1,
                         category="日常", category_key="daily", views=5, comment_count=13)
    item_replied = FeedPost(post_id=p_done_id, url="https://www.nodeseek.com/post-903-1", title="已回复的帖子", author="a", author_uid=1,
                            category="日常", category_key="daily", views=5, comment_count=15)

    class SortedFake:
        def fetch_feed(self, page=1, sort="postTime"):
            return [item_new, item_skip, item_replied] if sort == "replyTime" else []

    with session_scope(factory) as s:
        res = discover_feed(s, cfg, SortedFake())  # 默认只监测 replyTime
        assert res.new_posts == 1
        newp = s.get(Post, 901)
        assert newp.source_tab == "replyTime" and newp.status == "watching"
        assert s.get(Post, 902).status == "skipped" and s.get(Post, 902).skip_reason == "user_skip"
        assert s.get(Post, 903).status == "replied"


def test_trigger_requires_page_two(db, cfg):
    """列表显示 11 条评论但详情还没到第二页（#11 不存在）时不触发；评论进入第二页才触发。"""
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=201, title="刚发的新帖", text="正文", comment_count=11, page_count=1,
                  floor_count=10, status="watching", age_minutes=10)
    # 只有第一页（#0–#10）：不触发
    client = FakeClient(details={(201, 1): make_detail(201, page=1, page_count=1, floors=[0] + list(range(1, 11)))})
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client, max_checks=5)
        p = s.get(Post, 201)
        assert res.checked == 1 and res.triggered == []
        assert p.status == "watching" and p.page_count == 1 and p.floor_count == 10

    # 评论到第二页（#11 出现）：触发
    with session_scope(factory) as s:
        p = s.get(Post, 201)
        p.comment_count = 11
        p.raw_json = {}  # 清掉上次检查时间，避免 watch_interval 跳过
    client2 = FakeClient(
        details={
            (201, 1): make_detail(201, page=1, page_count=2, floors=[0] + list(range(1, 11))),
            (201, 2): make_detail(201, page=2, page_count=2, floors=[11, 12]),
        }
    )
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client2, max_checks=5)
        p = s.get(Post, 201)
        assert res.triggered == [201]
        assert p.status == "eligible"
        assert p.trigger_at is not None and p.eligible_at is not None
        assert 30 <= (p.eligible_at - p.trigger_at).total_seconds() <= 180  # 随机 0.5–3 分钟
        assert p.page_count == 2 and p.floor_count == 12
        floors = [c.floor_index for c in s.query(Comment).filter_by(post_id=201).all()]
        assert 11 in floors and 12 in floors and 0 in floors
    assert (201, 1) in client2.fetch_calls and (201, 2) in client2.fetch_calls


def test_trigger_skips_pinned_but_allows_high_comment_count(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        # 评论数超过 30 也可以触发（不再限制评论数量；旧帖也不按年龄跳过）
        make_post(s, post_id=202, comment_count=31, page_count=4, floor_count=31, age_minutes=999, status="watching")
        make_post(s, post_id=203, comment_count=30, page_count=3, floor_count=30, age_minutes=20, pinned=True, status="watching")
        make_post(s, post_id=204, comment_count=12, page_count=2, floor_count=10, age_minutes=1200, status="watching")
    client = FakeClient(
        details={
            (202, 1): make_detail(202, page=1, page_count=4, floors=[0] + list(range(1, 11)), created_minutes_ago=999),
            (202, 2): make_detail(202, page=2, page_count=4, floors=list(range(11, 21)), created_minutes_ago=999),
            (204, 1): make_detail(204, page=1, page_count=2, floors=[0] + list(range(1, 11)), created_minutes_ago=1200),
            (204, 2): make_detail(204, page=2, page_count=2, floors=[11, 12], created_minutes_ago=1200),
        }
    )
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client, max_checks=10)
        assert s.get(Post, 203).status == "skipped" and s.get(Post, 203).skip_reason == "pinned"
        assert s.get(Post, 202).status == "eligible"
        assert s.get(Post, 204).status == "eligible"
        assert {202, 204}.issubset(set(res.triggered))
        assert 203 not in [p for p, _ in client.fetch_calls]


def test_trigger_skips_already_commented_and_own_post(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=205, comment_count=12, page_count=2, floor_count=10, age_minutes=10, status="watching")
        make_post(s, post_id=206, comment_count=12, page_count=2, floor_count=10, age_minutes=10, status="watching")
    d205_1 = make_detail(205, page=1, page_count=2, floors=[0] + list(range(1, 11)))
    d205_1.comments[3].is_own = True  # 我们已在这个帖子回复过
    d205_2 = make_detail(205, page=2, page_count=2, floors=[11, 12])
    d206_1 = make_detail(206, page=1, page_count=2, floors=[0] + list(range(1, 11)))
    d206_1.comments[0].is_own = True  # 自己发的帖
    d206_2 = make_detail(206, page=2, page_count=2, floors=[11, 12])
    client = FakeClient(details={(205, 1): d205_1, (205, 2): d205_2, (206, 1): d206_1, (206, 2): d206_2})
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client, max_checks=5)
        assert res.triggered == []
        assert s.get(Post, 205).status == "skipped" and s.get(Post, 205).skip_reason == "already_commented"
        assert s.get(Post, 206).status == "skipped" and s.get(Post, 206).skip_reason == "own_post"


def test_watch_max_checks_limits_requests(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=301, comment_count=11, page_count=2, floor_count=10, age_minutes=10, status="watching")
        make_post(s, post_id=302, comment_count=12, page_count=2, floor_count=10, age_minutes=10, status="watching")
    client = FakeClient(
        details={
            (301, 1): make_detail(301, page_count=1, floors=[0] + list(range(1, 11))),
            (302, 1): make_detail(302, page_count=1, floors=[0] + list(range(1, 11))),
        }
    )
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client, max_checks=1)
        assert res.checked == 1
        assert len(client.fetch_calls) == 1


def test_watch_skips_deleted_post(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=207, comment_count=12, page_count=2, floor_count=10, age_minutes=10, status="watching")
    client = FakeClient(details={(207, 1): NotFoundError("HTTP 404 not found")})
    with session_scope(factory) as s:
        res = process_watch_candidates(s, cfg, client, max_checks=5)
        p = s.get(Post, 207)
        assert p.status == "skipped" and p.skip_reason == "post_not_found"
        assert res.skipped == [(207, "post_not_found")]
        assert res.errors == []
