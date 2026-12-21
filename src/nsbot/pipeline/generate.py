"""回复生成：上下文 + 风格样本 + 反馈规则 → LLM 多候选 → AI 味检测/去重/安全 → 选优 → 草稿。"""

from __future__ import annotations

import random
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy.orm import Session

from ..config import AppConfig, load_persona
from ..learning.feedback import build_feedback_prompt
from ..llm import LLMClient, LLMError
from ..store.models import Draft, Post, utcnow
from ..store.repo import (
    active_draft_for_post,
    audit,
    bump_daily,
    count_drafts_today,
    published_for_post,
    recent_reply_texts,
    today_str,
)
from ..timeutil import utcnow_naive
from .ai_taste import llm_judge, score_ai_taste
from .context import PostContext, build_post_context, render_context_text
from .dedupe import is_near_duplicate
from .emoji import KAOMOJI_BANK, MOODS, choose_emoji, compose_reply
from .quick_replies import generate_quick_reply
from .safety import check_reply_safety
from .style import (
    examples_block,
    load_style_profile,
    persona_block,
    retrieve_examples,
)

ARCHETYPES = ["agree", "quip", "add_point", "experience", "joke", "ask", "warn"]
ARCHETYPE_SYNONYMS: dict[str, str] = {
    "同感": "agree",
    "附和": "agree",
    "赞同": "agree",
    "认同": "agree",
    "共鸣": "agree",
    "吐槽": "quip",
    "调侃": "quip",
    "抖机灵": "quip",
    "反驳": "quip",
    "补充": "add_point",
    "信息": "add_point",
    "建议": "add_point",
    "经验": "experience",
    "分享": "experience",
    "经历": "experience",
    "梗": "joke",
    "幽默": "joke",
    "玩笑": "joke",
    "接梗": "joke",
    "提问": "ask",
    "发问": "ask",
    "询问": "ask",
    "提醒": "warn",
    "警告": "warn",
    "风险": "warn",
}
ARCHETYPE_DESC = {
    "agree": "同感/附和一句",
    "quip": "一句简短吐槽/调侃",
    "add_point": "补充一个关键点",
    "experience": "一句自己的经验/见闻",
    "joke": "轻松接个梗",
    "ask": "简短反问或发问",
    "warn": "提醒一个风险",
}
BUCKET_DESC = {
    "short": "一个短句，4–20 个字，句尾不加标点",
    "ultra": "一个超短句，2–8 个字，句尾不加标点",
}

_STRIP_TRAILING_STICKER_RE = re.compile(r"\s*:[a-z]{1,8}\d{1,5}:\s*$")
_ALL_KAOMOJI = {k for bank in KAOMOJI_BANK.values() for k in bank}
_GENERIC_REPLIES = {
    "蹲后续",
    "蹲个后续",
    "确实",
    "不错",
    "看看",
    "帮顶",
    "bd",
    "不懂帮顶",
    "水一下",
    "路过",
    "前排",
    "吃瓜",
    "好家伙",
    "学到了",
    "感谢分享",
    "谢谢分享",
    "收藏了",
}


@dataclass
class GenerationOutcome:
    status: str  # drafted | skipped | error | deferred
    draft_id: str | None = None
    reason: str = ""


def visible_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def _clean_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    # 去掉模型偶发的包裹引号/前缀
    s = s.strip("`").strip()
    if len(s) >= 2 and s[0] in "\"“「『" and s[-1] in "\"”」』":
        s = s[1:-1].strip()
    s = re.sub(r"[ \t]+", " ", s)
    # 模型若自己加了站内表情或颜文字，去掉，由系统统一选择
    s = _STRIP_TRAILING_STICKER_RE.sub("", s).strip()
    for k in sorted(_ALL_KAOMOJI, key=len, reverse=True):
        if s.endswith(k):
            s = s[: -len(k)].strip()
            break
    # 句尾标点去掉（内部逗号/句号等由 AI 味检测直接拦截，保证只留一个无标点短句）
    s = s.strip(" \t\r\n，,。.！!？?；;、…~～：:")
    return s


def _norm_archetype(v: Any) -> str:
    s = str(v or "").strip()
    if s in ARCHETYPES:
        return s
    low = s.lower()
    if low in ARCHETYPES:
        return low
    for key, val in ARCHETYPE_SYNONYMS.items():
        if key in s:
            return val
    mapping = {
        "humor": "joke",
        "funny": "joke",
        "question": "ask",
        "warning": "warn",
        "supplement": "add_point",
    }
    return mapping.get(low, "quip")


