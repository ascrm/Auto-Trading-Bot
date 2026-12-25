"""健康监控器：定时检测币安 serverTime 时钟偏移、RTT 延迟与行情断流 STALE。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
from redis.exceptions import RedisError

from binance_bot.bus.base import PUB_RISK, SNAP_HEALTH, BusAdapter
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.logging_setup import get_logger

AlertCallback = Callable[[str, str, str], Awaitable[Any]]


class HealthMonitor:
    """持续维护引擎健康快照并在断流或时钟偏移 >500ms 时发射 RISK_ALERT。"""

    def __init__(
        self,
        *,
        mode: str,
        bus: BusAdapter,
        rest: BinanceRestClient,
        get_ws_info: Callable[[], tuple[dict[str, str], str, dict[str, int]]],
        on_alert: AlertCallback | None = None,
    ) -> None:
        self.mode = mode.upper()
        self.bus = bus
        self.rest = rest
        self._get_ws_info = get_ws_info
        self._on_alert = on_alert
        self.binance_rtt_ms: float | None = None
        self.clock_drift_ms: float | None = None
        self._stale_alerted = False
        self._futures_connected_at_mono: float = 0.0
        self._futures_disconnected_at_mono: float = 0.0
        self._logger = get_logger("engine.health")

    async def _time_sync_loop(self) -> None:
        """独立后台时钟偏移与 RTT 采样，绝不阻塞 2s 心跳快照落盘。"""
        while True:
            try:
                server_ms, rtt_ms = await self.rest.fetch_server_time_ms()
                local_mid = int(time.time() * 1000)
                drift = float(local_mid - server_ms)
                self.binance_rtt_ms = round(rtt_ms, 2)
                self.clock_drift_ms = round(drift, 2)
                if abs(drift) > 500.0:
                    await self._emit_alert(
                        "CLOCK_DRIFT",
                        "WARN",
                        f"本机与币安时钟偏移达 {drift:+.0f}ms（>500ms），可能影响实盘签名",
                    )
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError, RedisError) as exc:
                self._logger.warning("health_time_check_failed", error=str(exc))
            await asyncio.sleep(30.0)

    async def tick(self) -> dict[str, Any]:
        """执行一次健康采样并覆盖写入 bot:snap:health（零网络等待）。"""
        now_ms = int(time.time() * 1000)
        now_mono = time.monotonic()

        ws_states, ws_private, last_ts_map = self._get_ws_info()
        ws_spot = ws_states.get("spot", "idle")
        ws_futures = ws_states.get("futures", "idle")

        if ws_futures == "connected":
            if self._futures_connected_at_mono <= 0.0:
                self._futures_connected_at_mono = now_mono
            self._futures_disconnected_at_mono = 0.0
        else:
            self._futures_connected_at_mono = 0.0
            if self._futures_disconnected_at_mono <= 0.0:
                self._futures_disconnected_at_mono = now_mono

        # 优先校验永续流鲜活度；连接后 5s 未收到首包同样视为陈旧
        last_futures_ts = last_ts_map.get("futures", 0)
        last_spot_ts = last_ts_map.get("spot", 0)
        futures_stale = ws_futures == "connected" and (
            (last_futures_ts > 0 and (now_ms - last_futures_ts) > 5000)
            or (
                last_futures_ts == 0
                and self._futures_connected_at_mono > 0
                and (now_mono - self._futures_connected_at_mono) > 5.0
            )
        )
        spot_stale = (
            ws_futures != "connected"
            and ws_spot == "connected"
            and last_spot_ts > 0
            and (now_ms - last_spot_ts) > 5000
        )

        # 短暂重连宽限期（3s）内标记为 STALE 而非直接 DISCONNECTED，减少界面闪烁误锁
        in_reconnect_grace = (
            ws_futures in ("connecting", "disconnected")
            and self._futures_disconnected_at_mono > 0
            and (now_mono - self._futures_disconnected_at_mono) <= 3.0
        )
        if ws_futures == "disconnected" or (ws_spot == "disconnected" and ws_futures != "connected"):
            status = "STALE" if in_reconnect_grace else "DISCONNECTED"
        elif futures_stale or spot_stale:
            status = "STALE"
            if not self._stale_alerted:
                self._stale_alerted = True
                stream_label = "永续合约" if futures_stale else "现货"
                await self._emit_alert("MARKET_STALE", "WARN", f"{stream_label}行情流已超过 5 秒未收到消息")
        elif ws_futures == "connected" or ws_spot == "connected":
            status = "OK"
            self._stale_alerted = False
        else:
            status = "STALE" if in_reconnect_grace else "DISCONNECTED"

        snapshot = {
            "status": status,
            "mode": self.mode,
            "serverTs": now_ms,
            "binanceRttMs": self.binance_rtt_ms,
            "clockDriftMs": self.clock_drift_ms,
            "wsSpot": ws_spot,
            "wsFutures": ws_futures,
            "wsPrivate": ws_private,
            "engineAlive": True,
            "lastEngineHeartbeatTs": now_ms,
        }
        await self.bus.set_snapshot(SNAP_HEALTH, snapshot)
        return snapshot

    async def _emit_alert(self, code: str, level: str, message: str) -> None:
        payload = {"code": code, "level": level, "message": message, "ts": int(time.time() * 1000)}
        await self.bus.publish(PUB_RISK, payload)
        if self._on_alert is not None:
            await self._on_alert(code, level, message)

    async def run_loop(self) -> None:
        time_task = asyncio.create_task(self._time_sync_loop(), name="engine-health-time-sync")
        try:
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError, RedisError) as exc:
                    self._logger.warning("health_monitor_loop_error", error=str(exc))
                await asyncio.sleep(2.0)
        finally:
            time_task.cancel()
            await asyncio.gather(time_task, return_exceptions=True)
