"""去重：字符 n-gram Jaccard + 序列相似度，避免重复自己/别人/已有回复。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from ..config import GenerationCfg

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
