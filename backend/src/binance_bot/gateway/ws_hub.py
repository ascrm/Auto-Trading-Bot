"""前端 WebSocket 订阅中心：心跳 RTT、按频道扇出、Ticker 10Hz 节流与延迟退订。"""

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
    BusAdapter,
)
from binance_bot.logging_setup import get_logger


class WebSocketHub:
    """管理所有浏览器 WebSocket 连接，桥接 Redis Pub/Sub 并对 Ticker 高频节流。"""

    def __init__(self, bus: BusAdapter) -> None:
        self.bus = bus
        self._clients: dict[WebSocket, set[str]] = {}
        self._kline_refs: dict[str, int] = {}
        self._unsub_timers: dict[str, asyncio.Task[Any]] = {}
        self._pending_tickers: dict[str, dict[str, Any]] = {}
        self._fanout_task: asyncio.Task[Any] | None = None
        self._ticker_flush_task: asyncio.Task[Any] | None = None
        self._logger = get_logger("gateway.ws_hub")

    async def start(self) -> None:
        if self._fanout_task is not None:
            return
        self._fanout_task = asyncio.create_task(self._fanout_loop(), name="gw-ws-fanout")
        self._ticker_flush_task = asyncio.create_task(self._ticker_flush_loop(), name="gw-ticker-flush")

    async def stop(self) -> None:
        for t in list(self._unsub_timers.values()):
            t.cancel()
        self._unsub_timers.clear()
        for t in (self._fanout_task, self._ticker_flush_task):
            if t is not None:
                t.cancel()
        tasks = [t for t in (self._fanout_task, self._ticker_flush_task) if t is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._fanout_task = None
        self._ticker_flush_task = None
        for ws in list(self._clients.keys()):
            try:
                await ws.close()
            except Exception as exc:
                self._logger.debug("ws_close_on_shutdown", error=str(exc))
        self._clients.clear()

    async def _send_json(self, ws: WebSocket, msg: dict[str, Any]) -> bool:
        try:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))
            return True
        except Exception:
            return False

    async def _broadcast_channel(self, channel: str, msg: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws, subs in list(self._clients.items()):
            if channel not in subs:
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
            parts = channel.split(":")
            if len(parts) == 3:
                _, symbol, interval = parts
                try:
                    await self.bus.send_command(
                        "UNSUBSCRIBE_CHANNEL",
                        {"symbol": symbol, "interval": interval, "market": "futures"},
                        timeout=3.0,
                    )
                except Exception as exc:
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

        if channel.startswith("kline:"):
            prev = self._kline_refs.get(channel, 0)
            self._kline_refs[channel] = prev + 1
            timer = self._unsub_timers.pop(channel, None)
            if timer is not None:
                timer.cancel()
            if prev == 0:
                parts = channel.split(":")
                if len(parts) == 3:
                    _, symbol, interval = parts
                    try:
                        await self.bus.send_command(
                            "SUBSCRIBE_CHANNEL",
                            {"symbol": symbol, "interval": interval, "market": "futures"},
                            timeout=3.0,
                        )
                    except Exception as exc:
                        self._logger.debug("notify_engine_sub_failed", channel=channel, error=str(exc))
            return

        if channel.startswith("ticker:"):
            return

    async def _remove_subscription(self, ws: WebSocket, channel: str) -> None:
        subs = self._clients.get(ws)
        if subs is None or channel not in subs:
            return
        subs.discard(channel)
        if channel.startswith("kline:"):
            cnt = max(0, self._kline_refs.get(channel, 1) - 1)
            self._kline_refs[channel] = cnt
            if cnt == 0 and channel not in self._unsub_timers:
                self._unsub_timers[channel] = asyncio.create_task(self._delayed_unsubscribe(channel))

    async def _disconnect(self, ws: WebSocket) -> None:
        subs = self._clients.pop(ws, None)
        if not subs:
            return
        for ch in list(subs):
            if ch.startswith("kline:"):
                cnt = max(0, self._kline_refs.get(ch, 1) - 1)
                self._kline_refs[ch] = cnt
                if cnt == 0 and ch not in self._unsub_timers:
                    self._unsub_timers[ch] = asyncio.create_task(self._delayed_unsubscribe(ch))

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
                    await self._send_json(
                        ws,
                        {
                            "type": "PONG",
                            "ts": msg.get("ts") or 0,
                            "serverTs": int(time.time() * 1000),
                        },
                    )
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
        except Exception as exc:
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
            for sym, data in batch.items():
                await self._broadcast_channel(
                    f"ticker:{sym}",
                    {"type": "TICKER_UPDATE", "data": data},
                )

    async def _fanout_loop(self) -> None:
        async for channel, payload in self.bus.subscribe(ALL_PUB_CHANNELS):
            if channel == PUB_KLINE:
                sym = str(payload.get("symbol") or "").upper()
                interval = str(payload.get("interval") or "")
                await self._broadcast_channel(
                    f"kline:{sym}:{interval}",
                    {"type": "KLINE_UPDATE", "symbol": sym, "interval": interval, "data": payload.get("data")},
                )
            elif channel == PUB_TICKER:
                sym = str(payload.get("symbol") or "").upper()
                if sym:
                    self._pending_tickers[sym] = payload
            elif channel == PUB_ACCOUNT:
                await self._broadcast_channel("account", {"type": "ACCOUNT_UPDATE", "data": payload})
            elif channel == PUB_LOG:
                await self._broadcast_channel("logs", {"type": "STRATEGY_LOG", "data": payload})
            elif channel == PUB_RISK:
                # 风控告警全连接推送，确保未显式订阅的页面也能第一时间锁死下单
                dead: list[WebSocket] = []
                frame = {"type": "RISK_ALERT", "data": payload}
                for ws in list(self._clients.keys()):
                    if not await self._send_json(ws, frame):
                        dead.append(ws)
                for ws in dead:
                    await self._disconnect(ws)
            elif channel == PUB_BACKTEST:
                await self._broadcast_channel("backtest", {"type": "BACKTEST_PROGRESS", "data": payload})
