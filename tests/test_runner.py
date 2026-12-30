from __future__ import annotations

import time

from nsbot.pipeline import publish as pub
from nsbot.pipeline import runner as runner_mod
from nsbot.pipeline.runner import Runner
from nsbot.db import session_scope
from nsbot.models import Draft, Post
from nsbot.repo import set_paused

from .conftest import make_draft, make_post
from .test_generator import GOOD, FakeLLM
from .test_publish import FakeClient, _detail


class DummyClient:
    def check_login(self):  # pragma: no cover - 不应在测试里发起网络
        raise AssertionError("no network in unit test")

    def fetch_feed(self, page=1):
        raise AssertionError("no network in unit test")


def test_runner_generates_due_and_respects_pause(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=5001, title="千兆宽带有必要升 2000M 吗", text="平时就刷视频，偶尔下载。")
    runner = Runner(cfg, factory, llm=FakeLLM([GOOD]), client=DummyClient())
    runner._next_poll = time.monotonic() + 9999  # 跳过轮询

    # 暂停时不生成
    with session_scope(factory) as s:
        set_paused(cfg, s, True, "test")
    runner._loop_once()
    with session_scope(factory) as s:
        assert s.query(Draft).count() == 0
        assert s.get(Post, 5001).status == "eligible"

    # 恢复后生成待审草稿（不发布）
    with session_scope(factory) as s:
        set_paused(cfg, s, False)
    runner._loop_once()
    with session_scope(factory) as s:
        drafts = s.query(Draft).all()
        assert len(drafts) == 1
        assert drafts[0].status == "pending_review"
        assert drafts[0].post_id == 5001
        assert s.get(Post, 5001).status == "drafted"
        # 没有已批准草稿，不会触发发布
        assert s.query(Draft).filter(Draft.status.in_(["approved", "queued", "published"])).count() == 0


def test_runner_publishes_while_paused(db, cfg, monkeypatch):
    engine, factory = db
    monkeypatch.setattr(pub, "jitter_sleep", lambda *a, **k: 0.0)
    monkeypatch.setattr(pub, "_try_browser_submit", lambda cfg, pid, content: (None, "disabled in tests"))
    with session_scope(factory) as s:
        make_post(s, post_id=5003, status="drafted", comment_count=12, page_count=2, floor_count=12)
        make_draft(s, draft_id="paused-1", post_id=5003, status="approved", text="够用就别升了")
        set_paused(cfg, s, True, "test-pause")
    client = FakeClient(detail=_detail(5003, [0, 11, 12], page=2, page_count=2))
    runner = Runner(cfg, factory, llm=FakeLLM([]), client=client)
    runner._next_poll = time.monotonic() + 9999
    runner._next_login_check = time.monotonic() + 9999
    runner._loop_once()
    with session_scope(factory) as s:
        d = s.get(Draft, "paused-1")
        assert d.status == "published"
        assert s.get(Post, 5003).status == "replied"
    assert client.submit_calls == [(5003, "够用就别升了")]


def test_runner_skips_ineligible_post(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=5002, title="出一个闲置", text="明盘 100", category="交易", category_key="trade")
    runner = Runner(cfg, factory, llm=FakeLLM([GOOD]), client=DummyClient())
    runner._next_poll = time.monotonic() + 9999
    runner._loop_once()
    with session_scope(factory) as s:
        assert s.query(Draft).count() == 0
        p = s.get(Post, 5002)
        assert p.status == "skipped" and "board_excluded" in p.skip_reason


def test_runner_backs_off_after_precheck_retry(db, cfg, monkeypatch):
    engine, factory = db
    calls = []

    def fake_queue(session, cfg, client):
        calls.append(1)
        return pub.PublishOutcome("d1", "deferred", "precheck_retry:SiteError")

    monkeypatch.setattr(runner_mod, "process_publish_queue", fake_queue)
    runner = Runner(cfg, factory, llm=FakeLLM([]), client=DummyClient())
    runner._next_poll = time.monotonic() + 9999
    runner._next_login_check = time.monotonic() + 9999
    runner._loop_once()
    runner._loop_once()
    assert len(calls) == 1
    assert runner._next_publish_try > time.monotonic()


def test_runner_runs_scheduled_cleanup(db, cfg, monkeypatch):
    engine, factory = db
    calls = []

    def fake_cleanup(session, cfg, **kwargs):
        calls.append(1)
        return {"total": 0}

    monkeypatch.setattr(runner_mod, "cleanup_database", fake_cleanup)
    runner = Runner(cfg, factory, llm=FakeLLM([]), client=DummyClient())
    runner._next_poll = time.monotonic() + 9999
    runner._next_login_check = time.monotonic() + 9999
    runner._loop_once()
    runner._loop_once()
    assert len(calls) == 1
    assert runner._next_cleanup_check > time.monotonic()
    cfg.retention.enabled = False
    runner._next_cleanup_check = 0.0
    runner._loop_once()
    assert len(calls) == 1