def _norm_mood(v: Any) -> str:
    s = str(v or "").strip().lower()
    return s if s in MOODS else "none"


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s or "")
    if len(s) <= 1:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _relevance(text: str, ctx: PostContext) -> float:
    ctx_text = " ".join(
        [ctx.title, ctx.content] + [c.text for c in ctx.comments[:20]]
    )
    chars = {ch for ch in re.sub(r"\s+", "", text) if ch}
    if not chars:
        return 0.0
    char_ov = sum(1 for ch in chars if ch in ctx_text) / len(chars)
    bgrams = _bigrams(text)
    if bgrams:
        bi_ov = sum(1 for bg in bgrams if bg in ctx_text) / len(bgrams)
    else:
        bi_ov = 0.0
    return max(0.0, min(1.0, 0.45 * char_ov + 0.55 * bi_ov))


def _style_fit(text: str, bucket: str, persona: dict[str, Any]) -> float:
    n = visible_len(text)
    if bucket == "ultra":
        fit = 1.0 if n <= 8 else (0.65 if n <= 12 else 0.25)
    else:  # short：只写一个短句
        fit = 1.0 if 4 <= n <= 20 else (0.65 if n <= 25 else 0.2)
    if n < 2:
        fit = 0.0
    endings = persona.get("sentence_endings") or []
    if any(str(e) and text.endswith(str(e)) for e in endings):
        fit = min(1.0, fit + 0.08)
    if any(p in text for p in "吧啊了呗呢哈嘛呀哦咯"):
        fit = min(1.0, fit + 0.04)
    return round(max(0.0, min(1.0, fit)), 3)


def _sample_bucket(persona: dict[str, Any], rng: random.Random) -> str:
    lp = persona.get("length_preference") or {}
    weights = {
        "short": max(0.0001, float(lp.get("short", 0.82))),
        "ultra": max(0.0001, float(lp.get("ultra_short", 0.18))),
    }
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def _sample_archetype(persona: dict[str, Any], rng: random.Random) -> str:
    w = persona.get("archetype_weights") or {}
    keys = [a for a in ARCHETYPES if float(w.get(a, 1.0)) > 0]
    if not keys:
        return "quip"
    return rng.choices(keys, weights=[float(w.get(k, 1.0)) for k in keys], k=1)[0]


def _build_system_prompt(
    persona: dict[str, Any],
    profile: dict[str, Any],
    examples: list[dict[str, Any]],
    feedback_text: str,
    bucket: str,
    archetype_hint: str,
) -> str:
    schema = (
        '{"replies":[{"text":"最终回帖正文（只写一个短句，不带任何标点，不带表情代码/颜文字）",'
        '"archetype":"agree|quip|add_point|experience|joke|ask|warn",'
        '"tone":"两三个字形容语气",'
        '"mood":"none|happy|speechless|melon|shocked|agree|sweat|confused|sigh|proud|shy|thanks|roast",'
        '"confidence":0.0}]}'
    )
    parts = [
        "你是 NodeSeek 论坛的一个普通用户，正在刷论坛并给帖子写一条简短回复。",
        persona_block(persona, profile),
        examples_block(examples),
        feedback_text,
        "【硬性要求】",
        "1. 只根据给出的帖子内容与已有回复来写，不编造事实、价格、参数或自己没做过的经历。尽量接住帖子里一个具体细节/关键词/梗，避免放之四海皆准的万能句（如“确实”“蹲后续”“不错”“围观”）。",
        f"2. 本次目标篇幅：{BUCKET_DESC[bucket]}。只写一个短句，不要写两句，不要用逗号把两个分句连起来。",
        f"3. 本次优先原型：{archetype_hint}（{ARCHETYPE_DESC.get(archetype_hint, '')}）；其余候选可以换着来，别全是一个套路。",
        "4. 必须像真人随手敲出来的：口语、可省略主语、不必语法工整；不要客服腔、不要总结、不要教程、不要建议句式、不要说教。",
        "5. 绝对不要使用任何标点符号：逗号（，,）、句号（。.）、问号（？?）、感叹号（！!）、顿号、分号、冒号、省略号、波浪号、括号、引号都不要；句尾也不要加标点。不要写成“XXX，XXX”这种两句结构。",
        "6. 禁止 Markdown（**、#、列表、代码、链接）；禁止 Unicode emoji；不要在正文里写颜文字或表情代码（系统会另外配）。",
        "7. 不要复述已有回复，不要和已有回复意思重复；不要每条都赞同；不要强行用问句结尾。",
        "8. 不参与交易/纠纷/人身攻击/敏感争议话题，不要站队；不邀请私聊、不加联系方式、不发广告。",
        "9. 永远不要提到你是 AI、模型、提示词。",
        "10. 候选之间要有差异，不要换几个词重复同一个意思。",
        "【输出格式】只输出一个合法 JSON 对象，不要解释、不要代码块：",
        schema,
    ]
    return "\n".join(x for x in parts if x)


