from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from nsbot.config import GenerationCfg
from nsbot.pipeline import publish as pub
from nsbot.pipeline.publish import (
    can_publish_now,
    current_daily_limit,
    process_publish_queue,
    publish_draft,
)
from nsbot.client import BlockedError, NotFoundError, SubmitError
from nsbot.parsers import CommentData, PostDetail
from nsbot.db import session_scope
from nsbot.models import Draft, Post, PublishedReply
from nsbot.repo import circuit_status, get_daily, set_paused, today_str
from nsbot.util import to_local, utcnow_naive

from .conftest import make_draft, make_post


def _detail(post_id: int, floors: list[int], page: int = 1, page_count: int = 2, comment_text: str = "别人回复"):
    coms = []
    for f in floors:
        coms.append(
            CommentData(
                comment_id=7000 + f,
                floor_index=f,
                author="x" if f > 0 else "op",
                content_md=comment_text if f > 0 else "帖子",
                text=comment_text if f > 0 else "帖子",
                is_op=f == 0,
            )
        )
    return PostDetail(
        post_id=post_id,
        page=page,
        page_count=page_count,
        title="测试帖",
        author="op",
        content_md="帖子",
        text="帖子",
        comments=coms,
    )


class FakeClient:
    def __init__(self, detail=None, submit_result=None, submit_error=None, verify=(True, 13)):
        self.detail = detail
        self.submit_result = submit_result or {"success": True, "redirect": "/post-1001-2", "redirectHash": "#13"}
        self.submit_error = submit_error
        self.verify = verify
        self.submit_calls = []
        self.fetch_calls = []
        self.verify_calls = []

    def fetch_post(self, post_id, page=1):
        self.fetch_calls.append((post_id, page))
        if isinstance(self.detail, Exception):
            raise self.detail
        d = self.detail
        return PostDetail(
            post_id=d.post_id,
            page=page,
            page_count=d.page_count,
            title=d.title,
            author=d.author,
            content_md=d.content_md,
            text=d.text,
            comments=d.comments,
            created_at=d.created_at,
        )

    def submit_comment(self, post_id, content_md):
        self.submit_calls.append((post_id, content_md))
        if self.submit_error:
            raise self.submit_error
        return self.submit_result

    def verify_reply_visible(self, post_id, content_text, comment_id=None):
        self.verify_calls.append((post_id, content_text, comment_id))
        if isinstance(self.verify, Exception):
            raise self.verify
        return self.verify


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(pub, "jitter_sleep", lambda *a, **k: 0.0)
    monkeypatch.setattr(pub, "_try_browser_submit", lambda cfg, pid, content: (None, "disabled in tests"))


@pytest.fixture
def all_day(cfg):
    return cfg


def test_publish_success(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted", comment_count=12, page_count=2, floor_count=12)
        make_draft(s, draft_id="d1", post_id=1001, status="approved", text="够用就别升了")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2, page_count=2))
        out = publish_draft(s, all_day, s.get(Draft, "d1"), client)
        assert out.status == "published" and out.floor == 13
        d = s.get(Draft, "d1")
        assert d.status == "published" and d.published_floor == 13 and d.published_at is not None
        pr = s.query(PublishedReply).filter_by(draft_id="d1").one()
        assert pr.post_id == 1001 and pr.floor == 13 and pr.verified is True and pr.method == "http"
        assert client.submit_calls == [(1001, "够用就别升了")]
        assert s.get(Post, 1001).status == "replied"
        daily = get_daily(s, today_str(all_day), create=False)
        assert daily.published == 1
        assert not circuit_status(s)["open"]


def test_publish_duplicate_comment_cancelled(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted", comment_count=13, page_count=2, floor_count=13)
        make_draft(s, draft_id="d2", post_id=1001, status="approved", text="够用就别升了")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12, 13], page=2, page_count=2, comment_text="够用就别升了"))
        out = publish_draft(s, all_day, s.get(Draft, "d2"), client)
        assert out.status == "skipped" and out.reason == "duplicate_in_thread"
        assert s.get(Draft, "d2").status == "skipped"
        assert client.submit_calls == []


