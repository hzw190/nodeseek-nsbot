from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy import event

from nsbot.learning.feedback import build_feedback_prompt
from nsbot.server.app import create_app
from nsbot.store.db import session_scope
from nsbot.store.models import Draft, Feedback, Post
from nsbot.store.repo import open_circuit

from .conftest import add_comments, login_console, make_draft, make_post


def _client(cfg, factory) -> TestClient:
    return login_console(TestClient(create_app(cfg, factory)))


def test_queue_batches_comments_and_recent_texts(db, cfg):
    engine, factory = db
    with session_scope(factory) as session:
        for i in range(10):
            make_post(session, post_id=100+i)
            make_draft(session, post_id=100+i, draft_id=str(i), status="pending_review")
            add_comments(session, 100+i, [f"{i}-{n}" for n in range(34)], start_floor=10)
    client = _client(cfg, factory)
    queries = []
    event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    cards = client.get("/api/queue").json()["pending"]
    assert len(queries) <= 8
    assert len(cards) == 10
    for card in cards:
        assert [c["floor"] for c in card["comments"]] == list(range(10, 40))
        assert card["comments"][0]["text"] == f"{card['id']}-0"


def test_index_and_empty_queue(db, cfg):
    engine, factory = db
    client = _client(cfg, factory)
    r = client.get("/")
    assert r.status_code == 200 and "<title>NodeSeek回帖助手</title>" in r.text
    assert '<option value="latest" selected>最新优先</option>' in r.text
    q = client.get("/api/queue").json()
    assert q["pending"] == [] and q["queued"] == [] and q["mode"] == "review"
    stats = client.get("/api/stats").json()
    assert stats["mode"] == "review" and stats["pending_count"] == 0
    assert stats["config"]["trigger_min_comments"] == 11
    assert stats["config"]["trigger_min_pages"] == 2
    assert stats["config"]["daily_publish_limit"] == 20


