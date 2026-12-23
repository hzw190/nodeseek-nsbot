from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nsbot.config import AppConfig, load_app_config
from nsbot.store.db import create_db_engine, init_db, make_session_factory, session_scope
from nsbot.store.models import Comment, Draft, Post
from nsbot.timeutil import utcnow_naive


TEST_PASSWORD = "test-only-passphrase"


@pytest.fixture(autouse=True)
def console_environment(monkeypatch):
    monkeypatch.setenv("NSBOT_UI_PASSWORD", TEST_PASSWORD)
    monkeypatch.setenv("NSBOT_UI_SECURE_COOKIE", "0")
    monkeypatch.delenv("NSBOT_UI_BASE_PATH", raising=False)


def login_console(client):
    response = client.post("/api/login", json={"password": TEST_PASSWORD})
    assert response.status_code == 200
    return client


@pytest.fixture
def cfg(tmp_path: Path) -> AppConfig:
    cfg = load_app_config()
    cfg.paths.db_path = str(tmp_path / "nsbot.db")
    cfg.paths.data_dir = str(tmp_path / "data")
    cfg.paths.log_dir = str(tmp_path / "logs")
    cfg.paths.storage_state_path = str(tmp_path / "storage_state.json")
    cfg.paths.browser_profile_dir = str(tmp_path / "profile")
    cfg.paths.stop_file = str(tmp_path / "STOP")
    cfg.generation.kaomoji_probability = 0.0
    cfg.checkin.enabled = False  # 单元测试不触发每日签到网络请求
    cfg.mode = "review"
    return cfg


@pytest.fixture
def db(cfg: AppConfig):
    engine = create_db_engine(cfg.db_path)
    init_db(engine)
    factory = make_session_factory(engine)
    yield engine, factory
    engine.dispose()


def make_post(
    session,
    *,
    post_id: int = 1001,
    title: str = "家里千兆宽带有必要升 2000M 吗",
    text: str = "现在千兆平时除了测速基本用不满，运营商说可以加钱升 2000M。",
    category: str = "日常",
    category_key: str = "daily",
    comment_count: int = 12,
    page_count: int = 2,
    floor_count: int = 12,
    status: str = "eligible",
    age_minutes: int = 25,
    author_uid: int = 5566,
    author: str = "tester",
    pinned: bool = False,
    locked: bool = False,
    content_md: str | None = None,
) -> Post:
    post = Post(
        id=post_id,
        url=f"https://www.nodeseek.com/post-{post_id}-1",
        title=title,
        author=author,
        author_uid=author_uid,
        category=category,
        category_key=category_key,
        content_md=content_md if content_md is not None else text,
        text=text,
        created_at=utcnow_naive() - timedelta(minutes=age_minutes),
        discovered_at=utcnow_naive() - timedelta(minutes=age_minutes),
        status=status,
        comment_count=comment_count,
        page_count=page_count,
        floor_count=floor_count,
        pinned=pinned,
        locked=locked,
        eligible_at=utcnow_naive() - timedelta(seconds=1) if status == "eligible" else None,
    )
    session.add(post)
    session.flush()
    return post


def add_comments(session, post_id: int, texts: list[str], *, start_floor: int = 1) -> None:
    for i, t in enumerate(texts):
        session.add(
            Comment(
                post_id=post_id,
                comment_id=1000000 + start_floor + i,
                floor_index=start_floor + i,
                author=f"user{i}",
                author_uid=9000 + i,
                text=t,
                content_md=t,
            )
        )


def make_draft(
    session,
    *,
    draft_id: str = "draft-1",
    post_id: int = 1001,
    status: str = "approved",
    text: str = "够用就别升了",
    reviewed: bool = True,
) -> Draft:
    draft = Draft(
        id=draft_id,
        post_id=post_id,
        status=status,
        primary_text=text,
        final_text=text,
        ai_score=0.05,
        total_score=0.6,
        reason="test",
        created_at=utcnow_naive(),
        reviewed_at=utcnow_naive() if reviewed else None,
        idempotency_key=f"key-{draft_id}",
    )
    session.add(draft)
    session.flush()
    return draft
