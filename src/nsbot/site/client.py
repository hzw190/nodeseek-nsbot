"""NodeSeek HTTP 客户端（curl_cffi + 浏览器登录态复用）。

认证：仅使用用户本人通过 Cookie-Editor 导出并导入的 cookie（data/storage_state.json）。
发布：POST /api/content/new-comment（与站点编辑器相同的请求格式）：
  headers: Content-Type: application/json, csrf-token: <随机16位>
  body: {"content": "<markdown>", "mode": "new-comment", "postId": <int>}
"""

from __future__ import annotations

import json
import random
import secrets
import string
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from curl_cffi import requests as curl_requests
from loguru import logger

from ..config import AppConfig
from ..net.ratelimit import RateLimiter, jitter_sleep
from ..timeutil import utcnow_naive
from .parsers import (
    ParseError,
    PostDetail,
    feed_url,
    parse_feed,
    parse_post_page,
    post_url,
)


class SiteError(RuntimeError):
    pass


class AuthError(SiteError):
    pass


class BlockedError(SiteError):
    def __init__(self, message: str, status: int = 0, url: str = ""):
        super().__init__(message)
        self.status = status
        self.url = url


class RateLimitError(SiteError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class SubmitError(SiteError):
    def __init__(self, message: str, response: dict[str, Any] | None = None, status: int = 0):
        super().__init__(message)
        self.response = response or {}
        self.status = status


@dataclass
class LoginStatus:
    logged_in: bool
    name: str = ""
    uid: int | None = None
    detail: str = ""


DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
}


