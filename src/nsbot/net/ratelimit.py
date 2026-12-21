"""限速与人类化随机延迟工具。"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field


def jitter_sleep(bounds: list[int] | tuple[int, int], extra: float = 0.0) -> float:
    """在 [a, b] 秒内随机等待并 sleep，返回实际等待秒数。"""
    a, b = int(bounds[0]), int(bounds[1])
    if b < a:
        a, b = b, a
    seconds = random.uniform(a, b) + extra
    if seconds > 0:
        time.sleep(seconds)
    return seconds


@dataclass
class RateLimiter:
    """极简最小间隔限速器（用于站内抓取，保护账号）。"""

    min_interval: float = 1.5
    max_interval: float = 3.5
    _last: float = field(default=0.0, init=False)

    def wait(self) -> float:
        now = time.monotonic()
        elapsed = now - self._last
        target = random.uniform(self.min_interval, self.max_interval)
        sleep_for = max(0.0, target - elapsed)
        if sleep_for > 0:
            time.sleep(sleep_for)
        self._last = time.monotonic()
        return sleep_for
