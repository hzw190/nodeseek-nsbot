"""Playwright 浏览器会话：浏览器内提交回退与 UA 复用。

论坛 Cookie 通过 Cookie-Editor 导出后由 `nsbot import-cookies` 导入，保存在
data/storage_state.json；导入时会把本机浏览器 UA 保存到 data/browser_ua.txt，
HTTP 客户端复用同一 UA 以匹配 cf_clearance，降低 403/503 概率。

HTTP 提交被拦截时，使用本机真实 Chrome（channel=chrome）在页面上下文里同源调用回复接口。
"""

from __future__ import annotations

import json
import random
import secrets
import string
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from loguru import logger
from playwright.sync_api import BrowserContext, Page, sync_playwright

from ..config import AppConfig
from ..site.parsers import post_url

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
]


def browser_ua_path(cfg: AppConfig) -> Path:
    return cfg.data_dir / "browser_ua.txt"


def save_browser_ua(cfg: AppConfig, ua: str | None) -> None:
    if not ua:
        return
    try:
        p = browser_ua_path(cfg)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(ua.strip(), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        logger.debug("保存 browser UA 失败: {}", e)


def _launch_kwargs(cfg: AppConfig, headless: bool) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "user_data_dir": str(cfg.browser_profile_dir),
        "headless": headless,
        "locale": "zh-CN",
        "timezone_id": cfg.site.timezone,
        "viewport": {"width": 1440, "height": 900},
        "ignore_default_args": ["--enable-automation"],
        "args": LAUNCH_ARGS,
    }
    if cfg.browser.channel:
        kw["channel"] = cfg.browser.channel
    if proxy := cfg.forum_proxy():
        kw["proxy"] = proxy
    if cfg.browser.user_agent:
        kw["user_agent"] = cfg.browser.user_agent
    return kw


@contextmanager
def open_persistent_context(cfg: AppConfig, *, headless: bool = True) -> Iterator[tuple[Any, BrowserContext]]:
    """使用持久化 profile 启动浏览器（默认真实 Chrome，保留可信指纹）。"""
    cfg.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    try:
        ctx = pw.chromium.launch_persistent_context(**_launch_kwargs(cfg, headless))
    except Exception:
        pw.stop()
        raise
    try:
        yield pw, ctx
    finally:
        try:
            ctx.close()
        finally:
            pw.stop()


def _first_page(ctx: BrowserContext) -> Page:
    return ctx.pages[0] if ctx.pages else ctx.new_page()


def browser_fetch_comment(cfg: AppConfig, post_id: int, content_md: str, *, headless: bool = True) -> dict[str, Any]:
    """在真实浏览器页面上下文里调用发表评论接口（HTTP 被拦截时的回退）。"""
    url = post_url(cfg.site.base_url, post_id, 1)
    with open_persistent_context(cfg, headless=headless) as (_pw, ctx):
        # 服务器只迁移论坛会话，不复制桌面浏览器的完整配置目录。
        if not ctx.cookies(cfg.site.base_url) and cfg.storage_state_path.is_file():
            state = json.loads(cfg.storage_state_path.read_text(encoding="utf-8"))
            ctx.add_cookies(state.get("cookies") or [])
        page = _first_page(ctx)
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(random.randint(800, 1800))
        page.mouse.wheel(0, random.randint(200, 600))
        page.wait_for_timeout(random.randint(300, 800))
        token = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
        payload = {"content": content_md, "mode": "new-comment", "postId": int(post_id)}
        result = page.evaluate(
            """async ({payload, token}) => {
                const r = await fetch('/api/content/new-comment', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'csrf-token': token},
                    body: JSON.stringify(payload)
                });
                let data = null;
                try { data = await r.json(); } catch (e) { data = {success: false, message: 'non-json', status: r.status}; }
                return {status: r.status, data};
            }""",
            {"payload": payload, "token": token},
        )
        page.wait_for_timeout(random.randint(1000, 2200))
        data = (result or {}).get("data") or {}
        status = (result or {}).get("status")
        logger.info("browser_fetch_comment post_id={} status={} success={}", post_id, status, data.get("success"))
        return {"status": status, "data": data}


__all__ = [
    "open_persistent_context",
    "browser_fetch_comment",
    "save_browser_ua",
    "browser_ua_path",
]
