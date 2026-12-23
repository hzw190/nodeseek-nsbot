"""常驻运行器：监测“新评论”→触发→生成草稿→审核队列→按限额限流发布。

数据库使用原则：绝不在持有 SQLite 写事务时做网络/LLM 等待。
每一段网络请求前先提交事务，控制台点击“确认发送”就不会被后台任务阻塞。
"""

from __future__ import annotations

import random
import threading
import time
from datetime import timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..config import AppConfig
from ..llm import LLMClient
from ..site.client import BlockedError, NodeSeekClient, RateLimitError, SiteError
from ..site.parsers import ParseError
from ..store.db import session_scope
from ..store.models import Post
from ..store.repo import (
    audit,
    bump_daily,
    circuit_status,
    count_drafts_today,
    get_kv,
    is_paused,
    open_circuit,
    recently_replied_authors,
    set_kv,
    today_str,
)
from ..timeutil import utcnow_naive
from .checkin import run_checkin
from .discover import discover_feed
from .generate import generate_draft_for_post
from .publish import process_publish_queue
from .select import evaluate_post
from .watch import process_watch_candidates


class Runner:
    def __init__(
        self,
        cfg: AppConfig,
        session_factory: sessionmaker[Session],
        *,
        llm: LLMClient | None = None,
        client: NodeSeekClient | None = None,
    ):
        self.cfg = cfg
        self.session_factory = session_factory
        self.llm = llm or LLMClient(cfg)
        self.client = client or NodeSeekClient(cfg)
        self._stop = threading.Event()
        self._next_poll = 0.0
        self._next_login_check = 0.0
        self._next_checkin_check = 0.0
        self._own_uid: int | None = None
        self._thread: threading.Thread | None = None
        self._rng = random.Random()

    # ---------- 生命周期 ----------

    def stop(self) -> None:
        self._stop.set()

    def start_background(self) -> threading.Thread:
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self.run_forever, name="nsbot-runner", daemon=True)
        self._thread.start()
        return self._thread

    def run_forever(self) -> None:
        logger.info("runner started (mode={})", self.cfg.mode)
        try:
            while not self._stop.is_set():
                started = time.monotonic()
                try:
                    self._loop_once()
                except Exception as e:  # noqa: BLE001 - 常驻进程不能因单次异常退出
                    logger.exception("runner loop error: {}", e)
                elapsed = time.monotonic() - started
                # 每 2–4 秒醒来检查一次（有暂停/停止/新确认草稿时及时响应）
                self._stop.wait(timeout=max(1.0, 2.5 - min(elapsed, 2.0) + self._rng.random()))
        finally:
            logger.info("runner stopped")

    # ---------- 单轮 ----------

    def _loop_once(self) -> None:
        # 只读检查，不持锁
        with session_scope(self.session_factory) as session:
            paused, _ = is_paused(self.cfg, session)
            circuit_open = bool(circuit_status(session).get("open"))

        # 每日签到独立于回帖流程：暂停或抓帖熔断期间也按计划执行
        self._maybe_checkin()

        if circuit_open:
            return

        self._check_login_if_due()

        # 暂停只停止监测与生成；已确认 / 已排队的回复仍按限额继续发布。
        if not paused:
            mono = time.monotonic()
            if mono >= self._next_poll:
                self._poll_and_watch()
                lo, hi = self.cfg.monitor.poll_interval_seconds
                self._next_poll = time.monotonic() + self._rng.uniform(min(lo, hi), max(lo, hi))

            self._generate_due()

        # 发布队列：每轮最多处理一条；不满足限流条件时直接跳过。会话内部在每次网络请求前都会 commit 释放锁
        with session_scope(self.session_factory) as session:
            outcome = process_publish_queue(session, self.cfg, self.client)
        if outcome is not None and outcome.status not in ("deferred",):
            logger.info("publish queue outcome: {} {} {}", outcome.draft_id, outcome.status, outcome.reason)

    def _maybe_checkin(self) -> None:
        if not self.cfg.checkin.enabled:
            return
        mono = time.monotonic()
        if mono < self._next_checkin_check:
            return
        self._next_checkin_check = mono + 30.0
        try:
            run_checkin(self.cfg, self.session_factory, self.client)
        except Exception as e:  # noqa: BLE001 - 签到失败不能影响主循环
            logger.warning("checkin loop error: {}: {}", type(e).__name__, e)

    def _check_login_if_due(self, *, force: bool = False) -> None:
        mono = time.monotonic()
        if not force and mono < self._next_login_check:
            return
        self._next_login_check = mono + 600
        try:
            status = self.client.check_login()
        except Exception as e:  # noqa: BLE001
            logger.warning("login check error: {}", e)
            return
        self._own_uid = status.uid
        with session_scope(self.session_factory) as session:
            set_kv(
                session,
                "login_status",
                {
                    "logged_in": status.logged_in,
                    "name": status.name,
                    "uid": status.uid,
                    "detail": status.detail,
                    "checked_at": utcnow_naive().isoformat(),
                },
            )
            audit(session, "login_check", logged_in=status.logged_in, uid=status.uid, name=status.name)
        if not status.logged_in:
            logger.warning("login status: NOT logged in ({})", status.detail)

    # ---------- 轮询 + 观察 ----------

    def _poll_and_watch(self) -> None:
        try:
            with session_scope(self.session_factory) as session:
                discover_feed(session, self.cfg, self.client, max_pages=self.cfg.monitor.feed_pages)
                set_kv(session, "fetch_failures", {"count": 0, "at": utcnow_naive().isoformat()})
        except (BlockedError, RateLimitError) as e:
            with session_scope(self.session_factory) as session:
                val = get_kv(session, "fetch_failures") or {}
                count = int(val.get("count", 0)) + 1
                set_kv(session, "fetch_failures", {"count": count, "at": utcnow_naive().isoformat(), "last": str(e)[:200]})
                audit(session, "fetch_blocked", count=count, error=str(e)[:200])
                if count >= 3:
                    open_circuit(session, f"fetch blocked: {type(e).__name__}", hours=6)
            logger.warning("feed blocked/rate-limited ({}/3): {}", count, e)
            if count >= 3:
                logger.error("circuit opened due to repeated fetch blocks")
            self._next_poll = time.monotonic() + self._rng.uniform(120, 240)
            return
        except (SiteError, ParseError, Exception) as e:  # noqa: BLE001
            with session_scope(self.session_factory) as session:
                audit(session, "fetch_error", error=f"{type(e).__name__}: {str(e)[:200]}")
            logger.warning("feed fetch error: {}: {}", type(e).__name__, e)
            self._next_poll = time.monotonic() + self._rng.uniform(90, 180)
            return

        try:
            with session_scope(self.session_factory) as session:
                res = process_watch_candidates(session, self.cfg, self.client)
            if res.checked or res.triggered:
                logger.info(
                    "watch: checked={} triggered={} skipped={} errors={}",
                    res.checked,
                    res.triggered,
                    len(res.skipped),
                    len(res.errors),
                )
            if res.errors:
                with session_scope(self.session_factory) as session:
                    audit(session, "watch_errors", count=len(res.errors), errors=res.errors[:5])
        except Exception as e:  # noqa: BLE001
            logger.exception("watch processing error: {}", e)
            with session_scope(self.session_factory) as session:
                audit(session, "watch_error", error=f"{type(e).__name__}: {str(e)[:200]}")

    # ---------- 生成 ----------

    def _generate_due(self) -> None:
        with session_scope(self.session_factory) as session:
            now = utcnow_naive()
            if count_drafts_today(session, today_str(self.cfg), self.cfg.site.timezone) >= self.cfg.limits.daily_draft_limit:
                return
            due = (
                session.execute(
                    select(Post)
                    .where(Post.status == "eligible")
                    .where(Post.eligible_at.is_not(None))
                    .where(Post.eligible_at <= now)
                    .order_by(Post.eligible_at.asc())
                    .limit(3)
                )
                .scalars()
                .all()
            )
            if not due:
                return
            cooldown_uids = recently_replied_authors(session, self.cfg.screening.author_cooldown_hours)
            for post in due:
                # 释放上一帖写入产生的写锁，再进入本轮的读/LLM 调用
                session.commit()
                if count_drafts_today(session, today_str(self.cfg), self.cfg.site.timezone) >= self.cfg.limits.daily_draft_limit:
                    break
                sel = evaluate_post(
                    post,
                    self.cfg,
                    now=now,
                    recently_replied_uids=cooldown_uids,
                    own_uid=self._own_uid,
                )
                if not sel.ok:
                    post.status = "skipped"
                    post.skip_reason = ";".join(sel.reasons)[:240]
                    bump_daily(session, today_str(self.cfg), skipped=1)
                    audit(
                        session,
                        "post_skipped",
                        entity_type="post",
                        entity_id=post.id,
                        reasons=sel.reasons[:6],
                        score=sel.score,
                    )
                    logger.info("post skipped id={} reasons={}", post.id, sel.reasons)
                    session.commit()
                    continue
                try:
                    outcome = generate_draft_for_post(session, self.cfg, self.llm, post, now=now)
                except Exception as e:  # noqa: BLE001
                    logger.exception("generate crashed post={}: {}", post.id, e)
                    post.eligible_at = now + timedelta(minutes=8)
                    audit(session, "generate_error", entity_type="post", entity_id=post.id, error=str(e)[:200])
                    session.commit()
                    continue
                if outcome.status == "error":
                    post.eligible_at = now + timedelta(minutes=self._rng.uniform(5, 12))
                    audit(
                        session,
                        "generate_retry",
                        entity_type="post",
                        entity_id=post.id,
                        reason=outcome.reason,
                    )
                    logger.warning("generate error post={} reason={} will retry", post.id, outcome.reason)
                elif outcome.status == "deferred":
                    if outcome.reason == "daily_draft_limit_reached":
                        session.commit()
                        break
                    if outcome.reason.startswith("existing_draft"):
                        post.status = "drafted"
                    else:
                        post.eligible_at = now + timedelta(minutes=10)
                elif outcome.status == "skipped":
                    logger.info("generate skipped post={} reason={}", post.id, outcome.reason)
                else:
                    logger.info("draft ready post={} draft={}", post.id, outcome.draft_id)
                session.commit()
