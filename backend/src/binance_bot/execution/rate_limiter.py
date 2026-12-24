"""自适应令牌桶限频器，动态解析币安 X-MBX-USED-WEIGHT-1M 响应头。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping

from binance_bot.logging_setup import get_logger


class BinanceRateLimiter:
    """结合权重响应头与优先级的异步限频器，确保平仓/撤单始终拥有最高通行权。"""

    def __init__(self, weight_limit_per_min: int = 2400) -> None:
        self.weight_limit = max(60, int(weight_limit_per_min))
        self._lock = asyncio.Lock()
        self._used_weight = 0
        self._window_started_mono = time.monotonic()
        self._tokens = float(self.weight_limit)
        self._refill_per_sec = float(self.weight_limit) / 60.0
        self._last_refill_mono = time.monotonic()
        self._banned_until_mono = 0.0
        self._logger = get_logger("execution.rate_limiter")

    def _refill(self, now: float) -> None:
        if now - self._window_started_mono >= 60.0:
            self._window_started_mono = now
            self._used_weight = 0
        elapsed = max(0.0, now - self._last_refill_mono)
        self._tokens = min(float(self.weight_limit), self._tokens + elapsed * self._refill_per_sec)
        self._last_refill_mono = now

    @property
    def used_weight(self) -> int:
        return self._used_weight

    @property
    def is_banned(self) -> bool:
        return time.monotonic() < self._banned_until_mono

    def record_ban(self, retry_after_sec: float = 120.0) -> None:
        self._banned_until_mono = max(self._banned_until_mono, time.monotonic() + retry_after_sec)
        self._logger.error("binance_ip_ban_circuit_breaker", retry_after_sec=retry_after_sec)

    def update_from_headers(self, headers: Mapping[str, str]) -> None:
        raw = headers.get("X-MBX-USED-WEIGHT-1M") or headers.get("x-mbx-used-weight-1m")
        if not raw:
            return
        try:
            weight = int(raw)
        except (TypeError, ValueError):
            return
        now = time.monotonic()
        if now - self._window_started_mono >= 60.0:
            self._window_started_mono = now
        self._used_weight = max(self._used_weight, weight) if now - self._window_started_mono < 60.0 else weight

    async def acquire(self, weight: int = 1, priority: str = "normal") -> None:
        """按优先级与当前权重使用率获取请求配额（418 封禁对所有优先级生效）。"""
        if self.is_banned:
            remain = max(0.5, self._banned_until_mono - time.monotonic())
            self._logger.warning("rate_limiter_blocked_by_418", remain_sec=round(remain, 1), priority=priority)
            await asyncio.sleep(min(remain, 5.0))
            return

        sleep_sec = 0.0
        async with self._lock:
            now = time.monotonic()
            self._refill(now)
            if priority != "high":
                usage_ratio = self._used_weight / float(self.weight_limit)
                if usage_ratio >= 0.90:
                    sleep_sec = max(1.0, 60.0 - (now - self._window_started_mono))
                    self._logger.warning(
                        "rate_limiter_throttle_90",
                        used_weight=self._used_weight,
                        limit=self.weight_limit,
                        sleep_sec=round(sleep_sec, 2),
                    )
                elif usage_ratio >= 0.75:
                    sleep_sec = min(1.5, (usage_ratio - 0.70) * 5.0)
                elif self._tokens < weight:
                    sleep_sec = max(0.05, (weight - self._tokens) / self._refill_per_sec)
            self._tokens = max(0.0, self._tokens - float(weight))

        if sleep_sec > 0:
            await asyncio.sleep(sleep_sec)
