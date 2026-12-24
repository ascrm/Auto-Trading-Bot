import asyncio
import json
import threading
from typing import Callable

import aiohttp

from binance_bot.config import load_env_credentials, normalize_market, to_binance_symbol
from binance_bot.infra.logger import get_logger

SPOT_WS_BASE = "wss://stream.binance.com:9443/stream?streams="
FUTURES_WS_BASE = "wss://fstream.binance.com/market/stream?streams="
WS_BASES = {
    "spot": SPOT_WS_BASE,
    "futures": FUTURES_WS_BASE,
}


def build_market_streams(
    watchlist: list[dict],
    active_symbol: str,
    active_market: str,
    timeframe: str,
) -> dict[str, list[str]]:
    """按现货与永续合约分组构造币安组合流订阅列表。"""
    groups: dict[str, set[str]] = {"spot": set(), "futures": set()}
    for item in watchlist:
        mkt = normalize_market(item.get("market", "spot"))
        raw = to_binance_symbol(item["symbol"]).lower()
        groups[mkt].add(f"{raw}@aggTrade")
        groups[mkt].add(f"{raw}@ticker")

    act_mkt = normalize_market(active_market)
    act_raw = to_binance_symbol(active_symbol).lower()
    groups[act_mkt].add(f"{act_raw}@aggTrade")
    groups[act_mkt].add(f"{act_raw}@ticker")
    groups[act_mkt].add(f"{act_raw}@kline_{timeframe}")
    # 始终订阅全市场 1s 标记价与实时资金费率，支撑多仓实时止损与资费过滤
    groups["futures"].add("!markPrice@arr@1s")

    return {mkt: sorted(streams) for mkt, streams in groups.items()}


