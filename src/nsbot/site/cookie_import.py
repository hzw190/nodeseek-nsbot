"""从 Cookie-Editor 导出的 Cookie 文本导入登录态（仅本地使用，不打印 cookie 值）。

在你自己正常的浏览器里登录 NodeSeek，然后：
1. 在 NodeSeek 标签页打开 Cookie-Editor 扩展；
2. 点击 Export → Header String 或 JSON，内容会复制到剪贴板；
3. 运行 `uv run nsbot import-cookies --browser chrome|edge`（默认从剪贴板读取）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..browser.session import save_browser_ua
from ..config import AppConfig


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).strip("'\"")


def _extract_cookie(text: str) -> str | None:
    # cURL: -H 'cookie: ...' / --header 'cookie: ...' / -b '...'
    for pat in (
        r"(?is)(?:-H|--header)\s+['\"]cookie\s*:\s*([^'\"]+)['\"]",
        r"(?is)(?:-H|--header)\s+\"cookie\s*:\s*([^\"]+)\"",
        r"(?is)(?:^|\s)-b\s+['\"]([^'\"]+)['\"]",
    ):
        m = re.search(pat, text)
        if m:
            return _clean(m.group(1))
    # 请求头文本：单独一行 cookie: ...
    m = re.search(r"(?im)^\s*cookie\s*:\s*(.+?)\s*$", text)
    if m:
        return _clean(m.group(1))
    # 裸 Cookie 字符串（支持单个 cookie，如 "session=abc"）
    s = text.strip()
    if "=" in s and not s.lower().startswith("http"):
        first_token = s.split("=", 1)[0].strip()
        if first_token and " " not in first_token and "\n" not in first_token:
            return _clean(s)
    return None


def detect_browser_ua(browser: str | None) -> str | None:
    """根据本机已安装浏览器的版本构造真实 UA（Windows），用于匹配 cf_clearance。"""
    if not browser:
        return None
    browser = browser.lower().strip()
    paths: list[str] = []
    if browser == "chrome":
        paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    elif browser == "edge":
        paths = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    else:
        return None
    for p in paths:
        if not Path(p).exists():
            continue
        try:
            import subprocess

            r = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", f"(Get-Item '{p}').VersionInfo.ProductVersion"],
                capture_output=True,
                timeout=10,
            )
            ver = (r.stdout or b"").decode("utf-8", errors="ignore").strip()
            major = ver.split(".")[0]
            if not major.isdigit():
                continue
            base = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
            )
            if browser == "edge":
                base += f" Edg/{major}.0.0.0"
            return base
        except Exception:  # noqa: BLE001
            continue
    return None


def _extract_ua(text: str) -> str | None:
    for pat in (
        r"(?im)^\s*user-agent\s*:\s*(.+?)\s*$",
        r"(?is)(?:-H|--header)\s+['\"]user-agent\s*:\s*([^'\"]+)['\"]",
        r"(?is)(?:-A|--user-agent)\s+['\"]([^'\"]+)['\"]",
    ):
        m = re.search(pat, text)
        if m:
            return _clean(m.group(1))
    return None


def _cookies_from_json(text: str) -> list[dict[str, Any]] | None:
    """支持 Cookie-Editor 等扩展导出的 JSON 数组格式。"""
    s = text.strip()
    if not s.startswith("["):
        return None
    try:
        arr = json.loads(s)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(arr, list):
        return None
    cookies: list[dict[str, Any]] = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or "value" not in item:
            continue
        domain = str(item.get("domain") or ".nodeseek.com").strip() or ".nodeseek.com"
        if "nodeseek.com" not in domain:
            continue
        cookies.append(
            {
                "name": name,
                "value": str(item.get("value") or ""),
                "domain": domain,
                "path": str(item.get("path") or "/"),
                "expires": item.get("expirationDate", item.get("expires", -1)),
                "httpOnly": bool(item.get("httpOnly", True)),
                "secure": bool(item.get("secure", True)),
                "sameSite": item.get("sameSite") or "Lax",
            }
        )
    return cookies or None


def parse_cookie_text(text: str) -> tuple[list[dict[str, Any]], str | None]:
    """解析剪贴板/文件内容，返回 (Playwright 格式 cookies, UA 或 None)。

    支持：cURL(bash/cmd)、请求头 `cookie:` 行、裸 Cookie 字符串、Cookie-Editor JSON 数组。
    """
    if not text or not text.strip():
        raise ValueError("输入为空")
    json_cookies = _cookies_from_json(text)
    if json_cookies:
        return json_cookies, _extract_ua(text)
    raw = _extract_cookie(text)
    if not raw:
        raise ValueError("未识别到 Cookie（请用 Cookie-Editor 导出 Header String 或 JSON）")
    cookies: list[dict[str, Any]] = []
    seen: set[str] = set()
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"')
        if not name or name in seen:
            continue
        seen.add(name)
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": ".nodeseek.com",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            }
        )
    if not cookies:
        raise ValueError("解析到 0 个 cookie")
    return cookies, _extract_ua(text)


def import_cookie_text(cfg: AppConfig, text: str, *, ua: str | None = None) -> dict[str, Any]:
    cookies, text_ua = parse_cookie_text(text)
    final_ua = ua or text_ua
    state = {"cookies": cookies, "origins": []}
    cfg.storage_state_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.storage_state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    if final_ua:
        save_browser_ua(cfg, final_ua)
    names = {c["name"] for c in cookies}
    # 参考开源项目 lyhbdw/nodeseek-manager 的校验：登录态至少需要 session/pjwt/smac + cf_clearance
    required = ("session", "pjwt", "smac", "cf_clearance")
    missing = [n for n in required if n not in names]
    return {
        "count": len(cookies),
        "names": [c["name"] for c in cookies],
        "has_cf_clearance": "cf_clearance" in names,
        "missing_required": missing,
        "ua_from_text": bool(final_ua),
        "storage_state_path": str(cfg.storage_state_path),
    }
