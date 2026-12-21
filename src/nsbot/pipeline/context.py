"""组装生成上下文：帖子正文 + 前两页已有回复（按楼层）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.parsers import markdown_for_prompt, post_url
from ..store.models import Comment, Post


@dataclass
class CommentCtx:
    floor: int
    author: str
    text: str
    stickers: list[str] = field(default_factory=list)
    is_op: bool = False


@dataclass
class PostContext:
    post_id: int
    title: str
    category: str
    url: str
    content: str
    author: str
    comments: list[CommentCtx] = field(default_factory=list)
    comment_count: int = 0
    page_count: int = 1
    floor_count: int = 0

    def comment_texts(self) -> list[str]:
        return [c.text for c in self.comments if c.text]

def build_post_context(
    session: Session,
    cfg: AppConfig,
    post: Post,
    *,
    max_comments: int | None = None,
    max_content_chars: int = 1600,
    max_comment_chars: int = 200,
) -> PostContext:
    max_comments = max_comments or cfg.screening.max_context_comments
    rows = (
        session.execute(
            select(Comment)
            .where(Comment.post_id == post.id)
            .where(Comment.floor_index > 0)
            .order_by(Comment.floor_index.asc()).limit(max_comments)
        )
        .scalars()
        .all()
    )
    comments: list[CommentCtx] = []
    # 优先保留最早的楼层（1F–12F 等早期语境），超过上限时截断尾部
    for c in rows:
        txt = (c.text or "").strip()
        if not txt:
            # 纯表情/图片回复也保留一个占位，让模型知道语气
            txt = "[纯表情]" if c.stickers else "[图片/空]"
        if len(txt) > max_comment_chars:
            txt = txt[:max_comment_chars] + "…"
        comments.append(
            CommentCtx(
                floor=c.floor_index,
                author=c.author or "",
                text=txt,
                stickers=list(c.stickers or []),
                is_op=bool(c.is_op),
            )
        )
    content = markdown_for_prompt(post.content_md or "")
    if len(content) > max_content_chars:
        content = content[:max_content_chars] + "\n…（正文过长已截断）"
    url = post.url or post_url(cfg.site.base_url, post.id, 1)
    return PostContext(
        post_id=post.id,
        title=post.title or "",
        category=post.category or "",
        url=url,
        content=content,
        author=post.author or "",
        comments=comments,
        comment_count=post.comment_count or 0,
        page_count=post.page_count or 1,
        floor_count=post.floor_count or 0,
    )


def render_context_text(ctx: PostContext, max_comments: int | None = None) -> str:
    lines: list[str] = []
    lines.append(f"【帖子标题】{ctx.title}")
    lines.append(f"【板块】{ctx.category or '未知'}    楼主：{ctx.author or '未知'}")
    lines.append("【正文】")
    lines.append(ctx.content or "（无正文）")
    lines.append("")
    lines.append(f"【已有回复（共 {ctx.comment_count} 条，评论已进入第 {ctx.page_count} 页）】")
    comments = ctx.comments if max_comments is None else ctx.comments[:max_comments]
    if not comments:
        lines.append("（暂无回复）")
    for c in comments:
        tag = " 楼主" if c.is_op else ""
        lines.append(f"#{c.floor} {c.author}{tag}：{c.text}")
    return "\n".join(lines)
