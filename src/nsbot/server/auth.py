"""控制台口令与独立的浏览器会话，不使用论坛登录凭证。"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import time
from collections import OrderedDict
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from ..config import AppConfig
from ..store.db import session_scope
from ..store.models import ConsoleSession
from ..timeutil import utcnow_naive

REMEMBER_SECONDS = 30 * 86400
SESSION_SECONDS = 12 * 3600
PUBLIC_ASSETS = {"/static/login.css", "/static/login.js", "/static/logo.svg"}


def _password(data_dir: Path) -> bytes:
    value = os.getenv("NSBOT_UI_PASSWORD")
    if not value:
        path = data_dir / "console-password.txt"
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            value = path.read_text(encoding="utf-8-sig").rstrip("\r\n")
        else:
            value = secrets.token_urlsafe(24)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value + "\n")
            print(f"控制台初始口令已保存至 {path}，请妥善保管。")
    if len(value.strip()) < 6 or len(value) > 1024:
        raise ValueError("控制台口令须为 6 至 1024 个字符，请检查 NSBOT_UI_PASSWORD 或 console-password.txt")
    return value.encode("utf-8")


def install_console_auth(
    app: FastAPI, cfg: AppConfig, factory: sessionmaker[Session], static_dir: Path
) -> None:
    password = _password(cfg.data_dir)
    # 反向代理剥离路径前缀，重定向和 Cookie 仍需使用外部路径。
    prefix = os.getenv("NSBOT_UI_BASE_PATH", "").rstrip("/")
    if not re.fullmatch(r"(/[A-Za-z0-9_-]+)*", prefix):
        raise ValueError("NSBOT_UI_BASE_PATH 格式错误")
    cookie_path = prefix + "/"
    secure_name = "__Secure-nsbot" if prefix else "__Host-nsbot"
    force_secure = os.getenv("NSBOT_UI_SECURE_COOKIE", "").lower() in {"1", "true", "yes"}
    # 单进程控制台按来源限速，失败记录占用的内存有上限。
    failures: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def digest(token: str) -> str:
        # 只在数据库中保存与当前口令绑定的摘要。更换口令并重启后旧 Cookie 不再匹配。
        return hmac.digest(password, token.encode("utf-8"), "sha256").hex()

    def valid(key: str) -> bool:
        with session_scope(factory) as db:
            session = db.get(ConsoleSession, key)
            return session is not None and session.expires_at > utcnow_naive()

    def issue(key: str, old_key: str | None, ttl: int) -> None:
        now = utcnow_naive()
        with session_scope(factory) as db:
            db.execute(delete(ConsoleSession).where(
                (ConsoleSession.expires_at <= now) | (ConsoleSession.digest == old_key)
            ))
            db.add(ConsoleSession(digest=key, expires_at=now + timedelta(seconds=ttl)))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        secure = force_secure or request.url.scheme == "https"
        request.state.cookie = secure_name if secure else "nsbot_session"
        request.state.secure = secure
        token = request.cookies.get(request.state.cookie, "")
        request.state.key = digest(token) if len(token) == 43 else None
        read = request.method in {"GET", "HEAD"}
        origin = request.headers.get("origin")
        cross_site = (
            request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or (origin and origin != f"{request.url.scheme}://{request.url.netloc}")
        )
        if not read and cross_site:
            response = JSONResponse({"detail": "不允许跨站操作"}, status_code=403)
        elif (read and path in PUBLIC_ASSETS) or (request.method == "POST" and path == "/api/login"):
            response = await call_next(request)
        else:
            logged_in = request.state.key and await run_in_threadpool(valid, request.state.key)
            if path == "/login" and read:
                response = RedirectResponse(cookie_path, 303) if logged_in else FileResponse(static_dir / "login.html")
            elif logged_in and read and path == "/static/index.html":
                response = RedirectResponse(cookie_path, 303)
            elif logged_in:
                response = await call_next(request)
            elif read and path in {"/", "/static/index.html"}:
                response = RedirectResponse(prefix + "/login", 303)
            else:
                response = JSONResponse({"detail": "请先登录控制台"}, status_code=401)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https: http:; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'; object-src 'none'"
        )
        return response

    @app.post("/api/login")
    async def login(request: Request):
        ip = request.client.host if request.client else "unknown"
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"detail": "请使用 JSON 提交口令"}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                return JSONResponse({"detail": "输入过长"}, status_code=413)
            body.extend(chunk)
        try:
            payload = json.loads(body)
            candidate = payload.get("password") if isinstance(payload, dict) else None
            if not isinstance(candidate, str):
                raise ValueError
            raw = candidate.encode("utf-8")
        except (ValueError, RecursionError):
            return JSONResponse({"detail": "请输入有效口令"}, status_code=400)

        now = time.monotonic()
        count, until = failures.get(ip, (0, 0.0))
        if now >= until:
            count, until = 0, now + 60
        if count >= 5:
            return JSONResponse({"detail": "尝试次数过多，请稍后重试"}, status_code=429,
                                headers={"Retry-After": str(int(until - now) + 1)})
        if not secrets.compare_digest(password, raw):
            failures[ip] = count + 1, until
            failures.move_to_end(ip)
            if len(failures) > 4096:
                failures.popitem(last=False)
            return JSONResponse({"detail": "口令不正确，请重新输入"}, status_code=401)
        failures.pop(ip, None)
        remember = payload.get("remember") is True
        token = secrets.token_urlsafe(32)
        ttl = REMEMBER_SECONDS if remember else SESSION_SECONDS
        await run_in_threadpool(issue, digest(token), request.state.key, ttl)
        response = JSONResponse({"ok": True})
        response.set_cookie(request.state.cookie, token, max_age=ttl if remember else None,
                            httponly=True, secure=request.state.secure, samesite="lax", path=cookie_path)
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        with session_scope(factory) as db:
            db.execute(delete(ConsoleSession).where(ConsoleSession.digest == request.state.key))
        response = JSONResponse({"ok": True})
        response.delete_cookie(request.state.cookie, path=cookie_path, secure=request.state.secure,
                               httponly=True, samesite="lax")
        return response

