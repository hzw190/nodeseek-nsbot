"""设置页后端：读取/保存配置、人设、兴趣筛选、短评词库、环境变量与模型目录。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import httpx

from ..config import (
    ROOT,
    AppConfig,
    load_interests,
    load_persona,
    save_yaml_config,
)
from ..pipeline.quick_replies import load_quick_config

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

    if not new_cfg.llm.providers:
        raise ValueError("至少需要一个 LLM provider")
    if not (1 <= new_cfg.llm.timeout_seconds <= 600):
        raise ValueError("LLM 超时需在 1–600 秒之间")
    for p in new_cfg.llm.providers:
        if not p.name.strip():
            raise ValueError("provider 名称不能为空")
        base, _key, model = p.resolved()
        if not base:
            raise ValueError(f"provider {p.name} 缺少 base_url")
        if not model:
            raise ValueError(f"provider {p.name} 缺少 model")


def apply_config_inplace(target: AppConfig, source: AppConfig) -> None:
    # 保持同一个 cfg 对象：控制台与 Runner 共享它，保存后立即生效
    for field in ("mode", "site", "checkin", "monitor", "screening", "limits", "generation", "llm", "ui"):
        setattr(target, field, getattr(source, field))


def update_config_section(target_cfg: AppConfig, patch: dict[str, Any]) -> AppConfig:
    allowed = {"mode", "site", "checkin", "monitor", "screening", "limits", "generation", "llm", "ui"}
    patch = {k: v for k, v in (patch or {}).items() if k in allowed}
    raw = target_cfg.model_dump(exclude={"root"})
    _deep_merge(raw, patch)
    try:
        new_cfg = AppConfig.model_validate(raw)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"配置校验失败: {e}") from e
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


def env_status() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ENV_TOKEN_KEYS:
        val = os.getenv(key) or ""
        out[key] = {
            "configured": bool(val),
            "hint": ("…" + val[-4:]) if len(val) >= 8 else "",
        }
    return out


def update_env_section(cfg: AppConfig, patch: dict[str, Any]) -> dict[str, Any]:
    """更新 .env 中的 API Key（留空表示保持不变）；不会打印或返回明文。"""
    updates: dict[str, str] = {}
    for key in ENV_TOKEN_KEYS:
        val = (patch or {}).get(key)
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
    return env_status()


def fetch_model_catalog(cfg: AppConfig) -> dict[str, Any]:
    url = cfg.llm.model_catalog_url or "https://api.999555999.com/v1/models"
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for p in cfg.llm.providers:
        if not p.enabled:
            continue
        _base, key, _model = p.resolved()
        env_name = p.api_key_env or p.name
        ident = (env_name, url)
        if ident in seen:
            continue
        seen.add(ident)
        entry: dict[str, Any] = {"env": env_name, "ok": False, "models": [], "error": ""}
        if not key or key == "not-needed":
            entry["error"] = "未配置 API Key"
            out.append(entry)
            continue
        try:
            r = httpx.get(
                url,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                timeout=12,
            )
            if r.status_code != 200:
                entry["error"] = f"HTTP {r.status_code}"
            else:
                data = r.json()
                items = data.get("data") or data.get("models") or []
                entry["models"] = [str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")]
                entry["ok"] = True
        except Exception as e:  # noqa: BLE001
            entry["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        out.append(entry)
    return {"url": url, "groups": out}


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
        "env": env_status(),
        "options": {
            "boards": BOARDS,
            "groups": groups,
            "archetypes": ["agree", "quip", "add_point", "experience", "joke", "ask", "warn"],
            "modes": ["review", "auto"],
            "kaomoji_styles": ["site", "ascii", "mixed"],
        },
    }
