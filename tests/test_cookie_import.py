from __future__ import annotations

import json

import pytest

from nsbot.site.cookie_import import import_cookie_text, parse_cookie_text


def test_parse_raw_cookie_string():
    cookies, ua = parse_cookie_text("session=abc123; cf_clearance=xyz; foo=bar==")
    assert [(c["name"], c["value"]) for c in cookies] == [
        ("session", "abc123"),
        ("cf_clearance", "xyz"),
        ("foo", "bar=="),
    ]
    assert ua is None
    assert cookies[0]["domain"] == ".nodeseek.com"


def test_parse_header_line_with_ua():
    text = "user-agent: Mozilla/5.0 Test\ncookie: a=1; b=2; session=secret\naccept: */*"
    cookies, ua = parse_cookie_text(text)
    assert [(c["name"], c["value"]) for c in cookies] == [("a", "1"), ("b", "2"), ("session", "secret")]
    assert ua == "Mozilla/5.0 Test"


def test_parse_curl_bash():
    curl = """curl 'https://www.nodeseek.com/' \\
  -H 'accept: text/html' \\
  -H 'cookie: cf_clearance=abc; session=def' \\
  -H 'user-agent: Mozilla/5.0 (Windows NT 10.0) Chrome/159' \\
  --compressed"""
    cookies, ua = parse_cookie_text(curl)
    names = {c["name"]: c["value"] for c in cookies}
    assert names == {"cf_clearance": "abc", "session": "def"}
    assert ua.startswith("Mozilla/5.0")


def test_import_writes_storage_and_ua(cfg, tmp_path):
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    info = import_cookie_text(cfg, "cookie: session=abc; cf_clearance=xyz\nuser-agent: TestUA/1.0")
    assert info["count"] == 2 and info["has_cf_clearance"] and info["ua_from_text"]
    state = json.loads(cfg.storage_state_path.read_text(encoding="utf-8"))
    assert len(state["cookies"]) == 2
    assert (cfg.data_dir / "browser_ua.txt").read_text(encoding="utf-8") == "TestUA/1.0"


def test_parse_single_cookie_string():
    cookies, ua = parse_cookie_text("session=onlyone")
    assert [(c["name"], c["value"]) for c in cookies] == [("session", "onlyone")]
    assert ua is None


def test_parse_cookie_editor_json():
    import json as _json

    arr = [
        {"name": "session", "value": "abc", "domain": ".nodeseek.com", "path": "/", "httpOnly": True, "secure": True},
        {"name": "pjwt", "value": "jwt", "domain": "www.nodeseek.com", "path": "/"},
        {"name": "other", "value": "x", "domain": ".example.com", "path": "/"},
    ]
    cookies, ua = parse_cookie_text(_json.dumps(arr))
    assert [(c["name"], c["value"]) for c in cookies] == [("session", "abc"), ("pjwt", "jwt")]
    assert ua is None


def test_import_invalid():
    with pytest.raises(ValueError):
        parse_cookie_text("")
    with pytest.raises(ValueError):
        parse_cookie_text("hello world")
