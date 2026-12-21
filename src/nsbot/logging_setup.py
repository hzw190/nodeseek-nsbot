"""日志：控制台 + 滚动文件，并在写入前脱敏 cookie/token/key。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from loguru import logger

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(cookie|set-cookie)\s*[:=]\s*[^,\n]{6,}"), r"\1=<redacted>"),
    (re.compile(r"(?i)(authorization|x-api-key|api[_-]?key|csrf-token)\s*[:=]\s*[^\s,;\"']+"), r"\1=<redacted>"),
    (re.compile(r"(?i)bearer\s+[a-z0-9._\-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{12,}"), "sk-<redacted>"),
]


def redact(text: str) -> str:
    if not text:
        return text
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _patcher(record: dict) -> None:
    record["message"] = redact(str(record["message"]))


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.configure(patcher=_patcher)
    logger.add(
        sys.stderr,
        level=level,
        colorize=True,
        format="<green>{time:HH:mm:ss}</green> | <level>{level:<7}</level> | <cyan>{name}</cyan> - {message}",
        backtrace=False,
        diagnose=False,
    )
    logger.add(
        log_dir / "nsbot.log",
        level=level,
        rotation="5 MB",
        retention=5,
        encoding="utf-8",
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<7} | {name}:{function}:{line} - {message}",
        enqueue=False,
        backtrace=False,
        diagnose=False,
    )


__all__ = ["logger", "setup_logging", "redact"]
