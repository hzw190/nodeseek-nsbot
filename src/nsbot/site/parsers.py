"""NodeSeek 页面解析：列表页（新帖子）与帖子详情（服务端渲染的 base64 JSON 状态）。

页面结构来自 2026-12 的站点侦察（见 docs/site-notes.md）：
- 列表页：https://www.nodeseek.com/?sortBy=postTime 与 /page-N?sortBy=postTime
  每个帖子是 li.post-list-item；标题链接 /post-<id>-<page>。
- 详情页：/post-<id>-<page>，内嵌 <script type="application/json"> 的 base64 状态；
  postData.comments 里包含 floorIndex（0 是主楼）、markdown、poster、time 等；
  postData.postPageCount 是评论总页数（每页 10 条）。第 11 楼在第二页，即 postPageCount >= 2。
- 站内表情在 Markdown 中写作 :<group><num>:（如 :xhj024:、:ac10:），渲染为图片表情。
"""

from __future__ import annotations

import base64
import html as html_lib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup

from ..timeutil import parse_site_time

_POST_HREF_RE = re.compile(r"/post-(\d+)-(\d+)")
_SPACE_HREF_RE = re.compile(r"/space/(\d+)")
_CATEGORY_HREF_RE = re.compile(r"/categories/([A-Za-z0-9_\-]+)")
_STICKER_CODE_RE = re.compile(r":([a-z]{1,8}\d{1,5}):")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((https?://[^\s)]+)\)")
_HTML_IMAGE_RE = re.compile(r"<img[^>]+src=[\"'](https?://[^\"']+)[\"']", re.I)
_NUM_RE = re.compile(r"-?\d[\d,]*")
_BASE64_STATE_RE = re.compile(r"^[A-Za-z0-9+/=]{30,}$")


class ParseError(RuntimeError):
    """页面结构与预期不符（可能站点改版或被风控页拦截）。"""


@dataclass
class FeedPost:
    post_id: int
    url: str
    title: str
    author: str = ""
    author_uid: int | None = None
    category: str = ""
    category_key: str = ""
    views: int = 0
    comment_count: int = 0
    last_activity_at: datetime | None = None
    pinned: bool = False
    locked: bool = False
    href: str = ""


@dataclass
class CommentData:
    comment_id: int | None
    floor_index: int
    author: str = ""
    author_uid: int | None = None
    content_md: str = ""
    text: str = ""
    stickers: list[str] = field(default_factory=list)
    created_at: datetime | None = None
    is_op: bool = False
    is_own: bool = False
    hot: bool = False
    pinned: bool = False


@dataclass
class PostDetail:
    post_id: int
    page: int
    page_count: int
    title: str
    category: str = ""
    category_key: str = ""
    views: int = 0
    author: str = ""
    author_uid: int | None = None
    locked: bool = False
    created_at: datetime | None = None
    content_md: str = ""
    text: str = ""
    stickers: list[str] = field(default_factory=list)
    comments: list[CommentData] = field(default_factory=list)
    raw_state: dict[str, Any] = field(default_factory=dict)

    @property
    def max_floor(self) -> int:
        return max((c.floor_index for c in self.comments), default=0)

    def replies_only(self) -> list[CommentData]:
        return [c for c in self.comments if c.floor_index > 0]


def _to_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    m = _NUM_RE.search(str(value).replace(",", ""))
    return int(m.group(0)) if m else default


def decode_state(html: str) -> dict[str, Any] | None:
    """从页面中取出 base64 编码的 __config__ JSON 状态。"""
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for sc in soup.find_all("script"):
        typ = (sc.get("type") or "").lower()
        txt = (sc.string if sc.string is not None else sc.get_text()) or ""
        compact = "".join(txt.split())
        if not compact or not _BASE64_STATE_RE.match(compact):
            continue
        # 只接受能解出 JSON 且看起来是页面状态的 base64 块
        try:
            raw = base64.b64decode(compact + "=" * (-len(compact) % 4))
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and ("pageType" in data or "postData" in data):
            return data
    # 兜底：从原始 HTML 中抓取以 eyJ 开头的大块 base64
    for m in re.finditer(r">(eyJ[A-Za-z0-9+/=]{30,})<", html):
        compact = m.group(1)
        try:
            raw = base64.b64decode(compact + "=" * (-len(compact) % 4))
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            return data
    return None


def markdown_to_plain(md: str) -> str:
    """把回帖 Markdown 转成用于筛选/语料统计的纯文本。"""
    if not md:
        return ""
    s = str(md)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", " [图片] ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = _STICKER_CODE_RE.sub(" ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    s = s.replace("\u200b", "").replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def markdown_for_prompt(md: str) -> str:
    """给 LLM 的帖子/回帖摘录：保留换行与语义，压缩图片/表情为占位符。"""
    if not md:
        return ""
    s = str(md)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", "[图片]", s)
    s = _STICKER_CODE_RE.sub(lambda m: f"[表情:{m.group(1)}]", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s).replace("\u200b", "")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def extract_sticker_codes(text: str | None) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    for m in _STICKER_CODE_RE.finditer(str(text)):
        code = m.group(1)
        if code not in out:
            out.append(code)
    return out


def extract_image_urls(md: str | None) -> list[str]:
    """提取 Markdown/HTML 中的外链图片地址（用于审核控制台点击预览，不自动加载）。"""
    if not md:
        return []
    s = str(md)
    out: list[str] = []
    for u in _MD_IMAGE_RE.findall(s) + _HTML_IMAGE_RE.findall(s):
        u = u.strip().rstrip(".)")
        if u and u not in out:
            out.append(u)
    return out


def _parse_meta_count(el) -> int:
    if el is None:
        return 0
    for attr in ("title", "aria-label"):
        val = el.get(attr)
        if val:
            m = _NUM_RE.search(str(val))
            if m:
                return int(m.group(0).replace(",", ""))
    m = _NUM_RE.search(el.get_text(" ", strip=True))
    return int(m.group(0).replace(",", "")) if m else 0


def parse_feed(html: str, base_url: str = "https://www.nodeseek.com") -> list[FeedPost]:
    """解析“新帖子”列表页（sortBy=postTime 的 SSR HTML）。"""
    if not html or "post-list-item" not in html:
        # 风控页/空页：交给上层判断重试或回退浏览器
        raise ParseError("feed page has no post-list-item (blocked or empty)")
    soup = BeautifulSoup(html, "lxml")
    out: list[FeedPost] = []
    seen: set[int] = set()
    for li in soup.select("li.post-list-item"):
        title_a = li.select_one(".post-title a")
        if not title_a:
            continue
        href = (title_a.get("href") or "").strip()
        m = _POST_HREF_RE.search(href)
        if not m:
            continue
        post_id = int(m.group(1))
        if post_id in seen:
            continue
        seen.add(post_id)
        title = title_a.get_text(" ", strip=True)

        author = ""
        author_uid: int | None = None
        a_el = li.select_one(".info-author a")
        if a_el:
            author = a_el.get_text(" ", strip=True)
            um = _SPACE_HREF_RE.search(a_el.get("href") or "")
            if um:
                author_uid = int(um.group(1))

        category = ""
        category_key = ""
        cat_el = li.select_one(".post-category")
        if cat_el:
            category = cat_el.get_text(" ", strip=True)
            cm = _CATEGORY_HREF_RE.search(cat_el.get("href") or "")
            if cm:
                category_key = cm.group(1)

        views = 0
        v_el = li.select_one(".info-views")
        if v_el:
            views = _parse_meta_count(v_el)

        comment_count = 0
        c_el = li.select_one(".info-comments-count")
        if c_el:
            # 外层 title 是实际评论数；没有 title 时退回内层数字
            if c_el.get("title"):
                comment_count = _parse_meta_count(c_el)
            else:
                inner = c_el.select_one("span")
                comment_count = _parse_meta_count(inner or c_el)

        last_at = None
        t_el = li.select_one(".info-last-comment-time time")
        if t_el:
            last_at = parse_site_time(t_el.get("datetime") or t_el.get("title"))

        pinned = bool(li.select_one(".post-title svg use[href='#pin']")) or "置顶" in (
            li.select_one(".post-title") or li
        ).get_text(" ", strip=True)
        locked = bool(li.select_one("svg use[href='#lock']"))

        out.append(
            FeedPost(
                post_id=post_id,
                url=f"{base_url.rstrip('/')}/post-{post_id}-1",
                title=title,
                author=author,
                author_uid=author_uid,
                category=category,
                category_key=category_key,
                views=views,
                comment_count=comment_count,
                last_activity_at=last_at,
                pinned=pinned,
                locked=locked,
                href=href,
            )
        )
    if not out:
        raise ParseError("feed page parsed 0 posts")
    return out


def _comment_from_state(c: dict[str, Any], tz_name: str) -> CommentData | None:
    try:
        floor = int(c.get("floorIndex", -1))
    except (TypeError, ValueError):
        return None
    if floor < 0:
        return None
    poster = c.get("poster") or {}
    t = c.get("time") or {}
    md = c.get("markdown") or ""
    created = parse_site_time(t.get("createdDate"), tz_name)
    return CommentData(
        comment_id=_to_int(c.get("commentId"), 0) or None,
        floor_index=floor,
        author=str(poster.get("name") or ""),
        author_uid=_to_int(poster.get("uid"), 0) or None,
        content_md=str(md),
        text=markdown_to_plain(str(md)),
        stickers=extract_sticker_codes(str(md)),
        created_at=created,
        is_op=bool(poster.get("isOp")) or floor == 0,
        is_own=bool(poster.get("isMe")),
        hot=bool(c.get("hot")),
        pinned=bool(c.get("pined")),
    )


def parse_post_page(
    html: str,
    fallback_post_id: int | None = None,
    tz_name: str = "Asia/Shanghai",
) -> PostDetail:
    """解析帖子详情页（优先用 SSR JSON 状态；退回 DOM 解析）。"""
    if not html:
        raise ParseError("empty post html")
    state = decode_state(html)
    if state and isinstance(state.get("postData"), dict):
        pd = state["postData"]
        post_id = _to_int(pd.get("postId"), fallback_post_id or 0)
        comments: list[CommentData] = []
        seen: set[tuple[int | None, int]] = set()
        for raw_c in pd.get("comments") or []:
            cd = _comment_from_state(raw_c, tz_name)
            if cd is None:
                continue
            key = (cd.comment_id, cd.floor_index)
            if key in seen:
                continue
            seen.add(key)
            comments.append(cd)
        comments.sort(key=lambda x: (x.floor_index, x.comment_id or 0))
        op = next((c for c in comments if c.floor_index == 0), None)
        op_meta = pd.get("op") or {}
        author = (op.author if op and op.author else str(op_meta.get("name") or ""))
        author_uid = (op.author_uid if op and op.author_uid else _to_int(op_meta.get("uid"), 0) or None)
        content_md = op.content_md if op else ""
        cat_key = ""
        cat_link = str(pd.get("categoryLink") or "")
        m = _CATEGORY_HREF_RE.search(cat_link)
        if m:
            cat_key = m.group(1)
        if not cat_key:
            cat_key = str(pd.get("category") or "")
        created = op.created_at if op else None
        return PostDetail(
            post_id=post_id,
            page=_to_int(pd.get("postPage"), 1) or 1,
            page_count=max(1, _to_int(pd.get("postPageCount"), 1) or 1),
            title=str(pd.get("title") or ""),
            category=str(pd.get("categoryWord") or ""),
            category_key=cat_key,
            views=_to_int(pd.get("views"), 0),
            author=author,
            author_uid=author_uid,
            locked=bool(_to_int(pd.get("locked"), 0)),
            created_at=created,
            content_md=content_md,
            text=markdown_to_plain(content_md),
            stickers=extract_sticker_codes(content_md),
            comments=comments,
            raw_state=pd,
        )

    # DOM 兜底（状态块缺失时）
    soup = BeautifulSoup(html, "lxml")
    title_el = soup.select_one("h1.post-title-link") or soup.select_one("h1")
    article = soup.select_one(".nsk-post-wrapper article.post-content") or soup.select_one("article.post-content")
    if not title_el or not article:
        raise ParseError("post page structure not recognized")
    title = title_el.get_text(" ", strip=True)
    m = re.search(r"/post-(\d+)-(\d+)", html)
    post_id = int(m.group(1)) if m else (fallback_post_id or 0)
    page = int(m.group(2)) if m else 1
    comments = []
    for el in soup.select(".content-item"):
        try:
            floor = int(el.get("id") or -1)
        except ValueError:
            continue
        author_el = el.select_one(".author-name")
        art = el.select_one("article.post-content")
        time_el = el.select_one("time")
        if floor >= 0:
            comments.append(
                CommentData(
                    comment_id=_to_int(el.get("data-comment-id"), 0) or None,
                    floor_index=floor,
                    author=author_el.get_text(" ", strip=True) if author_el else "",
                    content_md=art.get_text("\n", strip=True) if art else "",
                    text=art.get_text(" ", strip=True) if art else "",
                    created_at=parse_site_time(time_el.get("datetime")) if time_el else None,
                    is_op=floor == 0,
                )
            )
    comments.sort(key=lambda c: c.floor_index)
    pages = [int(x) for x in re.findall(rf"/post-{post_id}-(\d+)", html)]
    page_count = max(pages + [page])
    op = next((c for c in comments if c.floor_index == 0), None)
    return PostDetail(
        post_id=post_id,
        page=page,
        page_count=page_count,
        title=title,
        author=op.author if op else "",
        created_at=op.created_at if op else None,
        content_md=op.content_md if op else "",
        text=op.text if op else "",
        comments=comments,
    )


def post_url(base_url: str, post_id: int, page: int = 1) -> str:
    return f"{base_url.rstrip('/')}/post-{post_id}-{page}"


def feed_url(base_url: str, page: int = 1, sort: str = "postTime") -> str:
    """列表页地址：sort='postTime' 是“新帖子” tab，sort='replyTime' 是“新评论” tab。"""
    base = base_url.rstrip("/")
    if page <= 1:
        return f"{base}/?sortBy={sort}"
    return f"{base}/page-{page}?sortBy={sort}"