def load_cookies_from_storage_state(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        logger.warning("读取 storage_state 失败: {}: {}", path, e)
        return []
    return data.get("cookies") or []


class NodeSeekClient:
    def __init__(
        self,
        cfg: AppConfig,
        *,
        storage_state_path: Path | None = None,
        use_cookies: bool = True,
        rate_limiter: RateLimiter | None = None,
    ):
        self.cfg = cfg
        self.base_url = cfg.site.base_url.rstrip("/")
        self.tz_name = cfg.site.timezone
        self.storage_state_path = storage_state_path or cfg.storage_state_path
        self.rate_limiter = rate_limiter or RateLimiter(1.5, 3.5)
        proxy = cfg.forum_proxy() or {}
        self.session = curl_requests.Session(
            impersonate="chrome",
            proxy=proxy.get("server", "").replace("socks5://", "socks5h://", 1) or None,
            proxy_auth=(proxy["username"], proxy["password"]) if "username" in proxy else None,
        )
        self.session.headers.update(DEFAULT_HEADERS)
        self._apply_browser_ua()
        self.cookies_loaded = 0
        if use_cookies:
            self._load_cookies()

    def _apply_browser_ua(self) -> None:
        """复用登录浏览器的真实 UA（cf_clearance 与 UA 绑定）。"""
        p = self.cfg.data_dir / "browser_ua.txt"
        try:
            if p.exists():
                ua = p.read_text(encoding="utf-8").strip()
                if ua:
                    self.session.headers["User-Agent"] = ua
        except Exception:  # noqa: BLE001
            pass

    def _load_cookies(self) -> None:
        cookies = load_cookies_from_storage_state(self.storage_state_path)
        for c in cookies:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            try:
                self.session.cookies.set(
                    str(name),
                    str(value),
                    domain=str(c.get("domain") or ".nodeseek.com"),
                    path=str(c.get("path") or "/"),
                )
                self.cookies_loaded += 1
            except Exception as e:  # noqa: BLE001
                logger.debug("设置 cookie {} 失败: {}", name, e)
        if cookies:
            logger.debug("已从 {} 加载 {} 条 cookie", self.storage_state_path, self.cookies_loaded)

    # ---------- 基础请求 ----------

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        retries: int = 2,
        rate_limit: bool = True,
        **kwargs: Any,
    ):
        if rate_limit:
            self.rate_limiter.wait()
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = self.session.request(
                    method,
                    url,
                    headers=headers,
                    timeout=kwargs.pop("timeout", 25),
                    **kwargs,
                )
            except Exception as e:  # noqa: BLE001
                last_exc = e
                logger.warning("请求异常 {} {} attempt={}: {}", method, url, attempt, type(e).__name__)
                if attempt < retries:
                    time.sleep(2.5 + attempt * 2 + random.random())
                    continue
                raise SiteError(f"网络请求失败: {type(e).__name__}: {e}") from e

            status = resp.status_code
            if status == 200:
                return resp
            if status == 429:
                retry_after = None
                try:
                    retry_after = float(resp.headers.get("Retry-After", ""))
                except Exception:  # noqa: BLE001
                    pass
                if attempt < retries:
                    time.sleep(retry_after or (6 + attempt * 5 + random.random() * 3))
                    continue
                raise RateLimitError(f"HTTP 429 rate limited: {url}", retry_after=retry_after)
            if status in (403, 503):
                snippet = (resp.text or "")[:200].replace("\n", " ")
                if attempt < retries:
                    time.sleep(4 + attempt * 4 + random.random() * 2)
                    continue
                raise BlockedError(f"HTTP {status} blocked/challenge: {url} | {snippet}", status=status, url=url)
            if status in (401,):
                raise AuthError(f"HTTP 401 未登录或登录失效: {url}")
            if status == 404:
                raise SiteError(f"HTTP 404 not found: {url}")
            snippet = (resp.text or "")[:200].replace("\n", " ")
            if attempt < retries and status >= 500:
                time.sleep(3 + attempt * 3)
                continue
            raise SiteError(f"HTTP {status} for {url}: {snippet}")
        raise SiteError(f"请求失败: {last_exc}")

    def _save_debug(self, name: str, content: str) -> None:
        try:
            d = self.cfg.data_dir / "debug"
            d.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(content, encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    # ---------- 页面抓取 ----------

    def fetch_feed_html(self, page: int = 1, sort: str = "postTime") -> str:
        url = feed_url(self.base_url, page, sort)
        resp = self._request(
            "GET",
            url,
            headers={"Referer": self.base_url + "/", "Accept": DEFAULT_HEADERS["Accept"]},
        )
        html = resp.text
        if "post-list-item" not in html:
            self._save_debug(f"feed_blocked_{sort}_{int(time.time())}.html", html)
            raise BlockedError("feed page missing post-list-item（可能被风控或改版）", status=resp.status_code, url=url)
        return html

    def fetch_feed(self, page: int = 1, sort: str = "postTime"):
        html = self.fetch_feed_html(page, sort)
        try:
            return parse_feed(html, self.base_url)
        except ParseError as e:
            self._save_debug(f"feed_parse_fail_{sort}_{int(time.time())}.html", html)
            raise

    def fetch_post_html(self, post_id: int, page: int = 1) -> str:
        url = post_url(self.base_url, post_id, page)
        resp = self._request(
            "GET",
            url,
            headers={"Referer": self.base_url + "/", "Accept": DEFAULT_HEADERS["Accept"]},
        )
        return resp.text

    def fetch_post(self, post_id: int, page: int = 1) -> PostDetail:
        html = self.fetch_post_html(post_id, page)
        try:
            return parse_post_page(html, fallback_post_id=post_id, tz_name=self.tz_name)
        except ParseError:
            self._save_debug(f"post_parse_fail_{post_id}_{page}_{int(time.time())}.html", html)
            raise

    # ---------- 登录态 ----------

    def check_login(self) -> LoginStatus:
        """检查登录态：读取首页 SSR 状态中的 user（登录时非空）。"""
        if self.cookies_loaded == 0:
            return LoginStatus(False, detail="未加载到 cookie（请先用 Cookie-Editor 导出并运行 uv run nsbot import-cookies）")
        try:
            resp = self._request("GET", self.base_url + "/", rate_limit=False, retries=1)
            from .parsers import decode_state

            state = decode_state(resp.text)
            user = (state or {}).get("user")
            if isinstance(user, dict):
                name = (
                    user.get("username")
                    or user.get("name")
                    or user.get("member_name")
                    or user.get("nickname")
                    or ""
                )
                uid = user.get("member_id") or user.get("uid") or user.get("id")
                return LoginStatus(True, name=str(name), uid=int(uid) if uid else None, detail="home state")
        except Exception as e:  # noqa: BLE001
            logger.debug("home login check failed: {}", e)
            return LoginStatus(False, detail=f"检查登录态失败: {type(e).__name__}: {e}")
        return LoginStatus(False, detail="cookie 中没有有效登录用户（可能已过期，请重新用 Cookie-Editor 导出并运行 uv run nsbot import-cookies）")

    # ---------- 每日签到 ----------

    def attendance_status(self) -> dict[str, Any]:
        """读取今日签到状态（只读）：GET /api/attendance/board?page=1。

        record 为今日签到记录（已签到含 gain 等字段），未签到时为 None。
        """
        url = f"{self.base_url}/api/attendance/board?page=1"
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{self.base_url}/board",
        }
        resp = self._request("GET", url, headers=headers, rate_limit=False, retries=1)
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            raise SiteError(f"读取签到状态返回非 JSON: {type(e).__name__}") from e
        if not isinstance(data, dict):
            raise SiteError("读取签到状态返回格式异常")
        return data

    def attendance(self, *, random_mode: bool = True) -> dict[str, Any]:
        """每日签到：POST /api/attendance?random=true|false。

        random_mode=True 为随机鸡腿（页面上的「试试手气」），False 为固定 5 鸡腿。
        同一账号每天只能成功一次；返回站点 JSON（success/message/current 等）。
        """
        flag = "true" if random_mode else "false"
        url = f"{self.base_url}/api/attendance?random={flag}"
        # 实测：无 body 会被站点以 404 拒绝；带 JSON body 和 x-csrf-challenge 才通过风控
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "x-csrf-challenge": "simple-token",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/board",
        }
        try:
            resp = self.session.post(url, headers=headers, json={}, timeout=25)
        except Exception as e:  # noqa: BLE001
            raise SiteError(f"签到请求网络异常: {type(e).__name__}: {e}") from e
        status = resp.status_code
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            snippet = (resp.text or "")[:200].replace("\n", " ")
            if status == 401:
                raise AuthError("签到返回 401：登录态失效") from e
            if status == 429:
                raise RateLimitError("签到被限流 HTTP 429") from e
            if status in (403, 503):
                raise BlockedError(f"签到被拦截 HTTP {status}: {snippet}", status=status, url=url) from e
            raise SiteError(f"签到返回非 JSON（HTTP {status}）: {snippet}") from e
        if not isinstance(data, dict):
            raise SiteError("签到返回格式异常")
        # 重复签到等业务失败站点会返回 HTTP 500 + JSON（success=false），交给调用方按 message 判断
        return data

    # ---------- 发表评论 ----------

    @staticmethod
    def _csrf_token() -> str:
        alphabet = string.ascii_letters + string.digits
        return "".join(secrets.choice(alphabet) for _ in range(16))

    def submit_comment(self, post_id: int, content_md: str) -> dict[str, Any]:
        """发表主楼回复。返回站点 JSON（含 success/redirect/redirectHash/message）。"""
        if not content_md.strip():
            raise SubmitError("回复内容为空")
        url = f"{self.base_url}/api/content/new-comment"
        body = {"content": content_md, "mode": "new-comment", "postId": int(post_id)}
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "csrf-token": self._csrf_token(),
            "Origin": self.base_url,
            "Referer": post_url(self.base_url, post_id, 1),
        }
        # 发布不套用抓取的固定限速（由发布器控速），这里只做请求
        try:
            resp = self.session.post(url, headers=headers, json=body, timeout=30)
        except Exception as e:  # noqa: BLE001
            raise SubmitError(f"提交回复网络异常: {type(e).__name__}: {e}") from e
        status = resp.status_code
        if status == 429:
            raise RateLimitError("提交回复被限流 HTTP 429")
        if status in (403, 503):
            snippet = (resp.text or "")[:200].replace("\n", " ")
            raise BlockedError(f"提交回复被拦截 HTTP {status}: {snippet}", status=status, url=url)
        if status == 401:
            raise AuthError("提交回复返回 401：登录态失效")
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            snippet = (resp.text or "")[:300].replace("\n", " ")
            if status >= 400:
                raise SubmitError(f"提交回复失败 HTTP {status}: {snippet}", status=status)
            raise SubmitError(f"提交回复返回非 JSON（可能被风控）: {snippet}", status=status)
        if not isinstance(data, dict):
            raise SubmitError("提交回复返回格式异常", response={"raw": data}, status=status)
        if not data.get("success"):
            message = str(data.get("message") or data.get("msg") or "unknown error")
            low = message.lower()
            if any(k in low for k in ("登录", "login", "未登录")) or "401" in str(status):
                raise AuthError(f"提交失败：{message}")
            if any(k in message for k in ("频繁", "太快", "稍后", "limit")):
                raise RateLimitError(f"提交失败：{message}")
            raise SubmitError(f"提交失败：{message}", response=data, status=status)
        logger.info("submit_comment ok post_id={} redirect={}", post_id, data.get("redirect"))
        return data

    def verify_reply_visible(self, post_id: int, content_text: str, comment_id: int | None = None) -> tuple[bool, int | None]:
        """回查新回复是否出现在帖子末页；返回 (是否可见, 楼层号)。"""
        first = self.fetch_post(post_id, 1)
        page = max(1, first.page_count)
        detail = first if page == 1 else self.fetch_post(post_id, page)
        target = (content_text or "").strip()
        for c in sorted(detail.comments, key=lambda x: x.floor_index, reverse=True):
            if comment_id and c.comment_id == comment_id:
                return True, c.floor_index
            if target and (c.text or "").strip() == target:
                return True, c.floor_index
        # 再看前一页（防止期间又翻页）
        if page > 1:
            prev = self.fetch_post(post_id, page - 1)
            for c in sorted(prev.comments, key=lambda x: x.floor_index, reverse=True):
                if comment_id and c.comment_id == comment_id:
                    return True, c.floor_index
                if target and (c.text or "").strip() == target:
                    return True, c.floor_index
        return False, None
