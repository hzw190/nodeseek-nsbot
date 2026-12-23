from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from nsbot.server.app import create_app
from nsbot.store.db import session_scope
from nsbot.store.models import ConsoleSession
from nsbot.timeutil import utcnow_naive
from .conftest import TEST_PASSWORD, login_console


def test_protected_routes_and_login_page(db, cfg):
    client = TestClient(create_app(cfg, db[1]), follow_redirects=False)
    for path in ["/", "/static/index.html"]:
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "访问口令" in client.get("/login").text
    for path in ["/static/login.js", "/static/login.css", "/static/logo.svg"]:
        assert client.get(path).status_code == 200
    for path in ["/static/console.js", "/api/queue", "/api/stats", "/api/settings",
                 "/api/published", "/api/feedback"]:
        assert client.get(path).status_code == 401
    for path in ["/api/pause", "/api/reset-circuit", "/api/drafts/1/approve", "/api/settings/env",
                 "/api/settings/llm/models"]:
        assert client.post(path, json={}).status_code == 401
    assert not cfg.stop_file.exists()
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert not client.cookies
    login_console(client)
    assert client.get("/login").headers["location"] == "/"
    assert client.get("/").status_code == 200
    settings = client.get("/api/settings")
    assert TEST_PASSWORD not in settings.text and settings.headers["cache-control"] == "no-store"
    assert client.post("/api/pause", json={"paused": True}, headers={"origin": "https://other.test"}).status_code == 403
    assert not cfg.stop_file.exists()


def test_remember_restart_logout_and_rotation(db, cfg, monkeypatch):
    def fresh():
        return TestClient(create_app(cfg, db[1]), base_url="https://console.test")

    client = fresh()
    r = client.post("/api/login", json={"password": TEST_PASSWORD, "remember": True})
    cookie = r.headers["set-cookie"].lower()
    assert all(attr in cookie for attr in ["httponly", "secure", "samesite=lax", "max-age=2592000"])
    session = client.cookies["__Host-nsbot"]
    with session_scope(db[1]) as s:
        row = s.scalar(select(ConsoleSession))
        assert session not in row.digest and row.expires_at > utcnow_naive() + timedelta(days=29)
    again = fresh()
    again.cookies.update(client.cookies)
    assert again.get("/api/stats").status_code == 200
    assert again.post("/api/logout").status_code == 200
    assert "__Host-nsbot" not in again.cookies
    assert client.get("/api/stats").status_code == 401
    login_console(client)
    monkeypatch.setenv("NSBOT_UI_PASSWORD", "replacement-password")
    rotated = fresh()
    rotated.cookies.update(client.cookies)
    assert rotated.get("/api/queue").status_code == 401
    assert rotated.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 401


def test_temporary_session_and_expiration(db, cfg):
    client = TestClient(create_app(cfg, db[1]))
    r = client.post("/api/login", json={"password": TEST_PASSWORD, "remember": False})
    assert "max-age" not in r.headers["set-cookie"].lower()
    with session_scope(db[1]) as s:
        row = s.scalar(select(ConsoleSession))
        assert row.expires_at <= utcnow_naive() + timedelta(hours=12)
        row.expires_at = utcnow_naive() - timedelta(seconds=1)
    assert client.get("/api/stats").status_code == 401


def test_first_start_and_throttle(db, cfg, monkeypatch):
    monkeypatch.delenv("NSBOT_UI_PASSWORD")
    app = create_app(cfg, db[1])
    password = (cfg.data_dir / "console-password.txt").read_text().strip()
    assert len(password) >= 24
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/api/login", json={"password": "no"}).status_code == 401
    limited = c.post("/api/login", json={"password": "no"})
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    c = TestClient(create_app(cfg, db[1]))
    assert c.post("/api/login", json={"password": password}).status_code == 200
    assert password not in c.get("/api/settings").text


def test_custom_password_and_invalid_config(db, cfg, monkeypatch):
    path = cfg.data_dir / "console-password.txt"
    monkeypatch.setenv("NSBOT_UI_PASSWORD", "abc12")
    with pytest.raises(ValueError, match="NSBOT_UI_PASSWORD"):
        create_app(cfg, db[1])
    assert not path.exists()
    monkeypatch.setenv("NSBOT_UI_PASSWORD", "六个字符12")
    client = TestClient(create_app(cfg, db[1]))
    assert client.post("/api/login", json={"password": "六个字符12"}).is_success
    assert not path.exists()


def test_logout_only_revokes_current_browser(db, cfg):
    app = create_app(cfg, db[1])
    desktop = login_console(TestClient(app))
    mobile = login_console(TestClient(app))
    assert desktop.post("/api/logout").is_success
    assert desktop.get("/api/queue").status_code == 401
    assert mobile.get("/api/queue").is_success


def test_external_base_path(db, cfg, monkeypatch):
    monkeypatch.setenv("NSBOT_UI_BASE_PATH", "/nodeseek/")
    client = TestClient(create_app(cfg, db[1]), base_url="https://console.test", follow_redirects=False)
    assert client.get("/").headers["location"] == "/nodeseek/login"
    r = client.post("/api/login", json={"password": TEST_PASSWORD, "remember": True})
    assert "Path=/nodeseek/" in r.headers["set-cookie"]
    assert "__Secure-nsbot" in client.cookies
    cookie = {"cookie": "__Secure-nsbot=" + client.cookies["__Secure-nsbot"]}
    assert client.get("/login", headers=cookie).headers["location"] == "/nodeseek/"
    assert "Path=/nodeseek/" in client.post("/api/logout", headers=cookie).headers["set-cookie"]
    assert client.get("/api/queue", headers=cookie).status_code == 401
