"""学习本人历史回帖：GET /api/content/list-comments?uid=<本人uid>&page=N（需登录）。

返回结构可能随站点版本变化，这里对常见结构做宽松解析；失败时保存原始 JSON 到 data/debug 便于适配。
"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.client import NodeSeekClient, SiteError
from ..store.models import Post, StyleSample
from ..timeutil import parse_site_time, utcnow_naive
from .corpus import add_style_sample, rebuild_profiles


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
