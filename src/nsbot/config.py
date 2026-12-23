"""配置加载：default.yaml + .env + persona/interests/feedback_rules。"""

from __future__ import annotations

import os
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[2]


class SiteCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    base_url: str = "https://www.nodeseek.com"
    new_posts_url: str = "https://www.nodeseek.com/?sortBy=postTime"
    comments_per_page: int = 10
    timezone: str = "Asia/Shanghai"


class MonitorCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    poll_interval_seconds: list[int] = Field(default_factory=lambda: [60, 180])
    # 只监测“新评论”(replyTime) 列表：目标帖子已有 ≥10 条评论，不需要再扫“新帖子”
    feed_tabs: list[str] = Field(default_factory=lambda: ["replyTime"])
    feed_pages: int = 2
    trigger_min_comments: int = 11
    trigger_min_pages: int = 2
    trigger_jitter_seconds: list[int] = Field(default_factory=lambda: [30, 180])
    stale_after_minutes: int = 120
    watch_interval_seconds: list[int] = Field(default_factory=lambda: [45, 120])
    max_watch_posts: int = 300


_HHMM_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


class CheckinCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    # True = 随机鸡腿（试试手气，random=true）；False = 固定 5 鸡腿
    random: bool = True
    # 固定时间 fixed：每天在 time 签到；随机时间 random：每天在 random_window 内随机选一个时刻
    time_mode: Literal["fixed", "random"] = "fixed"
    time: str = "08:30"
    random_window: list[str] = Field(default_factory=lambda: ["08:00", "10:00"])
    retry_minutes: int = Field(default=30, ge=1, le=1440)
    max_attempts: int = Field(default=6, ge=1, le=50)

    @field_validator("time")
    @classmethod
    def _valid_time(cls, value: str) -> str:
        text = str(value).strip()
        if not _HHMM_RE.fullmatch(text):
            raise ValueError("签到时间需为 HH:MM（00:00–23:59）")
        return text

    @field_validator("random_window")
    @classmethod
    def _valid_random_window(cls, value: list[str]) -> list[str]:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError("随机时间范围需要两个 HH:MM 时间")
        out: list[str] = []
        minutes: list[int] = []
        for item in value:
            text = str(item).strip()
            if not _HHMM_RE.fullmatch(text):
                raise ValueError("随机时间范围需为 HH:MM（00:00–23:59）")
            h, m = text.split(":")
            out.append(text)
            minutes.append(int(h) * 60 + int(m))
        if minutes[0] >= minutes[1]:
            raise ValueError("随机时间范围需满足开始时间早于结束时间")
        return out


class ScreeningCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    min_interest_score: float = 0.6
    author_cooldown_hours: float = 24
    max_context_comments: int = 25


class RampStep(BaseModel):
    model_config = ConfigDict(extra="ignore")

    from_day: int = 1
    limit: int = 3


class RampCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    steps: list[RampStep] = Field(
        default_factory=lambda: [
            RampStep(from_day=1, limit=3),
            RampStep(from_day=4, limit=5),
            RampStep(from_day=8, limit=10),
            RampStep(from_day=15, limit=20),
            RampStep(from_day=30, limit=50),
        ]
    )


class LimitsCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    daily_draft_limit: int = 100
    daily_publish_limit: int = 20
    hourly_publish_limit: int = 20
    # 发送队列限流：任意连续 burst_window_minutes 分钟内最多发 burst_limit 条
    burst_window_minutes: int = 10
    burst_limit: int = 5
    # 连续两条之间的随机间隔：review 模式用秒级（确认后无感入队，后台按间隔发）；auto 模式用分钟级
    review_min_interval_seconds: list[int] = Field(default_factory=lambda: [15, 45])
    min_publish_interval_minutes: list[int] = Field(default_factory=lambda: [6, 25])
    ramp: RampCfg = Field(default_factory=RampCfg)


class GenerationCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    candidates: int = 6
    temperature: float = 0.95
    max_length_chars: int = 25
    short_reply_max_chars: int = 20
    kaomoji_probability: float = 0.30
    kaomoji_max_per_reply: int = 1
    ai_taste_threshold: float = 0.55
    ai_taste_soft_threshold: float = 0.35
    dedupe_recent_count: int = 200
    dedupe_jaccard_threshold: float = 0.50
    dedupe_edit_ratio_threshold: float = 0.80
    llm_judge_enabled: bool = False


class LLMProviderCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    type: str = "openai"
    base_url: str | None = None
    base_url_env: str | None = None
    api_key_env: str | None = None
    model: str | None = None
    model_env: str | None = None
    enabled: bool = True
    extra_body: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float | None = None

    def resolved(self) -> tuple[str | None, str | None, str | None]:
        base = self.base_url or (os.getenv(self.base_url_env) if self.base_url_env else None)
        key = (os.getenv(self.api_key_env) if self.api_key_env else None) or "not-needed"
        model = self.model or (os.getenv(self.model_env) if self.model_env else None)
        return (base or None, key, model or None)


_PUBLIC_SUFFIXES = {
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "co.uk", "org.uk", "ac.uk", "co.jp", "ne.jp",
    "com.au", "com.hk", "com.tw", "com.sg",
}
_HOST_PREFIXES = {"www", "api", "v1", "chat", "openai", "llm", "ai", "gateway", "proxy"}


def provider_label(base_url: str) -> str:
    """从 Base URL 的域名中提取简短提供商标识（www.baidu.com → baidu）。"""
    try:
        host = (urlsplit(str(base_url or "").strip()).hostname or "").lower().strip(".")
    except Exception:  # noqa: BLE001
        host = ""
    if not host:
        return "新服务"
    if re.fullmatch(r"[\d.]+", host) or ":" in host:
        return host
    parts = [p for p in host.split(".") if p]
    if not parts:
        return host
    if len(parts) >= 2:
        suffix = ".".join(parts[-2:])
        rest = parts[:-2] if suffix in _PUBLIC_SUFFIXES else parts[:-1]
    else:
        rest = parts
    while len(rest) > 1 and rest[0] in _HOST_PREFIXES:
        rest = rest[1:]
    return (rest[-1] if rest else parts[0]) or host


class LLMEndpointCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    base_url: str
    api_key_env: str = ""

    def resolved_key(self) -> str:
        return (os.getenv(self.api_key_env) if self.api_key_env else "") or ""


class LLMCandidateCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    endpoint_id: str
    model: str
    enabled: bool = True
    extra_body: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float | None = None


class LLMCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    timeout_seconds: float = 60
    max_retries_per_provider: int = 1
    endpoints: list[LLMEndpointCfg] = Field(default_factory=list)
    candidates: list[LLMCandidateCfg] = Field(default_factory=list)
    # 兼容旧版配置：加载时迁移为 endpoints + candidates，不参与序列化
    model_catalog_url: str | None = Field(default=None, exclude=True)
    providers: list[LLMProviderCfg] = Field(default_factory=list, exclude=True)


def migrate_legacy_llm(llm: LLMCfg) -> None:
    """把旧版 llm.providers（每个模型一条）迁移为端点 + 有序候选模型列表。"""
    if llm.endpoints or llm.candidates or not llm.providers:
        return
    endpoints: list[LLMEndpointCfg] = []
    candidates: list[LLMCandidateCfg] = []
    by_key: dict[tuple[str, str], str] = {}
    used_ids: set[str] = set()
    used_envs: set[str] = set()
    for p in llm.providers:
        base = (p.base_url or (os.getenv(p.base_url_env) if p.base_url_env else None) or "").strip().rstrip("/")
        model = (p.model or (os.getenv(p.model_env) if p.model_env else None) or "").strip()
        if not base or not model:
            continue
        env = (p.api_key_env or "").strip()
        if not env:
            n = len(used_envs) + 1
            while f"NSBOT_LLM_KEY_{n}" in used_envs:
                n += 1
            env = f"NSBOT_LLM_KEY_{n}"
        used_envs.add(env)
        ident = (base, env)
        if ident not in by_key:
            n = len(endpoints) + 1
            eid = f"ep{n}"
            while eid in used_ids:
                n += 1
                eid = f"ep{n}"
            used_ids.add(eid)
            endpoints.append(LLMEndpointCfg(id=eid, base_url=base, api_key_env=env))
            by_key[ident] = eid
        candidates.append(
            LLMCandidateCfg(
                endpoint_id=by_key[ident],
                model=model,
                enabled=p.enabled,
                extra_body=dict(p.extra_body or {}),
                timeout_seconds=p.timeout_seconds,
            )
        )
    llm.endpoints = endpoints
    llm.candidates = candidates
    llm.providers = []


class UICfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8765
    auto_refresh_seconds: int = 5


class PathsCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data_dir: str = "data"
    db_path: str = "data/nsbot.db"
    browser_profile_dir: str = "data/browser_profile_chrome"
    storage_state_path: str = "data/storage_state.json"
    log_dir: str = "data/logs"
    stop_file: str = "data/STOP"


