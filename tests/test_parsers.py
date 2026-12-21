from __future__ import annotations

import base64
import json

from nsbot.site.parsers import (
    ParseError,
    decode_state,
    extract_sticker_codes,
    feed_url,
    markdown_for_prompt,
    markdown_to_plain,
    parse_feed,
    parse_post_page,
    post_url,
)


def _b64(obj: dict) -> str:
    return base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")


def _feed_html() -> str:
    return """
    <html><body>
    <ul class="post-list">
      <li class="post-list-item">
        <a href="/space/9"><img class="avatar-normal" data-uid="9"></a>
        <div class="post-list-content">
          <div class="post-title"><a href="/post-832584-1">置顶公告</a>
            <span title="置顶"><svg><use href="#pin"></use></svg></span>
          </div>
          <div class="post-info">
            <span class="info-item info-author"><a href="/space/9">酒神</a></span>
            <span class="info-item info-views"><span title="550958 views">550958</span></span>
            <span class="info-item info-comments-count" title="855 comments"><span title="856 comments">855</span></span>
            <a class="info-item info-last-comment-time" href="/post-832584-86#855"><time datetime="2026-12-21T06:28:46.000Z">2h ago</time></a>
            <a class="info-item post-category" href="/categories/dev">Dev</a>
          </div>
        </div>
      </li>
      <li class="post-list-item">
        <a href="/space/45672"><img class="avatar-normal" data-uid="45672"></a>
        <div class="post-list-content">
          <div class="post-title"><a href="/post-1145156-1">家里千兆宽带有必要升 2000M 吗</a></div>
          <div class="post-info">
            <span class="info-item info-author"><a href="/space/45672">zheng123</a></span>
            <span class="info-item info-views"><span title="112 views">112</span></span>
            <span class="info-item info-comments-count" title="11 comments"><span title="12 comments">11</span></span>
            <a class="info-item info-last-comment-time" href="/post-1145156-2"><time datetime="2026-12-21T08:12:53.000Z">34min ago</time></a>
            <a class="info-item post-category" href="/categories/daily">日常</a>
          </div>
        </div>
      </li>
    </ul></body></html>
    """


def test_parse_feed():
    posts = parse_feed(_feed_html())
    assert len(posts) == 2
    p1, p2 = posts
    assert p1.post_id == 832584 and p1.pinned is True
    assert p1.comment_count == 855 and p1.views == 550958
    assert p1.category == "Dev" and p1.category_key == "dev"
    assert p1.author == "酒神" and p1.author_uid == 9
    assert p1.last_activity_at is not None and p1.last_activity_at.hour == 6
    assert p2.post_id == 1145156 and p2.pinned is False
    assert p2.comment_count == 11  # 外层 title 才是实际评论数
    assert p2.category == "日常"


def test_parse_feed_raises_on_blocked_page():
    try:
        parse_feed("<html><title>Just a moment...</title></html>")
        assert False, "should raise"
    except ParseError:
        pass


def _post_html(page: int = 1, page_count: int = 2, comments_floor: list[int] | None = None) -> str:
    floors = comments_floor if comments_floor is not None else ([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10] if page == 1 else [11, 12])
    comments = []
    for fl in floors:
        md = f"楼层 {fl} 内容"
        if fl == 0:
            md = "现在是千兆，感觉平时用不满。\n\n![image](https://cdn.example.com/a.webp)"
        if fl == 2:
            md = "支持一下 :xhj024: "
        comments.append(
            {
                "commentId": 15200000 + fl,
                "hot": fl == 5 and page == 1,
                "pined": False,
                "floorIndex": fl,
                "poster": {"name": "楼主" if fl == 0 else f"用户{fl}", "uid": 100 if fl == 0 else 200 + fl,
                           "isOp": fl == 0, "isMe": fl == 99},
                "time": {"createdDate": "2026-12-21T08:10:08.000Z", "createdDateFormated": "2026-12-21 16:10:08"},
                "markdown": md,
                "signature": "",
            }
        )
    state = {
        "pageType": "post",
        "user": None,
        "commmentPerPage": 10,
        "postData": {
            "category": "daily",
            "categoryWord": "日常",
            "categoryLink": "/categories/daily",
            "postId": 1145156,
            "postPage": page,
            "postPageCount": page_count,
            "title": "家里千兆宽带有必要升级 2000 兆吗",
            "views": "330",
            "op": {"uid": 100, "name": "楼主"},
            "locked": 0,
            "award": 0,
            "comments": comments,
        },
    }
    return f"""<html><body>
      <h1><a class="post-title-link">家里千兆宽带有必要升级 2000 兆吗</a></h1>
      <script type="application/json">{_b64(state)}</script>
    </body></html>"""


def test_parse_post_page_state():
    d = parse_post_page(_post_html(page=1, page_count=2))
    assert d.post_id == 1145156 and d.page == 1 and d.page_count == 2
    assert d.title.startswith("家里千兆宽带")
    assert d.category == "日常" and d.category_key == "daily"
    assert d.author == "楼主" and d.author_uid == 100
    assert d.views == 330 and not d.locked
    assert d.created_at is not None and d.created_at.hour == 8  # UTC naive
    assert "现在是千兆" in d.content_md and "https://cdn" in d.content_md
    assert "[图片]" in markdown_to_plain(d.content_md)
    floors = [c.floor_index for c in d.comments]
    assert floors == sorted(floors) and max(floors) == 10
    c2 = next(c for c in d.comments if c.floor_index == 2)
    assert c2.stickers == ["xhj024"]
    assert c2.text == "支持一下"
    op = next(c for c in d.comments if c.floor_index == 0)
    assert op.is_op and op.comment_id == 15200000
    assert d.max_floor == 10


def test_parse_post_page_2_and_own():
    d2 = parse_post_page(_post_html(page=2, page_count=2, comments_floor=[11, 12]))
    assert d2.page == 2 and d2.page_count == 2
    assert [c.floor_index for c in d2.comments] == [11, 12]
    assert d2.created_at is None  # 第二页没有 OP


def test_parse_post_page_no_state_raises():
    try:
        parse_post_page("<html><body>Just a moment</body></html>")
        assert False
    except ParseError:
        pass


def test_markdown_helpers():
    md = "看这个 ![图片](https://x/y.png) 链接 [帖子](/post-1-1) :ac10: :xhj024: <b>bold</b>"
    plain = markdown_to_plain(md)
    assert "[图片]" in plain and "[表情" not in plain
    assert "看这个" in plain and "帖子" in plain and "<b>" not in plain
    prompt = markdown_for_prompt("第一行\n\n:ac10: 内容")
    assert "[表情:ac10]" in prompt and "第一行" in prompt
    assert extract_sticker_codes(":ac10: :xhj024: :ac10:") == ["ac10", "xhj024"]


def test_urls():
    assert feed_url("https://www.nodeseek.com", 1) == "https://www.nodeseek.com/?sortBy=postTime"
    assert feed_url("https://www.nodeseek.com/", 2) == "https://www.nodeseek.com/page-2?sortBy=postTime"
    assert post_url("https://www.nodeseek.com/", 123, 2) == "https://www.nodeseek.com/post-123-2"


def test_decode_state_b64():
    state = {"pageType": "list", "user": {"uid": 1, "name": "a"}}
    html = f"<script type='application/json'>{_b64(state)}</script>"
    assert decode_state(html) == state
