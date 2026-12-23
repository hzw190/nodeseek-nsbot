from __future__ import annotations

import os
import shutil

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from nsbot.server.app import create_app
from nsbot.store.db import create_db_engine, init_db, make_session_factory
from .conftest import login_console


@pytest.fixture
def iso(tmp_path, monkeypatch):
    import nsbot.config as config_mod
    import nsbot.pipeline.quick_replies as qr
    import nsbot.server.settings_store as ss

    real_root = config_mod.ROOT
    shutil.copytree(real_root / "config", tmp_path / "config")
    (tmp_path / ".env").write_text("API_AUTH_TOKEN=\nAPI_BEARER_TOKEN=\n", encoding="utf-8")
    monkeypatch.setattr(config_mod, "ROOT", tmp_path)
    monkeypatch.setattr(ss, "ROOT", tmp_path)
    monkeypatch.setattr(qr, "QUICK_CONFIG_PATH", tmp_path / "config" / "quick_replies.yaml")
    cfg = config_mod.load_app_config()
    cfg.paths.db_path = str(tmp_path / "test.db")
    engine = create_db_engine(cfg.db_path)
    init_db(engine)
    factory = make_session_factory(engine)
    yield cfg, factory, tmp_path
    engine.dispose()


def test_settings_get_and_update_config(iso):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    r = client.get("/api/settings")
    assert r.status_code == 200
    s = r.json()
    assert s["config"]["limits"]["daily_publish_limit"] == 20
    assert s["config"]["monitor"]["feed_tabs"] == ["replyTime"]
    assert s["options"]["boards"] and s["options"]["groups"]
    assert "API_AUTH_TOKEN" in s["env"] and "API_BEARER_TOKEN" in s["env"]
    # 敏感值绝不出现在响应里
    assert "sk-" not in r.text

    r = client.post(
        "/api/settings/config",
        json={"limits": {"daily_publish_limit": 15}, "monitor": {"feed_pages": 3}, "generation": {"max_length_chars": 30}},
    )
    assert r.status_code == 200, r.text
    assert cfg.limits.daily_publish_limit == 15
    assert cfg.monitor.feed_pages == 3
    assert cfg.generation.max_length_chars == 30
    assert "daily_publish_limit: 15" in (tmp / "config" / "default.yaml").read_text(encoding="utf-8")
    stats = client.get("/api/stats").json()
    assert stats["config"]["daily_publish_limit"] == 15
    assert stats["config"]["feed_pages"] == 3

    # 非法值被拒绝，且不影响原配置
    r = client.post("/api/settings/config", json={"limits": {"daily_publish_limit": 0}})
    assert r.status_code == 400
    assert cfg.limits.daily_publish_limit == 15


def test_settings_checkin_config(iso):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    r = client.post(
        "/api/settings/config",
        json={
            "checkin": {
                "enabled": True,
                "random": False,
                "time_mode": "random",
                "random_window": ["09:00", "11:00"],
                "retry_minutes": 15,
            }
        },
    )
    assert r.status_code == 200, r.text
    assert cfg.checkin.enabled is True
    assert cfg.checkin.random is False
    assert cfg.checkin.time_mode == "random"
    assert cfg.checkin.random_window == ["09:00", "11:00"]
    assert cfg.checkin.retry_minutes == 15
    yaml_text = (tmp / "config" / "default.yaml").read_text(encoding="utf-8")
    assert "time_mode: random" in yaml_text
    assert "09:00" in yaml_text and "11:00" in yaml_text

    r = client.post("/api/settings/config", json={"checkin": {"random_window": ["11:00", "09:00"]}})
    assert r.status_code == 400
    assert cfg.checkin.random_window == ["09:00", "11:00"]
    r = client.post("/api/settings/config", json={"checkin": {"time": "8:30"}})
    assert r.status_code == 400
    assert cfg.checkin.time == "08:30"


def test_settings_llm_providers_are_direct_api_not_magpie(iso):
    cfg, factory, _tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    names = [p.name for p in cfg.llm.providers]
    assert names == ["deepseek-flash", "deepseek-pro", "gpt-fallback"]
    assert all("magpie" not in (p.base_url or "").lower() for p in cfg.llm.providers)
    assert [p.model for p in cfg.llm.providers] == ["deepseek-v4.1-flash", "deepseek-v4-pro", "gpt-5.6-sol"]
    assert [p.api_key_env for p in cfg.llm.providers] == ["API_AUTH_TOKEN", "API_AUTH_TOKEN", "API_BEARER_TOKEN"]

    providers = [p.model_dump() for p in cfg.llm.providers]
    providers[2]["model"] = "gpt-6-sol"
    r = client.post("/api/settings/config", json={"llm": {"providers": providers, "timeout_seconds": 45}})
    assert r.status_code == 200, r.text
    assert cfg.llm.providers[2].model == "gpt-6-sol"
    assert cfg.llm.timeout_seconds == 45


