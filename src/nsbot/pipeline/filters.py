"""内容过滤：敏感词/风险话题/广告检查，以及重复度检测。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from ..config import GenerationCfg, load_interests

# ---------- safety.py ----------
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


# ---------- dedupe.py ----------
_NORM_RE = re.compile(r"[\s\W_]+", re.U)
_STICKER_RE = re.compile(r":[a-z]+\d+:")
_KAOMOJI_CHARS = set("（）()[]【】「」『』~～^_`＾ω・･°Д≧≦￣▽ヾゞﾉシっつ╯╰□△○●□■→←↘↙＼/\\\\|／")


def normalize_reply_text(text: str) -> str:
    """去掉颜文字/表情代码/标点空白，只留文字与字母数字用于比较。"""
    s = _STICKER_RE.sub("", text or "")
    s = "".join(ch for ch in s if ch not in _KAOMOJI_CHARS)
    s = _NORM_RE.sub("", s).lower()
    return s


def char_ngrams(s: str, n: int = 2) -> set[str]:
    if not s:
        return set()
    if len(s) <= n:
        return {s}
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def jaccard(a: str, b: str) -> float:
    sa, sb = char_ngrams(a), char_ngrams(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


@dataclass
class SimilarityResult:
    duplicate: bool
    max_jaccard: float
    max_ratio: float
    closest: str = ""


def is_near_duplicate(text: str, existing: list[str], cfg: GenerationCfg | None = None) -> SimilarityResult:
    cfg = cfg or GenerationCfg()
    norm = normalize_reply_text(text)
    if not norm:
        # 纯表情/颜文字：仅与完全相同的原文算重复
        raw = (text or "").strip()
        for e in existing:
            if raw and raw == (e or "").strip():
                return SimilarityResult(True, 1.0, 1.0, e)
        return SimilarityResult(False, 0.0, 0.0, "")

    best_j = 0.0
    best_r = 0.0
    closest = ""
    for e in existing:
        en = normalize_reply_text(e)
        if not en:
            continue
        if norm == en:
            return SimilarityResult(True, 1.0, 1.0, e)
        j = jaccard(norm, en)
        # 对很短的两句（≤4 字）Jaccard 会虚高/虚低，用序列比补足
        r = SequenceMatcher(None, norm, en).ratio()
        if j > best_j or (j == best_j and r > best_r):
            best_j, best_r, closest = j, r, e
        if j >= cfg.dedupe_jaccard_threshold or r >= cfg.dedupe_edit_ratio_threshold:
            return SimilarityResult(True, j, r, e)
    return SimilarityResult(False, best_j, best_r, closest)
