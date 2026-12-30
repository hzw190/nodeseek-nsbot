"""本地审核控制台（FastAPI + 原生 HTML/JS，默认仅监听 127.0.0.1）与口令认证。"""

from __future__ import annotations

import hmac
import json
import os
import random
import re
import secrets
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from .settings import build_settings_payload, fetch_llm_models, update_config_section, update_env_section, update_interests_section, update_persona_section, update_quick_section
from ..config import AppConfig, load_feedback_rules, provider_label
from ..db import session_scope
from ..learn import REJECT_REASON_TAGS, recent_feedback, record_feedback
from ..models import Comment, ConsoleSession, Draft, Feedback, Post, PublishedReply, StyleSample
from ..parsers import extract_image_urls, post_url
from ..pipeline.filters import check_reply_safety
from ..pipeline.publish import queue_summary
from ..pipeline.replies import generate_quick_reply, load_quick_config, split_reply
from ..pipeline.style import load_style_profile
from ..repo import audit, bump_daily, circuit_status, cleanup_database, close_circuit, expire_stale_drafts, get_daily, get_kv, recent_reply_texts, set_paused, today_str, utcnow_naive
from ..util import utcnow_naive

# ---------- app.py ----------
STATIC_DIR = Path(__file__).parent / "static"


def _iso_z(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(microsecond=0).isoformat() + "Z"


class ApproveBody(BaseModel):
    text: str | None = None


class RejectBody(BaseModel):
    reason_tag: str = ""
    suggestion: str = ""


class SkipBody(BaseModel):
    reason: str = "user_skip"


class PauseBody(BaseModel):
    paused: bool
    reason: str = "控制台"


def _queue_comments(session: Session, post_ids: set[int]) -> dict[int, list[dict]]:
    """每个帖子最多取前 30 条回复，批量读取，保留有缺楼的帖子。"""
    comments = defaultdict(list)
    if not post_ids:
        return comments
    rank = func.row_number().over(partition_by=Comment.post_id, order_by=Comment.floor_index)
    rows = select(
        Comment.post_id, Comment.floor_index, Comment.author, Comment.text,
        Comment.stickers, Comment.content_md, rank.label("n"),
    ).where(Comment.post_id.in_(post_ids), Comment.floor_index > 0).subquery()
    for c in session.execute(select(rows).where(rows.c.n <= 30).order_by(rows.c.post_id, rows.c.n)):
        comments[c.post_id].append({
            "floor": c.floor_index, "author": c.author, "text": (c.text or "")[:220],
            "stickers": c.stickers or [], "images": extract_image_urls(c.content_md or ""),
        })
    return comments


def _draft_card(
    cfg: AppConfig, draft: Draft, post: Post | None, comments: list[dict],
    recent: Callable[[], list[str]],
    quick_cfg: dict[str, Any] | None = None,
    avoid_words: list[str] | None = None,
) -> dict[str, Any]:
    now = utcnow_naive()
    age_min = max(0.0, (now - draft.created_at).total_seconds() / 60.0) if draft.created_at else 0.0
    normal_candidates = []
    quick_candidate: dict[str, Any] | None = None
    for c in (draft.candidates or []):
        if not isinstance(c, dict):
            continue
        if c.get("reject_reasons"):
            continue
        payload = {
            "text": c.get("text", ""),
            "archetype": c.get("archetype", ""),
            "ai_score": c.get("ai_score"),
            "total": c.get("total"),
            "style_fit": c.get("style_fit"),
            "relevance": c.get("relevance"),
            "source": c.get("source", ""),
            "quick_group": c.get("quick_group", ""),
            "sticker": c.get("sticker", ""),
        }
        if c.get("source") == "quick":
            quick_candidate = payload
        else:
            normal_candidates.append(payload)
    normal_candidates.sort(key=lambda x: float(x.get("total") or 0), reverse=True)
    normal_top = normal_candidates[:2]
    post_excerpt = (post.text or "")[:600] if post else ""
    post_images = extract_image_urls(post.content_md or "") if post else []
    sd = draft.score_detail or {}

    # 备选回复第三条：固定为本地短评库生成的“短词/短词+表情”（不用大模型）
    def _quick_payload() -> dict[str, Any] | None:
        excluded = {draft.primary_text.strip(), draft.final_text.strip()}
        excluded |= {str(c.get("text", "")).strip() for c in normal_top}
        existing_text = (quick_candidate or {}).get("text", "").strip()
        if quick_candidate and existing_text and existing_text not in excluded:
            return quick_candidate
        try:
            q = generate_quick_reply(
                title=post.title if post else "",
                content=(post.text if post else "") or "",
                category=post.category if post else "",
                comments=[c.get("text", "") for c in comments],
                recent_texts=recent(),
                exclude_texts=list(excluded),
                rng=random.Random(f"quick-card:{draft.id}"),
                config=quick_cfg,
                avoid_words=avoid_words,
            )
        except Exception:  # noqa: BLE001
            return None
        if q is None or q.text in excluded:
            return None
        return {
            "text": q.text,
            "archetype": "quick",
            "tone": q.group_name,
            "ai_score": 0.0,
            "total": 0.0,
            "style_fit": 1.0,
            "relevance": None,
            "source": "quick",
            "quick_group": q.group,
            "sticker": q.sticker,
        }

    third_quick = _quick_payload() if draft.status in ("pending_review", "stale") else None
    out_candidates = list(normal_top)
    if third_quick is not None:
        out_candidates.append(third_quick)

    return {
        "id": draft.id,
        "status": draft.status,
        "post_id": draft.post_id,
        "post_title": post.title if post else (draft.meta or {}).get("post_title", ""),
        "post_url": (post.url if post and post.url else post_url(cfg.site.base_url, draft.post_id, 1)),
        "category": post.category if post else "",
        "author": post.author if post else "",
        "post_created_at": _iso_z(post.created_at) if post else None,
        "page_count": post.page_count if post else None,
        "floor_count": post.floor_count if post else None,
        "comment_count": post.comment_count if post else draft.comment_count_at_draft,
        "comment_count_at_draft": draft.comment_count_at_draft,
        "floor_at_draft": draft.floor_at_draft,
        "post_excerpt": post_excerpt,
        "post_images": post_images,
        "comments": comments,
        "primary_text": draft.primary_text,
        "kaomoji": draft.kaomoji,
        "final_text": draft.final_text,
        "archetype": draft.archetype,
        "tone": draft.tone,
        "ai_score": draft.ai_score,
        "total_score": draft.total_score,
        "reason": draft.reason,
        "score_detail": {
            "style_fit": sd.get("style_fit"),
            "relevance": sd.get("relevance"),
            "bucket": sd.get("bucket"),
            "emoji": sd.get("emoji"),
            "llm": sd.get("llm"),
            "ai_flags": sd.get("ai_flags", [])[:6],
        },
        "candidates": out_candidates,
        "created_at": _iso_z(draft.created_at),
        "updated_at": _iso_z(draft.updated_at),
        "reviewed_at": _iso_z(draft.reviewed_at),
        "published_at": _iso_z(draft.published_at),
        "published_floor": draft.published_floor,
        "age_minutes": round(age_min, 1),
        "stale": age_min > cfg.monitor.stale_after_minutes,
        "error": draft.error,
    }


def create_app(cfg: AppConfig, session_factory: sessionmaker[Session]) -> FastAPI:
    app = FastAPI(title="nsbot console", docs_url=None, redoc_url=None, openapi_url=None)
    install_console_auth(app, cfg, session_factory, STATIC_DIR)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        idx = STATIC_DIR / "index.html"
        if not idx.exists():
            raise HTTPException(500, "missing static/index.html")
        return FileResponse(idx, media_type="text/html; charset=utf-8")

    @app.get("/api/queue")
    def api_queue():
        with session_scope(session_factory) as session:
            # 待审核按生成时间正序：新草稿追加在最下面，避免你正在点按钮时列表跳动
            pending = session.scalars(
                select(Draft).where(Draft.status == "pending_review").order_by(Draft.created_at).limit(200)
            ).all()
            stale_cutoff = utcnow_naive() - timedelta(minutes=cfg.monitor.stale_after_minutes)
            stale_count = session.scalar(
                select(func.count()).select_from(Draft).where(
                    Draft.status.in_(["pending_review", "stale"]),
                    Draft.created_at < stale_cutoff,
                )
            ) or 0
            queued = session.scalars(
                select(Draft).where(Draft.status.in_(["approved", "queued", "publishing"]))
                .order_by(Draft.reviewed_at, Draft.created_at).limit(30)
            ).all()
            ids = {d.post_id for d in pending + queued}
            posts = {p.id: p for p in session.scalars(select(Post).where(Post.id.in_(ids)))} if ids else {}
            comments = _queue_comments(session, ids)
            quick_cfg = load_quick_config()
            avoid_words = load_feedback_rules().get("avoid") or []

            @cache
            def recent():
                return recent_reply_texts(session, 200)

            def card(d: Draft):
                return _draft_card(
                    cfg, d, posts.get(d.post_id), comments[d.post_id], recent,
                    quick_cfg=quick_cfg, avoid_words=avoid_words,
                )

            return {
                "pending": [card(d) for d in pending],
                "queued": [card(d) for d in queued],
                "mode": cfg.mode,
                "server_time": _iso_z(utcnow_naive()),
                "stale_after_minutes": cfg.monitor.stale_after_minutes,
                "stale_count": int(stale_count),
            }

    def _get_draft(session: Session, draft_id: str) -> Draft:
        draft = session.get(Draft, draft_id)
        if draft is None:
            raise HTTPException(404, "draft not found")
        return draft

    @app.post("/api/drafts/{draft_id}/approve")
    def api_approve(draft_id: str, body: ApproveBody | None = None):
        with session_scope(session_factory) as session:
            draft = _get_draft(session, draft_id)
            if draft.status not in ("pending_review", "stale"):
                raise HTTPException(409, f"当前状态不可发送: {draft.status}")
            body = body or ApproveBody()
            edited = (body.text or "").strip() if body.text is not None else ""
            original = draft.final_text
            if edited and edited != original:
                # 用户直接编辑了整条回复文本（可能含表情）：拆出正文与附加表情
                new_text, appendix = split_reply(edited, draft.kaomoji)
                if appendix:
                    draft.primary_text = new_text
                    draft.kaomoji = appendix
                else:
                    draft.primary_text = edited
                    draft.kaomoji = ""
                draft.final_text = edited
                record_feedback(
                    session,
                    cfg,
                    draft=draft,
                    post_id=draft.post_id,
                    decision="edited",
                    reason_tag="人工修改",
                    suggestion="",
                    original_text=original,
                    edited_text=edited,
                )
            safety = check_reply_safety(draft.final_text)
            if not safety.ok:
                raise HTTPException(400, f"内容未通过安全检查：{safety.reason}")
            draft.status = "approved"
            draft.reviewed_at = utcnow_naive()
            draft.error = ""
            bump_daily(session, today_str(cfg), approved=1)
            audit(session, "review_approved", entity_type="draft", entity_id=draft.id, edited=bool(edited and edited != original))
            return {"ok": True, "draft_id": draft.id, "status": draft.status}

    @app.post("/api/drafts/{draft_id}/reject")
    def api_reject(draft_id: str, body: RejectBody):
        with session_scope(session_factory) as session:
            draft = _get_draft(session, draft_id)
            if draft.status not in ("pending_review", "stale"):
                raise HTTPException(409, f"当前状态不可拒绝: {draft.status}")
            draft.status = "rejected"
            draft.reviewed_at = utcnow_naive()
            post = session.get(Post, draft.post_id)
            if post is not None and post.status in ("drafted", "eligible"):
                post.status = "skipped"
                post.skip_reason = "user_rejected"
            record_feedback(
                session,
                cfg,
                draft=draft,
                post_id=draft.post_id,
                decision="rejected",
                reason_tag=(body.reason_tag or "").strip()[:60],
                suggestion=(body.suggestion or "").strip()[:1000],
            )
            audit(
                session,
                "review_rejected",
                entity_type="draft",
                entity_id=draft.id,
                reason_tag=body.reason_tag[:60],
                has_suggestion=bool((body.suggestion or "").strip()),
            )
            return {"ok": True, "draft_id": draft.id, "status": draft.status}

    @app.post("/api/drafts/{draft_id}/skip")
    def api_skip(draft_id: str, body: SkipBody | None = None):
        with session_scope(session_factory) as session:
            draft = _get_draft(session, draft_id)
            if draft.status not in ("pending_review", "stale"):
                raise HTTPException(409, f"当前状态不可跳过: {draft.status}")
            draft.status = "skipped"
            draft.reviewed_at = utcnow_naive()
            post = session.get(Post, draft.post_id)
            if post is not None and post.status in ("drafted", "eligible"):
                post.status = "skipped"
                post.skip_reason = "user_skip"
            bump_daily(session, today_str(cfg), skipped=1)
            audit(session, "review_skipped", entity_type="draft", entity_id=draft.id)
            return {"ok": True, "draft_id": draft.id, "status": draft.status}

    @app.post("/api/drafts/{draft_id}/snooze")
    def api_snooze(draft_id: str):
        with session_scope(session_factory) as session:
            draft = _get_draft(session, draft_id)
            if draft.status not in ("pending_review", "stale"):
                raise HTTPException(409, f"当前状态不可稍后: {draft.status}")
            audit(session, "review_snoozed", entity_type="draft", entity_id=draft.id)
            return {"ok": True, "draft_id": draft.id, "status": draft.status}

    @app.post("/api/drafts/cleanup-stale")
    def api_cleanup_stale():
        """把所有超过超时阈值的待审核草稿批量标记为已跳过，释放待审核列表名额。"""
        with session_scope(session_factory) as session:
            return {"ok": True, "cleaned": expire_stale_drafts(session, cfg)}

    @app.post("/api/maintenance/cleanup")
    def api_maintenance_cleanup(body: dict[str, Any] | None = None):
        """立即清理超过保留天数的已处理草稿、反馈、审计日志、快照与过期会话。"""
        days: int | None = None
        if body and body.get("days") is not None:
            try:
                days = int(body["days"])
            except (TypeError, ValueError):
                raise HTTPException(400, "保留天数必须是整数") from None
            if not (1 <= days <= 3650):
                raise HTTPException(400, "保留天数需在 1–3650 之间")
        with session_scope(session_factory) as session:
            return {"ok": True, **cleanup_database(session, cfg, days=days)}

    @app.post("/api/pause")
    def api_pause(body: PauseBody):
        with session_scope(session_factory) as session:
            set_paused(cfg, session, body.paused, body.reason or "控制台")
            audit(session, "pause_changed", paused=body.paused, reason=body.reason or "控制台")
            return {"ok": True, "paused": body.paused}

    @app.post("/api/reset-circuit")
    def api_reset_circuit():
        with session_scope(session_factory) as session:
            close_circuit(session)
            audit(session, "circuit_reset_manual")
            return {"ok": True, "circuit": circuit_status(session)}

    @app.get("/api/published")
    def api_published(limit: int = 40):
        limit = max(1, min(100, limit))
        with session_scope(session_factory) as session:
            rows = (
                session.execute(
                    select(PublishedReply).order_by(PublishedReply.published_at.desc()).limit(limit)
                )
                .scalars()
                .all()
            )
            posts = {
                p.id: p
                for p in session.execute(
                    select(Post).where(Post.id.in_([r.post_id for r in rows] or [-1]))
                )
                .scalars()
                .all()
            }
            out = []
            for r in rows:
                p = posts.get(r.post_id)
                out.append(
                    {
                        "draft_id": r.draft_id,
                        "post_id": r.post_id,
                        "post_title": p.title if p else "",
                        "post_url": p.url if p and p.url else post_url(cfg.site.base_url, r.post_id, 1),
                        "content": r.content,
                        "floor": r.floor,
                        "verified": r.verified,
                        "method": r.method,
                        "published_at": _iso_z(r.published_at),
                    }
                )
            return {"items": out}

    @app.get("/api/feedback")
    def api_feedback(limit: int = 40):
        limit = max(1, min(100, limit))
        with session_scope(session_factory) as session:
            rows = recent_feedback(session, limit=limit)
            out = [
                {
                    "id": f.id,
                    "draft_id": f.draft_id,
                    "post_id": f.post_id,
                    "decision": f.decision,
                    "reason_tag": f.reason_tag,
                    "suggestion": f.suggestion,
                    "original_text": f.original_text[:300],
                    "edited_text": f.edited_text[:300],
                    "applied": f.applied,
                    "created_at": _iso_z(f.created_at),
                }
                for f in rows
            ]
            return {"items": out, "reason_tags": REJECT_REASON_TAGS}

    @app.get("/api/stats")
    def api_stats():
        with session_scope(session_factory) as session:
            today = today_str(cfg)
            daily = get_daily(session, today, create=True)
            assert daily is not None
            q = queue_summary(session, cfg)
            login = get_kv(session, "login_status") or {}
            fk = get_kv(session, "fetch_failures") or {}
            cleanup = get_kv(session, "cleanup_status") or {}
            # 数量统计
            by_status = dict(
                session.execute(select(Post.status, func.count(Post.id)).group_by(Post.status)).all()
            )
            published_total, rejected_total, pending_count = session.execute(select(
                select(func.count()).select_from(PublishedReply).scalar_subquery(),
                select(func.count()).where(Feedback.decision == "rejected").scalar_subquery(),
                select(func.count()).where(Draft.status == "pending_review").scalar_subquery(),
            )).one()
            samples = dict(session.execute(
                select(StyleSample.source, func.count()).group_by(StyleSample.source)
            ).all())
            profile = load_style_profile(session, "default") or {}
            return {
                "today": {
                    "date": daily.date,
                    "drafted": daily.drafted,
                    "approved": daily.approved,
                    "rejected": daily.rejected,
                    "skipped": daily.skipped,
                    "published": daily.published,
                    "failed": daily.failed,
                    "draft_limit": cfg.limits.daily_draft_limit,
                    "queue_published": q["today_published"],
                    "publish_limit": q["daily_limit"],
                    "publish_limit_cap": q["daily_limit_cap"],
                },
                "queue": q,
                "mode": cfg.mode,
                "paused": q["paused"],
                "pause_reason": q["pause_reason"],
                "circuit": q["circuit"],
                "login": login,
                "fetch_failures": fk,
                "cleanup": cleanup,
                "posts_by_status": by_status,
                "pending_count": pending_count,
                "published_total": published_total,
                "rejected_total": rejected_total,
                "acceptance_rate": round(
                    published_total / max(1, published_total + rejected_total), 3
                ),
                "style": {
                    "own_samples": samples.get("own", 0),
                    "community_samples": samples.get("community", 0),
                    "basis": profile.get("basis"),
                    "count": profile.get("count", 0),
                    "length": profile.get("length", {}),
                    "sticker_rate": profile.get("sticker_rate"),
                },
                "config": {
                    "mode": cfg.mode,
                    "daily_draft_limit": cfg.limits.daily_draft_limit,
                    "daily_publish_limit": cfg.limits.daily_publish_limit,
                    "hourly_publish_limit": cfg.limits.hourly_publish_limit,
                    "burst_window_minutes": cfg.limits.burst_window_minutes,
                    "burst_limit": cfg.limits.burst_limit,
                    "review_min_interval_seconds": cfg.limits.review_min_interval_seconds,
                    "min_publish_interval_minutes": cfg.limits.min_publish_interval_minutes,
                    "ramp_enabled": cfg.limits.ramp.enabled,
                    "ramp_steps": [s.model_dump() for s in cfg.limits.ramp.steps],
                    "trigger_min_comments": cfg.monitor.trigger_min_comments,
                    "trigger_min_pages": cfg.monitor.trigger_min_pages,
                    "poll_interval_seconds": cfg.monitor.poll_interval_seconds,
                    "feed_tabs": cfg.monitor.feed_tabs,
                    "feed_pages": cfg.monitor.feed_pages,
                    "stale_after_minutes": cfg.monitor.stale_after_minutes,
                    "retention_enabled": cfg.retention.enabled,
                    "retention_days": cfg.retention.days,
                    "retention_interval_hours": cfg.retention.interval_hours,
                    "kaomoji_probability": cfg.generation.kaomoji_probability,
                    "llm_providers": [
                        f"{provider_label(e.base_url)}:{c.model}"
                        for c in cfg.llm.candidates if c.enabled
                        for e in cfg.llm.endpoints if e.id == c.endpoint_id
                    ],
                },
                "server_time": _iso_z(utcnow_naive()),
            }

    # ---------- 设置页 ----------

    @app.get("/api/settings")
    def api_get_settings():
        return build_settings_payload(cfg)

    @app.post("/api/settings/llm/models")
    def api_settings_llm_models(payload: dict[str, Any]):
        return fetch_llm_models(
            str(payload.get("base_url") or ""),
            str(payload.get("api_key") or ""),
            str(payload.get("api_key_env") or ""),
        )

    updates = {
        "config": lambda payload: update_config_section(cfg, payload),
        "interests": update_interests_section,
        "persona": update_persona_section,
        "quick_replies": update_quick_section,
        "env": lambda payload: update_env_section(cfg, payload),
    }

    @app.post("/api/settings/{section}")
    def api_settings_update(section: str, payload: dict[str, Any]):
        update = updates.get(section)
        if update is None:
            raise HTTPException(404, "设置项不存在")
        try:
            update(payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        with session_scope(session_factory) as session:
            audit(session, "settings_updated", section=section)
        return {"ok": True, "settings": build_settings_payload(cfg)}

    return app


# ---------- auth.py ----------
REMEMBER_SECONDS = 30 * 86400
SESSION_SECONDS = 12 * 3600
PUBLIC_ASSETS = {"/static/login.css", "/static/login.js", "/static/logo.svg"}


def _password(data_dir: Path) -> bytes:
    value = os.getenv("NSBOT_UI_PASSWORD")
    if not value:
        path = data_dir / "console-password.txt"
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            value = path.read_text(encoding="utf-8-sig").rstrip("\r\n")
        else:
            value = secrets.token_urlsafe(24)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value + "\n")
            print(f"控制台初始口令已保存至 {path}，请妥善保管。")
    if len(value.strip()) < 6 or len(value) > 1024:
        raise ValueError("控制台口令须为 6 至 1024 个字符，请检查 NSBOT_UI_PASSWORD 或 console-password.txt")
    return value.encode("utf-8")


def install_console_auth(
    app: FastAPI, cfg: AppConfig, factory: sessionmaker[Session], static_dir: Path
) -> None:
    password = _password(cfg.data_dir)
    # 反向代理剥离路径前缀，重定向和 Cookie 仍需使用外部路径。
    prefix = os.getenv("NSBOT_UI_BASE_PATH", "").rstrip("/")
    if not re.fullmatch(r"(/[A-Za-z0-9_-]+)*", prefix):
        raise ValueError("NSBOT_UI_BASE_PATH 格式错误")
    cookie_path = prefix + "/"
    secure_name = "__Secure-nsbot" if prefix else "__Host-nsbot"
    force_secure = os.getenv("NSBOT_UI_SECURE_COOKIE", "").lower() in {"1", "true", "yes"}
    # 单进程控制台按来源限速，失败记录占用的内存有上限。
    failures: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def digest(token: str) -> str:
        # 只在数据库中保存与当前口令绑定的摘要。更换口令并重启后旧 Cookie 不再匹配。
        return hmac.digest(password, token.encode("utf-8"), "sha256").hex()

    def valid(key: str) -> bool:
        with session_scope(factory) as db:
            session = db.get(ConsoleSession, key)
            return session is not None and session.expires_at > utcnow_naive()

    def issue(key: str, old_key: str | None, ttl: int) -> None:
        now = utcnow_naive()
        with session_scope(factory) as db:
            db.execute(delete(ConsoleSession).where(
                (ConsoleSession.expires_at <= now) | (ConsoleSession.digest == old_key)
            ))
            db.add(ConsoleSession(digest=key, expires_at=now + timedelta(seconds=ttl)))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        secure = force_secure or request.url.scheme == "https"
        request.state.cookie = secure_name if secure else "nsbot_session"
        request.state.secure = secure
        token = request.cookies.get(request.state.cookie, "")
        request.state.key = digest(token) if len(token) == 43 else None
        read = request.method in {"GET", "HEAD"}
        origin = request.headers.get("origin")
        cross_site = (
            request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or (origin and origin != f"{request.url.scheme}://{request.url.netloc}")
        )
        if not read and cross_site:
            response = JSONResponse({"detail": "不允许跨站操作"}, status_code=403)
        elif (read and path in PUBLIC_ASSETS) or (request.method == "POST" and path == "/api/login"):
            response = await call_next(request)
        else:
            logged_in = request.state.key and await run_in_threadpool(valid, request.state.key)
            if path == "/login" and read:
                response = RedirectResponse(cookie_path, 303) if logged_in else FileResponse(static_dir / "login.html")
            elif logged_in and read and path == "/static/index.html":
                response = RedirectResponse(cookie_path, 303)
            elif logged_in:
                response = await call_next(request)
            elif read and path in {"/", "/static/index.html"}:
                response = RedirectResponse(prefix + "/login", 303)
            else:
                response = JSONResponse({"detail": "请先登录控制台"}, status_code=401)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https: http:; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'; object-src 'none'"
        )
        return response

    @app.post("/api/login")
    async def login(request: Request):
        ip = request.client.host if request.client else "unknown"
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"detail": "请使用 JSON 提交口令"}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                return JSONResponse({"detail": "输入过长"}, status_code=413)
            body.extend(chunk)
        try:
            payload = json.loads(body)
            candidate = payload.get("password") if isinstance(payload, dict) else None
            if not isinstance(candidate, str):
                raise ValueError
            raw = candidate.encode("utf-8")
        except (ValueError, RecursionError):
            return JSONResponse({"detail": "请输入有效口令"}, status_code=400)

        now = time.monotonic()
        count, until = failures.get(ip, (0, 0.0))
        if now >= until:
            count, until = 0, now + 60
        if count >= 5:
            return JSONResponse({"detail": "尝试次数过多，请稍后重试"}, status_code=429,
                                headers={"Retry-After": str(int(until - now) + 1)})
        if not secrets.compare_digest(password, raw):
            failures[ip] = count + 1, until
            failures.move_to_end(ip)
            if len(failures) > 4096:
                failures.popitem(last=False)
            return JSONResponse({"detail": "口令不正确，请重新输入"}, status_code=401)
        failures.pop(ip, None)
        remember = payload.get("remember") is True
        token = secrets.token_urlsafe(32)
        ttl = REMEMBER_SECONDS if remember else SESSION_SECONDS
        await run_in_threadpool(issue, digest(token), request.state.key, ttl)
        response = JSONResponse({"ok": True})
        response.set_cookie(request.state.cookie, token, max_age=ttl if remember else None,
                            httponly=True, secure=request.state.secure, samesite="lax", path=cookie_path)
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        with session_scope(factory) as db:
            db.execute(delete(ConsoleSession).where(ConsoleSession.digest == request.state.key))
        response = JSONResponse({"ok": True})
        response.delete_cookie(request.state.cookie, path=cookie_path, secure=request.state.secure,
                               httponly=True, samesite="lax")
        return response