class BinanceMarketStream:
    """基于 aiohttp 的币安现货与 U 本位永续 WebSocket 毫秒级行情流。"""

    def __init__(
        self,
        on_trade: Callable[[str, str, float, int], None],
        on_ticker: Callable[[str, str, dict, int], None],
        on_kline: Callable[[str, str, str, dict, bool, int], None],
        on_status: Callable[[dict], None],
        on_mark_prices: Callable[[list[dict]], None] | None = None,
    ) -> None:
        self._on_trade = on_trade
        self._on_ticker = on_ticker
        self._on_kline = on_kline
        self._on_status = on_status
        self._on_mark_prices = on_mark_prices
        self._logger = get_logger("ws")

        self._desired_lock = threading.Lock()
        self._desired_streams: dict[str, list[str]] = {"spot": [], "futures": []}
        self._status_lock = threading.Lock()
        self._market_states: dict[str, str] = {"spot": "idle", "futures": "idle"}
        self._market_errors: dict[str, str | None] = {"spot": None, "futures": None}
        self._last_status: dict | None = None

        self._ctrl_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reload_events: dict[str, asyncio.Event] = {}
        self._stopping = False
        self._thread: threading.Thread | None = None

    def start(
        self,
        watchlist: list[dict],
        active_symbol: str,
        active_market: str,
        timeframe: str,
    ) -> None:
        streams = build_market_streams(watchlist, active_symbol, active_market, timeframe)
        with self._desired_lock:
            self._desired_streams = streams
        with self._ctrl_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = threading.Thread(
                target=self._thread_entry,
                name="binance-ws-stream",
                daemon=True,
            )
            self._thread.start()

    def update_subscriptions(
        self,
        watchlist: list[dict],
        active_symbol: str,
        active_market: str,
        timeframe: str,
    ) -> None:
        streams = build_market_streams(watchlist, active_symbol, active_market, timeframe)
        with self._desired_lock:
            self._desired_streams = streams
        self._wake_all()

    def stop(self) -> None:
        with self._ctrl_lock:
            self._stopping = True
            thread = self._thread
        self._wake_all()
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=3.0)

    def _get_streams(self, market: str) -> list[str]:
        with self._desired_lock:
            return list(self._desired_streams.get(market, []))

    def _wake_all(self) -> None:
        with self._ctrl_lock:
            loop = self._loop
            events = dict(self._reload_events)
        if loop is None or loop.is_closed():
            return
        for event in events.values():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _update_market_status(self, market: str, state: str, error: str | None = None) -> None:
        with self._status_lock:
            self._market_states[market] = state
            self._market_errors[market] = error
            active_markets = [m for m in ("spot", "futures") if self._get_streams(m)]
            connected = bool(active_markets) and any(
                self._market_states[m] == "connected" for m in active_markets
            )
            all_connected = bool(active_markets) and all(
                self._market_states[m] == "connected" for m in active_markets
            )
            err_msg = None
            for m in active_markets:
                if self._market_errors[m]:
                    err_msg = self._market_errors[m]
                    break
            status = {
                "spot": self._market_states["spot"],
                "futures": self._market_states["futures"],
                "connected": connected,
                "all_connected": all_connected,
                "error": err_msg,
            }
            if status == self._last_status:
                return
            self._last_status = dict(status)

        try:
            self._on_status(status)
        except Exception as exc:
            self._logger.warning("WS 状态回调异常: %s", exc)

    def _thread_entry(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main(loop))
        except Exception as exc:
            self._logger.error("WS 事件循环退出异常: %s", exc)
        finally:
            with self._ctrl_lock:
                self._loop = None
                self._reload_events = {}
            loop.close()

    async def _main(self, loop: asyncio.AbstractEventLoop) -> None:
        events = {"spot": asyncio.Event(), "futures": asyncio.Event()}
        with self._ctrl_lock:
            self._loop = loop
            self._reload_events = events

        # 禁止设置 total 超时，避免长连接被固定时长强制断开
        timeout = aiohttp.ClientTimeout(sock_connect=15, sock_read=None)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            tasks = [
                asyncio.create_task(self._run_market_loop(session, "spot", events["spot"])),
                asyncio.create_task(self._run_market_loop(session, "futures", events["futures"])),
            ]
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _watch_reload(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        market: str,
        streams: list[str],
        reload_event: asyncio.Event,
    ) -> None:
        while not self._stopping:
            await reload_event.wait()
            reload_event.clear()
            if self._stopping or self._get_streams(market) != streams:
                await ws.close()
                return

    async def _wait_backoff(self, seconds: float, reload_event: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(reload_event.wait(), timeout=seconds)
            reload_event.clear()
        except asyncio.TimeoutError:
            pass

    async def _run_market_loop(
        self,
        session: aiohttp.ClientSession,
        market: str,
        reload_event: asyncio.Event,
    ) -> None:
        backoff = 1.0
        while not self._stopping:
            streams = self._get_streams(market)
            if not streams:
                self._update_market_status(market, "idle", None)
                reload_event.clear()
                if self._stopping:
                    break
                await reload_event.wait()
                reload_event.clear()
                backoff = 1.0
                continue

            url = WS_BASES[market] + "/".join(streams)
            proxy = load_env_credentials()["proxy"] or None
            self._update_market_status(market, "connecting", None)

            watch_task: asyncio.Task | None = None
            reloaded = False
            disconnected_reported = False
            try:
                async with session.ws_connect(
                    url,
                    proxy=proxy,
                    heartbeat=20.0,
                    autoping=True,
                ) as ws:
                    reload_event.clear()
                    if self._stopping or self._get_streams(market) != streams:
                        reloaded = True
                        continue
                    self._update_market_status(market, "connected", None)
                    backoff = 1.0
                    self._logger.info("WS 已连接 [%s]，订阅 %d 条流", market, len(streams))
                    watch_task = asyncio.create_task(
                        self._watch_reload(ws, market, streams, reload_event)
                    )

                    async for msg in ws:
                        if self._stopping:
                            break
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle_message(market, msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                            break
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            raise RuntimeError(f"WS 接收异常: {ws.exception()}")

                    reloaded = self._stopping or self._get_streams(market) != streams
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stopping or self._get_streams(market) != streams:
                    reloaded = True
                else:
                    err_text = f"WS[{market}] 连接异常: {exc}"
                    self._logger.warning("%s，%.0f 秒后重连", err_text, backoff)
                    self._update_market_status(market, "disconnected", err_text)
                    disconnected_reported = True
            finally:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    try:
                        await watch_task
                    except (asyncio.CancelledError, Exception):
                        pass

            if self._stopping:
                break
            if reloaded:
                backoff = 1.0
                continue

            if not disconnected_reported:
                msg = f"WS[{market}] 连接已断开，{backoff:.0f} 秒后重连"
                self._logger.warning("%s", msg)
                self._update_market_status(market, "disconnected", msg)

            await self._wait_backoff(backoff, reload_event)
            backoff = min(backoff * 2.0, 15.0)

        self._update_market_status(market, "idle", None)

    def _handle_message(self, market: str, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            return

        stream_name = msg.get("stream") if isinstance(msg, dict) else None
        payload = msg.get("data") if isinstance(msg, dict) and "data" in msg else msg
        if isinstance(payload, list):
            if stream_name == "!markPrice@arr@1s" and self._on_mark_prices is not None:
                try:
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
                        self._on_mark_prices(items)
                except Exception as exc:
                    self._logger.warning("WS 标记价处理异常: %s", exc)
            return

        if not isinstance(payload, dict):
            return

        event_type = payload.get("e")
        try:
            if event_type == "aggTrade":
                raw_symbol = str(payload.get("s") or "").upper()
                price = float(payload["p"])
                event_ts = int(payload.get("T") or payload.get("E") or 0)
                if raw_symbol and price > 0:
                    self._on_trade(market, raw_symbol, price, event_ts)
            elif event_type == "24hrTicker":
                raw_symbol = str(payload.get("s") or "").upper()
                if not raw_symbol:
                    return
                event_ts = int(payload.get("E") or 0)
                ticker = {
                    "last": float(payload.get("c") or 0.0),
                    "bid": float(payload.get("b") or 0.0),
                    "ask": float(payload.get("a") or 0.0),
                    "change_pct": float(payload.get("P") or 0.0),
                    "high": float(payload.get("h") or 0.0),
                    "low": float(payload.get("l") or 0.0),
                    "volume": float(payload.get("q") or payload.get("v") or 0.0),
                }
                self._on_ticker(market, raw_symbol, ticker, event_ts)
            elif event_type == "kline":
                raw_symbol = str(payload.get("s") or "").upper()
                k = payload.get("k")
                if not raw_symbol or not isinstance(k, dict):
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
                event_ts = int(payload.get("E") or k.get("T") or 0)
                self._on_kline(market, raw_symbol, interval, candle, is_closed, event_ts)
        except Exception as exc:
            self._logger.warning("WS 消息处理异常 [%s/%s]: %s", market, event_type, exc)