def test_settings_interests_persona_quick_replies(iso):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))

    r = client.post(
        "/api/settings/interests",
        json={
            "boards": {"include": ["日常"], "exclude": ["交易", "拼车"]},
            "keywords": {"include": ["阿里云"], "exclude": ["抽奖"]},
            "sensitive_keywords": ["测试敏感词"],
            "risky_topics": ["纠纷", "跑路"],
        },
    )
    assert r.status_code == 200, r.text
    it = r.json()["settings"]["interests"]
    assert it["boards"]["exclude"] == ["交易", "拼车"]
    assert it["keywords"]["include"] == ["阿里云"]
    assert "测试敏感词" in it["sensitive_keywords"]
    assert "交易" in (tmp / "config" / "interests.yaml").read_text(encoding="utf-8")

    r = client.post(
        "/api/settings/persona",
        json={
            "identity": "测试身份",
            "tone": ["随意", "简短"],
            "length_preference": {"short": 0.9, "ultra_short": 0.1},
            "kaomoji": {"enabled": False, "style": "ascii"},
        },
    )
    assert r.status_code == 200, r.text
    p = r.json()["settings"]["persona"]
    assert p["identity"] == "测试身份" and p["tone"] == ["随意", "简短"]
    assert p["length_preference"]["short"] == 0.9
    assert p["kaomoji"]["enabled"] is False and p["kaomoji"]["style"] == "ascii"
    assert "favorite_words" in p  # 未在页面编辑的字段保留

    r = client.post(
        "/api/settings/quick_replies",
        json={
            "enabled": True,
            "sticker_probability": 0.3,
            "groups": {
                "confused": {
                    "stickers": [":ac1007:", ":xhj024:"],
                    "phrases": ["何意味", "新短语一"],
                    "fallback_phrases": ["何意味", "不在短语里"],
                }
            },
        },
    )
    assert r.status_code == 200, r.text
    q = r.json()["settings"]["quick_replies"]
    assert q["sticker_probability"] == 0.3
    assert q["groups"]["confused"]["phrases"] == ["何意味", "新短语一"]
    assert q["groups"]["confused"]["fallback_phrases"] == ["何意味"]  # 不在短语内的自动过滤
    assert q["groups"]["confused"]["stickers"] == [":ac1007:", ":xhj024:"]
    assert "classifier" in q and "speechless" in q["groups"]  # 未编辑部分保留
    assert "新短语一" in (tmp / "config" / "quick_replies.yaml").read_text(encoding="utf-8")

    # 含标点的短语、非法表情码会被拒绝
    assert client.post(
        "/api/settings/quick_replies",
        json={"groups": {"confused": {"phrases": ["你好，世界"]}}},
    ).status_code == 400
    assert client.post(
        "/api/settings/quick_replies",
        json={"groups": {"confused": {"stickers": ["not-a-code"]}}},
    ).status_code == 400
    assert client.post("/api/settings/quick_replies", json={"sticker_probability": 2}).status_code == 400


def test_settings_env_update_masked_and_catalog(iso, monkeypatch):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    old = os.environ.get("API_AUTH_TOKEN")
    try:
        r = client.post("/api/settings/env", json={"API_AUTH_TOKEN": "sk-test-secret-987654"})
        assert r.status_code == 200, r.text
        assert "sk-test-secret-987654" not in r.text
        env = r.json()["settings"]["env"]["API_AUTH_TOKEN"]
        assert env["configured"] is True and env["hint"] == "…7654"
        assert "API_AUTH_TOKEN=sk-test-secret-987654" in (tmp / ".env").read_text(encoding="utf-8")
        assert os.environ.get("API_AUTH_TOKEN") == "sk-test-secret-987654"
    finally:
        if old is None:
            os.environ.pop("API_AUTH_TOKEN", None)
        else:
            os.environ["API_AUTH_TOKEN"] = old

    import nsbot.server.settings_store as ss

    old_b = os.environ.get("API_BEARER_TOKEN")
    os.environ["API_AUTH_TOKEN"] = "key-one"
    os.environ["API_BEARER_TOKEN"] = "key-two"
    try:
        def fake_get(url, headers=None, timeout=None):
            class R:
                status_code = 200
                def __init__(self, ids): self._ids = ids
                def json(self): return {"data": [{"id": i} for i in self._ids]}

            return R(["deepseek-v4.1-flash", "deepseek-v4-pro"] if headers["Authorization"].endswith("key-one") else ["gpt-5.6-sol"])

        monkeypatch.setattr(ss.httpx, "get", fake_get)
        res = ss.fetch_model_catalog(cfg)
        groups = {g["env"]: g for g in res["groups"]}
        assert groups["API_AUTH_TOKEN"]["ok"] and groups["API_AUTH_TOKEN"]["models"] == ["deepseek-v4.1-flash", "deepseek-v4-pro"]
        assert groups["API_BEARER_TOKEN"]["ok"] and groups["API_BEARER_TOKEN"]["models"] == ["gpt-5.6-sol"]
        assert "key-one" not in str(res) and "key-two" not in str(res)
    finally:
        if old_b is None:
            os.environ.pop("API_BEARER_TOKEN", None)
        else:
            os.environ["API_BEARER_TOKEN"] = old_b
        if old is None:
            os.environ.pop("API_AUTH_TOKEN", None)
        else:
            os.environ["API_AUTH_TOKEN"] = old


