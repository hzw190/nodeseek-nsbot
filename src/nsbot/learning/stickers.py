"""站内表情目录：从站点 markdownEditor 的 JS 中提取分组/文件清单并入库。

表情在 Markdown 中写作 :<group><num>:（例如 :xhj024:、:ac10:），渲染为图片/动图表情。
目录提取自 /assets/markdownEditor-*.js 中的内嵌数组（[{group:"ac",cn_text:"AC娘",files:[...]}]）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..site.client import NodeSeekClient
from ..store.models import Sticker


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


def sticker_usage_from_texts(texts: list[str]) -> dict[str, int]:
    from ..site.parsers import extract_sticker_codes

    counts: dict[str, int] = {}
    for t in texts:
        for code in extract_sticker_codes(t):
            counts[code] = counts.get(code, 0) + 1
    return counts
