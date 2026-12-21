"""时间/节奏工具：触发抖动、灰度放量曲线、确定性随机。"""

from __future__ import annotations

import hashlib
import random
from datetime import date, datetime

from ..config import AppConfig
from ..timeutil import from_local, local_now, parse_site_time, tz


def stable_random(*parts: object) -> random.Random:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return random.Random(int.from_bytes(h[:8], "big"))


def stable_jitter_seconds(*parts: object, bounds: list[int] | tuple[int, int]) -> int:
    a, b = int(bounds[0]), int(bounds[1])
    if b < a:
        a, b = b, a
    rng = stable_random(*parts)
    return rng.randint(a, b)


def ramp_day_index(cfg: AppConfig, start_date: date, today: date | None = None) -> int:
    today = today or local_now(cfg.site.timezone).date()
    return max(1, (today - start_date).days + 1)


def effective_daily_limit(cfg: AppConfig, start_date: date, today: date | None = None) -> int:
    """灰度放量：min(配置上限, 当前阶段 limit)。"""
    cap = cfg.limits.daily_publish_limit
    ramp = cfg.limits.ramp
    if not ramp.enabled or not ramp.steps:
        return cap
    day_index = ramp_day_index(cfg, start_date, today)
    limit = cap
    for step in sorted(ramp.steps, key=lambda s: s.from_day):
        if day_index >= step.from_day:
            limit = step.limit
    return max(0, min(cap, limit))


def local_date_to_utc_start(date_str: str, tz_name: str) -> datetime:
    d = date.fromisoformat(date_str)
    return from_local(datetime(d.year, d.month, d.day, tzinfo=tz(tz_name)))


def parse_iso_naive(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:  # noqa: BLE001
        return None


def parse_trigger_time(value: str | None) -> datetime | None:
    return parse_site_time(value)
