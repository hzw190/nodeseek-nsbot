from __future__ import annotations

import os
import shutil

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from nsbot.server.app import create_app
from nsbot.db import create_db_engine, init_db, make_session_factory
from .conftest import login_console


@pytest.fixture
def iso(tmp_path, monkeypatch):
    import nsbot.config as config_mod
    import nsbot.pipeline.replies as qr
    import nsbot.server.settings as ss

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


def test_settings_retention_config(iso):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    settings = client.get("/api/settings").json()
    assert settings["config"]["retention"] == {"enabled": True, "days": 30, "interval_hours": 6}
    r = client.post(
        "/api/settings/config",
        json={"retention": {"enabled": False, "days": 15, "interval_hours": 12}},
    )
    assert r.status_code == 200, r.text
    assert cfg.retention.enabled is False
    assert cfg.retention.days == 15 and cfg.retention.interval_hours == 12
    yaml_text = (tmp / "config" / "default.yaml").read_text(encoding="utf-8")
    assert "days: 15" in yaml_text and "interval_hours: 12" in yaml_text
    assert client.post("/api/settings/config", json={"retention": {"days": 0}}).status_code == 400
    assert client.post("/api/settings/config", json={"retention": {"interval_hours": 999}}).status_code == 400
    assert cfg.retention.days == 15 and cfg.retention.interval_hours == 12


def test_settings_llm_endpoints_and_candidates(iso, monkeypatch):
    cfg, factory, tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    settings = client.get("/api/settings").json()
    llm = settings["config"]["llm"]
    assert [e["base_url"] for e in llm["endpoints"]] == [
        "https://api.999555999.com/v1",
        "https://api.999555999.com/v1",
    ]
    assert [c["model"] for c in llm["candidates"]] == [
        "deepseek-v4.1-flash",
        "deepseek-v4-pro",
        "gpt-5.6-sol",
    ]
    assert "providers" not in llm and "model_catalog_url" not in llm

    endpoints = [
        {"id": "ep1", "base_url": "https://api.example.com/v1/", "api_key_env": "NSBOT_LLM_KEY_1"},
        {"id": "ep2", "base_url": "https://api.other.com/v1", "api_key_env": "NSBOT_LLM_KEY_2"},
    ]
    candidates = [
        {"endpoint_id": "ep2", "model": "model-b"},
        {"endpoint_id": "ep1", "model": "model-a"},
    ]
    r = client.post(
        "/api/settings/config",
        json={"llm": {"endpoints": endpoints, "candidates": candidates, "timeout_seconds": 45}},
    )
    assert r.status_code == 200, r.text
    assert cfg.llm.timeout_seconds == 45
    assert [e.base_url for e in cfg.llm.endpoints] == ["https://api.example.com/v1", "https://api.other.com/v1"]
    assert [(c.endpoint_id, c.model) for c in cfg.llm.candidates] == [
        ("ep2", "model-b"),
        ("ep1", "model-a"),
    ]
    text = (tmp / "config" / "default.yaml").read_text(encoding="utf-8")
    assert "NSBOT_LLM_KEY_1" in text and "model-b" in text
    assert "model_catalog_url" not in text and "providers:" not in text

    # 非法配置被拒绝，原配置保持不变
    assert client.post(
        "/api/settings/config",
        json={"llm": {"candidates": [{"endpoint_id": "missing", "model": "x"}]}},
    ).status_code == 400
    assert client.post("/api/settings/config", json={"llm": {"candidates": []}}).status_code == 400
    assert client.post(
        "/api/settings/config",
        json={"llm": {"candidates": [
            {"endpoint_id": "ep1", "model": "model-a"},
            {"endpoint_id": "ep1", "model": "model-a"},
        ]}},
    ).status_code == 400
    assert client.post(
        "/api/settings/config",
        json={"llm": {"endpoints": [{"id": "ep1", "base_url": "not-a-url", "api_key_env": "NSBOT_LLM_KEY_1"}]}},
    ).status_code == 400
    assert [(c.endpoint_id, c.model) for c in cfg.llm.candidates] == [
        ("ep2", "model-b"),
        ("ep1", "model-a"),
    ]

    # 新服务的 API Key 写入 .env，并返回掩码状态
    try:
        r = client.post("/api/settings/env", json={"NSBOT_LLM_KEY_1": "sk-llm-test-12345678"})
        assert r.status_code == 200, r.text
        assert "sk-llm-test-12345678" not in r.text
        env = r.json()["settings"]["env"]["NSBOT_LLM_KEY_1"]
        assert env["configured"] is True and env["hint"] == "…5678"
        assert "NSBOT_LLM_KEY_1=sk-llm-test-12345678" in (tmp / ".env").read_text(encoding="utf-8")
        assert os.environ.get("NSBOT_LLM_KEY_1") == "sk-llm-test-12345678"
    finally:
        os.environ.pop("NSBOT_LLM_KEY_1", None)


