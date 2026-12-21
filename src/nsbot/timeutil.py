"""时间工具：站内时间是 UTC，展示/统计按配置时区（默认 Asia/Shanghai）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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


def utc_to_local_date(dt: datetime | None, tz_name: str = "Asia/Shanghai") -> str | None:
    loc = to_local(dt, tz_name)
    return loc.date().isoformat() if loc else None


def add_seconds(dt: datetime, seconds: float) -> datetime:
    return dt + timedelta(seconds=seconds)