def test_settings_page_ui_renders_and_saves(iso):
    cfg, factory, tmp = iso
    with sync_playwright() as playwright, TestClient(create_app(cfg, factory)) as client:
        login_console(client)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        from urllib.parse import urlsplit

        def route_console(route):
            req = route.request
            url = urlsplit(req.url)
            if url.hostname != "console.test":
                route.abort()
                return
            res = client.request(
                req.method, url.path + "?" + url.query, content=req.post_data_buffer,
                headers={"content-type": req.headers.get("content-type", "")},
            )
            route.fulfill(status=res.status_code, content_type=res.headers["content-type"], body=res.content)

        page.route("**/*", route_console)
        page.goto("http://console.test/")
        page.locator('[data-tab="settings"]').click()
        expect(page.locator("#tab-settings")).to_contain_text("API 与模型")
        expect(page.locator("#tab-settings")).to_contain_text("短评词库")
        expect(page.locator("#tab-settings")).to_contain_text("每天回复目标")
        limit = page.locator('input[data-s="config"][data-p="limits.daily_publish_limit"]')
        expect(limit).to_have_value("20")
        limit.fill("17")
        page.locator("#btn-settings-save").click()
        expect(page.locator("#toast")).to_contain_text("设置已保存")
        assert cfg.limits.daily_publish_limit == 17
        assert "daily_publish_limit: 17" in (tmp / "config" / "default.yaml").read_text(encoding="utf-8")
        assert client.get("/api/stats").json()["config"]["daily_publish_limit"] == 17
        page.locator('[data-page="monitor"]').click()
        page.locator('input[value="postTime"]').check()
        page.locator('input[value="replyTime"]').uncheck()
        page.locator('[data-page="checkin"]').click()
        expect(page.locator("#settings-checkin")).to_contain_text("随机时间")
        page.locator('[data-p="checkin.time_mode"][value="random"]').check()
        expect(page.locator('[data-p="checkin.time"]')).to_be_hidden()
        window = page.locator('[data-p="checkin.random_window"]')
        expect(window.nth(0)).to_be_visible()
        window.nth(0).fill("09:00")
        window.nth(1).fill("11:00")
        page.locator('[data-p="checkin.random"]').uncheck()
        page.locator('[data-page="boards"]').click()
        page.locator('[data-p="boards.include"][value="技术"]').check()
        page.locator('[data-p="boards.exclude"][value="拼车"]').uncheck()
        page.locator('[data-page="keywords"]').click()
        box = page.locator('[data-p="keywords.include"]')
        box.locator("input").fill("宽带，路由器，宽带")
        box.locator("input").press("Enter")
        expect(box.locator(".token")).to_have_count(2)
        box.locator("[data-remove]").first.click()
        expect(box.locator(".token")).to_have_text("路由器")
        box.locator("[data-bulk]").click()
        page.locator("#bulk-text").fill("路由器\n云服务器，路由器")
        page.locator("#bulk-apply").click()
        page.locator('[data-page="generation"]').click()
        page.locator('[data-p="generation.llm_judge_enabled"]').check()
        page.locator('[data-p="generation.kaomoji_probability"]').fill("35")
        page.locator("#btn-settings-save").click()
        expect(page.locator("#save-state")).to_have_text("")
        state = client.get("/api/settings").json()
        assert state["interests"]["keywords"]["include"] == ["路由器", "云服务器"]
        assert state["interests"]["boards"]["include"] == ["技术"]
        assert "拼车" not in state["interests"]["boards"]["exclude"]
        assert cfg.monitor.feed_tabs == ["postTime"]
        assert cfg.generation.llm_judge_enabled and cfg.generation.kaomoji_probability == 0.35
        assert cfg.checkin.time_mode == "random"
        assert cfg.checkin.random_window == ["09:00", "11:00"]
        assert cfg.checkin.random is False
        page.locator("#btn-settings-reload").click()
        expect(page.locator("#toast")).to_contain_text("已重新载入")
        page.locator('[data-page="keywords"]').click()
        expect(box.locator(".token")).to_have_count(2)
        assert not errors, errors[:3]
        browser.close()
