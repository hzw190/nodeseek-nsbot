"""反馈：记录“不发+建议/修改后发送”，注入下次生成，并归纳为规则。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig, load_feedback_rules, save_yaml_config
from ..store.models import Draft, Feedback
from ..store.repo import audit, bump_daily, today_str
from ..timeutil import utcnow_naive

REJECT_REASON_TAGS = ["太AI", "太水", "不合适", "重复", "不感兴趣", "太长", "太敷衍", "其他"]


def recent_feedback(session: Session, limit: int = 15) -> list[Feedback]:
    return list(
        session.execute(select(Feedback).order_by(Feedback.id.desc()).limit(limit)).scalars().all()
    )


def record_feedback(
    session: Session,
    cfg: AppConfig,
    *,
    draft: Draft | None,
    post_id: int | None,
    decision: str,
    reason_tag: str = "",
    suggestion: str = "",
    original_text: str = "",
    edited_text: str = "",
) -> Feedback:
    fb = Feedback(
        draft_id=draft.id if draft else None,
        post_id=post_id if post_id is not None else (draft.post_id if draft else None),
        decision=decision,
        reason_tag=reason_tag.strip()[:60],
        suggestion=suggestion.strip()[:1000],
        original_text=(original_text or (draft.final_text if draft else ""))[:2000],
        edited_text=(edited_text or "")[:2000],
        created_at=utcnow_naive(),
    )
    session.add(fb)
    session.flush()
    if decision == "rejected":
        bump_daily(session, today_str(cfg), rejected=1)
    audit(
        session,
        "feedback_recorded",
        entity_type="draft",
        entity_id=draft.id if draft else "",
        decision=decision,
        reason_tag=fb.reason_tag,
        has_suggestion=bool(fb.suggestion),
    )
    return fb


def build_feedback_prompt(session: Session, limit: int = 12) -> str:
    """最近拒绝建议 + 已生效规则，拼成提示词片段。"""
    lines: list[str] = []
    rules = load_feedback_rules()
    avoid = [str(x).strip() for x in (rules.get("avoid") or []) if str(x).strip()]
    prefer = [str(x).strip() for x in (rules.get("prefer") or []) if str(x).strip()]
    notes = [str(x).strip() for x in (rules.get("notes") or []) if str(x).strip()]
    if avoid:
        lines.append("【用户确认过的避雷规则】避免：" + "；".join(avoid[:15]))
    if prefer:
        lines.append("【用户确认过的偏好】倾向：" + "；".join(prefer[:15]))
    if notes:
        lines.append("【用户确认过的备注】" + "；".join(notes[:8]))

    fbs = recent_feedback(session, limit=limit)
    suggestions: list[str] = []
    tags: list[str] = []
    for fb in fbs:
        if fb.reason_tag and fb.reason_tag not in tags:
            tags.append(fb.reason_tag)
        s = (fb.suggestion or "").strip()
        if s and s not in suggestions:
            suggestions.append(s[:160])
    if tags:
        lines.append("【最近被拒绝的原因标签】" + "、".join(tags[:8]))
    if suggestions:
        lines.append("【用户最近对回复的建议（务必吸收，避免再犯）】")
        for s in suggestions[:10]:
            lines.append(f"- {s}")
    return "\n".join(lines)


# ---------- 反馈归纳 ----------

_DIGEST_SYSTEM = (
    "你是回复风格规则整理助手。下面是用户对自动回帖候选的拒绝原因与自由建议。"
    "请把它们归纳为可执行、简短、通用的规则，只输出 JSON："
    "{\"avoid\": [\"避免项\"], \"prefer\": [\"偏好项\"], \"notes\": [\"其他备注\"]}。"
    "每条不超过 30 字；不要编造用户没说过的内容；空则给空数组。"
)


def _heuristic_digest(feedbacks: list[Feedback]) -> dict[str, list[str]]:
    avoid: list[str] = []
    prefer: list[str] = []
    notes: list[str] = []
    tag_map = {
        "太AI": "不要 AI 味/书面腔/客服腔",
        "太水": "不要没有信息量的废话",
        "太长": "回复再短一点，以一句话为主",
        "太敷衍": "不要过于敷衍的万能短句",
        "重复": "避免和最近发过的回复重复",
        "不合适": "语气/内容要更贴合当前帖子",
        "不感兴趣": "少回复这类话题",
    }
    tags = {fb.reason_tag for fb in feedbacks if fb.reason_tag}
    for tag in tags:
        if tag in tag_map:
            avoid.append(tag_map[tag])
    for fb in feedbacks:
        s = (fb.suggestion or "").strip()
        if s:
            notes.append(s[:120])
    # 去重保序
    def uniq(xs: list[str]) -> list[str]:
        out: list[str] = []
        for x in xs:
            if x and x not in out:
                out.append(x)
        return out

    return {"avoid": uniq(avoid), "prefer": uniq(prefer), "notes": uniq(notes)}


def digest_feedback(
    session: Session,
    cfg: AppConfig,
    *,
    llm=None,
    apply: bool = False,
    limit: int = 80,
) -> dict[str, Any]:
    """把未应用的反馈归纳成规则；apply=True 时写入 config/feedback_rules.yaml。"""
    rows = list(
        session.execute(
            select(Feedback).where(Feedback.applied == False).order_by(Feedback.id.desc()).limit(limit)  # noqa: E712
        )
        .scalars()
        .all()
    )
    if not rows:
        return {"ok": False, "message": "没有新的未归纳反馈", "applied": False}

    payload: dict[str, list[str]] | None = None
    source = "heuristic"
    if llm is not None:
        lines = []
        for fb in rows:
            line = f"- 决定={fb.decision} 原因={fb.reason_tag or '无'} 建议={fb.suggestion or '无'}"
            if fb.original_text:
                line += f" 原候选={fb.original_text[:120]}"
            lines.append(line)
        try:
            data, _res = llm.chat_json(
                _DIGEST_SYSTEM,
                "反馈记录：\n" + "\n".join(lines) + "\n只输出 JSON。",
                temperature=0.2,
                max_tokens=900,
            )
            if isinstance(data, dict):
                payload = {
                    "avoid": [str(x)[:60] for x in (data.get("avoid") or []) if str(x).strip()],
                    "prefer": [str(x)[:60] for x in (data.get("prefer") or []) if str(x).strip()],
                    "notes": [str(x)[:120] for x in (data.get("notes") or []) if str(x).strip()],
                }
                source = "llm"
        except Exception as e:  # noqa: BLE001
            logger.warning("feedback digest llm failed, fallback heuristic: {}", e)
    if payload is None:
        payload = _heuristic_digest(rows)

    existing = load_feedback_rules()
    merged = {
        "updated_at": utcnow_naive().isoformat(),
        "avoid": _uniq(list(existing.get("avoid") or []) + payload["avoid"])[:40],
        "prefer": _uniq(list(existing.get("prefer") or []) + payload["prefer"])[:40],
        "notes": _uniq(list(existing.get("notes") or []) + payload["notes"])[:40],
    }
    proposal = {
        "ok": True,
        "source": source,
        "feedback_count": len(rows),
        "proposal": payload,
        "merged": merged,
        "applied": False,
    }
    cfg.ensure_dirs()
    out = cfg.data_dir / "feedback_digest.json"
    out.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")
    if apply:
        save_yaml_config("feedback_rules.yaml", merged)
        for fb in rows:
            fb.applied = True
        audit(session, "feedback_digest_applied", count=len(rows), source=source)
        proposal["applied"] = True
    return proposal


def _uniq(xs: list[str]) -> list[str]:
    out: list[str] = []
    for x in xs:
        x = (x or "").strip()
        if x and x not in out:
            out.append(x)
    return out
