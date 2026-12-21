import pytest

from nsbot.browser.session import _launch_kwargs
from nsbot.server.settings_store import build_settings_payload
from nsbot.site.client import NodeSeekClient


def test_forum_proxy_scope(cfg):
    assert cfg.forum_proxy() is None
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.data_dir / "forum-proxy.txt"
    path.write_text("http://tester:p%40ss-test@127.0.0.1:17892", encoding="utf-8")
    proxy = _launch_kwargs(cfg, headless=True)["proxy"]
    assert proxy["password"] == "p@ss-test"
    session = NodeSeekClient(cfg, use_cookies=False).session
    assert session.proxies["all"] == proxy["server"] == "http://127.0.0.1:17892"
    assert session.proxy_auth == ("tester", "p@ss-test")
    assert "17892" not in str(build_settings_payload(cfg))
    session.close()
    path.write_text("https://example.org/subscription/private-token", encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        cfg.forum_proxy()
    assert "private-token" not in str(failure.value)