class BrowserCfg(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # HTTP 提交被拦截时用于浏览器内同源提交回退；默认使用本机真实 Chrome，
    # 设为 null 则退回 Playwright Chromium。Edge 用户可改为 "msedge"。
    channel: str | None = "chrome"
    user_agent: str | None = None


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["review", "auto"] = "review"
    site: SiteCfg = Field(default_factory=SiteCfg)
    browser: BrowserCfg = Field(default_factory=BrowserCfg)
    checkin: CheckinCfg = Field(default_factory=CheckinCfg)
    monitor: MonitorCfg = Field(default_factory=MonitorCfg)
    screening: ScreeningCfg = Field(default_factory=ScreeningCfg)
    limits: LimitsCfg = Field(default_factory=LimitsCfg)
    generation: GenerationCfg = Field(default_factory=GenerationCfg)
    llm: LLMCfg = Field(default_factory=LLMCfg)
    ui: UICfg = Field(default_factory=UICfg)
    paths: PathsCfg = Field(default_factory=PathsCfg)

    root: Path = Field(default=ROOT, exclude=True)

    @model_validator(mode="after")
    def _migrate_llm(self) -> "AppConfig":
        migrate_legacy_llm(self.llm)
        return self

    def abs_path(self, p: str | Path) -> Path:
        p = Path(p)
        return p if p.is_absolute() else (self.root / p)

    @property
    def db_path(self) -> Path:
        return self.abs_path(self.paths.db_path)

    @property
    def data_dir(self) -> Path:
        return self.abs_path(self.paths.data_dir)

    def forum_proxy(self) -> dict[str, str] | None:
        """独立的论坛代理。凭证不进入可序列化的设置模型。"""
        path = self.data_dir / "forum-proxy.txt"
        if not path.is_file():
            return None
        try:
            url = urlsplit(path.read_text(encoding="utf-8-sig").strip())
            if (url.scheme not in {"http", "https", "socks5"} or not url.hostname or not url.port
                    or url.path not in {"", "/"} or url.query or url.fragment):
                raise ValueError
        except ValueError:
            raise ValueError("请检查 data/forum-proxy.txt 中的代理协议、主机和端口") from None
        proxy = {"server": f"{url.scheme}://{url.netloc.rsplit('@', 1)[-1]}"}
        if url.username:
            proxy.update(username=unquote(url.username), password=unquote(url.password or ""))
        return proxy

    @property
    def browser_profile_dir(self) -> Path:
        return self.abs_path(self.paths.browser_profile_dir)

    @property
    def storage_state_path(self) -> Path:
        return self.abs_path(self.paths.storage_state_path)

    @property
    def log_dir(self) -> Path:
        return self.abs_path(self.paths.log_dir)

    @property
    def stop_file(self) -> Path:
        return self.abs_path(self.paths.stop_file)

    def ensure_dirs(self) -> None:
        for d in [self.data_dir, self.log_dir, self.db_path.parent, self.browser_profile_dir.parent]:
            d.mkdir(parents=True, exist_ok=True)


def config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.getenv("NSBOT_CONFIG")
    if env:
        return Path(env)
    return ROOT / "config" / "default.yaml"


def load_app_config(explicit: str | os.PathLike[str] | None = None) -> AppConfig:
    """加载 .env 与 YAML 配置。相对路径以项目根目录为基准。"""
    load_dotenv(ROOT / ".env", override=False)
    path = config_path(explicit)
    if not path.is_absolute():
        path = ROOT / path
    cfg = AppConfig.model_validate(read_yaml(path))
    cfg.root = ROOT
    return cfg


@lru_cache(maxsize=16)
def _parse_yaml(content: bytes) -> dict[str, Any]:
    data = yaml.safe_load(content)
    return data if isinstance(data, dict) else {}


def read_yaml(path: Path) -> dict[str, Any]:
    """按文件内容复用解析结果。返回独立副本，避免未保存的编辑污染运行配置。"""
    try:
        return deepcopy(_parse_yaml(path.read_bytes()))
    except FileNotFoundError:
        return {}


def load_persona() -> dict[str, Any]:
    return read_yaml(ROOT / "config" / "persona.yaml")


def load_interests() -> dict[str, Any]:
    return read_yaml(ROOT / "config" / "interests.yaml")


def load_feedback_rules() -> dict[str, Any]:
    return read_yaml(ROOT / "config" / "feedback_rules.yaml")


def save_yaml_config(name: str, data: dict[str, Any]) -> Path:
    """仅供 `feedback digest` 等命令写回 config/ 下的文件。"""
    path = ROOT / "config" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return path
