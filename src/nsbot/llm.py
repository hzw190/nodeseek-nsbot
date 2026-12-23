"""LLM 客户端：OpenAI 兼容协议（/v1/chat/completions）+ 候选模型失败自动降级。

候选模型按 config/default.yaml 中 llm.candidates 的顺序依次尝试；
每个候选模型通过 llm.endpoints 引用一个 Base URL 与 API Key（密钥在 .env）。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from loguru import logger

from .config import AppConfig, LLMProviderCfg, provider_label


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    latency_ms: int
    raw: dict[str, Any] = field(default_factory=dict)


def extract_json(text: str) -> Any:
    """从模型输出中提取第一个合法 JSON 对象/数组（容忍代码块和前后废话）。"""
    if text is None:
        raise ValueError("empty text")
    s = text.strip()
    # 去代码围栏
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", s, re.S | re.I)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    # 找第一个 { 或 [
    start_candidates = [i for i in (s.find("{"), s.find("[")) if i >= 0]
    if not start_candidates:
        raise ValueError("no json start found")
    start = min(start_candidates)
    opener = s[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                chunk = s[start : i + 1]
                return json.loads(chunk)
    raise ValueError("unbalanced json in model output")


class LLMClient:
    def __init__(self, cfg: AppConfig, provider_names: list[str] | None = None):
        self.cfg = cfg
        self.provider_names = provider_names
        self._client = httpx.Client(timeout=cfg.llm.timeout_seconds, follow_redirects=True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def active_providers(self) -> list[tuple[LLMProviderCfg, str, str, str]]:
        """按候选模型列表顺序返回可用 provider（连接 + 模型 + 密钥）。"""
        endpoints = {e.id: e for e in self.cfg.llm.endpoints}
        out: list[tuple[LLMProviderCfg, str, str, str]] = []
        for c in self.cfg.llm.candidates:
            if not c.enabled:
                continue
            endpoint = endpoints.get(c.endpoint_id)
            if endpoint is None:
                continue
            base = (endpoint.base_url or "").strip().rstrip("/")
            model = (c.model or "").strip()
            if not base or not model:
                continue
            name = f"{provider_label(base)}:{model}"
            if self.provider_names and name not in self.provider_names:
                continue
            provider = LLMProviderCfg(
                name=name,
                base_url=base,
                api_key_env=endpoint.api_key_env,
                model=model,
                enabled=True,
                extra_body=dict(c.extra_body or {}),
                timeout_seconds=c.timeout_seconds,
            )
            out.append((provider, base, endpoint.resolved_key(), model))
        return out

    def _headers(self, key: str) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if key and key != "not-needed":
            h["Authorization"] = f"Bearer {key}"
        return h

    def _chat_once(
        self,
        provider: LLMProviderCfg,
        base: str,
        key: str,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        extra: dict[str, Any] | None,
    ) -> LLMResult:
        url = f"{base}/chat/completions"
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if extra:
            body.update(extra)
        if provider.extra_body:
            body.update(provider.extra_body)
        t0 = time.time()
        resp = self._client.post(
            url,
            headers=self._headers(key),
            json=body,
            timeout=(provider.timeout_seconds or self.cfg.llm.timeout_seconds),
        )
        latency_ms = int((time.time() - t0) * 1000)
        if resp.status_code >= 400:
            snippet = resp.text[:300].replace("\n", " ")
            raise LLMError(f"HTTP {resp.status_code} from {provider.name}: {snippet}")
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"{provider.name} returned no choices: {str(data)[:200]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):  # 某些兼容实现返回分段 content
            content = "".join(str(x.get("text", "")) for x in content if isinstance(x, dict))
        content = (content or "").strip()
        finish = choices[0].get("finish_reason")
        if not content:
            raise LLMError(f"{provider.name} returned empty content (finish={finish})")
        return LLMResult(
            text=content,
            provider=provider.name,
            model=model,
            latency_ms=latency_ms,
            raw={"finish_reason": finish, "usage": data.get("usage")},
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int = 1200,
        json_mode: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        """依次尝试 provider；全部失败抛 LLMError。"""
        providers = self.active_providers()
        if not providers:
            raise LLMError("没有可用的 LLM provider（检查配置与 .env）")
        temp = self.cfg.generation.temperature if temperature is None else temperature
        errors: list[str] = []
        for provider, base, key, model in providers:
            for attempt in range(max(1, self.cfg.llm.max_retries_per_provider + 1)):
                try:
                    res = self._chat_once(
                        provider, base, key, model, messages, temp, max_tokens, json_mode, extra
                    )
                    logger.info(
                        "llm ok provider={} model={} latency_ms={} chars={}",
                        provider.name,
                        model,
                        res.latency_ms,
                        len(res.text),
                    )
                    return res
                except Exception as e:  # noqa: BLE001 - 需要降级到下一个 provider
                    err = f"{provider.name}[{attempt}]: {type(e).__name__}: {e}"
                    errors.append(err)
                    logger.warning("llm failed {}", err[:300])
                    # 4xx 中的 401/403/404 或 400(response_format 不支持) 不重试同 provider
                    msg = str(e)
                    if "HTTP 400" in msg and "response_format" in msg and json_mode:
                        try:
                            res = self._chat_once(
                                provider, base, key, model, messages, temp, max_tokens, False, extra
                            )
                            logger.info("llm ok(no response_format) provider={} model={}", provider.name, model)
                            return res
                        except Exception as e2:  # noqa: BLE001
                            errors.append(f"{provider.name}[retry-no-format]: {e2}")
                    if "HTTP 401" in msg or "HTTP 403" in msg or "HTTP 404" in msg:
                        break
                    if attempt < self.cfg.llm.max_retries_per_provider:
                        time.sleep(0.8 + attempt)
        raise LLMError("所有 LLM provider 均失败: " + " | ".join(errors[-4:]))

    def chat_json(
        self,
        system: str,
        user: str,
        temperature: float | None = None,
        max_tokens: int = 1600,
    ) -> tuple[Any, LLMResult]:
        """要求模型返回 JSON；解析失败时追加一次修复请求。"""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        res = self.chat(messages, temperature=temperature, max_tokens=max_tokens, json_mode=True)
        try:
            return extract_json(res.text), res
        except Exception as e:  # noqa: BLE001
            logger.warning("llm json parse failed: {} | head={}", e, res.text[:120].replace("\n", " "))
            repair_messages = messages + [
                {"role": "assistant", "content": res.text[:1500]},
                {
                    "role": "user",
                    "content": "上面的输出不是合法 JSON。不要解释，只输出符合要求的合法 JSON。",
                },
            ]
            res2 = self.chat(repair_messages, temperature=0.2, max_tokens=max_tokens, json_mode=True)
            return extract_json(res2.text), res2

    def health(self) -> list[dict[str, Any]]:
        """逐个 provider 检查 /models 是否可达、模型是否存在。"""
        out: list[dict[str, Any]] = []
        for provider, base, key, model in self.active_providers():
            item: dict[str, Any] = {"name": provider.name, "base_url": base, "model": model}
            try:
                r = self._client.get(f"{base}/models", headers=self._headers(key), timeout=8)
                item["status"] = r.status_code
                item["ok"] = r.status_code == 200
                if r.status_code == 200:
                    try:
                        data = r.json()
                        ids = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)]
                        item["model_listed"] = model in ids if ids else None
                    except Exception:  # noqa: BLE001
                        item["model_listed"] = None
            except Exception as e:  # noqa: BLE001
                item["ok"] = False
                item["error"] = f"{type(e).__name__}: {str(e)[:160]}"
            out.append(item)
        return out
