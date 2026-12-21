from __future__ import annotations

import pytest

from nsbot.llm import LLMClient, LLMError, extract_json
from nsbot.config import load_app_config


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": [1, 2]}\n```') == {"a": [1, 2]}
    assert extract_json('好的，结果是：{"text": "里面有 } 和 ] 字符", "x": {"y": 2}} 谢谢') == {
        "text": "里面有 } 和 ] 字符",
        "x": {"y": 2},
    }
    assert extract_json('[{"a": 1}]') == [{"a": 1}]
    with pytest.raises(Exception):
        extract_json("完全不是 JSON")
    with pytest.raises(Exception):
        extract_json("")


def test_active_providers_resolution(monkeypatch):
    cfg = load_app_config()
    monkeypatch.setenv("API_AUTH_TOKEN", "key-ds")
    monkeypatch.setenv("API_BEARER_TOKEN", "key-gpt")
    with LLMClient(cfg) as llm:
        provs = llm.active_providers()
    names = [p.name for p, *_ in provs]
    assert names == ["deepseek-flash", "deepseek-pro", "gpt-fallback"]
    assert provs[0][1] == "https://api.999555999.com/v1" and provs[0][2] == "key-ds" and provs[0][3] == "deepseek-v4.1-flash"
    assert provs[1][2] == "key-ds" and provs[1][3] == "deepseek-v4-pro"
    assert provs[2][1] == "https://api.999555999.com/v1" and provs[2][2] == "key-gpt" and provs[2][3] == "gpt-5.6-sol"
    # 没有任何 Magpie/本地中转 provider 残留
    assert all("magpie" not in n.lower() and "opencode" not in n.lower() for n in names)


def test_env_based_provider_requires_env(monkeypatch):
    cfg = load_app_config()
    from nsbot.config import LLMProviderCfg

    monkeypatch.delenv("CUSTOM_BASE_URL", raising=False)
    cfg.llm.providers.append(LLMProviderCfg(name="custom", base_url_env="CUSTOM_BASE_URL", api_key_env="API_AUTH_TOKEN", model="x"))
    with LLMClient(cfg) as llm:
        assert "custom" not in [p.name for p, *_ in llm.active_providers()]
    monkeypatch.setenv("CUSTOM_BASE_URL", "https://api.example.com/v1")
    with LLMClient(cfg) as llm:
        assert "custom" in [p.name for p, *_ in llm.active_providers()]


def test_llm_error_when_no_providers(monkeypatch):
    cfg = load_app_config()
    for p in cfg.llm.providers:
        p.enabled = False
    with LLMClient(cfg) as llm:
        with pytest.raises(LLMError):
            llm.chat([{"role": "user", "content": "hi"}])
