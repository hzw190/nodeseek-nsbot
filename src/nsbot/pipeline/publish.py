"""发布与调度：review/auto 队列、限额、熔断、HTTP 发布 + 浏览器回退（任何时间都可发布）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from .filters import is_near_duplicate
from ..browser import browser_fetch_comment
from ..client import AuthError, BlockedError, NodeSeekClient, NotFoundError, RateLimitError, SiteError, SubmitError
from ..config import AppConfig
from ..models import Draft, Post, PublishedReply
from ..repo import audit, bump_daily, circuit_status, count_published_on_date, count_published_since, get_kv, is_paused, last_published_at, published_for_post, record_publish_failure, reset_publish_failures, set_kv, today_str
from ..util import effective_daily_limit, jitter_sleep, local_now, stable_jitter_seconds, utcnow_naive

@dataclass
class PublishOutcome:
    draft_id: str
    status: str  # published | failed | skipped | deferred
    reason: str = ""
    floor: int | None = None
    comment_id: int | None = None


def get_bot_start_date(session: Session, cfg: AppConfig) -> date:
    key = "bot_start_date"
    val = get_kv(session, key) or {}
    today = local_now(cfg.site.timezone).date()
    if val.get("date"):
        try:
            return date.fromisoformat(val["date"])
        except ValueError:
            pass
    set_kv(session, key, {"date": today.isoformat()})
    session.flush()
    return today


def current_daily_limit(session: Session, cfg: AppConfig) -> int:
    start = get_bot_start_date(session, cfg)
    return effective_daily_limit(cfg, start, local_now(cfg.site.timezone).date())


def published_count_today(session: Session, cfg: AppConfig) -> int:
    return count_published_on_date(session, today_str(cfg), cfg.site.timezone)


def _min_publish_gap_seconds(cfg: AppConfig, last_at: datetime) -> float:
    if cfg.mode == "review":
        bounds = cfg.limits.review_min_interval_seconds
        secs = stable_jitter_seconds("gap-review", last_at.isoformat(), bounds=[int(bounds[0]), int(bounds[1])])
        return float(secs)
    bounds = cfg.limits.min_publish_interval_minutes
    secs = stable_jitter_seconds("gap-auto", last_at.isoformat(), bounds=[int(bounds[0] * 60), int(bounds[1] * 60)])
    return float(secs)


def can_publish_now(
    session: Session,
    cfg: AppConfig,
    *,
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """发送队列闸门：熔断/日限额/小时限额/短时截流/最小随机间隔。

    发布不限制时间段，也不受「暂停运行」影响：暂停只停止监测与生成，已确认的回复仍会按队列发送。
    确认发送的接口只负责入队（立即返回），真正的发送和验证都在后台队列里按这里限流。
    """
    now_utc = now_utc or utcnow_naive()
    circuit = circuit_status(session)
    if circuit.get("open"):
        return False, f"circuit_open: {circuit.get('reason')}"
    limit = current_daily_limit(session, cfg)
    if published_count_today(session, cfg) >= limit:
        return False, f"daily_limit_reached({limit})"
    if count_published_since(session, now_utc - timedelta(hours=1)) >= cfg.limits.hourly_publish_limit:
        return False, "hourly_limit_reached"
    if count_published_since(session, now_utc - timedelta(minutes=cfg.limits.burst_window_minutes)) >= cfg.limits.burst_limit:
        return False, "burst_limit_reached"
    last = last_published_at(session)
    if last is not None:
        gap = _min_publish_gap_seconds(cfg, last)
        elapsed = (now_utc - last).total_seconds()
        if elapsed < gap:
            return False, f"min_interval({int(gap - elapsed)}s left)"
    return True, "ok"


def _try_browser_submit(cfg: AppConfig, post_id: int, content: str) -> tuple[dict[str, Any] | None, str]:
    try:
        res = browser_fetch_comment(cfg, post_id, content, headless=True)
        data = res.get("data") or {}
        if data.get("success"):
            return data, ""
        return None, f"status={res.get('status')} message={data.get('message')}"
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


def parse_floor_from_redirect(data: dict[str, Any]) -> int | None:
    for key in ("redirectHash", "redirect", "hash"):
        val = str(data.get(key) or "")
        m = re.search(r"#(\d+)", val)
        if m:
            return int(m.group(1))
    return None


def _total_comments_latest(client: NodeSeekClient, post_id: int) -> tuple[Any, int]:
    """抓取帖子最新页，返回 (PostDetail 最新页, 当前总楼层数)。"""
    d1 = client.fetch_post(post_id, 1)
    if d1.page_count <= 1:
        return d1, d1.max_floor
    last = client.fetch_post(post_id, d1.page_count)
    return last, max(d1.max_floor, last.max_floor)


def publish_draft(
    session: Session,
    cfg: AppConfig,
    draft: Draft,
    client: NodeSeekClient,
    *,
    now: datetime | None = None,
    allow_browser_fallback: bool = True,
) -> PublishOutcome:
    """发布一条已批准的草稿。幂等：同一草稿不会重复提交。"""
    now = now or utcnow_naive()
    if draft.status not in ("approved", "queued", "publishing"):
        return PublishOutcome(draft.id, "deferred", f"status={draft.status}")
    if published_for_post(session, draft.post_id) is not None:
        draft.status = "skipped"
        draft.error = "post_already_published"
        return PublishOutcome(draft.id, "skipped", "post_already_published")

    post = session.get(Post, draft.post_id)
    if post is None:
        draft.status = "failed"
        draft.error = "post_missing"
        return PublishOutcome(draft.id, "failed", "post_missing")

    # 0) 发布前重新做一次安全检查（审核期间规则可能更新；避免已过时的草稿发到风险话题下）
    from ..config import load_interests
    from .filters import check_post_safety, check_reply_safety

    interests = load_interests()
    p_safety = check_post_safety(post, interests)
    if not p_safety.ok:
        draft.status = "skipped"
        draft.error = f"safety_post: {p_safety.reason}"[:400]
        post.status = "skipped"
        post.skip_reason = p_safety.reason[:200]
        bump_daily(session, today_str(cfg), skipped=1)
        audit(session, "publish_cancelled", entity_type="draft", entity_id=draft.id, reason=f"safety_post: {p_safety.reason}")
        return PublishOutcome(draft.id, "skipped", f"safety_post: {p_safety.reason}")
    r_safety = check_reply_safety(draft.final_text, interests)
    if not r_safety.ok:
        draft.status = "skipped"
        draft.error = f"safety_reply: {r_safety.reason}"[:400]
        post.status = "skipped"
        post.skip_reason = f"safety_reply: {r_safety.reason}"[:200]
        bump_daily(session, today_str(cfg), skipped=1)
        audit(session, "publish_cancelled", entity_type="draft", entity_id=draft.id, reason=f"safety_reply: {r_safety.reason}")
        return PublishOutcome(draft.id, "skipped", f"safety_reply: {r_safety.reason}")

    # 先认领草稿并提交事务：立即释放 SQLite 写锁，后面的抓取/提交/验证等网络等待不会阻塞控制台
    draft.status = "publishing"
    draft.error = ""
    session.commit()

    # 1) 发布前复核帖子状态（是否锁定、是否已被别人说了类似的话）
    try:
        latest, total_floors = _total_comments_latest(client, post.id)
    except NotFoundError as e:
        # 帖子已删除/不存在：立即跳过，不能循环重试（会触发站点风控）
        draft.status = "skipped"
        draft.error = f"post_not_found: {e}"[:400]
        post.status = "skipped"
        post.skip_reason = "post_not_found"
        bump_daily(session, today_str(cfg), skipped=1)
        audit(session, "publish_cancelled", entity_type="draft", entity_id=draft.id, reason="post_not_found")
        session.commit()
        return PublishOutcome(draft.id, "skipped", "post_not_found")
    except (AuthError, BlockedError, RateLimitError) as e:
        # 风控/登录/限流：保留草稿在队列中，短熔断后重试，避免瞬时拦截把待发草稿永久标失败
        draft.status = "approved"
        draft.error = f"precheck_blocked: {e}"[:400]
        record_publish_failure(session, f"precheck:{type(e).__name__}: {e}", hard=True, hours=1)
        audit(session, "publish_precheck_blocked", entity_type="draft", entity_id=draft.id, error=str(e)[:200])
        session.commit()
        return PublishOutcome(draft.id, "deferred", f"precheck_blocked: {type(e).__name__}")
    except SiteError as e:
        # 网络类：放回队列，稍后重试（runner 会退避，避免高频重试触发风控）
        draft.status = "approved"
        draft.error = f"precheck_retry: {e}"[:400]
        session.commit()
        return PublishOutcome(draft.id, "deferred", f"precheck_retry: {type(e).__name__}")

    if latest.locked:
        draft.status = "skipped"
        draft.error = "post_locked"
        post.status = "skipped"
        post.skip_reason = "locked"
        audit(session, "publish_cancelled", entity_type="draft", entity_id=draft.id, reason="post_locked")
        session.commit()
        return PublishOutcome(draft.id, "skipped", "post_locked")

    # 已有评论去重（避免插楼时观点/句子撞车）
    existing_texts = [c.text for c in latest.comments if c.floor_index > 0 and not c.is_own]
    dup = is_near_duplicate(draft.primary_text, existing_texts, cfg.generation)
    if dup.duplicate:
        draft.status = "skipped"
        draft.error = "duplicate_in_thread"
        post.status = "skipped"
        post.skip_reason = "duplicate_in_thread"
        bump_daily(session, today_str(cfg), skipped=1)
        audit(
            session,
            "publish_cancelled",
            entity_type="draft",
            entity_id=draft.id,
            reason="duplicate_in_thread",
            closest=dup.closest[:80],
        )
        session.commit()
        return PublishOutcome(draft.id, "skipped", "duplicate_in_thread")

    # 2) 提交（draft 已是 publishing 状态并已提交事务，这里网络请求不占用数据库写锁）
    method = "http"
    data: dict[str, Any] = {}
    submit_error: Exception | None = None
    try:
        data = client.submit_comment(post.id, draft.final_text)
    except Exception as e:  # noqa: BLE001 - 统一分类并在下面处理
        submit_error = e

    # HTTP 被风控/失败（非登录失效/限流）时，尝试浏览器页面内同源提交回退
    if (
        submit_error is not None
        and allow_browser_fallback
        and not isinstance(submit_error, (AuthError, RateLimitError))
    ):
        fb_data, fb_err = _try_browser_submit(cfg, post.id, draft.final_text)
        if fb_data is not None:
            data = fb_data
            method = "browser"
            submit_error = None
            logger.info("publish fell back to browser submit success draft={} post={}", draft.id, post.id)
        else:
            logger.warning("browser fallback failed draft={} post={}: {}", draft.id, post.id, fb_err[:200])

    if submit_error is not None:
        draft.status = "failed"
        if isinstance(submit_error, AuthError):
            draft.error = f"auth: {submit_error}"[:400]
            record_publish_failure(session, f"auth: {submit_error}", hard=True, hours=24)
        elif isinstance(submit_error, RateLimitError):
            draft.error = f"rate_limit: {submit_error}"[:400]
            record_publish_failure(session, f"rate_limit: {submit_error}", hard=True, hours=12)
        elif isinstance(submit_error, BlockedError):
            draft.error = f"blocked: {submit_error}"[:400]
            record_publish_failure(session, f"blocked: {submit_error}", hard=True, hours=24)
        elif isinstance(submit_error, SubmitError):
            draft.error = f"submit: {submit_error}"[:400]
            record_publish_failure(session, f"submit: {submit_error}", hard=False, threshold=2, hours=12)
        else:
            draft.error = f"site: {submit_error}"[:400]
            record_publish_failure(session, f"site: {submit_error}", hard=False, threshold=2, hours=12)
        logger.warning("publish failed draft={} post={} err={}", draft.id, post.id, submit_error)
        audit(session, "publish_failed", entity_type="draft", entity_id=draft.id, error=str(submit_error)[:200])
        session.commit()
        return PublishOutcome(draft.id, "failed", str(submit_error)[:200])

    # 3) 成功响应：先落库并释放写锁（界面马上看到已发送），验证可见性放到提交之后异步/后台进行
    floor = parse_floor_from_redirect(data)
    comment_id: int | None = None
    published = PublishedReply(
        draft_id=draft.id,
        post_id=post.id,
        comment_id=comment_id,
        floor=floor,
        content=draft.final_text,
        method=method,
        verified=False,
        published_at=utcnow_naive(),
        raw_response={k: v for k, v in data.items() if k in ("success", "redirect", "redirectHash", "message")},
    )
    session.add(published)
    draft.status = "published"
    draft.published_at = published.published_at
    draft.published_floor = floor
    draft.published_comment_id = comment_id
    draft.error = ""
    post.status = "replied"
    bump_daily(session, today_str(cfg), published=1)
    reset_publish_failures(session)
    audit(
        session,
        "published",
        entity_type="draft",
        entity_id=draft.id,
        post_id=post.id,
        floor=floor,
        verified=False,
        mode=cfg.mode,
    )
    session.commit()  # 释放写锁，控制台/审核操作无需等待下面的可见性验证

    # 4) 后台验证回复是否可见（不持有数据库写锁；失败也不影响已发布记录）
    verified = False
    try:
        jitter_sleep([1, 3])
        ok, f2 = client.verify_reply_visible(post.id, draft.primary_text, comment_id=comment_id)
        if ok:
            verified = True
            if f2 is not None:
                floor = f2
                draft.published_floor = f2
                published.floor = f2
            published.verified = True
            audit(session, "reply_verified", entity_type="draft", entity_id=draft.id, post_id=post.id, floor=floor)
            session.commit()
    except SiteError as e:
        logger.warning("verify reply failed (still mark published) draft={}: {}", draft.id, e)
    except Exception as e:  # noqa: BLE001
        logger.warning("verify reply error draft={}: {}", draft.id, e)

    logger.info("published draft={} post={} floor={} verified={}", draft.id, post.id, floor, verified)
    return PublishOutcome(draft.id, "published", "ok", floor=floor, comment_id=comment_id)


def next_queued_draft(session: Session) -> Draft | None:
    return session.execute(
        select(Draft)
        .where(Draft.status.in_(["approved", "queued"]))
        .order_by(Draft.reviewed_at.asc(), Draft.created_at.asc())
        .limit(1)
    ).scalar_one_or_none()


def process_publish_queue(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    now: datetime | None = None,
) -> PublishOutcome | None:
    """若当前允许且队列里有已批准草稿，则发布一条；否则返回 None。"""
    now = now or utcnow_naive()
    draft = next_queued_draft(session)
    if draft is None:
        return None
    ok, reason = can_publish_now(session, cfg, now_utc=now)
    if not ok:
        return PublishOutcome(draft.id, "deferred", reason)
    # 发布前按配置做一次随机 1–4 秒小停顿，避免机械感
    return publish_draft(session, cfg, draft, client, now=now)


def queue_summary(session: Session, cfg: AppConfig) -> dict[str, Any]:
    drafts = session.execute(
        select(Draft).where(Draft.status.in_(["approved", "queued", "publishing"]))
    ).scalars().all()
    ok, reason = can_publish_now(session, cfg)
    circuit = circuit_status(session)
    paused, pause_reason = is_paused(cfg, session)
    return {
        "mode": cfg.mode,
        "paused": paused,
        "pause_reason": pause_reason,
        "circuit": circuit,
        "can_publish": ok,
        "can_publish_reason": reason,
        "queued": len([d for d in drafts if d.status in ("approved", "queued")]),
        "publishing": len([d for d in drafts if d.status == "publishing"]),
        "today_published": published_count_today(session, cfg),
        "daily_limit": current_daily_limit(session, cfg),
        "daily_limit_cap": cfg.limits.daily_publish_limit,
        "hourly_published": count_published_since(session, utcnow_naive() - timedelta(hours=1)),
        "hourly_limit": cfg.limits.hourly_publish_limit,
        "burst_published": count_published_since(session, utcnow_naive() - timedelta(minutes=cfg.limits.burst_window_minutes)),
        "burst_limit": cfg.limits.burst_limit,
        "burst_window_minutes": cfg.limits.burst_window_minutes,
        "review_min_interval_seconds": cfg.limits.review_min_interval_seconds,
    }
