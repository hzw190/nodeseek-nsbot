"""NodeSeek 每日签到：默认随机鸡腿（页面「试试手气」，POST /api/attendance?random=true）。

调度状态保存在 KVState（key=checkin_state），由常驻 Runner 到点后自动执行；
签到前先读只读状态接口，今日已签到则直接记为完成，不会重复提交。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from ..config import AppConfig, CheckinCfg
from ..site.client import NodeSeekClient
from ..store.db import session_scope
from ..store.repo import audit, get_kv, set_kv
from ..timeutil import local_now, tz

KV_KEY = "checkin_state"
_GAIN_RE = re.compile(r"(?:鸡腿\s*[x×+]?\s*(\d+)|(\d+)\s*个?鸡腿)")


@dataclass
class CheckinResult:
    status: str  # done / already / failed
    message: str
    gain: int | None = None
    coin: int | None = None
    order: int | None = None
    random_mode: bool = True
    date: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("done", "already")


def parse_checkin_minutes(value: str) -> int:
    """把 HH:MM 转成当日分钟数；格式错误返回 -1。"""
    try:
        hh, mm = str(value).strip().split(":", 1)
        h, m = int(hh), int(mm)
    except (TypeError, ValueError):
        return -1
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return -1
    return h * 60 + m


def parse_gain_from_message(message: str) -> int | None:
    m = _GAIN_RE.search(message or "")
    if not m:
        return None
    try:
        return int(m.group(1) or m.group(2))
    except (TypeError, ValueError):
        return None


def scheduled_checkin_minutes(checkin: CheckinCfg, now_local: datetime) -> int:
    """返回当天计划签到的分钟数（相对 00:00）；配置无效时返回 -1。

    随机时间模式下按「日期 + 时间窗口」固定种子选取，保证同一天内多次检查结果一致，
    不会因为每次重新随机而一直错过目标时间。
    """
    if checkin.time_mode == "random":
        window = list(checkin.random_window or [])
        if len(window) != 2:
            return -1
        lo = parse_checkin_minutes(window[0])
        hi = parse_checkin_minutes(window[1])
        if lo < 0 or hi < 0 or lo >= hi:
            return -1
        rng = random.Random(f"{now_local.date().isoformat()}|{lo}|{hi}")
        return rng.randint(lo, hi)
    return parse_checkin_minutes(checkin.time)


def is_checkin_due(checkin: CheckinCfg, state: dict[str, Any] | None, now_local: datetime) -> bool:
    if not checkin.enabled:
        return False
    scheduled = scheduled_checkin_minutes(checkin, now_local)
    if scheduled < 0:
        return False
    if now_local.hour * 60 + now_local.minute < scheduled:
        return False
    today = now_local.date().isoformat()
    state = state or {}
    if state.get("date") == today:
        if state.get("status") in ("done", "already"):
            return False
        attempts = int(state.get("attempts") or 0)
        if attempts >= checkin.max_attempts:
            return False
        retry_at = state.get("next_retry_at")
        if retry_at:
            try:
                if now_local < datetime.fromisoformat(str(retry_at)):
                    return False
            except ValueError:
                pass
    return True


def record_gain(record: Any) -> int | None:
    if isinstance(record, dict):
        for key in ("gain", "amount", "coin"):
            value = record.get(key)
            if value is not None:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    pass
    return None


def run_checkin(
    cfg: AppConfig,
    session_factory: sessionmaker[Session],
    client: NodeSeekClient,
    *,
    force: bool = False,
    random_mode: bool | None = None,
    now: datetime | None = None,
) -> CheckinResult | None:
    """执行一次签到（或判定今日已完成）。未到时间/已禁用/等待重试时返回 None。"""
    tz_name = cfg.site.timezone
    now_local = now or local_now(tz_name)
    if now_local.tzinfo is None:
        now_local = now_local.replace(tzinfo=tz(tz_name))
    today = now_local.date().isoformat()

    with session_scope(session_factory) as session:
        state = get_kv(session, KV_KEY) or {}

    if not force and not is_checkin_due(cfg.checkin, state, now_local):
        return None

    use_random = cfg.checkin.random if random_mode is None else bool(random_mode)
    same_day = state.get("date") == today
    attempts = (int(state.get("attempts") or 0) if same_day else 0) + 1

    try:
        board = client.attendance_status()
        record = board.get("record")
        if record:
            gain = record_gain(record)
            result = CheckinResult(
                status="already",
                message=f"今日已签到（获得鸡腿 {gain} 个）" if gain is not None else "今日已签到",
                gain=gain,
                order=board.get("order"),
                random_mode=use_random,
                date=today,
            )
        else:
            resp = client.attendance(random_mode=use_random)
            message = str(resp.get("message") or resp.get("msg") or "")
            current = resp.get("current")
            coin = int(current) if isinstance(current, (int, float)) else None
            if resp.get("success"):
                raw_gain = resp.get("gain")
                gain: int | None = None
                if raw_gain is not None:
                    try:
                        gain = int(raw_gain)
                    except (TypeError, ValueError):
                        gain = None
                order = board.get("order")
                try:
                    latest = client.attendance_status()
                    rec = latest.get("record")
                    if rec:
                        if gain is None:
                            gain = record_gain(rec)
                        order = latest.get("order")
                except Exception as e:  # noqa: BLE001
                    logger.debug("checkin: 读取签到后状态失败: {}", e)
                if gain is None:
                    gain = parse_gain_from_message(message)
                result = CheckinResult(
                    status="done",
                    message=message or "签到成功",
                    gain=gain,
                    coin=coin,
                    order=order,
                    random_mode=use_random,
                    date=today,
                )
            elif any(k in message for k in ("已签到", "已经签到", "签到过", "已完成签到", "完成签到", "请勿重复")):
                result = CheckinResult(
                    status="already",
                    message=message,
                    coin=coin,
                    random_mode=use_random,
                    date=today,
                )
            else:
                result = CheckinResult(
                    status="failed",
                    message=message or "签到失败",
                    random_mode=use_random,
                    date=today,
                )
    except Exception as e:  # noqa: BLE001 - 网络/风控错误交给下次重试
        logger.warning("checkin error: {}: {}", type(e).__name__, e)
        result = CheckinResult(
            status="failed",
            message=f"{type(e).__name__}: {e}",
            random_mode=use_random,
            date=today,
        )

    new_state: dict[str, Any] = {
        "date": today,
        "status": "done" if result.ok else "failed",
        "message": result.message[:200],
        "gain": result.gain,
        "coin": result.coin,
        "order": result.order,
        "random": use_random,
        "attempts": 1 if result.ok else attempts,
        "at": now_local.isoformat(),
    }
    if not result.ok:
        new_state["next_retry_at"] = (
            now_local + timedelta(minutes=max(1, cfg.checkin.retry_minutes))
        ).isoformat()

    with session_scope(session_factory) as session:
        set_kv(session, KV_KEY, new_state)
        audit(
            session,
            "checkin_ok" if result.ok else "checkin_failed",
            status=result.status,
            gain=result.gain,
            coin=result.coin,
            random=use_random,
            message=result.message[:200],
        )

    if result.ok:
        logger.info(
            "checkin {} random={} gain={} coin={} order={} message={}",
            result.status,
            use_random,
            result.gain,
            result.coin,
            result.order,
            result.message,
        )
    else:
        logger.warning("checkin failed random={} attempt={} message={}", use_random, attempts, result.message)
    return result