def test_queue_card_and_reject_with_suggestion(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1001, title="千兆宽带升 2000M 值不值", text="现在千兆够用，纠结要不要升。")
        add_comments(s, 1001, ["没必要升", "钱多就升"])
        make_draft(s, draft_id="draft-a", post_id=1001, status="pending_review", text="够用就别升了", reviewed=False)
        s.flush()
    client = _client(cfg, factory)
    q = client.get("/api/queue").json()
    assert len(q["pending"]) == 1
    card = q["pending"][0]
    assert card["id"] == "draft-a" and card["post_title"].startswith("千兆宽带")
    assert card["final_text"] == "够用就别升了" and card["status"] == "pending_review"
    assert card["floor_count"] == 12 and card["page_count"] == 2
    assert len(card["comments"]) == 2
    assert "stale" in card

    r = client.post(
        "/api/drafts/draft-a/reject",
        json={"reason_tag": "太AI", "suggestion": "别用“够用就别升了”这种万能句，具体一点"},
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    with session_scope(factory) as s:
        d = s.get(Draft, "draft-a")
        assert d.status == "rejected" and d.reviewed_at is not None
        p = s.get(Post, 1001)
        assert p.status == "skipped" and p.skip_reason == "user_rejected"
        fb = s.query(Feedback).filter_by(draft_id="draft-a").one()
        assert fb.decision == "rejected" and fb.reason_tag == "太AI"
        assert "万能句" in fb.suggestion
        prompt = build_feedback_prompt(s)
        assert "万能句" in prompt and "太AI" in prompt
    q2 = client.get("/api/queue").json()
    assert q2["pending"] == []
    fb_list = client.get("/api/feedback").json()["items"]
    assert fb_list[0]["suggestion"].startswith("别用")
    stats = client.get("/api/stats").json()
    assert stats["today"]["rejected"] == 1 and stats["rejected_total"] == 1


def test_approve_with_edit_then_queued(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1002, title="测试帖", text="正文")
        make_draft(s, draft_id="draft-b", post_id=1002, status="pending_review", text="原来的回复", reviewed=False)
        s.flush()
    client = _client(cfg, factory)
    r = client.post("/api/drafts/draft-b/approve", json={"text": "我改过的回复"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    with session_scope(factory) as s:
        d = s.get(Draft, "draft-b")
        assert d.status == "approved" and d.final_text == "我改过的回复" and d.reviewed_at is not None
        fb = s.query(Feedback).filter_by(draft_id="draft-b", decision="edited").one()
        assert fb.original_text == "原来的回复" and fb.edited_text == "我改过的回复"
    q = client.get("/api/queue").json()
    assert q["pending"] == [] and len(q["queued"]) == 1 and q["queued"][0]["id"] == "draft-b"
    stats = client.get("/api/stats").json()
    assert stats["today"]["approved"] == 1 and stats["queue"]["queued"] == 1
    # 已批准的草稿不能再走 reject
    r2 = client.post("/api/drafts/draft-b/reject", json={"reason_tag": "x"})
    assert r2.status_code == 409


def test_approve_rejects_unsafe_edit(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1003)
        make_draft(s, draft_id="draft-c", post_id=1003, status="pending_review", reviewed=False)
        s.flush()
    client = _client(cfg, factory)
    r = client.post("/api/drafts/draft-c/approve", json={"text": "加我微信 abc12345 拉群"})
    assert r.status_code == 400 and "安全" in r.json()["detail"]


def test_queue_third_candidate_is_local_quick_reply(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1010, title="这波降智太离谱了直接翻车", text="无语了真的服了", category="日常", category_key="daily")
        d = make_draft(s, draft_id="draft-q", post_id=1010, status="pending_review", text="主文案", reviewed=False)
        d.candidates = [
            {"text": "备选一", "ai_score": 0.1, "total": 0.7, "archetype": "agree", "reject_reasons": []},
            {"text": "备选二", "ai_score": 0.1, "total": 0.6, "archetype": "quip", "reject_reasons": []},
            {"text": "备选三最差", "ai_score": 0.2, "total": 0.3, "archetype": "joke", "reject_reasons": []},
        ]
        s.flush()
    client = _client(cfg, factory)
    q = client.get("/api/queue").json()
    card = q["pending"][0]
    assert len(card["candidates"]) == 3
    assert [c["text"] for c in card["candidates"][:2]] == ["备选一", "备选二"]
    third = card["candidates"][2]
    assert third["source"] == "quick" and third["quick_group"] == "speechless"
    core = re.sub(r":[a-z]{1,8}\d{1,5}:", "", third["text"]).replace(" ", "")
    assert core and not re.search(r"[，,。.；;！!？?、…~～:：()（）\[\]【】\"'“”‘’]", core)


def test_skip_and_snooze(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=1004)
        make_draft(s, draft_id="draft-d", post_id=1004, status="pending_review", reviewed=False)
        s.flush()
    client = _client(cfg, factory)
    assert client.post("/api/drafts/draft-d/snooze").status_code == 200
    assert client.get("/api/queue").json()["pending"][0]["id"] == "draft-d"
    r = client.post("/api/drafts/draft-d/skip", json={})
    assert r.status_code == 200
    with session_scope(factory) as s:
        assert s.get(Draft, "draft-d").status == "skipped"
        assert s.get(Post, 1004).skip_reason == "user_skip"


def test_pause_and_reset_circuit_and_published(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        open_circuit(s, "test blocked", hours=1)
    client = _client(cfg, factory)
    stats = client.get("/api/stats").json()
    assert stats["circuit"]["open"] is True and stats["circuit"]["reason"] == "test blocked"
    r = client.post("/api/pause", json={"paused": True, "reason": "测试暂停"})
    assert r.status_code == 200
    assert cfg.stop_file.exists()
    stats = client.get("/api/stats").json()
    assert stats["paused"] is True and stats["queue"]["paused"] is True
    assert stats["queue"]["can_publish"] is False
    client.post("/api/pause", json={"paused": False})
    assert not cfg.stop_file.exists()
    r = client.post("/api/reset-circuit")
    assert r.status_code == 200 and r.json()["circuit"]["open"] is False
    # 已发送列表
    from nsbot.store.models import PublishedReply

    with session_scope(factory) as s:
        make_post(s, post_id=1004, title="已发送测试帖")
        s.add(
            PublishedReply(
                draft_id="pub-1",
                post_id=1004,
                content="测试已发送",
                floor=13,
                verified=True,
                method="http",
            )
        )
    items = client.get("/api/published").json()["items"]
    assert len(items) == 1 and items[0]["content"] == "测试已发送" and items[0]["post_title"]