def test_fetch_llm_models_endpoint(iso, monkeypatch):
    cfg, factory, _tmp = iso
    client = login_console(TestClient(create_app(cfg, factory)))
    calls = []

    class Resp:
        def __init__(self, status, data):
            self.status_code = status
            self._data = data
            self.text = ""

        def json(self):
            return self._data

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers.get("Authorization", "")))
        if url == "https://api.example.com/models":
            return Resp(404, {})
        if url == "https://www.baidu.com/v1/models" and headers.get("Authorization") == "Bearer key-new":
            return Resp(200, {"data": [{"id": "deepseek-v4.1-flash"}, {"id": "deepseek-v4-pro"}]})
        if url == "https://api.example.com/v1/models" and headers.get("Authorization") == "Bearer key-saved":
            return Resp(200, {"models": [{"id": "m-saved"}]})
        return Resp(401, {"error": "bad key"})

    monkeypatch.setattr("nsbot.server.settings.httpx.get", fake_get)
    r = client.post(
        "/api/settings/llm/models",
        json={"base_url": "https://www.baidu.com/v1", "api_key": "key-new"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True and data["label"] == "baidu"
    assert data["models"] == ["deepseek-v4.1-flash", "deepseek-v4-pro"]
    assert "key-new" not in r.text

    monkeypatch.setenv("API_AUTH_TOKEN", "key-saved")
    r = client.post(
        "/api/settings/llm/models",
        json={"base_url": "https://api.example.com", "api_key_env": "API_AUTH_TOKEN"},
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["models"] == ["m-saved"]
    assert calls[1][0] == "https://api.example.com/models" and calls[2][0] == "https://api.example.com/v1/models"

    r = client.post(
        "/api/settings/llm/models",
        json={"base_url": "https://www.baidu.com/v1", "api_key": "wrong-key"},
    )
    assert r.status_code == 200
    assert r.json()["ok"] is False and "认证失败" in r.json()["error"]

    r = client.post("/api/settings/llm/models", json={"base_url": "not-a-url"})
    assert r.status_code == 200 and r.json()["ok"] is False and "格式" in r.json()["error"]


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


def test_settings_env_update_masked(iso):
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
        page.locator('[data-page="retention"]').click()
        expect(page.locator("#settings-retention")).to_contain_text("定时清理过期数据")
        page.locator('[data-p="retention.days"]').fill("45")
        page.locator('[data-p="retention.enabled"]').uncheck()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#btn-cleanup-now").click()
        expect(page.locator("#toast")).to_contain_text("已清理")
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
        assert cfg.retention.enabled is False and cfg.retention.days == 45
        page.locator("#btn-settings-reload").click()
        expect(page.locator("#toast")).to_contain_text("已重新载入")
        page.locator('[data-page="keywords"]').click()
        expect(box.locator(".token")).to_have_count(2)
        assert not errors, errors[:3]
        browser.close()


def test_settings_models_page_ui(iso, monkeypatch):
    cfg, factory, tmp = iso

    class Resp:
        def __init__(self, status, data):
            self.status_code = status
            self._data = data
            self.text = ""

        def json(self):
            return self._data

    def fake_get(url, headers=None, timeout=None):
        auth = (headers or {}).get("Authorization", "")
        if url == "https://api.999555999.com/v1/models" and auth == "Bearer sk-ui-key":
            return Resp(200, {"data": [{"id": m} for m in [
                "deepseek-v4.1-flash", "deepseek-v4-pro", "gpt-5.6-sol", "deepseek-v4.2",
            ]]})
        if url == "https://www.baidu.com/v1/models" and auth == "Bearer key-baidu":
            return Resp(200, {"data": [{"id": "ernie-4.5"}]})
        return Resp(401, {"error": "bad key"})

    monkeypatch.setattr("nsbot.server.settings.httpx.get", fake_get)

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
        page.locator('[data-page="models"]').click()
        panel = page.locator("#settings-models")
        expect(panel).to_contain_text("模型服务")
        expect(panel).to_contain_text("候选模型")
        expect(panel.locator("[data-llm-endpoint]")).to_have_count(2)
        expect(panel.locator(".llm-candidate")).to_have_count(3)
        expect(panel.locator(".llm-candidate .llm-badge").first).to_have_text("999555999")

        first = panel.locator("[data-llm-endpoint]").first
        first.locator("[data-llm-key]").fill("sk-ui-key")
        first.locator("[data-llm-test]").click()
        expect(first.locator(".llm-test-status.ok")).to_contain_text("连接成功")
        expect(first.locator(".llm-model-option")).to_have_count(4)

        first.locator('.llm-model-option input[value="deepseek-v4.2"]').check()
        expect(panel.locator(".llm-candidate")).to_have_count(4)
        expect(panel.locator(".llm-candidate").last).to_contain_text("deepseek-v4.2")

        # 上移新模型，再移除最后一个（gpt-5.6-sol）
        panel.locator('[data-llm-up="3"]').click()
        expect(panel.locator(".llm-candidate").nth(2)).to_contain_text("deepseek-v4.2")
        expect(panel.locator(".llm-candidate").nth(3)).to_contain_text("gpt-5.6-sol")
        panel.locator('[data-llm-remove-candidate="3"]').click()
        expect(panel.locator(".llm-candidate")).to_have_count(3)

        # 添加第二个服务商并选择其模型
        panel.locator("[data-llm-add-endpoint]").click()
        expect(panel.locator("[data-llm-endpoint]")).to_have_count(3)
        third = panel.locator("[data-llm-endpoint]").nth(2)
        third.locator("[data-llm-base]").fill("https://www.baidu.com/v1")
        third.locator("[data-llm-key]").fill("key-baidu")
        third.locator("[data-llm-test]").click()
        expect(third.locator(".llm-test-status.ok")).to_contain_text("连接成功")
        expect(third.locator(".llm-badge").first).to_have_text("baidu")
        third.locator('.llm-model-option input[value="ernie-4.5"]').check()
        expect(panel.locator(".llm-candidate")).to_have_count(4)
        expect(panel.locator(".llm-candidate").last).to_contain_text("baidu")
        expect(panel.locator(".llm-candidate").last).to_contain_text("ernie-4.5")

        page.locator("#btn-settings-save").click()
        expect(page.locator("#toast")).to_contain_text("设置已保存")
        expect(page.locator("#save-state")).to_have_text("")

        state = client.get("/api/settings").json()
        llm = state["config"]["llm"]
        assert [e["base_url"] for e in llm["endpoints"]] == [
            "https://api.999555999.com/v1",
            "https://api.999555999.com/v1",
            "https://www.baidu.com/v1",
        ]
        assert llm["endpoints"][2]["api_key_env"] == "NSBOT_LLM_KEY_1"
        assert [c["model"] for c in llm["candidates"]] == [
            "deepseek-v4.1-flash", "deepseek-v4-pro", "deepseek-v4.2", "ernie-4.5",
        ]
        env_text = (tmp / ".env").read_text(encoding="utf-8")
        assert "API_AUTH_TOKEN=sk-ui-key" in env_text
        assert "NSBOT_LLM_KEY_1=key-baidu" in env_text
        assert state["env"]["NSBOT_LLM_KEY_1"]["configured"] is True
        assert "sk-ui-key" not in str(state)
        assert not errors, errors[:3]
        browser.close()
