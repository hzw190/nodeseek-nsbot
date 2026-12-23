from __future__ import annotations

import pytest

from nsbot.config import (
    LLMCfg,
    LLMProviderCfg,
    load_app_config,
    migrate_legacy_llm,
    provider_label,
)
from nsbot.llm import LLMClient, LLMError, extract_json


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


def test_provider_label_from_domain():
    assert provider_label("https://www.baidu.com/v1") == "baidu"
    assert provider_label("https://api.999555999.com/v1") == "999555999"
    assert provider_label("https://api.deepseek.com/v1") == "deepseek"
    assert provider_label("https://api.siliconflow.cn/v1") == "siliconflow"
    assert provider_label("http://127.0.0.1:11434/v1") == "127.0.0.1"
    assert provider_label("") == "新服务"


def test_active_providers_resolution(monkeypatch):
    cfg = load_app_config()
    monkeypatch.setenv("API_AUTH_TOKEN", "key-ds")
    monkeypatch.setenv("API_BEARER_TOKEN", "key-gpt")
    with LLMClient(cfg) as llm:
        provs = llm.active_providers()
    names = [p.name for p, *_ in provs]
    assert names == ["999555999:deepseek-v4.1-flash", "999555999:deepseek-v4-pro", "999555999:gpt-5.6-sol"]
    assert provs[0][1] == "https://api.999555999.com/v1" and provs[0][2] == "key-ds" and provs[0][3] == "deepseek-v4.1-flash"
    assert provs[1][2] == "key-ds" and provs[1][3] == "deepseek-v4-pro"
    assert provs[2][1] == "https://api.999555999.com/v1" and provs[2][2] == "key-gpt" and provs[2][3] == "gpt-5.6-sol"
    # 没有任何 Magpie/本地中转 provider 残留
    assert all("magpie" not in n.lower() and "opencode" not in n.lower() for n in names)


def test_active_providers_follow_candidate_order_and_enabled(monkeypatch):
    cfg = load_app_config()
    monkeypatch.setenv("API_AUTH_TOKEN", "key-ds")
    monkeypatch.setenv("API_BEARER_TOKEN", "key-gpt")
    cfg.llm.candidates.reverse()
    cfg.llm.candidates[0].enabled = False
    with LLMClient(cfg) as llm:
        names = [p.name for p, *_ in llm.active_providers()]
    assert names == ["999555999:deepseek-v4-pro", "999555999:deepseek-v4.1-flash"]


def test_legacy_provider_config_migrates():
    llm = LLMCfg(
        providers=[
            LLMProviderCfg(name="a", base_url="https://api.example.com/v1", api_key_env="API_AUTH_TOKEN", model="m1"),
            LLMProviderCfg(name="b", base_url="https://api.example.com/v1", api_key_env="API_AUTH_TOKEN", model="m2"),
            LLMProviderCfg(name="c", base_url="https://api.other.com/v1", api_key_env="KEY_2", model="m2"),
        ]
    )
    migrate_legacy_llm(llm)
    assert [(e.id, e.base_url, e.api_key_env) for e in llm.endpoints] == [
        ("ep1", "https://api.example.com/v1", "API_AUTH_TOKEN"),
        ("ep2", "https://api.other.com/v1", "KEY_2"),
    ]
    assert [(c.endpoint_id, c.model) for c in llm.candidates] == [
        ("ep1", "m1"),
        ("ep1", "m2"),
        ("ep2", "m2"),
    ]
    assert llm.providers == []


def test_llm_error_when_no_providers(monkeypatch):
    cfg = load_app_config()
    cfg.llm.candidates = []
    with LLMClient(cfg) as llm:
        with pytest.raises(LLMError):
            llm.chat([{"role": "user", "content": "hi"}])
