"""学习与反馈：本人历史回帖、社区语料、站内表情目录、风格画像与反馈归纳。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from .client import NodeSeekClient, SiteError
from .config import AppConfig, load_feedback_rules, save_yaml_config
from .models import Draft, Feedback, Post, Sticker, StyleSample
from .parsers import CommentData, extract_sticker_codes, markdown_to_plain
from .repo import audit, bump_daily, today_str
from .util import parse_site_time, utcnow_naive

# ---------- feedback.py ----------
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


# ---------- stickers.py ----------
@dataclass
class StickerSyncResult:
    groups: int = 0
    total: int = 0
    code_len: int = 0


def _find_array_bounds(js: str, start: int) -> int:
    """从 start（指向 '['）开始找匹配的 ']'，跳过字符串。"""
    depth = 0
    in_str = False
    quote = ""
    esc = False
    i = start
    while i < len(js):
        ch = js[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                in_str = False
        else:
            if ch in ('"', "'"):
                in_str = True
                quote = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return i + 1
        i += 1
    raise ValueError("unterminated array")


def extract_sticker_groups(js_text: str) -> list[dict[str, Any]]:
    """从 JS 文本中提取表情分组数组。"""
    # 优先匹配已带引号的 JSON 形式
    m = re.search(r'\[\{\s*"group"\s*:\s*"ac"', js_text)
    if m:
        start = m.start()
        end = _find_array_bounds(js_text, start)
        try:
            data = json.loads(js_text[start:end])
            if isinstance(data, list):
                return data
        except Exception:  # noqa: BLE001
            pass
    # 匹配 JS 字面量（键未加引号）
    m = re.search(r'\[\{\s*group\s*:\s*"ac"', js_text)
    if not m:
        raise ValueError("sticker array not found in JS")
    start = m.start()
    end = _find_array_bounds(js_text, start)
    chunk = js_text[start:end]
    # JS 字面量里的 !0 / !1
    chunk = re.sub(r":\s*!0\b", ":true", chunk)
    chunk = re.sub(r":\s*!1\b", ":false", chunk)
    fixed = re.sub(r'([{,])\s*(group|cn_text|files|is_video)\s*:', r'\1"\2":', chunk)
    # 单引号字符串兜底（数组内容不含单引号字符串时等价）
    fixed = fixed.replace("'", '"')
    data = json.loads(fixed)
    if not isinstance(data, list):
        raise ValueError("sticker array parse failed")
    return data


def fetch_markdown_editor_js(cfg: AppConfig, client: NodeSeekClient | None = None) -> str:
    """抓取首页并下载其中的 markdownEditor-*.js。"""
    from bs4 import BeautifulSoup

    client = client or NodeSeekClient(cfg)
    resp = client._request("GET", cfg.site.base_url + "/", retries=2)
    soup = BeautifulSoup(resp.text, "lxml")
    src = None
    for s in soup.find_all("script", src=True):
        if "markdownEditor" in s["src"]:
            src = s["src"]
            break
    if not src:
        raise RuntimeError("首页未找到 markdownEditor 脚本")
    url = src if src.startswith("http") else cfg.site.base_url.rstrip("/") + src
    r = client._request("GET", url, headers={"Referer": cfg.site.base_url + "/"}, retries=2)
    return r.text


def sync_sticker_catalog(session: Session, cfg: AppConfig, client: NodeSeekClient | None = None) -> StickerSyncResult:
    js = fetch_markdown_editor_js(cfg, client)
    groups = extract_sticker_groups(js)
    result = StickerSyncResult(groups=len(groups))
    existing = {s.id: s for s in session.execute(select(Sticker)).scalars().all()}
    for g in groups:
        gkey = str(g.get("group") or "")
        gname = str(g.get("cn_text") or gkey)
        files = g.get("files") or []
        is_video_group = bool(g.get("is_video"))
        for fn in files:
            fn = str(fn)
            stem = fn.rsplit(".", 1)[0]
            sid = f"{gkey}{stem}"
            if len(sid) > 32:
                continue
            code = f":{sid}:"
            row = existing.get(sid)
            if row is None:
                row = Sticker(id=sid)
                session.add(row)
                existing[sid] = row
            row.group_key = gkey
            row.group_name = gname
            row.filename = fn
            row.is_video = is_video_group or fn.lower().endswith((".mp4", ".webm", ".mov"))
            row.code = code
            if row.tags is None:
                row.tags = []
            if row.enabled is None:
                row.enabled = True
            result.total += 1
    logger.info("sticker catalog synced: groups={} total={}", result.groups, result.total)
    return result


# 人工查看图片后标注的常用站内表情情绪标签（可继续补充/修改）。
# 只在当前为空时补齐；不覆盖已有标签。
CURATED_TAGS: dict[str, list[str]] = {
    # 小黄鸡
    "xhj001": ["happy", "agree"],
    "xhj003": ["happy", "proud"],
    "xhj005": ["shocked"],
    "xhj006": ["agree", "happy"],
    "xhj007": ["happy"],
    "xhj008": ["happy"],
    "xhj009": ["sweat", "speechless"],
    "xhj010": ["roast"],
    "xhj012": ["agree"],
    "xhj013": ["happy", "agree"],
    "xhj014": ["sigh"],
    "xhj015": ["happy"],
    "xhj017": ["speechless", "sweat"],
    "xhj018": ["agree"],
    "xhj019": ["happy", "thanks"],
    "xhj022": ["shocked"],
    "xhj023": ["speechless", "sigh"],
    "xhj024": ["speechless", "sweat"],
    "xhj026": ["proud", "roast"],
    "xhj027": ["agree", "thanks"],
    "xhj028": ["happy", "thanks"],
    "xhj029": ["roast", "happy"],
    "xhj030": ["happy", "agree"],
    "xhj031": ["sweat", "speechless"],
    # AC娘
    "ac01": ["melon"],
    "ac02": ["speechless"],
    "ac03": ["confused", "sweat"],
    "ac04": ["shocked"],
    "ac05": ["confused"],
    "ac06": ["happy"],
    "ac07": ["speechless"],
    "ac08": ["happy"],
    "ac09": ["roast"],
    "ac10": ["agree", "happy"],
    "ac1001": ["roast"],
    "ac1003": ["melon"],
    "ac1004": ["confused"],
    "ac1005": ["shocked"],
    "ac1006": ["sweat"],
    "ac1007": ["confused"],
    "ac1008": ["happy"],
    "ac1009": ["roast"],
    "ac1010": ["shy"],
    "ac1011": ["happy"],
    "ac1012": ["speechless"],
    "ac1013": ["sigh"],
    "ac1014": ["sweat"],
    "ac1015": ["roast", "proud"],
    "ac1016": ["sigh"],
    "ac1017": ["roast"],
    "ac1018": ["happy"],
    "ac1019": ["roast"],
    "ac1020": ["happy"],
    "ac1021": ["agree", "happy"],
    "ac1022": ["confused"],
    "ac1023": ["shocked"],
    "ac1024": ["speechless"],
    "ac1027": ["speechless", "shocked"],
    "ac1029": ["sigh"],
    "ac1030": ["agree", "thanks"],
    "ac1033": ["roast"],
}


def apply_curated_tags(session: Session) -> int:
    updated = 0
    for sid, tags in CURATED_TAGS.items():
        row = session.get(Sticker, sid)
        if row and not row.tags:
            row.tags = list(tags)
            updated += 1
    return updated


# ---------- corpus.py ----------
_MIN_LEN = 2
_MAX_LEN = 100


def _core_length(text: str) -> int:
    return len(re.sub(r"\s+", "", (text or "").replace("[图片]", "")))


def add_style_sample(
    session: Session,
    *,
    source: str,
    post_id: int | None,
    comment_id: int | None,
    md: str,
    category: str = "",
    created_at=None,
) -> bool:
    """写入一条风格样本；已存在或质量不合适返回 False。"""
    plain = markdown_to_plain(md or "")
    if plain in ("", "[图片]"):
        return False
    length = _core_length(plain)
    if length < _MIN_LEN or length > _MAX_LEN:
        return False
    if "http" in plain.lower():
        return False
    if comment_id is not None:
        exists = session.execute(
            select(StyleSample.id)
            .where(StyleSample.source == source)
            .where(StyleSample.comment_id == comment_id)
            .limit(1)
        ).scalar_one_or_none()
        if exists:
            return False
    else:
        exists = session.execute(
            select(StyleSample.id)
            .where(StyleSample.source == source)
            .where(StyleSample.text == plain)
            .limit(1)
        ).scalar_one_or_none()
        if exists:
            return False
    stickers = extract_sticker_codes(md or "")
    session.add(
        StyleSample(
            source=source,
            post_id=post_id,
            comment_id=comment_id,
            text=plain,
            length=length,
            has_kaomoji=bool(stickers),
            sticker_code=stickers[0] if stickers else "",
            category=category or "",
            created_at=created_at or utcnow_naive(),
            meta={"raw_md": md or "", "stickers": stickers},
        )
    )
    return True


def ingest_comments(
    session: Session,
    post: Post,
    comments: list[CommentData],
    *,
    source: str = "community",
) -> int:
    added = 0
    for c in comments:
        if c.floor_index <= 0 or c.is_own:
            continue
        if c.is_op:
            continue
        if add_style_sample(
            session,
            source=source,
            post_id=post.id,
            comment_id=c.comment_id,
            md=c.content_md,
            category=post.category,
            created_at=c.created_at,
        ):
            added += 1
    return added


def rebuild_profiles(session: Session) -> dict[str, Any]:
    from .pipeline.style import compute_style_profile, save_style_profile

    rows = session.execute(select(StyleSample)).scalars().all()
    own = [r for r in rows if r.source == "own"]
    community = [r for r in rows if r.source == "community"]

    def to_samples(rs: list[StyleSample]) -> list[dict[str, Any]]:
        return [
            {
                "text": r.text,
                "length": r.length,
                "stickers": list((r.meta or {}).get("stickers") or []) if isinstance(r.meta, dict) else [],
            }
            for r in rs
            if r.text
        ]

    own_profile = compute_style_profile(to_samples(own))
    comm_profile = compute_style_profile(to_samples(community))

    sticker_counter: dict[str, int] = {}
    for r in rows:
        for code in extract_sticker_codes((r.meta or {}).get("raw_md", "") if isinstance(r.meta, dict) else ""):
            sticker_counter[code] = sticker_counter.get(code, 0) + 1
    top_stickers = sorted(sticker_counter.items(), key=lambda x: -x[1])[:30]
    for prof in (own_profile, comm_profile):
        prof["sticker_freq"] = dict(top_stickers)

    # default 画像：本人历史足够多（>=10）时优先本人，否则用社区
    if own_profile.get("count", 0) >= 10:
        default_profile = dict(own_profile)
        default_profile["basis"] = "own"
    elif comm_profile.get("count", 0) > 0:
        default_profile = dict(comm_profile)
        default_profile["basis"] = "community"
    else:
        default_profile = dict(own_profile if own_profile.get("count", 0) else comm_profile)
        default_profile["basis"] = "none"
    default_profile["sticker_freq"] = dict(top_stickers)

    save_style_profile(session, "own", own_profile)
    save_style_profile(session, "community", comm_profile)
    save_style_profile(session, "default", default_profile)
    return {"own": own_profile, "community": comm_profile, "default": default_profile}


def learn_community(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    max_posts: int = 25,
    max_pages: int = 2,
    post_ids: list[int] | None = None,
) -> dict[str, Any]:
    """从已入库的公开帖子/已有回复语料中学习（不再额外抓首页，仅补抓详情）。"""
    if post_ids:
        posts = [p for p in (session.get(Post, pid) for pid in post_ids) if p is not None]
    else:
        posts = list(
            session.execute(
                select(Post)
                .where(Post.comment_count > 0)
                .order_by(Post.discovered_at.desc())
                .limit(max_posts)
            )
            .scalars()
            .all()
        )
    stats = {"posts": 0, "added": 0, "errors": 0, "error_samples": []}
    consecutive_errors = 0
    for post in posts:
        try:
            first = client.fetch_post(post.id, 1)
            pages = [first]
            for pg in range(2, min(first.page_count, max_pages) + 1):
                pages.append(client.fetch_post(post.id, pg))
            all_comments: list[CommentData] = []
            for d in pages:
                all_comments.extend(d.comments)
            added = ingest_comments(session, post, all_comments, source="community")
            stats["posts"] += 1
            stats["added"] += added
            consecutive_errors = 0
            session.flush()
        except Exception as e:  # noqa: BLE001
            consecutive_errors += 1
            stats["errors"] += 1
            stats["error_samples"].append(f"{post.id}: {type(e).__name__}: {str(e)[:120]}")
            logger.warning("learn community post {} failed: {}", post.id, e)
            if consecutive_errors >= 3:
                stats["error_samples"].append("连续失败 3 次，已停止本轮抓取")
                break
    profiles = rebuild_profiles(session)
    stats["profile"] = {
        "own": profiles["own"].get("count", 0),
        "community": profiles["community"].get("count", 0),
        "default_basis": profiles["default"].get("basis"),
        "default_median": (profiles["default"].get("length") or {}).get("median"),
        "default_sticker_rate": profiles["default"].get("sticker_rate"),
    }
    return stats


# ---------- history.py ----------
def _extract_list(data: Any) -> list[dict[str, Any]]:
    """从接口返回中定位评论列表（宽松）。"""
    candidates: list[Any] = []
    if isinstance(data, list):
        candidates.append(data)
    elif isinstance(data, dict):
        for key in ("comments", "list", "items", "records", "rows", "data", "detail", "result"):
            v = data.get(key)
            if isinstance(v, list):
                candidates.append(v)
            elif isinstance(v, dict):
                for k2 in ("comments", "list", "items", "records", "rows", "data"):
                    if isinstance(v.get(k2), list):
                        candidates.append(v[k2])
    for c in candidates:
        if c and isinstance(c[0], dict):
            # 判断是否像评论记录
            joined = " ".join(str(k).lower() for k in c[0].keys())
            if any(k in joined for k in ("markdown", "content", "comment", "text", "floor")):
                return c
    return []


def _pick(d: dict[str, Any], *names: str) -> Any:
    for n in names:
        if isinstance(d, dict) and n in d and d[n] not in (None, ""):
            return d[n]
    return None


def _parse_comment_record(rec: dict[str, Any]) -> dict[str, Any] | None:
    md = _pick(rec, "markdown", "content", "comment", "text", "commentContent")
    if not isinstance(md, str) or not md.strip():
        return None
    cid = _pick(rec, "commentId", "comment_id", "id")
    pid = _pick(rec, "postId", "post_id", "topicId", "discussionId")
    time_obj = rec.get("time")
    created = None
    if isinstance(time_obj, dict):
        created = parse_site_time(time_obj.get("createdDate") or time_obj.get("date"))
    else:
        created = parse_site_time(_pick(rec, "createdAt", "created_at", "date"))
    post_title = _pick(rec, "postTitle", "post_title", "title", "topicTitle") or ""
    return {
        "comment_id": int(cid) if isinstance(cid, (int, str)) and str(cid).isdigit() else None,
        "post_id": int(pid) if isinstance(pid, (int, str)) and str(pid).isdigit() else None,
        "markdown": md,
        "created_at": created,
        "post_title": str(post_title),
    }


def learn_history(
    session: Session,
    cfg: AppConfig,
    client: NodeSeekClient,
    *,
    pages: int = 5,
    uid: int | None = None,
) -> dict[str, Any]:
    status = client.check_login()
    if not status.logged_in:
        raise SiteError(f"未登录或登录已失效：{status.detail}（请用 Cookie-Editor 重新导入 Cookie：uv run nsbot import-cookies）")
    uid = uid or status.uid
    if not uid:
        raise SiteError("无法获取当前账号 uid，请先运行 nsbot doctor 检查登录状态")

    stats = {"uid": uid, "pages": 0, "records": 0, "added": 0, "raw_shape": "", "error": ""}
    for page in range(1, max(1, pages) + 1):
        url = f"{cfg.site.base_url.rstrip('/')}/api/content/list-comments?uid={uid}&page={page}"
        try:
            resp = client._request(
                "GET",
                url,
                headers={
                    "Accept": "application/json",
                    "Referer": f"{cfg.site.base_url.rstrip('/')}/space/{uid}#/comments",
                },
                retries=2,
            )
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            stats["error"] = f"page {page}: {type(e).__name__}: {e}"
            logger.warning("learn history fetch failed: {}", stats["error"])
            if page == 1:
                # 保存原始响应便于排查
                try:
                    cfg.data_dir.mkdir(parents=True, exist_ok=True)
                    (cfg.data_dir / "debug").mkdir(exist_ok=True)
                    (cfg.data_dir / "debug" / "history_error.txt").write_text(str(e), encoding="utf-8")
                except Exception:  # noqa: BLE001
                    pass
            break
        if not isinstance(data, dict) or not data.get("success", True):
            msg = data.get("message") if isinstance(data, dict) else "non-dict response"
            stats["error"] = f"page {page}: api says: {msg}"
            try:
                (cfg.data_dir / "debug").mkdir(parents=True, exist_ok=True)
                (cfg.data_dir / "debug" / "history_raw.json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=2)[:200000], encoding="utf-8"
                )
            except Exception:  # noqa: BLE001
                pass
            break
        stats["pages"] = page
        items = _extract_list(data)
        if not stats["raw_shape"]:
            if items:
                stats["raw_shape"] = "keys=" + ",".join(list(items[0].keys())[:12])
            elif isinstance(data, dict):
                stats["raw_shape"] = "top=" + ",".join(list(data.keys())[:12])
        if not items:
            break
        stats["records"] += len(items)
        for rec in items:
            parsed = _parse_comment_record(rec)
            if not parsed:
                continue
            # 若帖子标题未知，尽量回填到对应 Post（不存在则不新建）
            if parsed["post_id"] and parsed["post_title"]:
                p = session.get(Post, parsed["post_id"])
                if p is not None and not p.title:
                    p.title = parsed["post_title"]
            if add_style_sample(
                session,
                source="own",
                post_id=parsed["post_id"],
                comment_id=parsed["comment_id"],
                md=parsed["markdown"],
                category="",
                created_at=parsed["created_at"],
            ):
                stats["added"] += 1
        session.flush()

    profiles = rebuild_profiles(session)
    stats["profile"] = {
        "own": profiles["own"].get("count", 0),
        "community": profiles["community"].get("count", 0),
        "default_basis": profiles["default"].get("basis"),
        "default_median": (profiles["default"].get("length") or {}).get("median"),
        "default_sticker_rate": profiles["default"].get("sticker_rate"),
    }
    return stats
