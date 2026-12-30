"""通用工具：站内时区时间、确定性抖动/灰度限额、限速与随机延迟。"""

from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import AppConfig

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


def utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def tz(name: str = "Asia/Shanghai"):
    """获取时区；Windows 缺少 IANA 数据时退回固定 UTC+8。"""
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - 缺少 tzdata 时兜底
        if name in ("Asia/Shanghai", "Asia/Chongqing", "PRC"):
            return timezone(timedelta(hours=8))
        return timezone.utc


def local_now(tz_name: str = "Asia/Shanghai") -> datetime:
    return datetime.now(tz(tz_name))


def local_today(tz_name: str = "Asia/Shanghai") -> date:
    return local_now(tz_name).date()


def local_date_str(tz_name: str = "Asia/Shanghai") -> str:
    return local_today(tz_name).isoformat()


def parse_site_time(value: str | None, tz_name: str = "Asia/Shanghai") -> datetime | None:
    """解析站内时间并统一为 naive UTC。

    支持 ISO8601（Z 结尾 / 带偏移）、以及不带时区的 'YYYY-MM-DD HH:MM:SS'（按站点本地时区理解）。
    """
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz(tz_name))
        else:
            dt = dt.astimezone(UTC)
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def to_local(dt: datetime | None, tz_name: str = "Asia/Shanghai") -> datetime | None:
    """naive UTC -> 本地 aware 时间（展示用）。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(tz(tz_name))


def from_local(local_dt: datetime) -> datetime:
    """aware 本地时间 -> naive UTC。"""
    return local_dt.astimezone(UTC).replace(tzinfo=None)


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


def parse_iso_naive(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:  # noqa: BLE001
        return None

def jitter_sleep(bounds: list[int] | tuple[int, int], extra: float = 0.0) -> float:
    """在 [a, b] 秒内随机等待并 sleep，返回实际等待秒数。"""
    a, b = int(bounds[0]), int(bounds[1])
    if b < a:
        a, b = b, a
    seconds = random.uniform(a, b) + extra
    if seconds > 0:
        time.sleep(seconds)
    return seconds


@dataclass
class RateLimiter:
    """极简最小间隔限速器（用于站内抓取，保护账号）。"""

    min_interval: float = 1.5
    max_interval: float = 3.5
    _last: float = field(default=0.0, init=False)

    def wait(self) -> float:
        now = time.monotonic()
        elapsed = now - self._last
        target = random.uniform(self.min_interval, self.max_interval)
        sleep_for = max(0.0, target - elapsed)
        if sleep_for > 0:
            time.sleep(sleep_for)
        self._last = time.monotonic()
        return sleep_for
