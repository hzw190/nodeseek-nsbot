"""安全检查：帖子/候选回复的敏感词、风险话题、广告引流过滤。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..config import load_interests

_URL_RE = re.compile(r"https?://[^\s]+|www\.[^\s]+", re.I)
_PROMO_RE = re.compile(
    r"(加我|私聊|私信我|联系方式|微信|vx|v信|wechat|telegram|t\.me|tg群|进群|邀请码|返利|aff|注册链接|拉新|代购|接单|低价出|明盘)"
)


@dataclass
class SafetyResult:
    ok: bool
    reason: str = ""


def _keyword_hit(text: str, keywords: list[str]) -> str | None:
    for kw in keywords:
        kw = str(kw).strip()
        if kw and kw in text:
            return kw
    return None


def check_post_safety(post: Any, interests: dict[str, Any] | None = None) -> SafetyResult:
    interests = interests if interests is not None else load_interests()
    blob = " ".join(
        [
            str(getattr(post, "title", "") or ""),
            str(getattr(post, "text", "") or ""),
            str(getattr(post, "category", "") or ""),
        ]
    )
    sensitive = interests.get("sensitive_keywords") or []
    hit = _keyword_hit(blob, sensitive)
    if hit:
        return SafetyResult(False, f"敏感话题: {hit}")
    risky = interests.get("risky_topics") or []
    hit = _keyword_hit(blob, risky)
    if hit:
        return SafetyResult(False, f"风险话题: {hit}")
    return SafetyResult(True)


def check_reply_safety(text: str, interests: dict[str, Any] | None = None) -> SafetyResult:
    interests = interests if interests is not None else load_interests()
    s = (text or "").strip()
    if not s:
        return SafetyResult(False, "空内容")
    if _URL_RE.search(s):
        return SafetyResult(False, "含链接")
    hit = _keyword_hit(s, interests.get("sensitive_keywords") or [])
    if hit:
        return SafetyResult(False, f"敏感词: {hit}")
    m = _PROMO_RE.search(s)
    if m:
        return SafetyResult(False, f"广告/引流词: {m.group(0)}")
    # 联系方式/微信号模式
    if re.search(r"(?i)(vx|v信|微信|wx)\s*[:：]?\s*[a-z0-9_\-]{5,}", s):
        return SafetyResult(False, "疑似联系方式")
    return SafetyResult(True)