def _build_user_prompt(
    ctx: PostContext,
    *,
    n_candidates: int,
    avoid_texts: list[str],
    strict_note: str = "",
) -> str:
    lines = [
        "下面是一个新发布的 NodeSeek 帖子（目前评论已进入第 2 页、11 楼以后）。"
        "请写回帖，回复在主楼下面。",
        "",
        render_context_text(ctx),
        "",
    ]
    if avoid_texts:
        lines.append("【你最近发过或当前帖已有、不要重复的意思/句式】")
        for t in avoid_texts[:25]:
            lines.append(f"- {t[:72]}")
        lines.append("")
    lines += [
        f"请生成 {n_candidates} 条候选回帖，每条都必须是一个短句（不超过 20 字）且不含任何标点，"
        "不要写两句，不要用逗号分开两个分句；"
        "至少 3 条不超过 10 字，至少 1 条带点个人口吻/语气词；"
        "至少 3 条要跟帖子的具体内容相关（点到某个关键词/细节），不要泛泛而谈。",
        "不要解释，不要输出 JSON 以外的内容。",
    ]
    if strict_note:
        lines.append(strict_note)
    return "\n".join(lines)


def _parse_replies(data: Any) -> list[dict[str, Any]]:
    items: Any = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("replies", "candidates", "items", "reply"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    out: list[dict[str, Any]] = []
    for it in items:
        if isinstance(it, str):
            out.append({"text": it, "archetype": "quip", "tone": "", "mood": "none", "confidence": 0.6})
            continue
        if not isinstance(it, dict):
            continue
        text = _clean_text(it.get("text") or it.get("content") or it.get("reply") or "")
        if not text:
            continue
        try:
            conf = float(it.get("confidence", 0.65))
        except (TypeError, ValueError):
            conf = 0.65
        out.append(
            {
                "text": text,
                "archetype": _norm_archetype(it.get("archetype")),
                "tone": str(it.get("tone") or "")[:30],
                "mood": _norm_mood(it.get("mood")),
                "confidence": max(0.0, min(1.0, conf)),
            }
        )
    return out


def _recent_kaomoji_context(session: Session, limit: int = 30) -> list[str]:
    return recent_reply_texts(session, limit)


def generate_draft_for_post(
    session: Session,
    cfg: AppConfig,
    llm: LLMClient,
    post: Post,
    *,
    now: datetime | None = None,
    rng: random.Random | None = None,
    persona: dict[str, Any] | None = None,
    force: bool = False,
) -> GenerationOutcome:
    """为已触发（eligible）帖子生成一条待审草稿；不发布。"""
    now = now or utcnow_naive()
    rng = rng or random.Random()
    persona = persona if persona is not None else load_persona()

    if published_for_post(session, post.id) is not None:
        return GenerationOutcome("skipped", reason="already_published")
    existing = active_draft_for_post(session, post.id)
    if existing is not None:
        return GenerationOutcome("deferred", reason=f"existing_draft:{existing.id}")
    if not force:
        today = today_str(cfg)
        if count_drafts_today(session, today, cfg.site.timezone) >= cfg.limits.daily_draft_limit:
            return GenerationOutcome("deferred", reason="daily_draft_limit_reached")

    ctx = build_post_context(session, cfg, post)
    profile = load_style_profile(session, "default") or load_style_profile(session, "community")
    examples = retrieve_examples(
        session,
        post_title=ctx.title,
        post_text=ctx.content,
        exclude_texts=ctx.comment_texts(),
        k=8,
    )
    feedback_text = build_feedback_prompt(session)
    bucket = _sample_bucket(persona, rng)
    archetype_hint = _sample_archetype(persona, rng)
    system_prompt = _build_system_prompt(persona, profile, examples, feedback_text, bucket, archetype_hint)

    avoid = recent_reply_texts(session, cfg.generation.dedupe_recent_count)
    existing_for_dedupe = avoid + ctx.comment_texts()

    n_candidates = max(3, cfg.generation.candidates)
    best: dict[str, Any] | None = None
    all_scored: list[dict[str, Any]] = []
    used_provider = ""
    used_model = ""
    attempts = 0
    strict_note = ""
    last_llm_error: Exception | None = None

    for attempt in range(2):
        attempts = attempt + 1
        user_prompt = _build_user_prompt(
            ctx, n_candidates=n_candidates, avoid_texts=avoid[:25], strict_note=strict_note
        )
        try:
            data, res = llm.chat_json(
                system_prompt,
                user_prompt,
                temperature=cfg.generation.temperature if attempt == 0 else max(0.4, cfg.generation.temperature - 0.3),
                max_tokens=1400,
            )
            used_provider, used_model = res.provider, res.model
        except (LLMError, ValueError) as e:
            last_llm_error = e
            logger.warning("generate llm error post={} attempt={}: {}", post.id, attempts, e)
            break

        raw_candidates = _parse_replies(data)[: max(n_candidates * 2, n_candidates)]
        seen_here: set[str] = set()
        for cand in raw_candidates:
            text = cand["text"]
            if text in seen_here:
                continue
            seen_here.add(text)
            safety = check_reply_safety(text)
            taste = score_ai_taste(text, cfg.generation, persona)
            dup = is_near_duplicate(text, existing_for_dedupe + [c["text"] for c in all_scored], cfg.generation)
            reject_reasons: list[str] = []
            if not safety.ok:
                reject_reasons.append(f"safety:{safety.reason}")
            if taste.rejected:
                reject_reasons.append("ai_taste")
            if len(text) > 100:
                reject_reasons.append("too_long")
            if dup.duplicate:
                reject_reasons.append("duplicate")
            n = visible_len(text)
            if n < 2:
                reject_reasons.append("too_short")

            judge_score = 0.0
            if cfg.generation.llm_judge_enabled and not reject_reasons:
                judge_score, _ = llm_judge(llm, text, f"{ctx.title} {ctx.content[:300]}")

            eff_ai = max(taste.score, judge_score) if judge_score else taste.score
            style_fit = _style_fit(text, bucket, persona)
            relevance = _relevance(text, ctx)
            generic_penalty = 0.0
            if re.sub(r"[\s。！？!?~～,，.…]+", "", text) in _GENERIC_REPLIES:
                generic_penalty = 0.30
            total = round(
                0.52 * style_fit + 0.22 * cand["confidence"] + 0.18 * relevance - 0.85 * eff_ai - generic_penalty,
                4,
            )
            scored = {
                "text": text,
                "archetype": cand["archetype"],
                "tone": cand["tone"],
                "mood": cand["mood"],
                "confidence": cand["confidence"],
                "ai_score": eff_ai,
                "ai_judge_score": judge_score,
                "ai_flags": taste.flags,
                "style_fit": style_fit,
                "relevance": relevance,
                "total": total,
                "reject_reasons": reject_reasons,
                "similarity": {
                    "jaccard": round(dup.max_jaccard, 3),
                    "ratio": round(dup.max_ratio, 3),
                    "closest": dup.closest[:60],
                },
            }
            all_scored.append(scored)
            if not reject_reasons and (best is None or total > best["total"]):
                best = scored

        if best is not None:
            break
        strict_note = "上一批候选太像 AI 或不合格。这次务必更短、更口语、更像随手一句；只要一个短句，不要两句、不要逗号、不要任何标点、避免书面词和总结句。"

    if best is None:
        if last_llm_error is not None:
            # LLM 故障：不改状态，让 runner 退避重试
            return GenerationOutcome("error", reason=f"llm_error: {type(last_llm_error).__name__}")
        # 候选全被淘汰：记录跳过（避免无限重试），但不影响其他帖子
        post.status = "skipped"
        post.skip_reason = "no_viable_candidate"
        bump_daily(session, today_str(cfg), skipped=1)
        audit(session, "draft_skipped", entity_type="post", entity_id=post.id, reason="no_viable_candidate")
        return GenerationOutcome("skipped", reason="no_viable_candidate")

    # 表情/颜文字
    recent_ctx = _recent_kaomoji_context(session, 30)
    emoji = choose_emoji(
        best["text"],
        archetype=best["archetype"],
        mood_hint=best["mood"],
        cfg=cfg.generation,
        persona=persona,
        session=session,
        recent_used=recent_ctx,
        rng=rng,
    )
    final_text = compose_reply(best["text"], emoji.appendix)

    # 本地短评候选（不调用大模型）：固定作为“备选回复”第三条（词 + 25% 概率站内表情，无颜文字）
    quick = None
    try:
        quick = generate_quick_reply(
            title=ctx.title,
            content=ctx.content,
            category=ctx.category,
            comments=ctx.comment_texts(),
            recent_texts=recent_reply_texts(session, cfg.generation.dedupe_recent_count),
            exclude_texts=[best["text"], final_text],
            rng=rng,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("quick reply generate failed post={}: {}", post.id, e)

    stored_candidates = list(all_scored[: n_candidates * 2])
    quick_meta: dict[str, Any] | None = None
    if quick is not None:
        quick_meta = {
            "text": quick.text,
            "word": quick.word,
            "group": quick.group,
            "group_name": quick.group_name,
            "sticker": quick.sticker,
            "confidence": quick.confidence,
            "high_confidence": quick.high_confidence,
            "fallback_reason": quick.fallback_reason,
        }
        if quick.text not in (best["text"], final_text):
            stored_candidates.append(
                {
                    "text": quick.text,
                    "archetype": "quick",
                    "tone": quick.group_name,
                    "mood": quick.group,
                    "confidence": 1.0,
                    "ai_score": 0.0,
                    "ai_flags": [],
                    "style_fit": 1.0,
                    "relevance": round(_relevance(quick.word, ctx), 3),
                    "total": 0.0,
                    "reject_reasons": [],
                    "similarity": {"jaccard": 0.0, "ratio": 0.0, "closest": ""},
                    "source": "quick",
                    "quick_group": quick.group,
                    "quick_group_name": quick.group_name,
                    "quick_word": quick.word,
                    "sticker": quick.sticker,
                }
            )

    draft_id = str(uuid.uuid4())
    auto = cfg.mode == "auto"
    reason = f"原型 {best['archetype']} · AI味 {best['ai_score']:.2f} · 篇幅匹配 {best['style_fit']:.2f} · 贴合 {best['relevance']:.2f}"
    draft = Draft(
        id=draft_id,
        post_id=post.id,
        status="approved" if auto else "pending_review",
        primary_text=best["text"],
        kaomoji=emoji.appendix,
        final_text=final_text,
        archetype=best["archetype"],
        tone=best["tone"],
        ai_score=float(best["ai_score"]),
        total_score=float(best["total"]),
        score_detail={
            "style_fit": best["style_fit"],
            "relevance": best["relevance"],
            "confidence": best["confidence"],
            "ai_flags": best["ai_flags"],
            "similarity": best["similarity"],
            "bucket": bucket,
            "archetype_hint": archetype_hint,
            "rejected_candidates": [
                {"text": c["text"], "reasons": c["reject_reasons"], "ai_score": c["ai_score"]}
                for c in all_scored
                if c["reject_reasons"]
            ][:12],
            "emoji": {"kind": emoji.kind, "mood": emoji.mood, "sticker_id": emoji.sticker_id},
            "llm": {"provider": used_provider, "model": used_model, "attempts": attempts},
            "feedback_used": bool(feedback_text),
            "examples_count": len(examples),
            "quick": quick_meta,
        },
        candidates=stored_candidates,
        reason=reason,
        floor_at_draft=post.floor_count or 0,
        comment_count_at_draft=post.comment_count or 0,
        created_at=now,
        reviewed_at=now if auto else None,
        idempotency_key=f"nsbot-post-{post.id}",
        meta={"post_title": post.title, "post_url": post.url, "auto_approved": auto},
    )
    session.add(draft)
    post.status = "drafted"
    bump_daily(session, today_str(cfg), drafted=1, **({"approved": 1} if auto else {}))
    audit(
        session,
        "draft_created",
        entity_type="draft",
        entity_id=draft_id,
        post_id=post.id,
        archetype=best["archetype"],
        ai_score=best["ai_score"],
        total=best["total"],
        mode=cfg.mode,
        emoji_kind=emoji.kind,
        bucket=bucket,
        attempts=attempts,
        provider=used_provider,
        model=used_model,
    )
    logger.info(
        "draft created post={} id={} text={!r} ai={:.2f} mode={}",
        post.id,
        draft_id,
        final_text,
        best["ai_score"],
        cfg.mode,
    )
    return GenerationOutcome("drafted", draft_id=draft_id)
