"""在隔离的 FastAPI 测试实例上验证审核交互，不连接实际控制台或论坛。"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from nsbot.server.app import create_app
from nsbot.db import session_scope
from nsbot.models import Draft
from nsbot.util import utcnow_naive

from .conftest import add_comments, login_console, make_draft, make_post


@pytest.fixture
def console(cfg, db):
    _, factory = db
    with session_scope(factory) as session:
        for i, title in enumerate(["家里千兆宽带有必要升级吗", "求推荐一台 NAS"], 1):
            make_post(session, post_id=i, title=title, content_md="![测试图片](http://console.test/static/logo.svg)")
            draft = make_draft(
                session, draft_id=f"draft-{i}", post_id=i, status="pending_review",
                text="按需升级 :xhj026:" if i == 1 else "旧电脑也能用", reviewed=False,
            )
            draft.total_score = i / 3
            draft.candidates = [{"text": "备选回复"}]
        add_comments(session, 1, ["没必要", "看预算吧"])

    with sync_playwright() as playwright, TestClient(create_app(cfg, factory)) as client:
        login_console(client)
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("未安装 Playwright Chromium")
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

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
        expect(page.locator(".draft")).to_have_count(2)
        yield page
        browser.close()
        assert not errors


def test_edit_refresh_and_approve(console):
    page = console
    editor = page.locator(".reply-text")
    # 默认按最新优先排序，首屏选中后生成的 draft-2
    expect(editor).to_have_value("旧电脑也能用")
    page.locator('[data-id="draft-1"]').click()
    expect(editor).to_have_value("按需升级 :xhj026:")
    expect(page.locator("#detail")).not_to_contain_text("<span")
    page.locator(".cand").first.click()
    expect(editor).to_have_value("备选回复")
    page.locator("#undo").click()
    expect(editor).to_have_value("按需升级 :xhj026:")

    expect(page.locator(".comments summary")).to_contain_text("已加载 2 / 12")
    page.locator(".comments summary").click()
    editor.fill("看你平时带宽能不能跑满")
    page.locator("#btn-refresh").click()
    expect(page.locator("#toast")).to_have_text("数据已刷新")
    expect(page.locator(".comments ol")).to_be_visible()
    page.locator("#sort").select_option("score")
    expect(page.locator(".draft").first).to_contain_text("NAS")
    page.locator("#search").fill("NAS")
    expect(editor).to_have_value("旧电脑也能用")
    page.locator("#search").clear()
    page.locator('[data-id="draft-1"]').click()
    expect(editor).to_have_value("看你平时带宽能不能跑满")
    page.locator('[data-action="approve"]').click()
    expect(page.locator(".draft")).to_have_count(1)
    page.locator('[data-tab="queued"]').click()
    expect(page.locator(".queued-text")).to_have_text("看你平时带宽能不能跑满")
    expect(page.locator(".post h2")).to_contain_text("千兆")
    expect(page.locator('[data-action="approve"]')).to_have_count(0)


def test_mobile_snooze_and_feedback(console, cfg, db):
    page = console
    page.set_viewport_size({"width": 360, "height": 760})
    expect(page.locator("#detail")).to_be_hidden()
    page.locator(".draft").first.click()
    expect(page.locator("#detail")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#next").click()
    expect(page.locator(".post h2")).to_contain_text("千兆")
    page.locator("#prev").click()
    page.locator(".reply-text").fill("等活动再升")
    page.locator('[data-action="snooze"]').click()
    expect(page.locator(".post h2")).to_contain_text("千兆")
    page.locator("#back").click()
    page.locator("#restore").click()
    page.locator(".draft").first.click()
    expect(page.locator(".reply-text")).to_have_value("等活动再升")
    page.locator('[data-action="reject"]').click()
    page.locator('[data-tag="太水"]').click()
    page.locator('[data-tag="重复"]').click()
    expect(page.locator('#tags [aria-pressed="true"]')).to_have_count(1)
    page.locator(".suggest").fill("建议再短些")
    page.locator("#reject-confirm").click()
    expect(page.locator(".post h2")).to_contain_text("千兆")
    page.once("dialog", lambda d: d.accept())
    page.locator('[data-action="skip"]').click()
    expect(page.locator("#idle")).to_be_visible()
    expect(page.locator('[data-tab="feedback"], #tab-feedback')).to_have_count(0)
    with TestClient(create_app(cfg, db[1])) as client:
        login_console(client)
        feedback = client.get("/api/feedback").json()["items"][0]
        assert feedback["reason_tag"] == "重复" and feedback["suggestion"] == "建议再短些"


@pytest.mark.parametrize("width,height", [(334, 206), (2400, 400), (480, 1680)])
def test_centered_preview(console, width, height):
    page = console
    page.route("**/static/logo.svg", lambda r: r.fulfill(
        content_type="image/svg+xml",
        body=f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"/>',
    ))
    page.locator(".image-btn").first.click()
    expect(page.locator("#img-modal")).to_be_visible()
    expect(page.locator("#img-modal-img")).to_be_visible()
    image = page.locator("#img-modal-img").bounding_box()
    frame = page.locator("#img-modal").bounding_box()
    assert image["width"] / image["height"] == pytest.approx(width / height, rel=0.01)
    for axis, size in (("x", "width"), ("y", "height")):
        assert 0 < frame[size] - image[size] <= 20
        assert abs(2 * image[axis] + image[size] - page.viewport_size[size]) < 2
    page.keyboard.press("Escape")
    expect(page.locator("#img-modal")).to_be_hidden()


def test_navigation_and_pause(console):
    page = console
    expect(page.locator("#tabs button")).to_have_count(4)
    expect(page.locator('#tab-status, [data-tab="status"], #summary')).to_have_count(0)
    expect(page.locator("#tabs #today-sent")).to_have_text("0")
    page.once("dialog", lambda d: d.accept())
    page.locator("#account-menu summary").click()
    expect(page.locator("#btn-pause")).to_have_attribute("title", "暂停监测与生成，已确认的回复继续发布")
    page.locator("#btn-pause").click()
    expect(page.locator("#run-state")).to_have_text("已暂停")
    expect(page.locator("#account-note")).to_contain_text("可发布")
    page.locator("#account-menu summary").click()
    page.locator("#btn-pause").click()
    expect(page.locator("#run-state")).to_have_text("运行中")
    page.locator('[data-tab="queued"]').click()
    expect(page.locator("#idle")).to_contain_text("暂无排队中的回复")
    expect(page.locator("#mode")).to_contain_text("逐条审核")



def test_cleanup_stale_ui(console, cfg, db):
    page = console
    _, factory = db
    with session_scope(factory) as s:
        draft = s.get(Draft, "draft-1")
        draft.created_at = utcnow_naive() - timedelta(minutes=cfg.monitor.stale_after_minutes + 5)
    page.locator("#btn-refresh").click()
    expect(page.locator("#cleanup-stale")).to_be_visible()
    expect(page.locator("#cleanup-stale .cleanup-label")).to_have_text("清理超时")
    expect(page.locator("#cleanup-stale-count")).to_have_text("1")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#cleanup-stale").click()
    expect(page.locator("#toast")).to_contain_text("已清理 1 条超时草稿")
    expect(page.locator(".draft")).to_have_count(1)
    expect(page.locator("#cleanup-stale")).to_be_hidden()
