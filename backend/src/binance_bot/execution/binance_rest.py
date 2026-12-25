"""异步币安公开行情、衍生品与交易规则 REST 客户端（aiohttp）。"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import aiohttp

from binance_bot.config.settings import (
    EnvSettings,
    normalize_market,
    to_binance_symbol,
)
from binance_bot.execution.base import D, SymbolRules
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger

SPOT_REST_BASE = "https://api.binance.com"
FUTURES_REST_BASE = "https://fapi.binance.com"
TESTNET_FUTURES_REST_BASE = "https://testnet.binancefuture.com"


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return num


class BinanceRestClient:
    """非阻塞币安 REST 客户端：内置响应头权重监控、429 退避、418 熔断与倒序衍生品分页。"""

    def __init__(
        self,
        env: EnvSettings,
        rate_limiter: BinanceRateLimiter | None = None,
        use_testnet: bool = False,
    ) -> None:
        self.env = env
        self.proxy = env.effective_proxy or None
        self.use_testnet = use_testnet
        self.futures_base = TESTNET_FUTURES_REST_BASE if use_testnet else FUTURES_REST_BASE
        self.rate_limiter = rate_limiter or BinanceRateLimiter()
        self._session: aiohttp.ClientSession | None = None
        self._rules_cache: dict[str, SymbolRules] = {}
        self._rules_updated_at: float = 0.0
        self._futures_meta: dict[str, dict[str, str]] = {}
        self._spot_meta: dict[str, dict[str, str]] = {}
        self._spot_meta_updated_at: float = 0.0
        self._market_symbols_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._market_symbols_lock = asyncio.Lock()
        self._logger = get_logger("execution.rest")

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=20, sock_connect=10, sock_read=15)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _get_json(
        self,
        base_url: str,
        path: str,
        params: dict[str, Any] | None = None,
        weight: int = 1,
        priority: str = "normal",
    ) -> Any:
        url = f"{base_url}{path}"
        backoff = 0.5
        for attempt in range(4):
            await self.rate_limiter.acquire(weight=weight, priority=priority)
            session = await self._get_session()
            try:
                async with session.get(url, params=params, proxy=self.proxy) as resp:
                    self.rate_limiter.update_from_headers(resp.headers)
                    if resp.status == 429:
                        retry_after = float(resp.headers.get("Retry-After") or backoff)
                        self._logger.warning("binance_http_429", path=path, retry_after=retry_after)
                        await asyncio.sleep(min(retry_after, 10.0))
                        backoff *= 2.0
                        continue
                    if resp.status == 418:
                        retry_after = float(resp.headers.get("Retry-After") or 120.0)
                        self.rate_limiter.record_ban(retry_after)
                        raise RuntimeError(f"触发币安 418 IP 限制，暂停请求 {retry_after}s")
                    if resp.status >= 400:
                        text = await resp.text()
                        raise RuntimeError(f"币安接口错误 HTTP {resp.status} {path}: {text[:240]}")
                    return await resp.json()
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt >= 3:
                    raise RuntimeError(f"请求币安失败 {path}: {exc}") from exc
                self._logger.warning("binance_http_retry", path=path, attempt=attempt + 1, error=str(exc))
                await asyncio.sleep(backoff)
                backoff *= 2.0
        raise RuntimeError(f"请求币安超过重试次数: {path}")

    async def fetch_server_time_ms(self) -> tuple[int, float]:
        """获取币安合约服务器时间与 RTT 延迟（ms）。"""
        t0 = time.monotonic()
        data = await self._get_json(self.futures_base, "/fapi/v1/time", weight=1, priority="high")
        rtt_ms = (time.monotonic() - t0) * 1000.0
        return int(data["serverTime"]), rtt_ms

    async def fetch_exchange_info_rules(self, force: bool = False) -> dict[str, SymbolRules]:
        """拉取并缓存 U 本位合约交易对 tickSize / stepSize / MIN_NOTIONAL。"""
        now = time.monotonic()
        if not force and self._rules_cache and (now - self._rules_updated_at) < 86400.0:
            return self._rules_cache
        data = await self._get_json(self.futures_base, "/fapi/v1/exchangeInfo", weight=1)
        rules_map: dict[str, SymbolRules] = {}
        futures_meta: dict[str, dict[str, str]] = {}
        for item in data.get("symbols") or []:
            sym = str(item.get("symbol") or "").upper()
            if not sym:
                continue
            contract_type = str(item.get("contractType") or "").upper()
            if (
                str(item.get("status") or "").upper() == "TRADING"
                and (
                    contract_type in ("PERPETUAL", "TRADIFI_PERPETUAL", "PRE_IPO")
                    or contract_type.endswith("_PERPETUAL")
                )
                and str(item.get("quoteAsset") or "").upper() == "USDT"
            ):
                futures_meta[sym] = {
                    "baseAsset": str(item.get("baseAsset") or sym[:-4]).upper(),
                    "quoteAsset": "USDT",
                }
            tick = D("0.01")
            step = D("0.001")
            min_qty = D("0.001")
            min_notional = D("10")
            for flt in item.get("filters") or []:
                ftype = flt.get("filterType")
                if ftype == "PRICE_FILTER":
                    tick = D(flt.get("tickSize"), "0.01")
                elif ftype == "LOT_SIZE":
                    step = D(flt.get("stepSize"), "0.001")
                    min_qty = D(flt.get("minQty"), "0.001")
                elif ftype in ("MIN_NOTIONAL", "NOTIONAL"):
                    min_notional = D(flt.get("notional") or flt.get("minNotional"), "10")
            rules_map[sym] = SymbolRules(
                symbol=sym,
                tick_size=tick,
                step_size=step,
                min_notional=min_notional,
                min_qty=min_qty,
            )
        self._rules_cache = rules_map
        if futures_meta:
            self._futures_meta = futures_meta
        self._rules_updated_at = now
        return rules_map

    async def get_symbol_rules(self, symbol: str) -> SymbolRules:
        raw_sym = to_binance_symbol(symbol)
        if raw_sym not in self._rules_cache:
            await self.fetch_exchange_info_rules(force=False)
        return self._rules_cache.get(raw_sym) or SymbolRules(symbol=raw_sym)

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 250,
        market: str = "futures",
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        mkt = normalize_market(market)
        base = self.futures_base if mkt == "futures" else SPOT_REST_BASE
        path = "/fapi/v1/klines" if mkt == "futures" else "/api/v3/klines"
        params: dict[str, Any] = {
            "symbol": to_binance_symbol(symbol),
            "interval": timeframe,
            "limit": min(1500 if mkt == "futures" else 1000, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        weight = 2 if params["limit"] <= 500 else 5
        rows = await self._get_json(base, path, params=params, weight=weight)
        return [
            {
                "ts": int(r[0]),
                "open": float(r[1]),
                "high": float(r[2]),
                "low": float(r[3]),
                "close": float(r[4]),
                "volume": float(r[5]),
            }
            for r in rows
        ]

    async def fetch_ohlcv_range(
        self,
        symbol: str,
        timeframe: str,
        start_time: int,
        end_time: int,
        market: str = "futures",
        step_ms: int = 15 * 60 * 1000,
    ) -> list[dict[str, Any]]:
        result_map: dict[int, dict[str, Any]] = {}
        cursor = int(start_time)
        batch_limit = 1000
        while cursor < end_time:
            batch = await self.fetch_ohlcv(
                symbol,
                timeframe,
                limit=batch_limit,
                market=market,
                start_time=cursor,
                end_time=end_time,
            )
            if not batch:
                break
            for bar in batch:
                result_map[int(bar["ts"])] = bar
            last_ts = int(batch[-1]["ts"])
            if last_ts <= cursor or len(batch) < batch_limit:
                break
            cursor = (last_ts + 1) if timeframe == "1M" else (last_ts + step_ms)
            await asyncio.sleep(0.03)
        return [result_map[k] for k in sorted(result_map)]

    async def fetch_ticker(self, symbol: str, market: str = "futures") -> dict[str, float]:
        mkt = normalize_market(market)
        base = self.futures_base if mkt == "futures" else SPOT_REST_BASE
        path = "/fapi/v1/ticker/24hr" if mkt == "futures" else "/api/v3/ticker/24hr"
        raw = await self._get_json(base, path, params={"symbol": to_binance_symbol(symbol)}, weight=1)
        return {
            "last": _safe_float(raw.get("lastPrice")),
            "bid": _safe_float(raw.get("bidPrice")),
            "ask": _safe_float(raw.get("askPrice")),
            "change_pct": _safe_float(raw.get("priceChangePercent")),
            "high": _safe_float(raw.get("highPrice")),
            "low": _safe_float(raw.get("lowPrice")),
            "volume": _safe_float(raw.get("quoteVolume") or raw.get("volume")),
        }

    async def fetch_all_futures_tickers(self) -> list[dict[str, Any]]:
        rows = await self._get_json(self.futures_base, "/fapi/v1/ticker/24hr", weight=40)
        if not isinstance(rows, list):
            return []
        result: list[dict[str, Any]] = []
        for raw in rows:
            sym = str(raw.get("symbol") or "").upper()
            if not sym.endswith("USDT"):
                continue
            result.append(
                {
                    "symbol": sym,
                    "last": _safe_float(raw.get("lastPrice")),
                    "change_pct": _safe_float(raw.get("priceChangePercent")),
                    "high": _safe_float(raw.get("highPrice")),
                    "low": _safe_float(raw.get("lowPrice")),
                    "quote_volume": _safe_float(raw.get("quoteVolume")),
                }
            )
        return result

    async def fetch_all_spot_tickers(self) -> list[dict[str, Any]]:
        """拉取全部 USDT 现货交易对 24h 行情。"""
        rows = await self._get_json(SPOT_REST_BASE, "/api/v3/ticker/24hr", weight=40)
        if not isinstance(rows, list):
            return []
        result: list[dict[str, Any]] = []
        for raw in rows:
            sym = str(raw.get("symbol") or "").upper()
            last = _safe_float(raw.get("lastPrice"))
            if not sym.endswith("USDT") or last <= 0:
                continue
            result.append(
                {
                    "symbol": sym,
                    "last": last,
                    "change_pct": _safe_float(raw.get("priceChangePercent")),
                    "high": _safe_float(raw.get("highPrice")),
                    "low": _safe_float(raw.get("lowPrice")),
                    "quote_volume": _safe_float(raw.get("quoteVolume")),
                }
            )
        return result

    async def _ensure_spot_meta(self) -> dict[str, dict[str, str]]:
        now = time.monotonic()
        if self._spot_meta and (now - self._spot_meta_updated_at) < 86400.0:
            return self._spot_meta
        try:
            data = await self._get_json(
                SPOT_REST_BASE,
                "/api/v3/exchangeInfo",
                params={"symbolStatus": "TRADING"},
                weight=20,
            )
            spot_meta: dict[str, dict[str, str]] = {}
            for item in data.get("symbols") or []:
                sym = str(item.get("symbol") or "").upper()
                if not sym:
                    continue
                if str(item.get("quoteAsset") or "").upper() != "USDT":
                    continue
                if item.get("isSpotTradingAllowed") is False:
                    continue
                spot_meta[sym] = {
                    "baseAsset": str(item.get("baseAsset") or sym[:-4]).upper(),
                    "quoteAsset": "USDT",
                }
            if spot_meta:
                self._spot_meta = spot_meta
                self._spot_meta_updated_at = now
        except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError) as exc:
            self._logger.warning("fetch_spot_exchange_info_failed", error=str(exc))
        return self._spot_meta

    async def _build_market_symbol_rows(self, market: str) -> list[dict[str, Any]]:
        if market == "futures":
            await self.fetch_exchange_info_rules(force=False)
            tickers = await self.fetch_all_futures_tickers()
            meta = self._futures_meta
            items: list[dict[str, Any]] = []
            for tk in tickers:
                sym = str(tk["symbol"]).upper()
                last = float(tk.get("last") or 0.0)
                if last <= 0:
                    continue
                if meta and sym not in meta:
                    continue
                base = meta[sym]["baseAsset"] if sym in meta else sym[:-4]
                items.append(
                    {
                        "symbol": sym,
                        "baseAsset": base,
                        "quoteAsset": "USDT",
                        "market": "futures",
                        "lastPrice": last,
                        "changePct24h": float(tk.get("change_pct") or 0.0),
                        "quoteVolume24h": float(tk.get("quote_volume") or 0.0),
                    }
                )
            return items

        meta = await self._ensure_spot_meta()
        tickers = await self.fetch_all_spot_tickers()
        leveraged_suffixes = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
        items = []
        for tk in tickers:
            sym = str(tk["symbol"]).upper()
            last = float(tk.get("last") or 0.0)
            if last <= 0:
                continue
            if meta:
                if sym not in meta:
                    continue
                base = meta[sym]["baseAsset"]
            else:
                if sym.endswith(leveraged_suffixes):
                    continue
                base = sym[:-4]
            items.append(
                {
                    "symbol": sym,
                    "baseAsset": base,
                    "quoteAsset": "USDT",
                    "market": "spot",
                    "lastPrice": last,
                    "changePct24h": float(tk.get("change_pct") or 0.0),
                    "quoteVolume24h": float(tk.get("quote_volume") or 0.0),
                }
            )
        return items

    async def fetch_market_symbols(self, market: str = "all") -> list[dict[str, Any]]:
        """返回活跃永续与现货交易对目录及 24h 行情（5 分钟缓存，按成交额降序）。"""
        req_mkt = str(market or "all").strip().lower()
        targets = ("futures", "spot") if req_mkt == "all" else (normalize_market(req_mkt),)
        ttl_sec = 300.0

        async with self._market_symbols_lock:
            now = time.monotonic()
            missing: list[str] = []
            for mkt in targets:
                cached = self._market_symbols_cache.get(mkt)
                if cached is None or (now - cached[0]) >= ttl_sec:
                    missing.append(mkt)

            if missing:
                results = await asyncio.gather(
                    *[self._build_market_symbol_rows(mkt) for mkt in missing],
                    return_exceptions=True,
                )
                for mkt, res in zip(missing, results, strict=True):
                    if isinstance(res, asyncio.CancelledError):
                        raise res
                    if isinstance(res, BaseException):
                        self._logger.warning("fetch_market_symbols_failed", market=mkt, error=str(res))
                        continue
                    self._market_symbols_cache[mkt] = (now, res)

            merged: list[dict[str, Any]] = []
            for mkt in targets:
                cached = self._market_symbols_cache.get(mkt)
                if cached is not None:
                    merged.extend(cached[1])
            merged.sort(key=lambda r: float(r.get("quoteVolume24h") or 0.0), reverse=True)
            return merged

    async def fetch_open_interest_hist(
        self,
        symbol: str,
        period: str = "5m",
        limit: int = 30,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "symbol": to_binance_symbol(symbol),
            "period": period,
            "limit": min(500, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = await self._get_json(
            self.futures_base, "/futures/data/openInterestHist", params=params, weight=1
        )
        if not isinstance(rows, list):
            return []
        return [
            {"ts": int(r["timestamp"]), "value": _safe_float(r.get("sumOpenInterestValue"))}
            for r in rows
            if r.get("timestamp") is not None
        ]

    async def fetch_taker_ratio_hist(
        self,
        symbol: str,
        period: str = "5m",
        limit: int = 12,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "symbol": to_binance_symbol(symbol),
            "period": period,
            "limit": min(500, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = await self._get_json(
            self.futures_base, "/futures/data/takerlongshortRatio", params=params, weight=1
        )
        if not isinstance(rows, list):
            return []
        return [
            {"ts": int(r["timestamp"]), "ratio": _safe_float(r.get("buySellRatio"))}
            for r in rows
            if r.get("timestamp") is not None
        ]

    async def fetch_premium_index(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = {"symbol": to_binance_symbol(symbol)} if symbol else None
        raw = await self._get_json(self.futures_base, "/fapi/v1/premiumIndex", params=params, weight=1)
        rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        result: list[dict[str, Any]] = []
        for r in rows:
            sym = str(r.get("symbol") or "").upper()
            if not sym:
                continue
            result.append(
                {
                    "symbol": sym,
                    "mark_price": _safe_float(r.get("markPrice")),
                    "funding_rate": _safe_float(r.get("lastFundingRate")),
                    "next_funding_ms": int(r.get("nextFundingTime") or 0),
                }
            )
        return result

    async def fetch_funding_rate_hist(
        self,
        symbol: str,
        limit: int = 1000,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "symbol": to_binance_symbol(symbol),
            "limit": min(1000, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = await self._get_json(self.futures_base, "/fapi/v1/fundingRate", params=params, weight=1)
        if not isinstance(rows, list):
            return []
        return [
            {"ts": int(r["fundingTime"]), "rate": _safe_float(r.get("fundingRate"))}
            for r in rows
            if r.get("fundingTime") is not None
        ]

    async def fetch_derivatives_range(
        self, symbol: str, start_time: int, end_time: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """按倒序游标分页拉取指定时间范围的 5m OI、5m 主动买卖比与资金费率历史。"""
        oi_map: dict[int, dict[str, Any]] = {}
        end_cursor = int(end_time)
        for _ in range(30):
            if end_cursor <= start_time:
                break
            batch = await self.fetch_open_interest_hist(
                symbol, period="5m", limit=500, start_time=start_time, end_time=end_cursor
            )
            if not batch:
                break
            for item in batch:
                oi_map[item["ts"]] = item
            first_ts = min(item["ts"] for item in batch)
            if first_ts >= end_cursor or len(batch) < 500:
                break
            end_cursor = first_ts - 1
            await asyncio.sleep(0.03)

        ratio_map: dict[int, dict[str, Any]] = {}
        end_cursor = int(end_time)
        for _ in range(30):
            if end_cursor <= start_time:
                break
            batch = await self.fetch_taker_ratio_hist(
                symbol, period="5m", limit=500, start_time=start_time, end_time=end_cursor
            )
            if not batch:
                break
            for item in batch:
                ratio_map[item["ts"]] = item
            first_ts = min(item["ts"] for item in batch)
            if first_ts >= end_cursor or len(batch) < 500:
                break
            end_cursor = first_ts - 1
            await asyncio.sleep(0.03)

        fund_hist = await self.fetch_funding_rate_hist(
            symbol, limit=1000, start_time=start_time, end_time=end_time
        )
        return (
            [oi_map[k] for k in sorted(oi_map)],
            [ratio_map[k] for k in sorted(ratio_map)],
            fund_hist,
        )