def test_publish_allows_high_comment_count(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted", comment_count=31, page_count=4, floor_count=31)
        make_draft(s, draft_id="d3", post_id=1001, status="approved", text="够用就别升了")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0] + list(range(1, 32)), page=4, page_count=4))
        out = publish_draft(s, all_day, s.get(Draft, "d3"), client)
        assert out.status == "published"
        assert s.get(Draft, "d3").status == "published"
        assert len(client.submit_calls) == 1


def test_publish_safety_recheck_cancels_risky_post(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        p = make_post(s, post_id=1001, status="drafted", title="Claude 过门户的一些疑问", text="帮忙过验证怎么收费")
        make_draft(s, draft_id="d-safe", post_id=1001, status="approved", text="这生意水挺深吧")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2))
        out = publish_draft(s, all_day, s.get(Draft, "d-safe"), client)
        assert out.status == "skipped" and out.reason.startswith("safety_post")
        assert s.get(Draft, "d-safe").status == "skipped"
        assert client.submit_calls == []
        assert s.get(Post, 1001).status == "skipped"


def test_publish_blocked_opens_circuit(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted")
        make_draft(s, draft_id="d4", post_id=1001, status="approved")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2), submit_error=BlockedError("403 challenge"))
        out = publish_draft(s, all_day, s.get(Draft, "d4"), client)
        assert out.status == "failed"
        assert s.get(Draft, "d4").status == "failed" and "blocked" in s.get(Draft, "d4").error
        cs = circuit_status(s)
        assert cs["open"] is True and cs["failures"] == 1
        assert "blocked" in cs["reason"]
        ok, reason = can_publish_now(s, all_day)
        assert not ok and "circuit_open" in reason


def test_two_soft_failures_open_circuit(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted")
        make_post(s, post_id=1002, status="drafted")
        make_draft(s, draft_id="d5", post_id=1001, status="approved")
        make_draft(s, draft_id="d6", post_id=1002, status="approved", text="另一个回复")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2), submit_error=SubmitError("boom"))
        publish_draft(s, all_day, s.get(Draft, "d5"), client)
        assert not circuit_status(s)["open"]
        client2 = FakeClient(detail=_detail(1002, [0, 11, 12], page=2), submit_error=SubmitError("boom2"))
        publish_draft(s, all_day, s.get(Draft, "d6"), client2)
        assert circuit_status(s)["open"]


def test_publish_http_success_but_verify_fails_still_published(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted")
        make_draft(s, draft_id="d7", post_id=1001, status="approved")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2), verify=(False, None))
        out = publish_draft(s, all_day, s.get(Draft, "d7"), client)
        assert out.status == "published"
        pr = s.query(PublishedReply).filter_by(draft_id="d7").one()
        assert pr.verified is False


def test_no_double_publish_for_same_post(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted")
        make_draft(s, draft_id="d8", post_id=1001, status="approved")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2))
        publish_draft(s, all_day, s.get(Draft, "d8"), client)
        # 伪造第二条可发草稿（不同 id），应被“帖子已发布”拦截
        make_draft(s, draft_id="d9", post_id=1001, status="approved", text="再来一条")
        s.flush()
        out2 = publish_draft(s, all_day, s.get(Draft, "d9"), client)
        assert out2.status == "skipped"
        assert len(client.submit_calls) == 1


