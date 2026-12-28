"""前端 WebSocket 订阅中心：健康态联动 PONG、market 维度频道扇出、Ticker 10Hz 节流与快照首推。"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from redis.exceptions import RedisError

from binance_bot.bus.base import (
    ALL_PUB_CHANNELS,
    PUB_ACCOUNT,
    PUB_BACKTEST,
    PUB_KLINE,
    PUB_LOG,
    PUB_OPTIMIZER,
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


@dataclass
class _ClientState:
    ws: WebSocket
    subs: set[str] = field(default_factory=set)
    priority_queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    market_queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    writer_task: asyncio.Task[Any] | None = None


class WebSocketHub:
    """管理所有浏览器 WebSocket 连接，每客户端独立有界发送队列与超时断开隔离。"""

    def __init__(self, bus: BusAdapter) -> None:
        self.bus = bus
        self._clients: dict[WebSocket, _ClientState] = {}
        self._kline_refs: dict[str, int] = {}
        self._unsub_timers: dict[str, asyncio.Task[Any]] = {}
        self._notify_tasks: set[asyncio.Task[Any]] = set()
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
        for nt in list(self._notify_tasks):
            nt.cancel()
        self._notify_tasks.clear()
        bg_tasks = [t_bg for t_bg in (self._fanout_task, self._ticker_flush_task) if t_bg is not None]
        for t_bg in bg_tasks:
            t_bg.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        self._fanout_task = None
        self._ticker_flush_task = None
        for ws, state in list(self._clients.items()):
            if state.writer_task is not None:
                state.writer_task.cancel()
            try:
                await ws.close()
            except (RuntimeError, OSError) as exc:
                self._logger.debug("ws_close_on_shutdown", error=str(exc))
        self._clients.clear()

    def _enqueue_client(self, state: _ClientState, payload_text: str, *, droppable: bool = True) -> None:
        target_q = state.market_queue if droppable else state.priority_queue
        if target_q.full():
            # 满队时淘汰队首旧消息并保留最新消息，严禁丢弃当前风控告警/账户快照/心跳
            try:
                target_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            target_q.put_nowait(payload_text)
        except asyncio.QueueFull:
            pass
        state.wakeup.set()

    async def _client_writer_loop(self, state: _ClientState) -> None:
        ws = state.ws
        try:
            while True:
                if not state.priority_queue.empty():
                    text = state.priority_queue.get_nowait()
                elif not state.market_queue.empty():
                    text = state.market_queue.get_nowait()
                else:
                    state.wakeup.clear()
                    if not state.priority_queue.empty() or not state.market_queue.empty():
                        continue
                    await state.wakeup.wait()
                    continue
                await asyncio.wait_for(ws.send_text(text), timeout=2.0)
        except asyncio.CancelledError:
            raise
        except (TimeoutError, RuntimeError, OSError, WebSocketDisconnect):
            await self._disconnect(ws)

    def _spawn_engine_notify(self, action: str, payload: dict[str, Any], channel: str) -> None:
        async def _send() -> None:
            try:
                await self.bus.send_command(action, payload, timeout=3.0)
            except (TimeoutError, OSError, RuntimeError, RedisError) as exc:
                self._logger.debug("notify_engine_channel_failed", action=action, channel=channel, error=str(exc))

        task = asyncio.create_task(_send(), name=f"ws-notify-{action.lower()}")
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    def _broadcast_channels(
        self, channels: tuple[str, ...], msg: dict[str, Any], *, droppable: bool = True
    ) -> None:
        encoded = json.dumps(msg, ensure_ascii=False)
        for state in list(self._clients.values()):
            if any(ch in state.subs for ch in channels):
                self._enqueue_client(state, encoded, droppable=droppable)

    async def _delayed_unsubscribe(self, channel: str) -> None:
        try:
            await asyncio.sleep(30.0)
            if self._kline_refs.get(channel, 0) > 0:
                return
            parsed = _parse_kline_channel(channel)
            if parsed is not None:
                mkt, symbol, interval = parsed
                self._spawn_engine_notify(
                    "UNSUBSCRIBE_CHANNEL",
                    {"symbol": symbol, "interval": interval, "market": mkt},
                    channel,
                )
        except asyncio.CancelledError:
            pass
        finally:
            self._unsub_timers.pop(channel, None)

    async def _add_subscription(self, state: _ClientState, channel: str) -> None:
        if channel in state.subs:
            return
        state.subs.add(channel)

        if channel == "account":
            snap = await self.bus.get_snapshot(SNAP_ACCOUNT)
            if snap is not None:
                self._enqueue_client(
                    state, json.dumps({"type": "ACCOUNT_UPDATE", "data": snap}, ensure_ascii=False), droppable=False
                )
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
                self._spawn_engine_notify(
                    "SUBSCRIBE_CHANNEL",
                    {"symbol": symbol, "interval": interval, "market": mkt},
                    canonical,
                )
            return

        ticker_parsed = _parse_ticker_channel(channel)
        if ticker_parsed is not None:
            mkt, symbol = ticker_parsed
            cached = await self.bus.get_hash_field(SNAP_TICKERS, f"{mkt}:{symbol}")
            if cached is None and mkt == "futures":
                cached = await self.bus.get_hash_field(SNAP_TICKERS, symbol)
            if cached is not None:
                self._enqueue_client(
                    state, json.dumps({"type": "TICKER_UPDATE", "data": cached}, ensure_ascii=False)
                )

    async def _remove_subscription(self, state: _ClientState, channel: str) -> None:
        if channel not in state.subs:
            return
        state.subs.discard(channel)
        kline_parsed = _parse_kline_channel(channel)
        if kline_parsed is not None:
            mkt, symbol, interval = kline_parsed
            canonical = f"kline:{mkt}:{symbol}:{interval}"
            cnt = max(0, self._kline_refs.get(canonical, 1) - 1)
            self._kline_refs[canonical] = cnt
            if cnt == 0 and canonical not in self._unsub_timers:
                self._unsub_timers[canonical] = asyncio.create_task(self._delayed_unsubscribe(canonical))

    async def _disconnect(self, ws: WebSocket) -> None:
        state = self._clients.pop(ws, None)
        if state is None:
            return
        if state.writer_task is not None and state.writer_task is not asyncio.current_task():
            state.writer_task.cancel()
        for ch in list(state.subs):
            kline_parsed = _parse_kline_channel(ch)
            if kline_parsed is not None:
                mkt, symbol, interval = kline_parsed
                canonical = f"kline:{mkt}:{symbol}:{interval}"
                cnt = max(0, self._kline_refs.get(canonical, 1) - 1)
                self._kline_refs[canonical] = cnt
                if cnt == 0 and canonical not in self._unsub_timers:
                    self._unsub_timers[canonical] = asyncio.create_task(self._delayed_unsubscribe(canonical))
        try:
            await ws.close()
        except (RuntimeError, OSError):
            pass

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
        state = _ClientState(ws=ws)
        state.writer_task = asyncio.create_task(self._client_writer_loop(state), name="gw-ws-writer")
        self._clients[ws] = state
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
                    pong = await self._build_pong(msg.get("ts"))
                    self._enqueue_client(state, json.dumps(pong, ensure_ascii=False), droppable=False)
                elif mtype == "SUBSCRIBE":
                    for ch in msg.get("channels") or []:
                        if isinstance(ch, str) and ch:
                            await self._add_subscription(state, ch)
                elif mtype == "UNSUBSCRIBE":
                    for ch in msg.get("channels") or []:
                        if isinstance(ch, str) and ch:
                            await self._remove_subscription(state, ch)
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
            try:
                await asyncio.sleep(0.1)
                if not self._pending_tickers:
                    continue
                batch = self._pending_tickers
                self._pending_tickers = {}
                for (mkt, sym), data in batch.items():
                    targets = (f"ticker:{mkt}:{sym}", f"ticker:{sym}") if mkt == "futures" else (f"ticker:{mkt}:{sym}",)
                    self._broadcast_channels(targets, {"type": "TICKER_UPDATE", "data": data}, droppable=True)
            except asyncio.CancelledError:
                raise
            except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
                self._logger.warning("ticker_flush_loop_error", error=str(exc))
                await asyncio.sleep(0.5)

    async def _fanout_loop(self) -> None:
        while True:
            try:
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
                        self._broadcast_channels(
                            targets,
                            {
                                "type": "KLINE_UPDATE",
                                "symbol": sym,
                                "market": mkt,
                                "interval": interval,
                                "data": payload.get("data"),
                            },
                            droppable=True,
                        )
                    elif channel == PUB_TICKER:
                        sym = str(payload.get("symbol") or "").upper()
                        mkt = str(payload.get("market") or "futures").lower()
                        if sym:
                            self._pending_tickers[(mkt, sym)] = payload
                    elif channel == PUB_ACCOUNT:
                        self._broadcast_channels(("account",), {"type": "ACCOUNT_UPDATE", "data": payload}, droppable=False)
                    elif channel == PUB_LOG:
                        self._broadcast_channels(("logs",), {"type": "STRATEGY_LOG", "data": payload}, droppable=True)
                    elif channel == PUB_RISK:
                        encoded = json.dumps({"type": "RISK_ALERT", "data": payload}, ensure_ascii=False)
                        for state in list(self._clients.values()):
                            self._enqueue_client(state, encoded, droppable=False)
                    elif channel == PUB_BACKTEST:
                        self._broadcast_channels(("backtest",), {"type": "BACKTEST_PROGRESS", "data": payload}, droppable=False)
                    elif channel == PUB_OPTIMIZER:
                        self._broadcast_channels(("optimizer",), {"type": "OPTIMIZER_PROGRESS", "data": payload}, droppable=False)
            except asyncio.CancelledError:
                raise
            except (RedisError, RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
                self._logger.warning("ws_fanout_loop_error_retrying", error=str(exc))
                await asyncio.sleep(1.0)
