"""纯 asyncio 币安现货与 U 本位永续 WebSocket 组合流（支持动态订阅与断线退避重连）。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from binance_bot.config.settings import normalize_market, to_binance_symbol
from binance_bot.logging_setup import get_logger

SPOT_WS_BASE = "wss://stream.binance.com:9443/stream?streams="
FUTURES_WS_BASE = "wss://fstream.binance.com/market/stream?streams="
TESTNET_FUTURES_WS_BASE = "wss://stream.binancefuture.com/stream?streams="

TradeCallback = Callable[[str, str, float, int], Awaitable[None]]
TickerCallback = Callable[[str, str, dict[str, Any], int], Awaitable[None]]
KlineCallback = Callable[[str, str, str, dict[str, Any], bool, int], Awaitable[None]]
MarkPricesCallback = Callable[[list[dict[str, Any]]], Awaitable[None]]
StatusCallback = Callable[[dict[str, Any]], Awaitable[None]]


class BinanceMarketWS:
    """单事件循环异步公开行情流客户端，支持动态增减 kline 订阅与心跳断流检测。"""

    def __init__(
        self,
        *,
        proxy: str | None,
        use_testnet: bool,
        watchlist: list[dict[str, Any]],
        on_trade: TradeCallback,
        on_ticker: TickerCallback,
        on_kline: KlineCallback,
        on_mark_prices: MarkPricesCallback,
        on_status: StatusCallback,
    ) -> None:
        self.proxy = proxy or None
        self.use_testnet = use_testnet
        self._ws_bases = {
            "spot": SPOT_WS_BASE,
            "futures": TESTNET_FUTURES_WS_BASE if use_testnet else FUTURES_WS_BASE,
        }
        self._watchlist = list(watchlist)
        self._kline_subs: set[tuple[str, str, str]] = set()
        self._on_trade = on_trade
        self._on_ticker = on_ticker
        self._on_kline = on_kline
        self._on_mark_prices = on_mark_prices
        self._on_status = on_status

        self._states: dict[str, str] = {"spot": "idle", "futures": "idle"}
        self._errors: dict[str, str | None] = {"spot": None, "futures": None}
        self._last_msg_ts_by_market: dict[str, int] = {"spot": 0, "futures": 0}
        self._reload_events: dict[str, asyncio.Event] = {
            "spot": asyncio.Event(),
            "futures": asyncio.Event(),
        }
        self._tasks: list[asyncio.Task[Any]] = []
        self._session: aiohttp.ClientSession | None = None
        self._stopping = False
        self._sub_seq = 0
        self._logger = get_logger("streams.market_ws")

    @property
    def last_message_ts_ms(self) -> int:
        return self._last_msg_ts_by_market["futures"] or self._last_msg_ts_by_market["spot"]

    @property
    def last_message_ts_by_market(self) -> dict[str, int]:
        return dict(self._last_msg_ts_by_market)

    @property
    def states(self) -> dict[str, str]:
        return dict(self._states)

    def _build_streams(self, market: str) -> list[str]:
        streams: set[str] = set()
        for item in self._watchlist:
            mkt = normalize_market(item.get("market", "spot"))
            if mkt != market:
                continue
            raw = to_binance_symbol(item["symbol"]).lower()
            streams.add(f"{raw}@aggTrade")
            streams.add(f"{raw}@ticker")
        for mkt, raw_sym, interval in self._kline_subs:
            if mkt == market:
                streams.add(f"{raw_sym.lower()}@kline_{interval}")
                streams.add(f"{raw_sym.lower()}@ticker")
        if market == "futures":
            streams.add("!markPrice@arr@1s")
        return sorted(streams)

    async def start(self) -> None:
        if self._tasks:
            return
        self._stopping = False
        timeout = aiohttp.ClientTimeout(sock_connect=15, sock_read=None)
        self._session = aiohttp.ClientSession(timeout=timeout)
        self._tasks = [
            asyncio.create_task(self._run_loop("spot"), name="ws-spot"),
            asyncio.create_task(self._run_loop("futures"), name="ws-futures"),
        ]

    async def stop(self) -> None:
        self._stopping = True
        for ev in self._reload_events.values():
            ev.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def update_watchlist(self, watchlist: list[dict[str, Any]]) -> None:
        self._watchlist = list(watchlist)
        for ev in self._reload_events.values():
            ev.set()

    def subscribe_kline(self, symbol: str, interval: str, market: str = "futures") -> None:
        mkt = normalize_market(market)
        raw_sym = to_binance_symbol(symbol)
        key = (mkt, raw_sym, interval)
        if key in self._kline_subs:
            return
        self._kline_subs.add(key)
        self._reload_events[mkt].set()

    def unsubscribe_kline(self, symbol: str, interval: str, market: str = "futures") -> None:
        mkt = normalize_market(market)
        raw_sym = to_binance_symbol(symbol)
        key = (mkt, raw_sym, interval)
        if key not in self._kline_subs:
            return
        self._kline_subs.discard(key)
        self._reload_events[mkt].set()

    async def _set_status(self, market: str, state: str, error: str | None = None) -> None:
        self._states[market] = state
        self._errors[market] = error
        await self._on_status(
            {
                "spot": self._states["spot"],
                "futures": self._states["futures"],
                "error": self._errors["futures"] or self._errors["spot"],
            }
        )

    async def _watch_reload(
        self, ws: aiohttp.ClientWebSocketResponse, market: str, active_streams: set[str]
    ) -> None:
        """通过币安原生 SUBSCRIBE/UNSUBSCRIBE 帧增量热更新订阅，消除切币断连盲窗。"""
        ev = self._reload_events[market]
        while not self._stopping and not ws.closed:
            await ev.wait()
            ev.clear()
            if self._stopping:
                await ws.close()
                return
            desired = set(self._build_streams(market))
            if not desired:
                await ws.close()
                return
            to_add = sorted(desired - active_streams)
            to_rem = sorted(active_streams - desired)
            if not to_add and not to_rem:
                continue
            try:
                if to_add:
                    self._sub_seq += 1
                    await ws.send_json({"method": "SUBSCRIBE", "params": to_add, "id": self._sub_seq})
                    active_streams.update(to_add)
                if to_rem:
                    self._sub_seq += 1
                    await ws.send_json({"method": "UNSUBSCRIBE", "params": to_rem, "id": self._sub_seq})
                    active_streams.difference_update(to_rem)
                self._logger.debug("market_ws_streams_updated", market=market, added=len(to_add), removed=len(to_rem))
            except (aiohttp.ClientError, TimeoutError, RuntimeError, OSError) as exc:
                self._logger.warning("market_ws_dynamic_sub_failed", market=market, error=str(exc))
                await ws.close()
                return

    async def _run_loop(self, market: str) -> None:
        backoff = 1.0
        ev = self._reload_events[market]
        while not self._stopping:
            streams = self._build_streams(market)
            if not streams:
                await self._set_status(market, "idle", None)
                ev.clear()
                await ev.wait()
                ev.clear()
                continue

            url = self._ws_bases[market] + "/".join(streams)
            await self._set_status(market, "connecting", None)
            watch_task: asyncio.Task[Any] | None = None
            reloaded = False
            try:
                assert self._session is not None
                async with self._session.ws_connect(
                    url, proxy=self.proxy, heartbeat=20.0, autoping=True
                ) as ws:
                    ev.clear()
                    active_streams = set(streams)
                    backoff = 1.0
                    await self._set_status(market, "connected", None)
                    self._logger.info("market_ws_connected", market=market, streams=len(active_streams))
                    watch_task = asyncio.create_task(self._watch_reload(ws, market, active_streams))
                    if set(self._build_streams(market)) != active_streams:
                        ev.set()
                    async for msg in ws:
                        if self._stopping:
                            break
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._last_msg_ts_by_market[market] = int(time.time() * 1000)
                            need_reconnect = await self._dispatch(market, msg.data)
                            if need_reconnect:
                                break
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                            break
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            raise RuntimeError(f"WS receive error: {ws.exception()}")
                    reloaded = self._stopping or not self._build_streams(market)
                    if not reloaded and not self._stopping:
                        await self._set_status(market, "disconnected", "行情连接已断开")
            except asyncio.CancelledError:
                break
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                if self._stopping:
                    reloaded = True
                else:
                    self._logger.warning("market_ws_error", market=market, error=str(exc), backoff=backoff)
                    await self._set_status(market, "disconnected", str(exc))
            finally:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)

            if self._stopping:
                break
            if reloaded:
                backoff = 1.0
                continue
            try:
                await asyncio.wait_for(ev.wait(), timeout=backoff)
                ev.clear()
            except TimeoutError:
                pass
            backoff = min(backoff * 2.0, 15.0)
        await self._set_status(market, "idle", None)

    async def _dispatch(self, market: str, raw_text: str) -> bool:
        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            return False
        if isinstance(msg, dict) and "error" in msg:
            self._logger.warning("market_ws_subscribe_error", market=market, error=msg.get("error"), id=msg.get("id"))
            return True
        if isinstance(msg, dict) and "result" in msg and "id" in msg:
            return False
        stream_name = msg.get("stream") if isinstance(msg, dict) else None
        payload = msg.get("data") if isinstance(msg, dict) and "data" in msg else msg

        if isinstance(payload, list):
            if stream_name == "!markPrice@arr@1s":
                items = []
                for row in payload:
                    if not isinstance(row, dict):
                        continue
                    raw_sym = str(row.get("s") or "").upper()
                    if not raw_sym:
                        continue
                    items.append(
                        {
                            "symbol": raw_sym,
                            "mark_price": float(row.get("p") or 0.0),
                            "funding_rate": float(row.get("r") or 0.0),
                            "next_funding_ms": int(row.get("T") or 0),
                            "event_ms": int(row.get("E") or 0),
                        }
                    )
                if items:
                    await self._on_mark_prices(items)
            return False

        if not isinstance(payload, dict):
            return False
        event_type = payload.get("e")
        try:
            if event_type == "aggTrade":
                raw_sym = str(payload.get("s") or "").upper()
                price = float(payload["p"])
                ts = int(payload.get("T") or payload.get("E") or 0)
                if raw_sym and price > 0:
                    await self._on_trade(market, raw_sym, price, ts)
            elif event_type == "24hrTicker":
                raw_sym = str(payload.get("s") or "").upper()
                if not raw_sym:
                    return
                ts = int(payload.get("E") or 0)
                ticker = {
                    "last": float(payload.get("c") or 0.0),
                    "bid": float(payload.get("b") or 0.0),
                    "ask": float(payload.get("a") or 0.0),
                    "changePct": float(payload.get("P") or 0.0),
                    "high": float(payload.get("h") or 0.0),
                    "low": float(payload.get("l") or 0.0),
                    "volume": float(payload.get("q") or payload.get("v") or 0.0),
                }
                await self._on_ticker(market, raw_sym, ticker, ts)
            elif event_type == "kline":
                raw_sym = str(payload.get("s") or "").upper()
                k = payload.get("k")
                if not raw_sym or not isinstance(k, dict):
                    return
                interval = str(k.get("i") or "")
                candle = {
                    "ts": int(k["t"]),
                    "open": float(k["o"]),
                    "high": float(k["h"]),
                    "low": float(k["l"]),
                    "close": float(k["c"]),
                    "volume": float(k["v"]),
                }
                is_closed = bool(k.get("x"))
                ts = int(payload.get("E") or k.get("T") or 0)
                await self._on_kline(market, raw_sym, interval, candle, is_closed, ts)
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            self._logger.warning("market_ws_dispatch_error", market=market, event_type=event_type, error=str(exc))
        return False
