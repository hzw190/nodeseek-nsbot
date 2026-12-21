"""Use an ephemeral loopback server so Chromium handles redirects and cookies itself."""
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from nsbot.server.app import create_app
from .conftest import TEST_PASSWORD


@pytest.fixture
def console_url(cfg, db):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(cfg, db[1]), log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def test_remembered_browser_and_logout(console_url, tmp_path):
    with sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("未安装 Playwright Chromium")
        profile = tmp_path / "profile"
        ctx = p.chromium.launch_persistent_context(profile, locale="zh-CN")
        page = ctx.pages[0]
        page.goto(console_url + "/#settings/keywords")
        expect(page.locator("#password")).to_be_visible()
        expect(page.locator("#remember")).to_be_checked()
        page.locator("#password").fill("wrong")
        page.locator(".submit").click()
        expect(page.locator("#error")).to_contain_text("口令不正确")
        page.locator("#password").fill(TEST_PASSWORD)
        page.locator("#password").press("Enter")
        expect(page.locator("#settings-keywords")).to_be_visible()
        assert ctx.cookies()[0]["httpOnly"] and ctx.cookies()[0]["expires"] > time.time()
        assert not page.evaluate("document.cookie")
        ctx.close()

        ctx = p.chromium.launch_persistent_context(profile, locale="zh-CN")
        page = ctx.pages[0]
        page.goto(console_url)
        expect(page.locator("#tabs")).to_be_visible()
        page.locator("#account-menu summary").click()
        page.locator("#btn-logout").click()
        expect(page.locator("#password")).to_be_visible()
        assert not ctx.cookies()
        page.locator("#remember").uncheck()
        page.locator("#password").fill(TEST_PASSWORD)
        page.locator(".submit").click()
        expect(page.locator("#tabs")).to_be_visible()
        assert ctx.cookies()[0]["expires"] == -1
        page.wait_for_load_state("networkidle")
        ctx.clear_cookies()
        page.locator("#btn-refresh").click()
        expect(page.locator("#password")).to_be_visible()
        ctx.close()
