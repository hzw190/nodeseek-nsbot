from __future__ import annotations

import re
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import event

from nsbot.learn import build_feedback_prompt
from nsbot.server.app import create_app
from nsbot.db import session_scope
from nsbot.models import AuditLog, ConsoleSession, Draft, Feedback, Post, PostSnapshot
from nsbot.repo import open_circuit
from nsbot.util import utcnow_naive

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
    from nsbot.models import PublishedReply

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


def test_cleanup_stale_drafts(db, cfg):
    engine, factory = db
    with session_scope(factory) as s:
        make_post(s, post_id=2001)
        old = make_draft(s, draft_id="stale-old", post_id=2001, status="pending_review", reviewed=False)
        old.created_at = utcnow_naive() - timedelta(minutes=cfg.monitor.stale_after_minutes + 10)
        make_post(s, post_id=2002)
        make_draft(s, draft_id="fresh", post_id=2002, status="pending_review", reviewed=False)
        s.flush()
    client = _client(cfg, factory)
    q = client.get("/api/queue").json()
    assert q["stale_count"] == 1
    assert q["stale_after_minutes"] == cfg.monitor.stale_after_minutes
    assert [c["id"] for c in q["pending"]] == ["stale-old", "fresh"]
    r = client.post("/api/drafts/cleanup-stale")
    assert r.status_code == 200 and r.json() == {"ok": True, "cleaned": 1}
    with session_scope(factory) as s:
        old_d = s.get(Draft, "stale-old")
        assert old_d.status == "skipped" and old_d.reviewed_at is not None
        assert s.get(Draft, "fresh").status == "pending_review"
        p = s.get(Post, 2001)
        assert p.status == "skipped" and p.skip_reason == "stale_cleanup"
        assert s.get(Post, 2002).status == "eligible"
    q2 = client.get("/api/queue").json()
    assert q2["stale_count"] == 0 and [c["id"] for c in q2["pending"]] == ["fresh"]
    r2 = client.post("/api/drafts/cleanup-stale")
    assert r2.status_code == 200 and r2.json()["cleaned"] == 0


def test_maintenance_cleanup_removes_expired_review_data(db, cfg):
    engine, factory = db
    old = utcnow_naive() - timedelta(days=cfg.retention.days + 2)
    with session_scope(factory) as s:
        make_post(s, post_id=2101)
        make_post(s, post_id=2102)
        old_draft = make_draft(s, draft_id="old-skipped", post_id=2101, status="skipped")
        old_draft.created_at = old
        old_draft.updated_at = old
        make_draft(s, draft_id="new-skipped", post_id=2102, status="skipped")
        stale_pending = make_draft(s, draft_id="stale-pending", post_id=2102, status="pending_review", reviewed=False)
        stale_pending.created_at = utcnow_naive() - timedelta(minutes=cfg.monitor.stale_after_minutes + 5)
        s.add_all([
            Feedback(draft_id="old-skipped", post_id=2101, decision="rejected", created_at=old),
            Feedback(draft_id="new-skipped", post_id=2102, decision="rejected", created_at=utcnow_naive()),
            AuditLog(ts=old, event="old_event"),
            AuditLog(ts=utcnow_naive(), event="keep_event"),
            PostSnapshot(post_id=2101, captured_at=old),
            PostSnapshot(post_id=2102, captured_at=utcnow_naive()),
        ])
        s.flush()
    client = _client(cfg, factory)
    with session_scope(factory) as s:
        s.add(ConsoleSession(digest="expired-session", expires_at=utcnow_naive() - timedelta(hours=1)))
    r = client.post("/api/maintenance/cleanup", json={"days": cfg.retention.days})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["drafts"] == 1 and body["feedback"] == 1
    assert body["audit_log"] == 1 and body["post_snapshots"] == 1 and body["sessions"] == 1
    assert body["stale_drafts"] == 1 and body["total"] == 6
    with session_scope(factory) as s:
        assert s.get(Draft, "old-skipped") is None
        assert s.get(Draft, "new-skipped") is not None
        stale = s.get(Draft, "stale-pending")
        assert stale is not None and stale.status == "skipped"
        assert s.query(Feedback).filter(Feedback.draft_id == "old-skipped").one_or_none() is None
        assert s.query(Feedback).filter(Feedback.draft_id == "new-skipped").one_or_none() is not None
        assert s.query(AuditLog).filter(AuditLog.event == "old_event").one_or_none() is None
        assert s.query(AuditLog).filter(AuditLog.event == "keep_event").one_or_none() is not None
        assert s.query(PostSnapshot).filter(PostSnapshot.post_id == 2101).one_or_none() is None
        assert s.query(PostSnapshot).filter(PostSnapshot.post_id == 2102).one_or_none() is not None
        assert s.get(ConsoleSession, "expired-session") is None
    stats = client.get("/api/stats").json()
    assert stats["cleanup"]["days"] == cfg.retention.days
    assert stats["cleanup"]["counts"]["total"] == 6
    assert stats["config"]["retention_days"] == cfg.retention.days
    assert stats["config"]["retention_interval_hours"] == cfg.retention.interval_hours
    assert client.post("/api/maintenance/cleanup", json={"days": 0}).status_code == 400
    assert client.post("/api/maintenance/cleanup", json={"days": 9999}).status_code == 400
