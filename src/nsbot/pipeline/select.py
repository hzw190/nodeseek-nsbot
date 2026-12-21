"""候选帖子筛选：兴趣评分、板块/关键词/敏感词过滤、作者冷却（不做随机跳过）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import AppConfig, load_interests
from ..timeutil import utcnow_naive
from .safety import check_post_safety


@dataclass
class SelectionResult:
    ok: bool
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "score": self.score, "reasons": self.reasons, "details": self.details}


def _contains_any(blob: str, words: list[str]) -> list[str]:
    hits: list[str] = []
    for w in words:
        w = str(w).strip()
        if w and w in blob:
            hits.append(w)
    return hits


def evaluate_post(
    post: Any,
    cfg: AppConfig,
    *,
    interests: dict[str, Any] | None = None,
    now: datetime | None = None,
    recently_replied_uids: set[int] | None = None,
    own_uid: int | None = None,
) -> SelectionResult:
    """对已触发的帖子做是否生成回复的筛选。

    返回 ok=False 时 reasons 说明拒绝原因；ok=True 时 score 为兴趣分。
    """
    interests = interests if interests is not None else load_interests()
    now = now or utcnow_naive()
    reasons: list[str] = []

    if getattr(post, "pinned", False):
        reasons.append("pinned")
    if getattr(post, "locked", False):
        reasons.append("locked")
    if own_uid and getattr(post, "author_uid", None) and int(post.author_uid) == int(own_uid):
        reasons.append("own_post")

    settings = cfg.monitor
    if post.comment_count < settings.trigger_min_comments - 1 and post.page_count < settings.trigger_min_pages:
        reasons.append("not_enough_comments")

    title = getattr(post, "title", "") or ""
    text = getattr(post, "text", "") or ""
    category = getattr(post, "category", "") or ""
    board_key = getattr(post, "category_key", "") or ""
    blob = f"{title}\n{text}"

    boards = interests.get("boards") or {}
    include_boards = [str(x) for x in (boards.get("include") or []) if str(x).strip()]
    exclude_boards = [str(x) for x in (boards.get("exclude") or []) if str(x).strip()]
    if exclude_boards and (_contains_any(category, exclude_boards) or _contains_any(board_key, exclude_boards)):
        reasons.append(f"board_excluded({category or board_key})")
    if include_boards and not (_contains_any(category, include_boards) or _contains_any(board_key, include_boards)):
        reasons.append(f"board_not_included({category or board_key})")

    keywords = interests.get("keywords") or {}
    include_kw = [str(x) for x in (keywords.get("include") or []) if str(x).strip()]
    exclude_kw = [str(x) for x in (keywords.get("exclude") or []) if str(x).strip()]
    exclude_hits = _contains_any(blob, exclude_kw)
    if exclude_hits:
        reasons.append("keyword_excluded:" + ",".join(exclude_hits[:3]))
    include_hits = _contains_any(blob, include_kw)
    if include_kw and not include_hits:
        reasons.append("keyword_not_included")

    # 敏感词/风险话题
    safety = check_post_safety(post, interests)
    if not safety.ok:
        reasons.append("safety:" + safety.reason)

    # 作者冷却
    if recently_replied_uids and getattr(post, "author_uid", None):
        if int(post.author_uid) in recently_replied_uids:
            reasons.append("author_cooldown")

    # 兴趣分
    score = 0.50
    if len(text.strip()) >= 15:
        score += 0.12
    if getattr(post, "source_tab", "") == "replyTime":
        # “新评论”列表里的帖子：不要求发帖时间新，略加一点权重
        score += 0.06
    elif post.created_at:
        age_hours = (now - post.created_at).total_seconds() / 3600.0
        if age_hours <= 1.0:
            score += 0.08
        elif age_hours <= 3.0:
            score += 0.05
    if include_hits:
        score += 0.15 * min(2, len(include_hits))
    if include_boards and (_contains_any(category, include_boards) or _contains_any(board_key, include_boards)):
        score += 0.20
    # 刚好过线（11–20 楼）更适合触发，过早/过热都略降
    if settings.trigger_min_comments <= post.comment_count <= settings.trigger_min_comments + 9:
        score += 0.08
    score = round(min(1.5, max(0.0, score)), 3)

    if not reasons and score < cfg.screening.min_interest_score:
        reasons.append(f"low_interest({score})")

    ok = len(reasons) == 0
    return SelectionResult(
        ok=ok,
        score=score,
        reasons=reasons,
        details={
            "category": category,
            "comment_count": post.comment_count,
            "page_count": post.page_count,
        },
    )
