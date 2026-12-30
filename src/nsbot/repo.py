"""常用数据访问辅助：状态 KV、审计、日统计、去重历史、熔断/暂停。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import AppConfig
from .models import AuditLog, ConsoleSession, DailyStat, Draft, Feedback, KVState, Post, PostSnapshot, PublishedReply
from .util import local_today, tz, utcnow_naive

# ---------- KV ----------

def get_kv(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(KVState, key)
    if row is None or row.value is None:
        return default
    return row.value


def set_kv(session: Session, key: str, value: dict[str, Any]) -> None:
    row = session.get(KVState, key)
    if row is None:
        session.add(KVState(key=key, value=value))
    else:
        row.value = value
        row.updated_at = utcnow_naive()


# ---------- 审计 ----------

def audit(
    session: Session,
    event: str,
    entity_type: str = "",
    entity_id: str | int = "",
    **detail: Any,
) -> None:
    session.add(
        AuditLog(
            event=event,
            entity_type=entity_type,
            entity_id=str(entity_id),
            detail=detail or {},
        )
    )


# ---------- 日统计 ----------

def get_daily(session: Session, date_str: str, create: bool = True) -> DailyStat | None:
    row = session.get(DailyStat, date_str)
    if row is None and create:
        row = DailyStat(date=date_str)
        session.add(row)
        session.flush()
    return row


def bump_daily(session: Session, date_str: str, **deltas: int) -> DailyStat:
    row = get_daily(session, date_str, create=True)
    assert row is not None
    for k, v in deltas.items():
        if hasattr(row, k):
            setattr(row, k, (getattr(row, k) or 0) + int(v))
    return row


def today_str(cfg: AppConfig) -> str:
    return local_today(cfg.site.timezone).isoformat()


def day_bounds_utc(date_str: str, tz_name: str = "Asia/Shanghai") -> tuple[datetime, datetime]:
    """本地日期 -> [start_utc_naive, end_utc_naive)。"""
    d = date.fromisoformat(date_str)
    local_zone = tz(tz_name)
    start_local = datetime(d.year, d.month, d.day, tzinfo=local_zone)
    end_local = start_local + timedelta(days=1)
    start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_local.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, end_utc


# ---------- 发布/草稿查询 ----------

def _published_texts(session: Session, limit: int) -> list[str]:
    rows = session.execute(
        select(PublishedReply.content).order_by(PublishedReply.published_at.desc()).limit(limit)
    ).scalars().all()
    return [str(x) for x in rows if x]


def _draft_texts(session: Session, limit: int) -> list[str]:
    stmt = (
        select(Draft.final_text)
        .where(Draft.final_text != "")
        .where(Draft.status.in_(["pending_review", "approved", "queued", "publishing", "published"]))
        .order_by(Draft.created_at.desc())
        .limit(limit)
    )
    rows = session.execute(stmt).scalars().all()
    return [str(x) for x in rows if x]


def recent_reply_texts(session: Session, limit: int = 200) -> list[str]:
    """近 limit 条已发 + 待发的回复文本，用于去重。"""
    rows = _published_texts(session, limit) + _draft_texts(session, limit)
    return list(dict.fromkeys(rows))[:limit]


def published_for_post(session: Session, post_id: int) -> PublishedReply | None:
    return session.execute(
        select(PublishedReply).where(PublishedReply.post_id == post_id).limit(1)
    ).scalar_one_or_none()


def active_draft_for_post(session: Session, post_id: int) -> Draft | None:
    """同一帖子只允许一条仍在审核/排队/已发布中的草稿。"""
    stmt = (
        select(Draft)
        .where(Draft.post_id == post_id)
        .where(Draft.status.in_(["pending_review", "approved", "queued", "publishing", "published"]))
        .order_by(Draft.created_at.desc())
        .limit(1)
    )
    return session.execute(stmt).scalar_one_or_none()


def last_published_at(session: Session) -> datetime | None:
    return session.execute(select(func.max(PublishedReply.published_at))).scalar_one_or_none()


def count_published_since(session: Session, since_utc: datetime) -> int:
    return int(
        session.execute(
            select(func.count(PublishedReply.id)).where(PublishedReply.published_at >= since_utc)
        ).scalar_one()
    )


def count_published_on_date(session: Session, date_str: str, tz_name: str = "Asia/Shanghai") -> int:
    start, end = day_bounds_utc(date_str, tz_name)
    return int(
        session.execute(
            select(func.count(PublishedReply.id)).where(
                PublishedReply.published_at >= start, PublishedReply.published_at < end
            )
        ).scalar_one()
    )


def count_drafts_today(session: Session, date_str: str, tz_name: str = "Asia/Shanghai") -> int:
    start, end = day_bounds_utc(date_str, tz_name)
    return int(
        session.execute(
            select(func.count(Draft.id)).where(Draft.created_at >= start, Draft.created_at < end)
        ).scalar_one()
    )


def recently_replied_authors(session: Session, hours: float) -> set[int]:
    """最近 hours 小时内已回复过的作者 uid 集合（用于作者冷却）。"""
    since = utcnow_naive() - timedelta(hours=hours)
    rows = session.execute(
        select(PublishedReply.post_id).where(PublishedReply.published_at >= since)
    ).scalars().all()
    if not rows:
        return set()
    from .models import Post

    uids = session.execute(
        select(Post.author_uid).where(Post.id.in_(list(rows))).where(Post.author_uid.is_not(None))
    ).scalars().all()
    return {int(u) for u in uids if u}


# ---------- 暂停 / 熔断 ----------

def is_paused(cfg: AppConfig, session: Session) -> tuple[bool, str]:
    if cfg.stop_file.exists():
        try:
            reason = cfg.stop_file.read_text(encoding="utf-8").strip()
        except Exception:  # noqa: BLE001
            reason = ""
        return True, reason or "STOP 文件存在"
    val = get_kv(session, "paused") or {}
    if val.get("paused"):
        return True, str(val.get("reason") or "控制台暂停")
    return False, ""


def set_paused(cfg: AppConfig, session: Session, paused: bool, reason: str = "") -> None:
    set_kv(session, "paused", {"paused": paused, "reason": reason, "at": utcnow_naive().isoformat()})
    if paused:
        cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
        cfg.stop_file.write_text(reason or "paused via nsbot", encoding="utf-8")
    else:
        try:
            cfg.stop_file.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


def circuit_status(session: Session) -> dict[str, Any]:
    val = get_kv(session, "circuit") or {}
    open_until = val.get("open_until")
    is_open = False
    if open_until:
        try:
            is_open = datetime.fromisoformat(open_until) > utcnow_naive()
        except ValueError:
            is_open = False
    display_until = None
    if is_open and open_until:
        try:
            display_until = datetime.fromisoformat(open_until).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        except ValueError:
            display_until = open_until
    return {
        "open": is_open,
        "open_until": display_until,
        "reason": val.get("reason", "") if is_open else "",
        "failures": int(val.get("failures", 0)),
    }


def open_circuit(session: Session, reason: str, hours: float = 12.0) -> dict[str, Any]:
    now = utcnow_naive()
    until = now + timedelta(hours=hours)
    failures = int((get_kv(session, "circuit") or {}).get("failures", 0)) + 1
    set_kv(
        session,
        "circuit",
        {
            "open_until": until.isoformat(),
            "reason": reason,
            "opened_at": now.isoformat(),
            "failures": failures,
        },
    )
    audit(session, "circuit_open", reason=reason, hours=hours, open_until=until.isoformat())
    return circuit_status(session)


def close_circuit(session: Session) -> None:
    set_kv(session, "circuit", {"open_until": None, "reason": "", "failures": 0, "closed_at": utcnow_naive().isoformat()})


def record_publish_failure(session: Session, reason: str, *, hard: bool = True, threshold: int = 2, hours: float = 12.0) -> dict[str, Any]:
    """连续失败达到阈值（或 hard 风控类错误）时打开熔断。"""
    now = utcnow_naive()
    val = get_kv(session, "consecutive_failures") or {}
    count = int(val.get("count", 0)) + 1
    set_kv(session, "consecutive_failures", {"count": count, "at": now.isoformat(), "last_reason": reason})
    if hard or count >= threshold:
        close_circuit(session)  # 重置后打开，保留原失败次数展示
        open_circuit(session, reason, hours)
    return circuit_status(session)


def reset_publish_failures(session: Session) -> None:
    set_kv(session, "consecutive_failures", {"count": 0, "at": utcnow_naive().isoformat()})
    if circuit_status(session).get("open"):
        close_circuit(session)


# ---------- 数据清理 ----------

def expire_stale_drafts(session: Session, cfg: AppConfig, *, now: datetime | None = None) -> int:
    """把超过 stale_after_minutes 未处理的待审核草稿标记为已跳过。"""
    now = now or utcnow_naive()
    cutoff = now - timedelta(minutes=cfg.monitor.stale_after_minutes)
    drafts = session.scalars(
        select(Draft).where(Draft.status.in_(["pending_review", "stale"]), Draft.created_at < cutoff)
    ).all()
    if not drafts:
        return 0
    for draft in drafts:
        draft.status = "skipped"
        draft.reviewed_at = now
        post = session.get(Post, draft.post_id)
        if post is not None and post.status in ("drafted", "eligible"):
            post.status = "skipped"
            post.skip_reason = "stale_cleanup"
    bump_daily(session, today_str(cfg), skipped=len(drafts))
    audit(session, "stale_cleanup", count=len(drafts), stale_after_minutes=cfg.monitor.stale_after_minutes)
    return len(drafts)


def cleanup_database(
    session: Session, cfg: AppConfig, *, now: datetime | None = None, days: int | None = None
) -> dict[str, int]:
    """按保留天数清理过期审核信息：已处理草稿、反馈、审计日志、帖子快照、过期会话。

    待审核与发布队列中的草稿不会被删除；超时未处理的待审核草稿会先标记为已跳过。
    """
    now = now or utcnow_naive()
    keep_days = int(days if days is not None else cfg.retention.days)
    cutoff = now - timedelta(days=keep_days)
    counts: dict[str, int] = {"stale_drafts": expire_stale_drafts(session, cfg, now=now)}
    counts["drafts"] = session.execute(
        delete(Draft).where(
            Draft.status.in_(["rejected", "skipped", "failed", "published"]),
            Draft.updated_at < cutoff,
        )
    ).rowcount or 0
    counts["feedback"] = session.execute(delete(Feedback).where(Feedback.created_at < cutoff)).rowcount or 0
    counts["audit_log"] = session.execute(delete(AuditLog).where(AuditLog.ts < cutoff)).rowcount or 0
    counts["post_snapshots"] = session.execute(
        delete(PostSnapshot).where(PostSnapshot.captured_at < cutoff)
    ).rowcount or 0
    counts["sessions"] = session.execute(
        delete(ConsoleSession).where(ConsoleSession.expires_at <= now)
    ).rowcount or 0
    counts["total"] = sum(counts.values())
    # 本次清理产生的统计与审计在本轮数据删除之后写入，不会被自己删掉
    set_kv(
        session,
        "cleanup_status",
        {"at": now.isoformat(), "days": keep_days, "counts": counts},
    )
    audit(session, "data_cleanup", retention_days=keep_days, **counts)
    return counts