def test_can_publish_now_limits(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        # 任何时间都可以发布
        ok, reason = can_publish_now(s, cfg)
        assert ok, reason
        # 「暂停运行」只暂停监测与生成，不影响已确认回复的发布
        set_paused(cfg, s, True, "test")
        ok, reason = can_publish_now(s, cfg)
        assert ok, reason
        set_paused(cfg, s, False)

        # 刚发过一条：review 和 auto 都要等最小随机间隔（发布进队列，后台限流发送）
        make_post(s, post_id=1009, status="replied")
        s.add(
            PublishedReply(
                draft_id="recent-1",
                post_id=1009,
                content="x",
                published_at=utcnow_naive() - timedelta(seconds=5),
                verified=True,
            )
        )
        s.flush()
        for mode in ("review", "auto"):
            cfg.mode = mode
            ok, reason = can_publish_now(s, cfg)
            assert not ok and reason.startswith("min_interval"), (mode, reason)
        cfg.mode = "review"

        # 短时截流：近 10 分钟内已发 5 条（最新一条 60 秒前，已超过随机间隔）→ burst_limit_reached
        cfg.limits.burst_window_minutes = 10
        cfg.limits.burst_limit = 5
        s.query(PublishedReply).delete()
        for i in range(5):
            s.add(
                PublishedReply(
                    draft_id=f"burst-{i}",
                    post_id=1009,
                    content="x",
                    published_at=utcnow_naive() - timedelta(seconds=60 * (i + 1)),
                    verified=True,
                )
            )
        s.flush()
        ok, reason = can_publish_now(s, cfg)
        assert not ok and "burst_limit" in reason, reason

        # 当日额度用尽：开启灰度曲线时第 1 天 limit=3；分布在一小时前，避免短时截流先命中
        cfg.limits.ramp.enabled = True
        assert current_daily_limit(s, cfg) == 3
        s.query(PublishedReply).delete()
        for i in range(3):
            s.add(
                PublishedReply(
                    draft_id=f"seed-{i}",
                    post_id=1009,
                    content="x",
                    published_at=utcnow_naive() - timedelta(hours=1 + i),
                    verified=True,
                )
            )
        s.flush()
        ok, reason = can_publish_now(s, cfg)
        assert not ok and "daily_limit_reached" in reason, reason


def test_process_queue_respects_gate(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, status="drafted")
        make_draft(s, draft_id="q1", post_id=1001, status="approved")
        s.flush()
        client = FakeClient(detail=_detail(1001, [0, 11, 12], page=2))
        out = process_publish_queue(s, cfg, client)
        assert out is not None and out.status == "published"
        assert process_publish_queue(s, cfg, client) is None  # 队列空


def test_publish_precheck_not_found_skips_without_circuit(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1010, status="drafted")
        make_draft(s, draft_id="nf", post_id=1010, status="approved")
        s.flush()
        client = FakeClient(detail=NotFoundError("HTTP 404 not found: https://www.nodeseek.com/post-1010-1"))
        out = publish_draft(s, all_day, s.get(Draft, "nf"), client)
        assert out.status == "skipped" and out.reason == "post_not_found"
        d = s.get(Draft, "nf")
        assert d.status == "skipped" and d.error.startswith("post_not_found")
        p = s.get(Post, 1010)
        assert p.status == "skipped" and p.skip_reason == "post_not_found"
        assert client.submit_calls == []
        assert not circuit_status(s)["open"]


def test_publish_precheck_blocked_defers_and_keeps_draft(db, all_day):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1011, status="drafted")
        make_draft(s, draft_id="pb", post_id=1011, status="approved")
        s.flush()
        client = FakeClient(detail=BlockedError("HTTP 403 challenge"))
        out = publish_draft(s, all_day, s.get(Draft, "pb"), client)
        assert out.status == "deferred" and out.reason.startswith("precheck_blocked")
        d = s.get(Draft, "pb")
        assert d.status == "approved" and "precheck_blocked" in d.error
        cs = circuit_status(s)
        assert cs["open"] is True and cs["failures"] == 1
        assert cs["open_until"].endswith("Z")
        until = datetime.fromisoformat(cs["open_until"].replace("Z", "+00:00")).replace(tzinfo=None)
        delta = (until - utcnow_naive()).total_seconds()
        assert 3500 < delta <= 3600
        assert client.submit_calls == []
