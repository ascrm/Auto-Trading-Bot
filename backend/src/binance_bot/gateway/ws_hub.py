"""前端 WebSocket 订阅中心：健康态联动 PONG、market 维度频道扇出、Ticker 10Hz 节流与快照首推。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from binance_bot.bus.base import (
    ALL_PUB_CHANNELS,
    PUB_ACCOUNT,
    PUB_BACKTEST,
    PUB_KLINE,
    PUB_LOG,
    PUB_RISK,
    PUB_TICKER,
    SNAP_ACCOUNT,
    SNAP_HEALTH,
    SNAP_TICKERS,
    BusAdapter,
)
from binance_bot.logging_setup import get_logger


def _parse_kline_channel(channel: str) -> tuple[str, str, str] | None:
    """解析 kline:{market}:{symbol}:{interval} 或兼容旧 kline:{symbol}:{interval}。"""
    parts = channel.split(":")
    if len(parts) == 4 and parts[0] == "kline":
        return parts[1].lower(), parts[2].upper(), parts[3]
    if len(parts) == 3 and parts[0] == "kline":
        return "futures", parts[1].upper(), parts[2]
    return None


def _parse_ticker_channel(channel: str) -> tuple[str, str] | None:
    """解析 ticker:{market}:{symbol} 或兼容旧 ticker:{symbol}。"""
    parts = channel.split(":")
    if len(parts) == 3 and parts[0] == "ticker":
        return parts[1].lower(), parts[2].upper()
    if len(parts) == 2 and parts[0] == "ticker":
        return "futures", parts[1].upper()
    return None


class WebSocketHub:
    """管理所有浏览器 WebSocket 连接，桥接消息总线并对 Ticker 高频节流。"""

    def __init__(self, bus: BusAdapter) -> None:
        self.bus = bus
        self._clients: dict[WebSocket, set[str]] = {}
        self._kline_refs: dict[str, int] = {}
        self._unsub_timers: dict[str, asyncio.Task[Any]] = {}
        self._pending_tickers: dict[tuple[str, str], dict[str, Any]] = {}
        self._fanout_task: asyncio.Task[Any] | None = None
        self._ticker_flush_task: asyncio.Task[Any] | None = None
        self._logger = get_logger("gateway.ws_hub")

    async def start(self) -> None:
        if self._fanout_task is not None:
            return
        self._fanout_task = asyncio.create_task(self._fanout_loop(), name="gw-ws-fanout")
        self._ticker_flush_task = asyncio.create_task(self._ticker_flush_loop(), name="gw-ticker-flush")

    async def stop(self) -> None:
        for timer in list(self._unsub_timers.values()):
            timer.cancel()
        self._unsub_timers.clear()
        bg_tasks = [t_bg for t_bg in (self._fanout_task, self._ticker_flush_task) if t_bg is not None]
        for t_bg in bg_tasks:
            t_bg.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        self._fanout_task = None
        self._ticker_flush_task = None
        for ws in list(self._clients.keys()):
            try:
                await ws.close()
            except (RuntimeError, OSError) as exc:
                self._logger.debug("ws_close_on_shutdown", error=str(exc))
        self._clients.clear()

    async def _send_json(self, ws: WebSocket, msg: dict[str, Any]) -> bool:
        try:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))
            return True
        except (RuntimeError, OSError, WebSocketDisconnect):
            return False

    async def _broadcast_channels(self, channels: tuple[str, ...], msg: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws, subs in list(self._clients.items()):
            if not any(ch in subs for ch in channels):
                continue
            ok = await self._send_json(ws, msg)
            if not ok:
                dead.append(ws)
        for ws in dead:
            await self._disconnect(ws)

    async def _delayed_unsubscribe(self, channel: str) -> None:
        try:
            await asyncio.sleep(30.0)
            if self._kline_refs.get(channel, 0) > 0:
                return
            parsed = _parse_kline_channel(channel)
            if parsed is not None:
                mkt, symbol, interval = parsed
                try:
                    await self.bus.send_command(
                        "UNSUBSCRIBE_CHANNEL",
                        {"symbol": symbol, "interval": interval, "market": mkt},
                        timeout=3.0,
                    )
                except (TimeoutError, OSError, RuntimeError) as exc:
                    self._logger.debug("notify_engine_unsub_failed", channel=channel, error=str(exc))
        except asyncio.CancelledError:
            pass
        finally:
            self._unsub_timers.pop(channel, None)

    async def _add_subscription(self, ws: WebSocket, channel: str) -> None:
        subs = self._clients.get(ws)
        if subs is None or channel in subs:
            return
        subs.add(channel)

        if channel == "account":
            snap = await self.bus.get_snapshot(SNAP_ACCOUNT)
            if snap is not None:
                await self._send_json(ws, {"type": "ACCOUNT_UPDATE", "data": snap})
            return

        kline_parsed = _parse_kline_channel(channel)
        if kline_parsed is not None:
            mkt, symbol, interval = kline_parsed
            canonical = f"kline:{mkt}:{symbol}:{interval}"
            prev = self._kline_refs.get(canonical, 0)
            self._kline_refs[canonical] = prev + 1
            timer = self._unsub_timers.pop(canonical, None)
            if timer is not None:
                timer.cancel()
            if prev == 0:
                try:
                    await self.bus.send_command(
                        "SUBSCRIBE_CHANNEL",
                        {"symbol": symbol, "interval": interval, "market": mkt},
                        timeout=3.0,
                    )
                except (TimeoutError, OSError, RuntimeError) as exc:
                    self._logger.debug("notify_engine_sub_failed", channel=canonical, error=str(exc))
            return

        ticker_parsed = _parse_ticker_channel(channel)
        if ticker_parsed is not None:
            mkt, symbol = ticker_parsed
            cached = await self.bus.get_hash_field(SNAP_TICKERS, f"{mkt}:{symbol}")
            if cached is None and mkt == "futures":
                cached = await self.bus.get_hash_field(SNAP_TICKERS, symbol)
            if cached is not None:
                await self._send_json(ws, {"type": "TICKER_UPDATE", "data": cached})

    async def _remove_subscription(self, ws: WebSocket, channel: str) -> None:
        subs = self._clients.get(ws)
        if subs is None or channel not in subs:
            return
        subs.discard(channel)
        kline_parsed = _parse_kline_channel(channel)
        if kline_parsed is not None:
            mkt, symbol, interval = kline_parsed
            canonical = f"kline:{mkt}:{symbol}:{interval}"
            cnt = max(0, self._kline_refs.get(canonical, 1) - 1)
            self._kline_refs[canonical] = cnt
            if cnt == 0 and canonical not in self._unsub_timers:
                self._unsub_timers[canonical] = asyncio.create_task(self._delayed_unsubscribe(canonical))

    async def _disconnect(self, ws: WebSocket) -> None:
        subs = self._clients.pop(ws, None)
        if not subs:
            return
        for ch in list(subs):
            kline_parsed = _parse_kline_channel(ch)
            if kline_parsed is not None:
                mkt, symbol, interval = kline_parsed
                canonical = f"kline:{mkt}:{symbol}:{interval}"
                cnt = max(0, self._kline_refs.get(canonical, 1) - 1)
                self._kline_refs[canonical] = cnt
                if cnt == 0 and canonical not in self._unsub_timers:
                    self._unsub_timers[canonical] = asyncio.create_task(self._delayed_unsubscribe(canonical))

    async def _build_pong(self, client_ts: Any) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        health = await self.bus.get_snapshot(SNAP_HEALTH)
        if not health:
            return {
                "type": "PONG",
                "ts": client_ts or 0,
                "serverTs": now_ms,
                "engineAlive": False,
                "healthStatus": "DISCONNECTED",
            }
        hb = int(health.get("lastEngineHeartbeatTs") or 0)
        engine_alive = hb > 0 and (now_ms - hb) < 10_000
        status = str(health.get("status") or "DISCONNECTED") if engine_alive else "DISCONNECTED"
        return {
            "type": "PONG",
            "ts": client_ts or 0,
            "serverTs": now_ms,
            "engineAlive": engine_alive,
            "healthStatus": status,
        }

    async def handle_client(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients[ws] = set()
        self._logger.info("frontend_ws_connected", clients=len(self._clients))
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = str(msg.get("type") or "").upper()
                if mtype == "PING":
                    await self._send_json(ws, await self._build_pong(msg.get("ts")))
                elif mtype == "SUBSCRIBE":
                    for ch in msg.get("channels") or []:
                        if isinstance(ch, str) and ch:
                            await self._add_subscription(ws, ch)
                elif mtype == "UNSUBSCRIBE":
                    for ch in msg.get("channels") or []:
                        if isinstance(ch, str) and ch:
                            await self._remove_subscription(ws, ch)
        except WebSocketDisconnect:
            pass
        except (RuntimeError, OSError) as exc:
            self._logger.debug("frontend_ws_closed_with_error", error=str(exc))
        finally:
            await self._disconnect(ws)
            self._logger.info("frontend_ws_disconnected", clients=len(self._clients))

    async def _ticker_flush_loop(self) -> None:
        """最高 10Hz 聚合推送 TICKER_UPDATE，避免极端行情撑爆慢客户端。"""
        while True:
            await asyncio.sleep(0.1)
            if not self._pending_tickers:
                continue
            batch = self._pending_tickers
            self._pending_tickers = {}
            for (mkt, sym), data in batch.items():
                targets = (f"ticker:{mkt}:{sym}", f"ticker:{sym}") if mkt == "futures" else (f"ticker:{mkt}:{sym}",)
                await self._broadcast_channels(targets, {"type": "TICKER_UPDATE", "data": data})

    async def _fanout_loop(self) -> None:
        async for channel, payload in self.bus.subscribe(ALL_PUB_CHANNELS):
            if channel == PUB_KLINE:
                sym = str(payload.get("symbol") or "").upper()
                mkt = str(payload.get("market") or "futures").lower()
                interval = str(payload.get("interval") or "")
                targets = (
                    (f"kline:{mkt}:{sym}:{interval}", f"kline:{sym}:{interval}")
                    if mkt == "futures"
                    else (f"kline:{mkt}:{sym}:{interval}",)
                )
                await self._broadcast_channels(
                    targets,
                    {
                        "type": "KLINE_UPDATE",
                        "symbol": sym,
                        "market": mkt,
                        "interval": interval,
                        "data": payload.get("data"),
                    },
                )
            elif channel == PUB_TICKER:
                sym = str(payload.get("symbol") or "").upper()
                mkt = str(payload.get("market") or "futures").lower()
                if sym:
                    self._pending_tickers[(mkt, sym)] = payload
            elif channel == PUB_ACCOUNT:
                await self._broadcast_channels(("account",), {"type": "ACCOUNT_UPDATE", "data": payload})
            elif channel == PUB_LOG:
                await self._broadcast_channels(("logs",), {"type": "STRATEGY_LOG", "data": payload})
            elif channel == PUB_RISK:
                dead: list[WebSocket] = []
                frame = {"type": "RISK_ALERT", "data": payload}
                for ws in list(self._clients.keys()):
                    if not await self._send_json(ws, frame):
                        dead.append(ws)
                for ws in dead:
                    await self._disconnect(ws)
            elif channel == PUB_BACKTEST:
                await self._broadcast_channels(("backtest",), {"type": "BACKTEST_PROGRESS", "data": payload})
