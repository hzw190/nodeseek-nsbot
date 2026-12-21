from __future__ import annotations

import time

from nsbot.pipeline.runner import Runner
from nsbot.store.db import session_scope
from nsbot.store.models import Draft, Post
from nsbot.store.repo import set_paused

from .conftest import make_post
from .test_generator import GOOD, FakeLLM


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
