"""设置页后端：读取/保存配置、人设、兴趣筛选、短评词库、环境变量与模型目录。"""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..config import AppConfig, ROOT, load_interests, load_persona, provider_label, save_yaml_config
from ..pipeline.replies import load_quick_config

BOARDS: list[dict[str, str]] = [
    {"key": "daily", "name": "日常"},
    {"key": "tech", "name": "技术"},
    {"key": "info", "name": "情报"},
    {"key": "review", "name": "测评"},
    {"key": "trade", "name": "交易"},
    {"key": "carpool", "name": "拼车"},
    {"key": "promotion", "name": "推广"},
    {"key": "life", "name": "生活"},
    {"key": "dev", "name": "Dev"},
    {"key": "photo-share", "name": "贴图"},
    {"key": "expose", "name": "曝光"},
    {"key": "meaningless", "name": "无意义"},
    {"key": "sandbox", "name": "沙盒"},
]
ENV_TOKEN_KEYS = ["API_AUTH_TOKEN", "API_BEARER_TOKEN", "ANTHROPIC_AUTH_TOKEN"]
LLM_KEY_ENV_RE = re.compile(r"^NSBOT_LLM_KEY_\d+$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
QUICK_PUNCT_RE = re.compile(r"[，,。.；;！!？?、…~～:：()（）\[\]【】「」『』\"'“”‘’]")
STICKER_CODE_RE = re.compile(r"^:[a-z]{1,8}\d{1,5}:$")


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = re.split(r"[\n\r,，]+", value)
    elif isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        items = [str(value)]
    out: list[str] = []
    for x in items:
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def _pair(value: Any, name: str, *, minimum: float = 0) -> list[int | float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} 需要两个数字 [最小值, 最大值]")
    try:
        a, b = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字") from None
    if a < minimum or b < minimum or a > b:
        raise ValueError(f"{name} 需要满足 {minimum} <= 最小 <= 最大")
    if a.is_integer() and b.is_integer():
        return [int(a), int(b)]
    return [a, b]


def _num(value: Any, name: str, *, lo: float | None = None, hi: float | None = None) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字") from None
    if lo is not None and v < lo:
        raise ValueError(f"{name} 不能小于 {lo}")
    if hi is not None and v > hi:
        raise ValueError(f"{name} 不能大于 {hi}")
    return v


def validate_config(new_cfg: AppConfig) -> None:
    if new_cfg.mode not in ("review", "auto"):
        raise ValueError("mode 只能是 review 或 auto")
    lim = new_cfg.limits
    if not (1 <= lim.daily_publish_limit <= 500):
        raise ValueError("每日发布上限需在 1–500 之间")
    if not (1 <= lim.daily_draft_limit <= 1000):
        raise ValueError("每日草稿上限需在 1–1000 之间")
    if not (1 <= lim.hourly_publish_limit <= 500):
        raise ValueError("每小时发布上限需在 1–500 之间")
    if not (1 <= lim.burst_limit <= 500):
        raise ValueError("短时截流条数需在 1–500 之间")
    if not (1 <= lim.burst_window_minutes <= 1440):
        raise ValueError("短时截流窗口需在 1–1440 分钟之间")
    _pair(lim.review_min_interval_seconds, "审核模式发布间隔")
    _pair(lim.min_publish_interval_minutes, "自动模式发布间隔")
    if lim.ramp.enabled:
        if not lim.ramp.steps:
            raise ValueError("灰度放量开启时至少需要一步")
        for s in lim.ramp.steps:
            if s.from_day < 1 or s.limit < 0:
                raise ValueError("灰度放量的起始天数和限额不能为负")

    mon = new_cfg.monitor
    bad_tabs = [t for t in mon.feed_tabs if t not in ("postTime", "replyTime")]
    if bad_tabs or not mon.feed_tabs:
        raise ValueError("监测列表只能包含 postTime / replyTime，且至少选一个")
    if not (1 <= mon.feed_pages <= 5):
        raise ValueError("每轮抓取页数需在 1–5 之间")
    _pair(mon.poll_interval_seconds, "轮询间隔", minimum=5)
    _pair(mon.watch_interval_seconds, "观察刷新间隔", minimum=5)
    _pair(mon.trigger_jitter_seconds, "触发抖动", minimum=0)
    if not (1 <= mon.trigger_min_comments <= 2000):
        raise ValueError("触发评论数需在 1–2000 之间")
    if not (1 <= mon.trigger_min_pages <= 200):
        raise ValueError("触达页数需在 1–200 之间")
    if mon.stale_after_minutes < 1:
        raise ValueError("草稿超时需大于 0")
    if mon.max_watch_posts < 1:
        raise ValueError("同时观察帖子数需大于 0")

    scr = new_cfg.screening
    _num(scr.min_interest_score, "最低兴趣分", lo=0, hi=2)
    _num(scr.author_cooldown_hours, "作者冷却小时数", lo=0, hi=720)
    if not (1 <= scr.max_context_comments <= 200):
        raise ValueError("上下文回复条数需在 1–200 之间")

    ret = new_cfg.retention
    if not (1 <= ret.days <= 3650):
        raise ValueError("数据保留天数需在 1–3650 之间")
    if not (1 <= ret.interval_hours <= 168):
        raise ValueError("自动清理间隔需在 1–168 小时之间")

    gen = new_cfg.generation
    if not (1 <= gen.candidates <= 20):
        raise ValueError("候选数需在 1–20 之间")
    _num(gen.temperature, "temperature", lo=0, hi=2)
    if not (2 <= gen.max_length_chars <= 200):
        raise ValueError("最大字数需在 2–200 之间")
    if not (1 <= gen.short_reply_max_chars <= gen.max_length_chars):
        raise ValueError("短句字数上限需在 1 与最大字数之间")
    _num(gen.kaomoji_probability, "颜文字概率", lo=0, hi=1)
    _num(gen.ai_taste_threshold, "AI 味阈值", lo=0, hi=1)
    _num(gen.ai_taste_soft_threshold, "AI 味软阈值", lo=0, hi=1)
    _num(gen.dedupe_jaccard_threshold, "去重 Jaccard 阈值", lo=0, hi=1)
    _num(gen.dedupe_edit_ratio_threshold, "去重相似度阈值", lo=0, hi=1)

    llm = new_cfg.llm
    if not (1 <= llm.timeout_seconds <= 600):
        raise ValueError("LLM 超时需在 1–600 秒之间")
    if not (0 <= llm.max_retries_per_provider <= 10):
        raise ValueError("单个模型失败重试次数需在 0–10 之间")
    if not llm.endpoints:
        raise ValueError("至少添加一个模型服务（Base URL）")
    if not llm.candidates:
        raise ValueError("至少选择一个候选模型")
    endpoint_ids: set[str] = set()
    for e in llm.endpoints:
        if not e.id:
            raise ValueError("服务 ID 不能为空")
        if e.id in endpoint_ids:
            raise ValueError(f"服务 ID 重复：{e.id}")
        endpoint_ids.add(e.id)
        try:
            parsed = urlsplit(e.base_url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError
        except Exception:  # noqa: BLE001
            raise ValueError(f"服务 Base URL 格式不正确：{e.base_url or '(空)'}") from None
        if not ENV_NAME_RE.fullmatch(e.api_key_env or ""):
            raise ValueError(f"API Key 环境变量名不合法：{e.api_key_env or '(空)'}")
    seen_models: set[tuple[str, str]] = set()
    for c in llm.candidates:
        if c.endpoint_id not in endpoint_ids:
            raise ValueError("候选模型引用了不存在的服务")
        if not c.model:
            raise ValueError("候选模型名称不能为空")
        if (c.endpoint_id, c.model) in seen_models:
            raise ValueError(f"候选模型重复：{c.model}")
        seen_models.add((c.endpoint_id, c.model))


def _normalize_llm_config(new_cfg: AppConfig) -> None:
    """补齐新服务的 ID / 密钥变量名，并规范 Base URL 与模型名。"""
    llm = new_cfg.llm
    used_ids = {e.id for e in llm.endpoints if e.id}
    used_envs = {e.api_key_env for e in llm.endpoints if e.api_key_env} | set(ENV_TOKEN_KEYS)
    for idx, e in enumerate(llm.endpoints):
        e.id = (e.id or "").strip()
        if not e.id:
            n = idx + 1
            while f"ep{n}" in used_ids:
                n += 1
            e.id = f"ep{n}"
            used_ids.add(e.id)
        e.base_url = (e.base_url or "").strip().rstrip("/")
        e.api_key_env = (e.api_key_env or "").strip()
        if not e.api_key_env:
            n = 1
            while f"NSBOT_LLM_KEY_{n}" in used_envs:
                n += 1
            e.api_key_env = f"NSBOT_LLM_KEY_{n}"
            used_envs.add(e.api_key_env)
    for c in llm.candidates:
        c.endpoint_id = (c.endpoint_id or "").strip()
        c.model = (c.model or "").strip()


def apply_config_inplace(target: AppConfig, source: AppConfig) -> None:
    # 保持同一个 cfg 对象：控制台与 Runner 共享它，保存后立即生效
    for field in ("mode", "site", "checkin", "retention", "monitor", "screening", "limits", "generation", "llm", "ui"):
        setattr(target, field, getattr(source, field))


def update_config_section(target_cfg: AppConfig, patch: dict[str, Any]) -> AppConfig:
    allowed = {"mode", "site", "checkin", "retention", "monitor", "screening", "limits", "generation", "llm", "ui"}
    patch = {k: v for k, v in (patch or {}).items() if k in allowed}
    raw = target_cfg.model_dump(exclude={"root"})
    _deep_merge(raw, patch)
    try:
        new_cfg = AppConfig.model_validate(raw)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"配置校验失败: {e}") from e
    _normalize_llm_config(new_cfg)
    validate_config(new_cfg)
    save_yaml_config("default.yaml", new_cfg.model_dump(exclude={"root"}))
    apply_config_inplace(target_cfg, new_cfg)
    return new_cfg


def update_interests_section(patch: dict[str, Any]) -> dict[str, Any]:
    merged = load_interests()
    patch = patch or {}
    for key in ("boards", "keywords"):
        if key in patch and isinstance(patch[key], dict):
            cur = dict(merged.get(key) or {})
            for sub in ("include", "exclude"):
                if sub in patch[key]:
                    cur[sub] = _str_list(patch[key][sub])
            merged[key] = cur
    for key in ("sensitive_keywords", "risky_topics"):
        if key in patch:
            merged[key] = _str_list(patch[key])
    save_yaml_config("interests.yaml", merged)
    return merged


def update_persona_section(patch: dict[str, Any]) -> dict[str, Any]:
    merged = load_persona()
    patch = patch or {}
    for key in ("identity",):
        if key in patch:
            merged[key] = str(patch[key] or "").strip()
    for key in ("tone", "background", "sentence_endings", "favorite_words", "avoid_words", "avoid_styles"):
        if key in patch:
            merged[key] = _str_list(patch[key])
    if isinstance(patch.get("length_preference"), dict):
        lp = dict(merged.get("length_preference") or {})
        for k in ("short", "ultra_short", "two_clause", "emoji_only"):
            if k in patch["length_preference"]:
                lp[k] = _num(patch["length_preference"][k], f"篇幅比例 {k}", lo=0, hi=1)
        merged["length_preference"] = lp
    if isinstance(patch.get("kaomoji"), dict):
        kk = dict(merged.get("kaomoji") or {})
        if "enabled" in patch["kaomoji"]:
            kk["enabled"] = bool(patch["kaomoji"]["enabled"])
        if "style" in patch["kaomoji"]:
            style = str(patch["kaomoji"]["style"] or "site")
            if style not in ("site", "ascii", "mixed"):
                raise ValueError("颜文字风格只能是 site / ascii / mixed")
            kk["style"] = style
        if "max_per_reply" in patch["kaomoji"]:
            kk["max_per_reply"] = int(_num(patch["kaomoji"]["max_per_reply"], "每帖表情上限", lo=0, hi=3))
        merged["kaomoji"] = kk
    save_yaml_config("persona.yaml", merged)
    return merged


def update_quick_section(patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(load_quick_config())
    patch = patch or {}
    if "enabled" in patch:
        merged["enabled"] = bool(patch["enabled"])
    if "sticker_probability" in patch:
        merged["sticker_probability"] = _num(patch["sticker_probability"], "表情概率", lo=0, hi=1)
    if isinstance(patch.get("groups"), dict):
        groups = dict(merged.get("groups") or {})
        for gid, upd in patch["groups"].items():
            if gid not in groups or not isinstance(upd, dict):
                continue
            g = dict(groups[gid])
            if "stickers" in upd:
                stickers = _str_list(upd["stickers"])
                for s in stickers:
                    if not STICKER_CODE_RE.match(s):
                        raise ValueError(f"表情格式不正确（应类似 :xhj024:）：{s}")
                if not stickers:
                    raise ValueError(f"{g.get('name') or gid} 至少保留一个表情")
                g["stickers"] = stickers
            if "phrases" in upd:
                phrases = _str_list(upd["phrases"])
                for ph in phrases:
                    if QUICK_PUNCT_RE.search(ph):
                        raise ValueError(f"短评短语不能包含标点：{ph}")
                    if len(ph) > 40:
                        raise ValueError(f"短评短语过长（>40字）：{ph}")
                if not phrases:
                    raise ValueError(f"{g.get('name') or gid} 至少保留一个短语")
                g["phrases"] = phrases
            if "fallback_phrases" in upd:
                allowed = set(g.get("phrases") or [])
                g["fallback_phrases"] = [p for p in _str_list(upd["fallback_phrases"]) if p in allowed]
            groups[gid] = g
        merged["groups"] = groups
    save_yaml_config("quick_replies.yaml", merged)
    return merged


def env_status(extra_keys: list[str] | None = None) -> dict[str, Any]:
    keys: list[str] = list(ENV_TOKEN_KEYS)
    for key in extra_keys or []:
        if key and key not in keys:
            keys.append(key)
    out: dict[str, Any] = {}
    for key in keys:
        val = os.getenv(key) or ""
        out[key] = {
            "configured": bool(val),
            "hint": ("…" + val[-4:]) if len(val) >= 8 else "",
        }
    return out


def update_env_section(cfg: AppConfig, patch: dict[str, Any]) -> dict[str, Any]:
    """更新 .env 中的 API Key（留空表示保持不变）；不会打印或返回明文。"""
    allowed = set(ENV_TOKEN_KEYS) | {e.api_key_env for e in cfg.llm.endpoints if e.api_key_env}
    updates: dict[str, str] = {}
    for key, val in (patch or {}).items():
        if not isinstance(key, str):
            continue
        if key not in allowed and not LLM_KEY_ENV_RE.fullmatch(key):
            continue
        if val is not None and str(val).strip():
            if "\n" in str(val).strip() or "\r" in str(val).strip():
                raise ValueError("API Key 不能包含换行")
            updates[key] = str(val).strip()
    if updates:
        path = ROOT / ".env"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        for key, value in updates.items():
            replaced = False
            for i, line in enumerate(lines):
                if line.startswith(key + "="):
                    lines[i] = f"{key}={value}"
                    replaced = True
                    break
            if not replaced:
                lines.append(f"{key}={value}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        for key, value in updates.items():
            os.environ[key] = value
    return env_status([e.api_key_env for e in cfg.llm.endpoints])


def _extract_model_ids(data: Any) -> list[str]:
    items: Any = []
    if isinstance(data, dict):
        items = data.get("data") or data.get("models") or []
    elif isinstance(data, list):
        items = data
    out: list[str] = []
    if not isinstance(items, list):
        return out
    for item in items:
        mid: Any = None
        if isinstance(item, dict):
            mid = item.get("id") or item.get("model") or item.get("name")
        elif isinstance(item, str):
            mid = item
        if mid:
            text = str(mid).strip()
            if text and text not in out:
                out.append(text)
    return out


def fetch_llm_models(base_url: str, api_key: str = "", api_key_env: str = "") -> dict[str, Any]:
    """用 Base URL + API Key 请求 /models，返回可用模型列表（供设置页测试）。"""
    raw = (base_url or "").strip().rstrip("/")
    label = provider_label(raw)
    if not raw:
        return {"ok": False, "base_url": "", "label": label, "url": "", "models": [], "error": "请填写 Base URL"}
    try:
        parsed = urlsplit(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError
    except Exception:  # noqa: BLE001
        return {
            "ok": False, "base_url": raw, "label": label, "url": "", "models": [],
            "error": "Base URL 格式不正确（需以 http:// 或 https:// 开头）",
        }
    key = (api_key or "").strip() or (os.getenv(api_key_env) if api_key_env else "") or ""
    if raw.endswith("/models"):
        urls = [raw]
    else:
        urls = [raw + "/models"]
        if not raw.endswith("/v1"):
            urls.append(raw + "/v1/models")
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last_error = ""
    for idx, url in enumerate(urls):
        try:
            r = httpx.get(url, headers=headers, timeout=15)
        except Exception as e:  # noqa: BLE001
            last_error = f"{type(e).__name__}: {str(e)[:160]}"
            continue
        if r.status_code == 404 and idx < len(urls) - 1:
            last_error = "HTTP 404"
            continue
        if r.status_code != 200:
            if r.status_code in (401, 403):
                last_error = f"认证失败 HTTP {r.status_code}，请检查 API Key"
                break
            if r.status_code == 404:
                last_error = "未找到模型目录接口（HTTP 404）"
            else:
                snippet = (getattr(r, "text", "") or "")[:120].replace("\n", " ")
                last_error = f"HTTP {r.status_code}: {snippet}"
            continue
        try:
            data = r.json()
        except Exception as e:  # noqa: BLE001
            last_error = f"返回非 JSON: {type(e).__name__}"
            continue
        models = _extract_model_ids(data)
        return {
            "ok": True, "base_url": raw, "label": label, "url": url,
            "models": models, "count": len(models),
        }
    return {
        "ok": False, "base_url": raw, "label": label, "url": urls[-1] if urls else "",
        "models": [], "error": last_error or "获取模型列表失败",
    }


def build_settings_payload(cfg: AppConfig) -> dict[str, Any]:
    quick = load_quick_config()
    groups = [
        {"id": gid, "name": (g or {}).get("name", gid)}
        for gid, g in (quick.get("groups") or {}).items()
    ]
    return {
        "config": cfg.model_dump(exclude={"root"}),
        "persona": load_persona(),
        "interests": load_interests(),
        "quick_replies": quick,
        "env": env_status([e.api_key_env for e in cfg.llm.endpoints]),
        "options": {
            "boards": BOARDS,
            "groups": groups,
            "archetypes": ["agree", "quip", "add_point", "experience", "joke", "ask", "warn"],
            "modes": ["review", "auto"],
            "kaomoji_styles": ["site", "ascii", "mixed"],
        },
    }
