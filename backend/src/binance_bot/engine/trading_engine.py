"""纯 asyncio 独立交易引擎中枢：策略并发扫池、实时风控监控、熔断与 Redis 指令处理。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import aiohttp

from binance_bot.bus.base import (
    PUB_ACCOUNT,
    PUB_KLINE,
    PUB_LOG,
    PUB_RISK,
    PUB_TICKER,
    SNAP_ACCOUNT,
    SNAP_TICKERS,
    BusAdapter,
    BusCommand,
    BusReply,
)
from binance_bot.config.settings import (
    BotConfig,
    EnvSettings,
    flatten_watchlist_groups,
    load_config,
    migrate_watchlist_to_groups,
    to_binance_symbol,
    validate_watchlist,
    validate_watchlist_groups,
    validate_watchlist_tags,
)
from binance_bot.core.risk import check_entry_risk, check_funding_rate_filter, evaluate_drawdown_guards
from binance_bot.core.strategy import (
    S1_COOLDOWN_MS,
    S2B_COOLDOWN_MS,
    S1Params,
    StrategyId,
    StrategyName,
    evaluate_position_exit,
    evaluate_s1_entry,
    evaluate_s1_trailing_sl,
    evaluate_s2a_entry,
    evaluate_s2b_entry,
)
from binance_bot.data.repository import TradingRepository
from binance_bot.engine.drift_monitor import PerformanceDriftMonitor
from binance_bot.engine.health_monitor import HealthMonitor
from binance_bot.engine.notifier import AlertNotifier
from binance_bot.engine.reconciler import PositionReconciler
from binance_bot.execution.base import (
    ONE,
    ZERO,
    D,
    ExecutionAdapter,
    OrderRequest,
    gen_client_order_id,
)
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.paper_broker import PaperBroker
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.streams.market_ws import BinanceMarketWS
from binance_bot.streams.user_data_ws import BinanceUserDataWS


class TradingEngine:
    """单事件循环异步交易引擎：无线程锁竞态，隔离网关与回测进程。"""

    def __init__(
        self,
        *,
        env: EnvSettings,
        bus: BusAdapter,
        repository: TradingRepository,
        config: BotConfig | None = None,
    ) -> None:
        self.env = env
        self.bus = bus
        self.repo = repository
        self.config = config or load_config()
        self.mode = (env.run_mode or self.config.mode or "PAPER").upper()
        if self.config.mode.upper() in ("TESTNET", "LIVE") and self.mode == "PAPER":
            self.mode = self.config.mode.upper()

        self.rate_limiter = BinanceRateLimiter()
        self.rest = BinanceRestClient(
            env=self.env,
            rate_limiter=self.rate_limiter,
            use_testnet=(self.mode == "TESTNET"),
        )
        self.notifier = AlertNotifier(
            webhook_url=self.env.notify_webhook_url,
            proxy=self.env.effective_proxy or None,
        )
        self.broker: ExecutionAdapter = self._build_broker(self.mode)
        self.market_ws: BinanceMarketWS | None = None
        self.user_data_ws: BinanceUserDataWS | None = None
        self.reconciler: PositionReconciler | None = None
        self.health_monitor: HealthMonitor | None = None
        self.profile_store = StrategyProfileStore(self.repo)
        self._s1_params: S1Params = S1Params()
        self._s1_baseline: dict[str, Any] = {}
        self._s1_timeframe: str = "1h"
        self.drift_monitor: PerformanceDriftMonitor | None = None

        self.running = False
        self._stop_event = asyncio.Event()
        self._monitor_wakeup = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._logger = get_logger("engine.core")

        from binance_bot.config.settings import load_env_settings

        self._load_env = load_env_settings
        self.mark_prices: dict[str, dict[str, Any]] = {}
        self.tickers: dict[tuple[str, str], dict[str, Any]] = {}
        self.live_extremes: dict[str, dict[str, Any]] = {}
        self.last_oi_check_mono: dict[str, float] = {}
        self.last_funding_settled_ts: dict[str, int] = {}
        self.risk_state: dict[str, Any] = {}
        self.cooldowns: dict[str, int] = {}
        self.last_account_snap: dict[str, Any] = {}
        self.last_s1_hour_key = -1
        self.last_s1_trail_hour_key = -1
        self.last_s2_quarter_key = -1
        self.last_s1_scan_ts = 0
        self.last_s2_scan_ts = 0
        self.s2_pool_cache: list[str] = []
        self.s2_pool_updated_mono = 0.0
        self.last_snapshot_ts_mono = 0.0
        self.ws_private_state = "idle"
        self._entry_lock = asyncio.Lock()
        self._last_saved_risk_state: dict[str, Any] = {}
        self._cached_today_pnl: float = 0.0
        self._today_pnl_dirty: bool = True
        self._today_pnl_utc_date: str = ""
        self._last_published_account_fp: str = ""
        self._last_account_pub_mono: float = 0.0
        self._last_trade_pub_mono: dict[tuple[str, str], float] = {}
        self._seen_trade_ids: set[str] = set()
        self._seen_trade_order: deque[str] = deque(maxlen=2000)
        self._zero_equity_strikes: int = 0
        self._last_zero_eq_alert_mono: float = 0.0
        self._exchange_prot_breach_mono: dict[str, float] = {}
        self._last_prune_mono: float = 0.0

    def _risk_state_key(self) -> str:
        return f"risk_state:{self.mode}"

    def _cooldowns_key(self) -> str:
        return f"cooldowns:{self.mode}"

    def _build_broker(self, mode: str) -> ExecutionAdapter:
        if mode in ("TESTNET", "LIVE"):
            return BinanceBroker(
                env=self.env,
                mode=mode,
                repository=self.repo,
                rest_client=self.rest,
                rate_limiter=self.rate_limiter,
                leverage=self.config.leverage,
            )
        return PaperBroker(
            repository=self.repo,
            initial_usdt=self.config.paper_initial_usdt,
            fee_rate=self.config.fee_rate,
            slippage_rate=self.config.slippage_rate,
            leverage=self.config.leverage,
            rest_client=self.rest,
        )

    @staticmethod
    def _utc_date_str() -> str:
        return datetime.now(UTC).strftime("%Y-%m-%d")

    async def _send_alert(self, title: str, message: str) -> None:
        await self.notifier.send(title, message)

    @staticmethod
    def _closed_bar_idx(candles: list[dict[str, Any]], interval_ms: int, now_ms: int) -> int:
        if not candles:
            return -1
        if int(candles[-1]["ts"]) + interval_ms <= now_ms:
            return len(candles) - 1
        return len(candles) - 2

    def _s1_interval_sec(self) -> int:
        return 14400 if self._s1_timeframe == "4h" else 3600

    def _s1_bar_key(self) -> int:
        return int((time.time() - 15) // self._s1_interval_sec())

    def _price_map_decimal(self) -> dict[str, Decimal]:
        prices: dict[str, Decimal] = {}
        for sym, info in self.mark_prices.items():
            mp = D(info.get("mark_price"))
            if mp > ZERO:
                prices[sym] = mp
        for (mkt, sym), tk in self.tickers.items():
            if mkt == "futures" and sym not in prices:
                last = D(tk.get("last"))
                if last > ZERO:
                    prices[sym] = last
        for (mkt, sym), tk in self.tickers.items():
            if mkt == "spot" and sym not in prices:
                last = D(tk.get("last"))
                if last > ZERO:
                    prices[sym] = last
        return prices

    async def _emit_log(
        self, level: str, message: str, *, category: str = "engine", symbol: str = "", context: dict[str, Any] | None = None
    ) -> None:
        lvl = level.upper()
        ts_ms = int(time.time() * 1000)
        log_id = await self.repo.add_log(
            level=lvl,
            message=message,
            category=category,
            symbol=symbol,
            context=context,
            ts_ms=ts_ms,
        )
        await self.bus.publish(
            PUB_LOG,
            {
                "id": str(log_id),
                "ts": ts_ms,
                "level": lvl,
                "category": category,
                "symbol": symbol,
                "message": message,
            },
        )
        self._logger.info("strategy_log", level=lvl, category=category, symbol=symbol, message=message)

    async def _emit_risk_alert(self, code: str, level: str, message: str) -> None:
        ts_ms = int(time.time() * 1000)
        await self.bus.publish(PUB_RISK, {"code": code, "level": level, "message": message, "ts": ts_ms})
        await self._emit_log("RISK", message, category="risk", context={"code": code, "severity": level})
        if level == "CRITICAL" or self.config.notify_on_error:
            await self.notifier.send(f"风控告警 {code}", message)

    async def _load_persisted_state(self) -> None:
        saved_risk = await self.repo.get_state(self._risk_state_key())
        if saved_risk is None and self.mode == "PAPER":
            saved_risk = await self.repo.get_state("risk_state")
        # 非模拟盘不得以 paper_initial_usdt 作为净值峰值初值，等待首条真实净值快照初始化
        default_eq = float(self.config.paper_initial_usdt) if self.mode == "PAPER" else 0.0
        self.risk_state = {
            "peak_equity": default_eq,
            "daily_start_equity": default_eq,
            "daily_utc_date": self._utc_date_str() if default_eq > 0 else "",
            "daily_loss_pct": 0.0,
            "drawdown_pct": 0.0,
            "daily_breaker_active": False,
            "system_halted": False,
            "halt_reason": "",
            "kill_switch_triggered": False,
        }
        if isinstance(saved_risk, dict):
            self.risk_state.update(saved_risk)
            self._last_saved_risk_state = dict(self.risk_state)
        else:
            self._last_saved_risk_state = {}
        self._zero_equity_strikes = 0

        saved_cd = await self.repo.get_state(self._cooldowns_key())
        if saved_cd is None and self.mode == "PAPER":
            saved_cd = await self.repo.get_state("cooldowns")
        now_ms = int(time.time() * 1000)
        if isinstance(saved_cd, dict):
            self.cooldowns = {str(k): int(v) for k, v in saved_cd.items() if int(v) > now_ms}
        else:
            self.cooldowns = {}

        saved_run = await self.repo.get_state("engine_running")
        self.running = bool(saved_run) and not bool(self.risk_state.get("system_halted"))

    async def _sync_watchlist_from_repo(self) -> None:
        """从数据库同步自选币种与分组；首次启动表为空时自动从配置迁移落库。"""
        wl = await self.repo.ensure_watchlist_seeded(
            fallback_items=self.config.watchlist,
            fallback_tags=self.config.watchlist_tags,
            fallback_groups=self.config.watchlist_groups,
        )
        self.config.watchlist = wl["items"]
        self.config.watchlist_tags = wl["tags"]
        self.config.watchlist_groups = wl["groups"]

    async def _save_risk_state(self) -> None:
        if self.risk_state == self._last_saved_risk_state:
            return
        await self.repo.set_state(self._risk_state_key(), self.risk_state)
        self._last_saved_risk_state = dict(self.risk_state)

    async def _record_cooldown(self, group: str, symbol: str, side: str, duration_ms: int) -> None:
        now_ms = int(time.time() * 1000)
        key = f"{group}:{symbol}:{side.upper()}"
        self.cooldowns[key] = now_ms + duration_ms
        cleaned = {k: v for k, v in self.cooldowns.items() if v > now_ms}
        self.cooldowns = cleaned
        await self.repo.set_state(self._cooldowns_key(), cleaned)

    async def _build_account_dto(self, snap: dict[str, Any] | None = None) -> dict[str, Any]:
        if snap is None:
            snap = await self.broker.fetch_account_snapshot(self._price_map_decimal())
        utc_today = self._utc_date_str()
        if self._today_pnl_dirty or utc_today != self._today_pnl_utc_date:
            summary = await self.repo.get_records_summary(
                total_equity=float(snap["total_equity"]),
                available_balance=float(snap["available_balance"]),
                mode=self.mode,
            )
            self._cached_today_pnl = float(summary["todayPnl"])
            self._today_pnl_utc_date = utc_today
            self._today_pnl_dirty = False
        now_ms = int(time.time() * 1000)
        payload = {
            "mode": self.mode,
            "balance": {
                "walletBalance": round(float(snap["wallet_balance"]), 4),
                "availableBalance": round(float(snap["available_balance"]), 4),
                "usedMargin": round(float(snap["used_margin"]), 4),
                "unrealizedPnl": round(float(snap["unrealized_pnl"]), 4),
                "totalEquity": round(float(snap["total_equity"]), 4),
                "todayPnl": round(self._cached_today_pnl, 4),
            },
            "positions": snap["positions"],
            "openOrders": snap["open_orders"],
            "strategies": [
                {
                    "id": StrategyId.S1_TREND_BREAKOUT.value,
                    "name": StrategyName.S1_TREND_BREAKOUT.value,
                    "enabled": bool(self.config.enable_s1_donchian),
                    "running": bool(self.running and self.config.enable_s1_donchian),
                    "detail": f"{self._s1_timeframe} · 候选池 {len(self.config.s1_pool)} 币",
                    "lastScanTs": self.last_s1_scan_ts,
                },
                {
                    "id": StrategyId.S2A_SQUEEZE_LONG.value,
                    "name": StrategyName.S2A_SQUEEZE_LONG.value,
                    "enabled": bool(self.config.enable_s2a_squeeze_long),
                    "running": bool(self.running and self.config.enable_s2a_squeeze_long),
                    "detail": f"15m · 异动池 {len(self.s2_pool_cache)} 币",
                    "lastScanTs": self.last_s2_scan_ts,
                },
                {
                    "id": StrategyId.S2B_EXHAUSTION_SHORT.value,
                    "name": StrategyName.S2B_EXHAUSTION_SHORT.value,
                    "enabled": bool(self.config.enable_s2b_exhaustion_short),
                    "running": bool(self.running and self.config.enable_s2b_exhaustion_short),
                    "detail": f"15m · 异动池 {len(self.s2_pool_cache)} 币",
                    "lastScanTs": self.last_s2_scan_ts,
                },
            ],
            "killSwitchState": {
                "peakEquity": round(float(self.risk_state.get("peak_equity") or 0.0), 4),
                "dailyStartEquity": round(float(self.risk_state.get("daily_start_equity") or 0.0), 4),
                "dailyLossPct": round(float(self.risk_state.get("daily_loss_pct") or 0.0), 4),
                "drawdownPct": round(float(self.risk_state.get("drawdown_pct") or 0.0), 4),
                "dailyBreakerActive": bool(self.risk_state.get("daily_breaker_active")),
                "systemHalted": bool(self.risk_state.get("system_halted")),
                "haltReason": str(self.risk_state.get("halt_reason") or ""),
            },
            "watchlist": self.config.watchlist,
            "watchlistTags": self.config.watchlist_tags,
            "watchlistGroups": self.config.watchlist_groups or [],
            "activeSymbol": self.config.symbol,
            "activeMarket": self.config.market,
            "serverTs": now_ms,
        }
        return payload

    async def _publish_account_snapshot(
        self, snap: dict[str, Any] | None = None, *, force: bool = False
    ) -> dict[str, Any]:
        dto = await self._build_account_dto(snap)
        self.last_account_snap = dto
        fp_payload = {k: v for k, v in dto.items() if k != "serverTs"}
        fp = json.dumps(fp_payload, sort_keys=True, ensure_ascii=False)
        now_mono = time.monotonic()
        if (
            not force
            and fp == self._last_published_account_fp
            and (now_mono - self._last_account_pub_mono) < 5.0
        ):
            return dto
        self._last_published_account_fp = fp
        self._last_account_pub_mono = now_mono
        await self.bus.set_snapshot(SNAP_ACCOUNT, dto)
        await self.bus.publish(PUB_ACCOUNT, dto)
        return dto

    async def _on_ws_trade(self, market: str, raw_sym: str, price: float, event_ts: int) -> None:
        key = (market, raw_sym)
        tk = self.tickers.setdefault(
            key,
            {
                "symbol": raw_sym,
                "market": market,
                "last": price,
                "bid": 0.0,
                "ask": 0.0,
                "changePct": 0.0,
                "high": 0.0,
                "low": 0.0,
                "volume": 0.0,
            },
        )
        tk["last"] = price
        tk["ts"] = event_ts
        if market == "futures":
            mp_info = self.mark_prices.get(raw_sym)
            if mp_info:
                tk["markPrice"] = mp_info.get("mark_price")
                tk["fundingRate"] = mp_info.get("funding_rate")
                tk["nextFundingTs"] = mp_info.get("next_funding_ms")
        now_mono = time.monotonic()
        if now_mono - self._last_trade_pub_mono.get(key, 0.0) >= 0.1:
            self._last_trade_pub_mono[key] = now_mono
            await self.bus.publish(PUB_TICKER, dict(tk))

    async def _on_ws_ticker(self, market: str, raw_sym: str, ticker: dict[str, Any], event_ts: int) -> None:
        mp_info = (self.mark_prices.get(raw_sym) or {}) if market == "futures" else {}
        payload = {
            "symbol": raw_sym,
            "market": market,
            **ticker,
            "markPrice": mp_info.get("mark_price"),
            "fundingRate": mp_info.get("funding_rate"),
            "nextFundingTs": mp_info.get("next_funding_ms"),
            "ts": event_ts,
        }
        self.tickers[(market, raw_sym)] = payload
        await self.bus.set_hash_field(SNAP_TICKERS, f"{market}:{raw_sym}", payload)
        if market == "futures":
            await self.bus.set_hash_field(SNAP_TICKERS, raw_sym, payload)
        await self.bus.publish(PUB_TICKER, payload)

    async def _on_ws_kline(
        self, market: str, raw_sym: str, interval: str, candle: dict[str, Any], is_closed: bool, event_ts: int
    ) -> None:
        _ = (is_closed, event_ts)
        await self.bus.publish(
            PUB_KLINE,
            {"symbol": raw_sym, "market": market, "interval": interval, "data": candle},
        )

    async def _on_ws_mark_prices(self, items: list[dict[str, Any]]) -> None:
        now_ms = int(time.time() * 1000)
        for item in items:
            sym = item["symbol"]
            mp = float(item.get("mark_price") or 0.0)
            if mp > 0:
                self.mark_prices[sym] = {
                    "mark_price": mp,
                    "funding_rate": float(item.get("funding_rate") or 0.0),
                    "next_funding_ms": int(item.get("next_funding_ms") or 0),
                    "updated_ms": int(item.get("event_ms") or now_ms),
                }

        # 更新持仓 1s 极值并检查是否需立即唤醒风控循环
        positions = self.last_account_snap.get("positions") or []
        if positions:
            for pos in positions:
                sym = str(pos["symbol"])
                mp_info = self.mark_prices.get(sym)
                if not mp_info:
                    continue
                mark = float(mp_info["mark_price"])
                entry = float(pos["entryPrice"])
                ext = self.live_extremes.setdefault(
                    sym, {"peak_price": max(entry, mark), "trough_price": min(entry, mark)}
                )
                ext["peak_price"] = max(float(ext["peak_price"]), mark)
                ext["trough_price"] = min(float(ext["trough_price"]), mark)
                sl = pos.get("stopLoss")
                if sl and (
                    (pos["side"] == "LONG" and mark <= float(sl))
                    or (pos["side"] == "SHORT" and mark >= float(sl))
                ):
                    self._monitor_wakeup.set()

    async def _on_ws_status(self, status: dict[str, Any]) -> None:
        self._logger.info("market_ws_status", **status)
        if status.get("futures") == "disconnected" and self.config.notify_on_disconnect:
            await self.bus.publish(
                PUB_RISK,
                {
                    "code": "WS_DISCONNECTED",
                    "level": "WARN",
                    "message": f"永续行情流断开: {status.get('error') or '连接中断'}",
                    "ts": int(time.time() * 1000),
                },
            )

    async def _on_position_disappeared(self, symbols: list[str]) -> None:
        self._logger.warning("reconcile_positions_disappeared", symbols=symbols)
        for sym in symbols:
            self.live_extremes.pop(sym, None)
            self.last_oi_check_mono.pop(sym, None)
        self._today_pnl_dirty = True
        await self._publish_account_snapshot(force=True)

    def _remember_trade_id(self, trade_key: str) -> bool:
        """返回 True 表示新成交，False 表示已处理过（幂等去重）。"""
        if not trade_key:
            return True
        if trade_key in self._seen_trade_ids:
            return False
        if len(self._seen_trade_order) == self._seen_trade_order.maxlen:
            oldest = self._seen_trade_order.popleft()
            self._seen_trade_ids.discard(oldest)
        self._seen_trade_order.append(trade_key)
        self._seen_trade_ids.add(trade_key)
        return True

    async def _on_user_event(self, event: dict[str, Any]) -> None:
        ev_type = str(event.get("e") or "")
        if ev_type not in ("ORDER_TRADE_UPDATE", "ACCOUNT_UPDATE", "ALGO_UPDATE"):
            return
        self._logger.info("user_data_event", event_type=ev_type)
        if ev_type == "ORDER_TRADE_UPDATE":
            o = event.get("o")
            if isinstance(o, dict):
                await self._handle_order_trade_update(o)
        if isinstance(self.broker, BinanceBroker):
            self.broker.invalidate_cache()
        self._today_pnl_dirty = True
        await self._publish_account_snapshot(force=True)

    async def _handle_order_trade_update(self, o: dict[str, Any]) -> None:
        sym = str(o.get("s") or "").upper()
        cid = str(o.get("c") or "")
        exec_type = str(o.get("x") or "").upper()
        raw_status = str(o.get("X") or "").upper()
        api_side = str(o.get("S") or "SELL").upper()
        order_type = str(o.get("ot") or o.get("o") or "MARKET").upper()
        reduce_only = bool(o.get("R"))
        ex_order_id = str(o.get("i") or "")
        avg_px = D(o.get("ap") or o.get("p") or "0")
        orig_qty = D(o.get("q") or "0")
        cum_qty = D(o.get("z") or "0")
        ts_ms = int(o.get("T") or int(time.time() * 1000))

        existing = await self.repo.get_order_by_client_id(cid) if cid else None
        prev_filled = D(existing["filled_qty"]) if existing is not None else ZERO
        status_map = {
            "NEW": "OPEN",
            "PARTIALLY_FILLED": "PARTIAL",
            "FILLED": "FILLED",
            "CANCELED": "CANCELED",
            "EXPIRED": "CANCELED",
            "REJECTED": "FAILED",
        }
        mapped_status = status_map.get(raw_status, "PENDING")
        if existing is not None and cid:
            await self.repo.upsert_order(
                client_order_id=cid,
                exchange_order_id=ex_order_id,
                symbol=sym,
                side=str(existing.get("side") or api_side),
                order_type=order_type,
                price=avg_px if avg_px > ZERO else D(existing.get("price")),
                quantity=orig_qty if orig_qty > ZERO else D(existing.get("quantity")),
                filled_qty=max(prev_filled, cum_qty),
                status=mapped_status,
                reduce_only=reduce_only,
                strategy=str(existing.get("strategy") or ""),
                reason=str(existing.get("reason") or ""),
                mode=self.mode,
                ts_ms=ts_ms,
            )

        if exec_type != "TRADE":
            return
        trade_id = str(o.get("t") or "")
        trade_key = f"{sym}:{trade_id}" if trade_id and trade_id != "0" else ""
        if not self._remember_trade_id(trade_key):
            return

        last_px = D(o.get("L") or o.get("ap") or "0")
        last_qty = D(o.get("l") or "0")
        fee = D(o.get("n") or "0")
        fee_asset = str(o.get("N") or "USDT")
        rp = D(o.get("rp") or "0")
        if last_px <= ZERO or last_qty <= ZERO:
            return

        # 按数据库订单已成交水位差判定增量，避免部分成交被吞掉或与同步落账重复
        delta_qty = max(ZERO, cum_qty - prev_filled) if existing is not None else last_qty
        if existing is not None and delta_qty <= ZERO:
            if fee > ZERO and cid:
                await self.repo.update_fill_commission(cid, self.mode, fee, fee_asset)
            return
        fill_qty = min(last_qty, delta_qty) if last_qty > ZERO else delta_qty

        # 异步补录限价成交、市价部分成交或交易所端止损/强平触发的成交明细
        is_closing = reduce_only or order_type in ("STOP_MARKET", "TAKE_PROFIT_MARKET") or rp != ZERO
        pos_meta: dict[str, Any] = {}
        if isinstance(self.broker, BinanceBroker):
            pos_map_db = await self.repo.get_positions(self.mode)
            if sym in pos_map_db:
                pos_meta = dict(pos_map_db[sym])
            if not pos_meta:
                pos_meta = self.broker.get_recent_meta(sym) or {}

        strat = str((existing or {}).get("strategy") or pos_meta.get("strategy") or "exchange")
        fill_side = (
            (f"CLOSE_{'LONG' if api_side == 'SELL' else 'SHORT'}")
            if is_closing
            else (f"OPEN_{'LONG' if api_side == 'BUY' else 'SHORT'}")
        )
        fill_id = await self.repo.add_fill(
            order_id=int(existing["id"]) if existing else None,
            client_order_id=cid,
            symbol=sym,
            side=fill_side,
            price=last_px,
            quantity=fill_qty,
            quote_amount=last_px * fill_qty,
            fee=fee,
            role="MAKER" if bool(o.get("m")) else "TAKER",
            fee_asset=fee_asset,
            strategy=strat,
            mode=self.mode,
            ts_ms=ts_ms,
            exchange_trade_id=trade_id if trade_id and trade_id != "0" else "",
        )
        if trade_id and trade_id != "0" and fill_id == 0:
            return

        if is_closing and (rp != ZERO or raw_status == "FILLED"):
            pos_side = "LONG" if api_side == "SELL" else "SHORT"
            entry_px = D(pos_meta.get("entry_price") or last_px)
            open_ts = int(pos_meta.get("opened_at_ms") or ts_ms)
            lev = max(1, int(self.config.leverage))
            margin_est = (entry_px * fill_qty) / Decimal(lev)
            net_pnl = rp - fee
            ret_pct = (net_pnl / margin_est * Decimal(100)) if margin_est > ZERO else ZERO
            await self.repo.add_closed_pnl(
                symbol=sym,
                side=pos_side,
                strategy=strat,
                open_ts_ms=open_ts,
                close_ts_ms=ts_ms,
                entry_price=entry_px,
                exit_price=last_px,
                quantity=fill_qty,
                gross_pnl=rp,
                fee_total=fee,
                net_pnl=net_pnl,
                return_pct=ret_pct,
                close_reason=order_type or "交易所成交",
                mode=self.mode,
            )
            if raw_status == "FILLED" and rp < ZERO and order_type in ("STOP_MARKET", "LIQUIDATION"):
                if strat == "s1_donchian":
                    await self._record_cooldown("s1", sym, pos_side, S1_COOLDOWN_MS)
                elif strat == "s2b_exhaustion_short" and pos_side == "SHORT":
                    await self._record_cooldown("s2b", sym, "SHORT", S2B_COOLDOWN_MS)
        elif not is_closing and existing is not None and isinstance(self.broker, BinanceBroker):
            pos_side = "LONG" if api_side == "BUY" else "SHORT"
            pos_map_db = await self.repo.get_positions(self.mode)
            prev = pos_map_db.get(sym)
            if prev and str(prev.get("side") or "").upper() == pos_side:
                p_qty = D(prev.get("qty"))
                p_entry = D(prev.get("entry_price") or last_px)
                tot_qty = p_qty + fill_qty
                w_entry = (p_entry * p_qty + last_px * fill_qty) / tot_qty if tot_qty > ZERO else last_px
                new_entry = {
                    **prev,
                    "entry_price": str(w_entry),
                    "qty": str(tot_qty),
                    "entry_fee_share": str(D(prev.get("entry_fee_share")) + fee),
                }
            else:
                tot_qty = fill_qty
                existing_meta = existing.get("meta") if isinstance(existing.get("meta"), dict) else {}
                new_entry = {
                    "symbol": sym,
                    "side": pos_side,
                    "strategy": strat,
                    "entry_price": str(last_px),
                    "qty": str(tot_qty),
                    "stop_loss": "0",
                    "init_stop_loss": "0",
                    "take_profit": "0",
                    "stop_order_id": "",
                    "take_profit_order_id": "",
                    "peak_price": str(last_px),
                    "trough_price": str(last_px),
                    "entry_fee_share": str(fee),
                    "opened_at_ms": ts_ms,
                    "partial_closed": False,
                    "trailing_activated": False,
                    "trailing_activation": str(D(existing_meta.get("trailing_activation"))),
                    "trailing_callback_pct": str(D(existing_meta.get("trailing_callback_pct"))),
                    "peak_oi": str(D(existing_meta.get("peak_oi"))),
                }

            preset_sl = D(existing.get("sl_price"))
            if preset_sl <= ZERO and prev:
                preset_sl = D(prev.get("stop_loss"))
            preset_tp = D(existing.get("tp_price"))
            if preset_tp <= ZERO and prev:
                preset_tp = D(prev.get("take_profit"))
            old_sl_id = str(prev.get("stop_order_id") or "") if prev else ""
            old_tp_id = str(prev.get("take_profit_order_id") or "") if prev else ""

            if preset_sl > ZERO or preset_tp > ZERO:
                prot = await self.broker.set_protection_orders(
                    sym,
                    pos_side,
                    tot_qty,
                    preset_sl if preset_sl > ZERO else None,
                    preset_tp if preset_tp > ZERO else None,
                    old_stop_order_id=old_sl_id or None,
                    old_tp_order_id=old_tp_id or None,
                )
                if prot.ok:
                    if preset_sl > ZERO and prot.stop_order_id:
                        new_entry["stop_loss"] = str(preset_sl)
                        if D(new_entry.get("init_stop_loss")) <= ZERO:
                            new_entry["init_stop_loss"] = str(preset_sl)
                        new_entry["stop_order_id"] = prot.stop_order_id
                    if preset_tp > ZERO and prot.take_profit_order_id:
                        new_entry["take_profit"] = str(preset_tp)
                        new_entry["take_profit_order_id"] = prot.take_profit_order_id
                elif preset_sl > ZERO:
                    await self._emit_risk_alert(
                        "LIMIT_PROTECTION_FAILED",
                        "CRITICAL",
                        f"{sym} {pos_side} 异步/部分成交后补挂止损失败，请立即人工核查: {prot.message}",
                    )
            await self.repo.upsert_position(self.mode, sym, new_entry)

    async def _on_user_status(self, status: str) -> None:
        self.ws_private_state = status

    async def _load_active_s1_profile(self) -> None:
        """加载并 SHA256 验签激活的 S1 参数包；未配置或校验失败时安全回退默认 S1Params。"""
        profile_id = (self.config.active_s1_profile_id or "").strip()
        prev_tf = self._s1_timeframe
        next_tf = "1h"
        if not profile_id:
            self._s1_params = S1Params()
            self._s1_baseline = {}
            if next_tf != prev_tf:
                self._s1_timeframe = next_tf
                self.last_s1_hour_key = -1
                self.last_s1_trail_hour_key = -1
            if self.drift_monitor is not None:
                self.drift_monitor.update_baseline({})
            return
        try:
            doc = await self.profile_store.load_and_verify_profile(profile_id)
            raw_p = doc.get("params") or {}
            self._s1_params = S1Params(**raw_p)
            self._s1_baseline = dict(doc.get("oosBaseline") or {})
            next_tf = "4h" if str(self._s1_baseline.get("timeframe") or "1h") == "4h" else "1h"
            if self.drift_monitor is not None:
                self.drift_monitor.update_baseline(self._s1_baseline)
            await self._emit_log("INFO", f"已校验并加载策略一参数包: {profile_id} ({next_tf})")
        except ProfileTamperedError as exc:
            self._s1_params = S1Params()
            self._s1_baseline = {}
            self.config.enable_s1_donchian = False
            await self._emit_risk_alert("PROFILE_TAMPERED", "CRITICAL", f"参数包防篡改校验失败，已停用 S1：{exc}")
        except (FileNotFoundError, ValueError, TypeError, KeyError, OSError) as exc:
            self._s1_params = S1Params()
            self._s1_baseline = {}
            self._logger.warning("load_s1_profile_failed", profile_id=profile_id, error=str(exc))
        if next_tf != prev_tf:
            self._s1_timeframe = next_tf
            self.last_s1_hour_key = -1
            self.last_s1_trail_hour_key = -1

    async def _pause_strategy_for_drift(self, strategy_id: str) -> None:
        if strategy_id == "s1_donchian" and self.config.enable_s1_donchian:
            self.config.enable_s1_donchian = False
            await self.repo.save_bot_config(self.config, source="drift_l3")
            await self._emit_log("RISK", "实盘退化触发 L3，已自动暂停 s1_donchian 开新仓（保留已有仓位保护单）")
            await self._publish_account_snapshot(force=True)

    async def start(self) -> None:
        """初始化所有异步资源并启动后台协程组。"""
        await self.repo.connect()
        await self.bus.connect()
        self.config = await self.repo.ensure_bot_config_seeded(self.config)
        # 以 SQLite bot_settings 为权威运行模式，消除 __init__ 与持久化配置裂脑
        auth_mode = (self.config.mode or self.env.run_mode or "PAPER").upper()
        if auth_mode != self.mode:
            await self.broker.close()
            await self.rest.close()
            self.mode = auth_mode
            self.rest = BinanceRestClient(
                env=self.env,
                rate_limiter=self.rate_limiter,
                use_testnet=(self.mode == "TESTNET"),
            )
            self.broker = self._build_broker(self.mode)
        elif isinstance(self.broker, PaperBroker):
            self.broker.update_params(
                initial_usdt=self.config.paper_initial_usdt,
                fee_rate=self.config.fee_rate,
                slippage_rate=self.config.slippage_rate,
                leverage=self.config.leverage,
            )
        elif isinstance(self.broker, BinanceBroker):
            self.broker.update_leverage(self.config.leverage)

        await self._load_persisted_state()
        await self._sync_watchlist_from_repo()
        await self._load_active_s1_profile()

        self.drift_monitor = PerformanceDriftMonitor(
            mode=self.mode,
            strategy="s1_donchian",
            repo=self.repo,
            bus=self.bus,
            baseline=self._s1_baseline,
            on_alert=lambda code, _lvl, msg: self._send_alert(f"退化告警 {code}", msg),
            on_pause_strategy=self._pause_strategy_for_drift,
        )
        await self.drift_monitor.load_state()

        if isinstance(self.broker, BinanceBroker):
            await self.broker.initialize_account()
            self.user_data_ws = BinanceUserDataWS(
                env=self.env,
                mode=self.mode,
                on_event=self._on_user_event,
                on_status=self._on_user_status,
                rate_limiter=self.rate_limiter,
            )
            await self.user_data_ws.start()
            self.reconciler = PositionReconciler(
                broker=self.broker,
                bus=self.bus,
                get_known_positions=lambda: {
                    p["symbol"]: p for p in (self.last_account_snap.get("positions") or [])
                },
                on_alert=lambda code, _lvl, msg: self._send_alert(f"对账告警 {code}", msg),
                on_position_disappeared=self._on_position_disappeared,
            )

        self.market_ws = BinanceMarketWS(
            proxy=self.env.effective_proxy or None,
            use_testnet=(self.mode == "TESTNET"),
            watchlist=self.config.watchlist,
            on_trade=self._on_ws_trade,
            on_ticker=self._on_ws_ticker,
            on_kline=self._on_ws_kline,
            on_mark_prices=self._on_ws_mark_prices,
            on_status=self._on_ws_status,
        )
        self.market_ws.subscribe_kline(self.config.symbol, self.config.timeframe, self.config.market)
        await self.market_ws.start()

        self.health_monitor = HealthMonitor(
            mode=self.mode,
            bus=self.bus,
            rest=self.rest,
            get_ws_info=lambda: (
                self.market_ws.states if self.market_ws else {},
                self.ws_private_state,
                self.market_ws.last_message_ts_by_market if self.market_ws else {},
            ),
            on_alert=lambda code, _lvl, msg: self._send_alert(f"健康告警 {code}", msg),
        )

        await self._publish_account_snapshot(force=True)
        await self._emit_log("INFO", f"异步交易引擎启动完成（模式 {self.mode}）")

        self._tasks = [
            asyncio.create_task(self.bus.consume_commands(f"engine-{uuid.uuid4().hex[:6]}", self._handle_command), name="engine-cmd"),
            asyncio.create_task(self._monitor_loop(), name="engine-monitor"),
            asyncio.create_task(self._scanner_loop(), name="engine-scanner"),
            asyncio.create_task(self.health_monitor.run_loop(), name="engine-health"),
        ]
        if self.drift_monitor is not None:
            self._tasks.append(asyncio.create_task(self.drift_monitor.run_loop(), name="engine-drift"))
        if self.reconciler is not None:
            self._tasks.append(asyncio.create_task(self.reconciler.run_loop(), name="engine-reconciler"))

    async def run_forever(self) -> None:
        try:
            await self.start()
            await self._stop_event.wait()
        finally:
            await self.shutdown()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._monitor_wakeup.set()

    async def shutdown(self, *, close_shared: bool = True) -> None:
        """优雅取消所有后台任务并关闭网络连接；单进程共享总线/仓库时可跳过重复关闭。"""
        self._logger.info("engine_shutting_down")
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        if self.market_ws is not None:
            await self.market_ws.stop()
        if self.user_data_ws is not None:
            await self.user_data_ws.stop()
        await self.broker.close()
        await self.rest.close()
        await self.notifier.close()
        if close_shared:
            await self.bus.close()
            await self.repo.close()
        self._logger.info("engine_shutdown_complete")

    async def _trigger_kill_switch(self, reason: str) -> None:
        self.running = False
        await self.repo.set_state("engine_running", False)
        price_map = self._price_map_decimal()
        await self.broker.cancel_all_orders(None)
        await self.broker.close_all_positions(price_map, f"Kill Switch: {reason}")
        self.live_extremes.clear()
        self.last_oi_check_mono.clear()
        self.risk_state["system_halted"] = True
        self.risk_state["halt_reason"] = reason
        self.risk_state["kill_switch_triggered"] = False
        await self._save_risk_state()
        await self._emit_risk_alert("KILL_SWITCH", "CRITICAL", f"触发紧急熔断：{reason}，已暂停策略、撤全单并全平")
        self._today_pnl_dirty = True
        await self._publish_account_snapshot(force=True)

    async def _monitor_once(self) -> None:
        price_map = self._price_map_decimal()
        if isinstance(self.broker, PaperBroker) and price_map:
            can_open_now = not bool(self.risk_state.get("system_halted")) and not bool(
                self.risk_state.get("daily_breaker_active")
            )
            filled = await self.broker.check_pending_orders(
                price_map,
                can_open=can_open_now,
                max_positions=int(self.config.max_concurrent_positions),
            )
            for res in filled:
                if res.ok:
                    self._today_pnl_dirty = True
                    await self._emit_log("ORDER", f"模拟限价单成交 {res.symbol} {res.side} @ {res.price}", symbol=res.symbol)

        snap = await self.broker.fetch_account_snapshot(price_map)
        cur_equity = float(snap["total_equity"])
        prev_peak = float(self.risk_state.get("peak_equity") or 0.0)
        # 遇 0 净值异常时强制绕过快照缓存二次核实，杜绝单次毛刺在 2s 内误触发 Kill Switch 全平
        if cur_equity <= 0.0 and (snap["raw_positions"] or prev_peak > 0.0):
            if isinstance(self.broker, BinanceBroker):
                self.broker.invalidate_cache()
            await asyncio.sleep(1.0)
            try:
                snap = await self.broker.fetch_account_snapshot(price_map, force=True)
                cur_equity = float(snap["total_equity"])
            except (aiohttp.ClientError, TimeoutError, RuntimeError, OSError) as exc:
                self._logger.warning("zero_equity_recheck_failed", error=str(exc))
                return

            if cur_equity <= 0.0 and snap["raw_positions"]:
                now_mono = time.monotonic()
                self._logger.critical(
                    "zero_equity_with_open_positions_ignored",
                    prev_peak=prev_peak,
                    positions=len(snap["raw_positions"]),
                )
                if now_mono - self._last_zero_eq_alert_mono >= 60.0:
                    self._last_zero_eq_alert_mono = now_mono
                    await self._emit_risk_alert(
                        "EQUITY_DATA_ANOMALY",
                        "CRITICAL",
                        f"账户持仓 {len(snap['raw_positions'])} 个但强制刷新净值仍为 0，判定数据源异常，已拦截自动强平",
                    )
                return

            if cur_equity <= 0.0:
                self._zero_equity_strikes += 1
                if self._zero_equity_strikes <= 2:
                    self._logger.warning(
                        "zero_equity_glitch_ignored",
                        strike=self._zero_equity_strikes,
                        prev_peak=prev_peak,
                        positions=0,
                    )
                else:
                    self.risk_state = evaluate_drawdown_guards(
                        self.config, self.risk_state, cur_equity, self._utc_date_str()
                    )
            else:
                self._zero_equity_strikes = 0
                self.risk_state = evaluate_drawdown_guards(
                    self.config, self.risk_state, cur_equity, self._utc_date_str()
                )
        else:
            self._zero_equity_strikes = 0
            self.risk_state = evaluate_drawdown_guards(
                self.config, self.risk_state, cur_equity, self._utc_date_str()
            )
        if self.risk_state.get("kill_switch_triggered"):
            await self._trigger_kill_switch(
                f"峰值回撤 {self.risk_state['drawdown_pct']:.2f}% >= {self.config.max_drawdown_pct:.1f}%"
            )
            return

        await self._save_risk_state()
        changed = False
        now_ms = int(time.time() * 1000)

        for sym, pos in list(snap["raw_positions"].items()):
            mark = float(pos.get("mark_price") or 0.0)
            if mark <= 0:
                continue

            # 模拟盘逐仓强平检测与持久化资费翻页结算
            if isinstance(self.broker, PaperBroker):
                liq_px = float(pos.get("liquidation_price") or 0.0)
                if liq_px > 0 and (
                    (pos["side"] == "LONG" and mark <= liq_px)
                    or (pos["side"] == "SHORT" and mark >= liq_px)
                ):
                    res = await self.broker.close_position(
                        sym, D(liq_px), "触发逐仓强平", ONE, str(pos["side"])
                    )
                    if res.ok:
                        self.live_extremes.pop(sym, None)
                        self.last_oi_check_mono.pop(sym, None)
                        await self._emit_risk_alert("PAPER_LIQUIDATION", "CRITICAL", f"{sym} 模拟仓位触发逐仓强平 @ {res.price}")
                        changed = True
                    continue

                mp_info = self.mark_prices.get(sym) or {}
                cur_next_ts = int(mp_info.get("next_funding_ms") or 0)
                cur_rate = D(mp_info.get("funding_rate"))
                tracked_ts = int(pos.get("tracked_next_funding_ms") or 0)
                tracked_rate = D(pos.get("tracked_funding_rate"))
                if cur_next_ts > 0:
                    if tracked_ts <= 0:
                        await self.broker.update_position_fields(
                            sym,
                            {
                                "tracked_next_funding_ms": cur_next_ts,
                                "tracked_funding_rate": str(cur_rate),
                            },
                        )
                    elif now_ms >= tracked_ts or cur_next_ts > tracked_ts:
                        settle_rate = tracked_rate if cur_next_ts > tracked_ts else cur_rate
                        await self.broker.apply_funding_settlement(sym, settle_rate, D(mark), now_ms)
                        await self.broker.update_position_fields(
                            sym,
                            {
                                "tracked_next_funding_ms": cur_next_ts,
                                "tracked_funding_rate": str(cur_rate),
                            },
                        )
                        changed = True

            ext = self.live_extremes.get(sym) or {}
            updates: dict[str, Any] = {}
            peak_p = max(float(pos.get("peak_price") or pos["entry_price"]), float(ext.get("peak_price") or pos["entry_price"]), mark)
            trough_p = min(float(pos.get("trough_price") or pos["entry_price"]), float(ext.get("trough_price") or pos["entry_price"]), mark)
            if peak_p != float(pos.get("peak_price") or 0.0):
                updates["peak_price"] = str(peak_p)
                pos["peak_price"] = peak_p
            if trough_p != float(pos.get("trough_price") or 0.0):
                updates["trough_price"] = str(trough_p)
                pos["trough_price"] = trough_p

            act = float(pos.get("trailing_activation") or 0.0)
            if not pos.get("trailing_activated") and act > 0 and (
                (pos["side"] == "LONG" and peak_p >= act)
                or (
                    pos["side"] == "SHORT"
                    and (pos.get("strategy") != "s2b_exhaustion_short" or pos.get("partial_closed"))
                    and trough_p <= act
                )
            ):
                updates["trailing_activated"] = True
                pos["trailing_activated"] = True

            current_oi = None
            if pos.get("strategy") == "s2a_squeeze_long":
                now_mono = time.monotonic()
                if now_mono - self.last_oi_check_mono.get(sym, 0.0) >= 300.0:
                    self.last_oi_check_mono[sym] = now_mono
                    try:
                        oi_rows = await self.rest.fetch_open_interest_hist(sym, period="5m", limit=12)
                        if oi_rows:
                            opened_ms = int(pos.get("opened_at_ms") or 0)
                            post_ois = [float(r["value"]) for r in oi_rows if int(r["ts"]) >= opened_ms]
                            if post_ois:
                                new_peak_oi = max(float(pos.get("peak_oi") or 0.0), max(post_ois))
                                if new_peak_oi > float(pos.get("peak_oi") or 0.0):
                                    updates["peak_oi"] = str(new_peak_oi)
                                    pos["peak_oi"] = new_peak_oi
                            current_oi = float(oi_rows[-1]["value"])
                    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, KeyError) as exc:
                        self._logger.warning("monitor_oi_check_failed", symbol=sym, error=str(exc))

            if pos.get("strategy") in ("s1_donchian", "s2a_squeeze_long", "s2b_exhaustion_short", "manual"):
                dec = evaluate_position_exit(pos, mark, now_ms, current_oi=current_oi)
                if dec.action == "CLOSE_ALL":
                    # 实盘已挂交易所原生条件单时先宽限 2.5s，避免软件市价单与条件单竞态
                    has_native_prot = isinstance(self.broker, BinanceBroker) and (
                        (dec.is_stop_loss and bool(pos.get("stop_order_id")))
                        or ("止盈" in dec.reason and bool(pos.get("take_profit_order_id")))
                    )
                    if has_native_prot:
                        now_m = time.monotonic()
                        first_m = self._exchange_prot_breach_mono.setdefault(sym, now_m)
                        if now_m - first_m < 2.5:
                            if updates:
                                await self.broker.update_position_fields(sym, updates)
                            continue
                    self._exchange_prot_breach_mono.pop(sym, None)
                    res = await self.broker.close_position(sym, D(mark), dec.reason, ONE, str(pos["side"]))
                    if res.ok:
                        self.live_extremes.pop(sym, None)
                        self.last_oi_check_mono.pop(sym, None)
                        await self._emit_log("ORDER", f"平仓 {sym} {pos['side']} @ {res.price} ({dec.reason})", symbol=sym)
                        if dec.is_stop_loss:
                            if pos["strategy"] == "s1_donchian":
                                s1_cd_ms = round(max(0.0, self._s1_params.cooldown_hours) * 3_600_000) or S1_COOLDOWN_MS
                                await self._record_cooldown("s1", sym, pos["side"], s1_cd_ms)
                            elif pos["strategy"] == "s2b_exhaustion_short":
                                await self._record_cooldown("s2b", sym, "SHORT", S2B_COOLDOWN_MS)
                            if self.config.notify_on_stop_loss:
                                await self.notifier.send("止损平仓", f"{sym} {pos['side']} @ {res.price}: {dec.reason}")
                        changed = True
                elif dec.action == "PARTIAL_CLOSE_50":
                    self._exchange_prot_breach_mono.pop(sym, None)
                    res = await self.broker.close_position(sym, D(mark), dec.reason, Decimal("0.5"), str(pos["side"]))
                    if res.ok:
                        if dec.new_sl is not None:
                            prot = await self.broker.set_protection_orders(
                                sym,
                                str(pos["side"]),
                                D(pos["qty"]) * Decimal("0.5"),
                                D(dec.new_sl),
                                old_stop_order_id=str(pos.get("stop_order_id") or "") or None,
                            )
                            if prot.ok:
                                updates["stop_loss"] = str(dec.new_sl)
                            else:
                                await self._emit_risk_alert(
                                    "PROTECTION_UPDATE_FAILED",
                                    "WARN",
                                    f"{sym} 2B 分批止盈后移保本失败: {prot.message}",
                                )
                        if act > 0 and trough_p <= act:
                            updates["trailing_activated"] = True
                        if updates:
                            await self.broker.update_position_fields(sym, updates)
                        await self._emit_log("ORDER", f"2B 分批止盈50% {sym} @ {res.price}", symbol=sym)
                        changed = True
                else:
                    self._exchange_prot_breach_mono.pop(sym, None)
                    if updates:
                        await self.broker.update_position_fields(sym, updates)
            elif updates:
                await self.broker.update_position_fields(sym, updates)

        if changed:
            self._today_pnl_dirty = True
            snap = await self.broker.fetch_account_snapshot(self._price_map_decimal())
            self.risk_state = evaluate_drawdown_guards(
                self.config, self.risk_state, float(snap["total_equity"]), self._utc_date_str()
            )
            await self._save_risk_state()

        now_mono = time.monotonic()
        if now_mono - self.last_snapshot_ts_mono >= 60.0:
            self.last_snapshot_ts_mono = now_mono
            await self.repo.add_equity_snapshot(
                mode=self.mode,
                wallet_balance=snap["wallet_balance"],
                available_balance=snap["available_balance"],
                used_margin=snap["used_margin"],
                unrealized_pnl=snap["unrealized_pnl"],
                total_equity=snap["total_equity"],
                drawdown_pct=float(self.risk_state.get("drawdown_pct") or 0.0),
                position_count=len(snap["positions"]),
            )
        if now_mono - self._last_prune_mono >= 86400.0:
            self._last_prune_mono = now_mono
            await self.repo.prune_old_records(30)
        await self._publish_account_snapshot(snap, force=changed)

    async def _monitor_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._monitor_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._logger.exception("monitor_loop_error", error=str(exc))
            try:
                await asyncio.wait_for(self._monitor_wakeup.wait(), timeout=1.0)
                self._monitor_wakeup.clear()
            except TimeoutError:
                pass

    async def _manage_s1_trailing_stops(self, force: bool = False) -> None:
        """独立维护已有 S1 持仓的保本与追踪移损，不受策略暂停或 L3 停开新仓阻塞。"""
        tf = self._s1_timeframe
        step_sec = self._s1_interval_sec()
        step_ms = step_sec * 1000
        bar_key = int((time.time() - 15) // step_sec)
        if not force and bar_key == self.last_s1_trail_hour_key:
            return
        snap = await self.broker.fetch_account_snapshot(self._price_map_decimal())
        s1_positions = [
            (sym, pos)
            for sym, pos in snap["raw_positions"].items()
            if pos.get("strategy") == "s1_donchian"
        ]
        self.last_s1_trail_hour_key = bar_key
        if not s1_positions:
            return
        now_ms = int(time.time() * 1000)
        for sym, pos in s1_positions:
            try:
                candles = await self.rest.fetch_ohlcv(sym, tf, limit=250, market="futures")
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                self._logger.warning("s1_trail_fetch_error", symbol=sym, error=str(exc))
                continue
            bar_idx = self._closed_bar_idx(candles, step_ms, now_ms)
            if bar_idx < self._s1_params.warmup_bars:
                continue
            bar = candles[bar_idx]
            if int(bar["ts"]) <= int(pos.get("opened_at_ms") or 0):
                continue
            pos["peak_price"] = max(float(pos.get("peak_price") or pos["entry_price"]), float(bar["high"]))
            pos["trough_price"] = min(float(pos.get("trough_price") or pos["entry_price"]), float(bar["low"]))
            dec = evaluate_s1_trailing_sl(pos, candles, bar_idx=bar_idx, params=self._s1_params)
            if dec.action == "UPDATE_SL" and dec.new_sl is not None:
                prot = await self.broker.set_protection_orders(
                    sym,
                    str(pos["side"]),
                    D(pos["qty"]),
                    D(dec.new_sl),
                    old_stop_order_id=str(pos.get("stop_order_id") or "") or None,
                )
                if prot.ok:
                    await self._emit_log("SIGNAL", f"[S1] {sym} 止损移至 {dec.new_sl:.4f} ({dec.reason})", symbol=sym)
                else:
                    await self._emit_risk_alert(
                        "PROTECTION_UPDATE_FAILED",
                        "WARN",
                        f"[S1] {sym} 追踪移损失败: {prot.message}",
                    )

    async def _scan_s1_pool(self, ticker_map: dict[str, dict[str, Any]], force: bool) -> None:
        if not self.config.enable_s1_donchian:
            return
        tf = self._s1_timeframe
        step_sec = self._s1_interval_sec()
        step_ms = step_sec * 1000
        bar_key = int((time.time() - 15) // step_sec)
        if not force and bar_key == self.last_s1_hour_key:
            return
        self.last_s1_hour_key = bar_key

        candidates: list[str] = []
        seen: set[str] = set()
        for raw in self.config.s1_pool:
            sym = to_binance_symbol(raw)
            info = ticker_map.get(sym)
            if ticker_map and info is None:
                continue
            if info and float(info.get("quote_volume") or 0.0) < self.config.s1_min_quote_volume:
                continue
            if sym not in seen:
                seen.add(sym)
                candidates.append(sym)
        if self.config.include_watchlist_in_scan:
            for item in self.config.watchlist:
                if item.get("market") == "futures":
                    sym = to_binance_symbol(item["symbol"])
                    if sym not in seen:
                        seen.add(sym)
                        candidates.append(sym)

        snap = await self.broker.fetch_account_snapshot(self._price_map_decimal())
        pos_map: dict[str, Any] = dict(snap["raw_positions"])
        sem = asyncio.Semaphore(5)
        now_ms = int(time.time() * 1000)

        async def _fetch_sym(sym: str) -> tuple[str, list[dict[str, Any]]]:
            async with sem:
                bars = await self.rest.fetch_ohlcv(sym, tf, limit=250, market="futures")
                return sym, bars

        results = await asyncio.gather(*[_fetch_sym(s) for s in candidates], return_exceptions=True)
        drift_scale = self.drift_monitor.risk_scale if self.drift_monitor is not None else 1.0
        triggered: list[tuple[str, Any]] = []
        for fetch_res in results:
            if isinstance(fetch_res, BaseException):
                if isinstance(fetch_res, asyncio.CancelledError):
                    raise fetch_res
                self._logger.warning("s1_fetch_error", error=str(fetch_res))
                continue
            sym, candles = fetch_res
            bar_idx = self._closed_bar_idx(candles, step_ms, now_ms)
            if bar_idx < self._s1_params.warmup_bars:
                continue
            pos = pos_map.get(sym)
            if pos is not None or len(pos_map) >= self.config.max_concurrent_positions:
                continue
            if self.risk_state.get("system_halted") or self.risk_state.get("daily_breaker_active"):
                continue
            if drift_scale <= 0.0:
                continue

            sig = evaluate_s1_entry(
                sym,
                candles,
                enable_short=self.config.s1_enable_short,
                bar_idx=bar_idx,
                params=self._s1_params,
            )
            if sig.action in ("OPEN_LONG", "OPEN_SHORT"):
                triggered.append((sym, sig))

        # 与组合回测 portfolio_sim.py 同序排队：按 (-adx14, symbol)
        triggered.sort(key=lambda item: (-float((item[1].meta or {}).get("adx14") or 0.0), item[0]))

        eff_cfg = (
            self.config.model_copy(
                update={
                    "risk_per_trade_pct": max(0.2, float(self.config.risk_per_trade_pct) * drift_scale),
                    "max_notional_equity_ratio": max(0.1, float(self.config.max_notional_equity_ratio) * drift_scale),
                }
            )
            if drift_scale < 0.999
            else self.config
        )

        for sym, sig in triggered:
            side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
            mp_info = self.mark_prices.get(sym) or {}
            async with self._entry_lock:
                raw_ref = float(
                    mp_info.get("mark_price")
                    or (ticker_map.get(sym) or {}).get("price")
                    or sig.entry_price
                )
                ref_px = raw_ref if raw_ref > 0 else float(sig.entry_price)
                if (side == "LONG" and sig.stop_loss >= ref_px) or (
                    side == "SHORT" and sig.stop_loss <= ref_px
                ):
                    await self._emit_log(
                        "RISK",
                        f"[S1] {sym} {side} 实时价 {ref_px:.4f} 已越过止损 {sig.stop_loss:.4f}，放弃入场",
                        symbol=sym,
                    )
                    continue
                if abs(ref_px - sig.stop_loss) / ref_px > self._s1_params.max_sl_pct / 100.0:
                    await self._emit_log(
                        "RISK",
                        f"[S1] {sym} {side} 实时止损距超 {self._s1_params.max_sl_pct:g}% 上限，放弃入场",
                        symbol=sym,
                    )
                    continue
                snap = await self.broker.fetch_account_snapshot(self._price_map_decimal(), force=True)
                pos_map = dict(snap["raw_positions"])
                ok, notional, _, msg = check_entry_risk(
                    cfg=eff_cfg,
                    risk_state=self.risk_state,
                    positions=pos_map,
                    symbol=sym,
                    side=side,
                    entry_price=ref_px,
                    stop_loss_price=sig.stop_loss,
                    total_equity=float(snap["total_equity"]),
                    available_margin=float(snap["available_balance"]),
                    now_ms=now_ms,
                    strategy_group="s1",
                    cooldowns=self.cooldowns,
                    funding_rate=mp_info.get("funding_rate"),
                    next_funding_ms=mp_info.get("next_funding_ms"),
                )
                if not ok:
                    await self._emit_log("RISK", f"[S1] {sym} {side} 被风控拦截: {msg}", symbol=sym)
                    continue

                qty = D(notional) / D(ref_px)
                req = OrderRequest(
                    client_order_id=gen_client_order_id("s1", "opn"),
                    symbol=sym,
                    side=side,
                    order_type="MARKET",
                    quantity=qty,
                    sl_price=D(sig.stop_loss),
                    leverage=self.config.leverage,
                    strategy="s1_donchian",
                    reason=sig.reason,
                    meta=sig.meta,
                )
                res = await self.broker.place_order(req, D(ref_px))
                if res.ok:
                    self._today_pnl_dirty = True
                    await self._emit_log("ORDER", f"[S1] 开{'多' if side == 'LONG' else '空'} {sym} @ {res.price}", symbol=sym)
                    if self.config.notify_on_fill:
                        await self.notifier.send("策略一开仓", f"{sym} {side} @ {res.price} 止损 {sig.stop_loss:.4f}")
                    snap = await self.broker.fetch_account_snapshot(self._price_map_decimal(), force=True)
                    pos_map = dict(snap["raw_positions"])

        self.last_s1_scan_ts = int(time.time() * 1000)

    async def _scan_s2_pool(
        self, all_tickers: list[dict[str, Any]], ticker_map: dict[str, dict[str, Any]], force: bool
    ) -> None:
        if not (self.config.enable_s2a_squeeze_long or self.config.enable_s2b_exhaustion_short):
            return
        quarter_key = int((time.time() - 15) // 900)
        if not force and quarter_key == self.last_s2_quarter_key:
            return
        self.last_s2_quarter_key = quarter_key

        now_mono = time.monotonic()
        if not self.s2_pool_cache or (now_mono - self.s2_pool_updated_mono) >= 300.0:
            eligible = [
                t for t in all_tickers if float(t.get("quote_volume") or 0.0) >= self.config.s2_min_quote_volume
            ]
            eligible.sort(key=lambda t: abs(float(t.get("change_pct") or 0.0)), reverse=True)
            self.s2_pool_cache = [t["symbol"] for t in eligible[:30]]
            self.s2_pool_updated_mono = now_mono

        candidates = list(self.s2_pool_cache)
        if self.config.include_watchlist_in_scan:
            seen = set(candidates)
            for item in self.config.watchlist:
                if item.get("market") == "futures":
                    sym = to_binance_symbol(item["symbol"])
                    if sym not in seen:
                        seen.add(sym)
                        candidates.append(sym)

        snap = await self.broker.fetch_account_snapshot(self._price_map_decimal())
        pos_map: dict[str, Any] = dict(snap["raw_positions"])
        sem = asyncio.Semaphore(5)
        now_ms = int(time.time() * 1000)

        async def _check_candidate(sym: str) -> None:
            nonlocal snap, pos_map
            if sym in pos_map or len(pos_map) >= self.config.max_concurrent_positions:
                return
            if self.risk_state.get("system_halted") or self.risk_state.get("daily_breaker_active"):
                return
            tinfo = ticker_map.get(sym) or {}
            chg_24h = float(tinfo.get("change_pct") or 0.0)
            qvol_24h = float(tinfo.get("quote_volume") or 0.0)
            if not self.config.enable_s2a_squeeze_long and (
                chg_24h < 25.0 or qvol_24h < self.config.s2_min_quote_volume
            ):
                return

            async with sem:
                candles = await self.rest.fetch_ohlcv(sym, "15m", limit=110, market="futures")
            bar_idx = self._closed_bar_idx(candles, 900_000, now_ms)
            if bar_idx < 15:
                return

            bar = candles[bar_idx]
            bar_open = float(bar["open"])
            close = float(bar["close"])
            maybe_2a = False
            if self.config.enable_s2a_squeeze_long and bar_open > 0 and close > 0:
                gain = (close - bar_open) / bar_open
                prev_12_high = max(float(c["high"]) for c in candles[bar_idx - 12 : bar_idx])
                maybe_2a = 0.015 <= gain <= 0.05 and close > prev_12_high
            maybe_2b = False
            if (
                self.config.enable_s2b_exhaustion_short
                and chg_24h >= 25.0
                and qvol_24h >= self.config.s2_min_quote_volume
            ):
                prev_4_low = min(float(c["low"]) for c in candles[bar_idx - 4 : bar_idx])
                maybe_2b = close < prev_4_low
            if not (maybe_2a or maybe_2b):
                return

            async with sem:
                oi_rows, ratio_rows = await asyncio.gather(
                    self.rest.fetch_open_interest_hist(sym, period="5m", limit=30),
                    self.rest.fetch_taker_ratio_hist(sym, period="5m", limit=12),
                )
            if len(oi_rows) < 4 or len(ratio_rows) < 3:
                return
            oi_vals = [float(r["value"]) for r in oi_rows]
            oi_ts = [int(r["ts"]) for r in oi_rows]
            ratio_vals = [float(r["ratio"]) for r in ratio_rows]
            ratio_ts = [int(r["ts"]) for r in ratio_rows]
            mp_info = self.mark_prices.get(sym)
            if not mp_info:
                pm = await self.rest.fetch_premium_index(sym)
                mp_info = pm[0] if pm else {}
            funding_rate = float(mp_info.get("funding_rate") or 0.0)
            next_funding_ms = int(mp_info.get("next_funding_ms") or 0)

            sig = None
            if maybe_2a:
                cand = evaluate_s2a_entry(
                    sym,
                    candles,
                    oi_vals,
                    ratio_vals,
                    funding_rate,
                    bar_idx=bar_idx,
                    oi_timestamps=oi_ts,
                    ratio_timestamps=ratio_ts,
                )
                if cand.action == "OPEN_LONG":
                    sig = cand
            if sig is None and maybe_2b:
                cand = evaluate_s2b_entry(
                    sym,
                    candles,
                    oi_vals,
                    ratio_vals,
                    funding_rate,
                    chg_24h,
                    qvol_24h,
                    bar_idx=bar_idx,
                    min_quote_volume=self.config.s2_min_quote_volume,
                    oi_timestamps=oi_ts,
                    ratio_timestamps=ratio_ts,
                )
                if cand.action == "OPEN_SHORT":
                    sig = cand
            if sig is None:
                return

            side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
            cd_group = "s2b" if sig.strategy == "s2b_exhaustion_short" else "s2a"
            # 加锁串行化风控校验与开仓，防止多信号同 Bar 并发突破并发持仓上限
            async with self._entry_lock:
                snap = await self.broker.fetch_account_snapshot(self._price_map_decimal(), force=True)
                pos_map = dict(snap["raw_positions"])
                if sym in pos_map or len(pos_map) >= self.config.max_concurrent_positions:
                    return
                ok, notional, _, msg = check_entry_risk(
                    cfg=self.config,
                    risk_state=self.risk_state,
                    positions=pos_map,
                    symbol=sym,
                    side=side,
                    entry_price=sig.entry_price,
                    stop_loss_price=sig.stop_loss,
                    total_equity=float(snap["total_equity"]),
                    available_margin=float(snap["available_balance"]),
                    now_ms=now_ms,
                    strategy_group=cd_group,
                    cooldowns=self.cooldowns,
                    funding_rate=funding_rate,
                    next_funding_ms=next_funding_ms,
                )
                if not ok:
                    await self._emit_log("RISK", f"[{sig.strategy}] {sym} {side} 被风控拦截: {msg}", symbol=sym)
                    return

                qty = D(notional) / D(sig.entry_price)
                req = OrderRequest(
                    client_order_id=gen_client_order_id(cd_group, "opn"),
                    symbol=sym,
                    side=side,
                    order_type="MARKET",
                    quantity=qty,
                    sl_price=D(sig.stop_loss),
                    leverage=self.config.leverage,
                    strategy=sig.strategy,
                    reason=sig.reason,
                    meta=sig.meta,
                )
                res = await self.broker.place_order(req, D(sig.entry_price))
                if res.ok:
                    self._today_pnl_dirty = True
                    await self._emit_log("ORDER", f"[{sig.strategy}] 开{'多' if side == 'LONG' else '空'} {sym} @ {res.price}", symbol=sym)
                    if self.config.notify_on_fill:
                        await self.notifier.send(f"策略二开仓 ({cd_group})", f"{sym} {side} @ {res.price}")
                    snap = await self.broker.fetch_account_snapshot(self._price_map_decimal(), force=True)
                    pos_map = dict(snap["raw_positions"])

        s2_results = await asyncio.gather(*[_check_candidate(s) for s in candidates], return_exceptions=True)
        for sym, res in zip(candidates, s2_results, strict=True):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, BaseException):
                self._logger.warning("s2_candidate_error", symbol=sym, error=str(res))
        self.last_s2_scan_ts = int(time.time() * 1000)

    async def _scan_once(self, force: bool = False) -> dict[str, Any]:
        await self._manage_s1_trailing_stops(force=force)
        all_tickers = await self.rest.fetch_all_futures_tickers()
        ticker_map = {t["symbol"]: t for t in all_tickers}
        await self._scan_s1_pool(ticker_map, force=force)
        await self._scan_s2_pool(all_tickers, ticker_map, force=force)
        await self._publish_account_snapshot(force=True)
        return {"s1Pool": len(self.config.s1_pool), "s2Pool": len(self.s2_pool_cache)}

    async def _scanner_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                # 无论策略运行/暂停状态，只要存在 S1 持仓即持续维护追踪移损
                s1_bar_key = self._s1_bar_key()
                if s1_bar_key != self.last_s1_trail_hour_key:
                    await self._manage_s1_trailing_stops(force=False)
                if self.running and not self.risk_state.get("system_halted"):
                    need_s1 = self.config.enable_s1_donchian and s1_bar_key != self.last_s1_hour_key
                    need_s2 = (
                        (self.config.enable_s2a_squeeze_long or self.config.enable_s2b_exhaustion_short)
                        and int((time.time() - 15) // 900) != self.last_s2_quarter_key
                    )
                    if need_s1 or need_s2:
                        await self._scan_once(force=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._logger.exception("scanner_loop_error", error=str(exc))
                await self._emit_log("ERROR", f"扫描周期异常: {exc}", category="scanner")
            await asyncio.sleep(max(10, self.config.poll_interval_sec))

    async def _reinit_runtime(self, new_cfg: BotConfig, new_env: EnvSettings) -> None:
        """热切换运行模式、代理或 API 密钥时安全重建网络连接、执行器、退化监控与私有流。"""
        new_mode = (new_cfg.mode or new_env.run_mode or "PAPER").upper()
        for task_name in ("engine-reconciler", "engine-drift"):
            for task in list(self._tasks):
                if task.get_name() == task_name:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    self._tasks.remove(task)
        self.reconciler = None
        self.drift_monitor = None
        if self.user_data_ws is not None:
            await self.user_data_ws.stop()
            self.user_data_ws = None
        if self.market_ws is not None:
            await self.market_ws.stop()
            self.market_ws = None
        await self.broker.close()
        await self.rest.close()
        await self.notifier.close()

        self.env = new_env
        self.config = new_cfg
        self.mode = new_mode
        self.ws_private_state = "idle"
        self.rest = BinanceRestClient(
            env=self.env,
            rate_limiter=self.rate_limiter,
            use_testnet=(self.mode == "TESTNET"),
        )
        self.notifier = AlertNotifier(
            webhook_url=self.env.notify_webhook_url,
            proxy=self.env.effective_proxy or None,
        )
        self.broker = self._build_broker(self.mode)
        await self._load_persisted_state()
        await self._sync_watchlist_from_repo()
        await self._load_active_s1_profile()
        self.drift_monitor = PerformanceDriftMonitor(
            mode=self.mode,
            strategy="s1_donchian",
            repo=self.repo,
            bus=self.bus,
            baseline=self._s1_baseline,
            on_alert=lambda code, _lvl, msg: self._send_alert(f"退化告警 {code}", msg),
            on_pause_strategy=self._pause_strategy_for_drift,
        )
        await self.drift_monitor.load_state()
        self._tasks.append(asyncio.create_task(self.drift_monitor.run_loop(), name="engine-drift"))
        if isinstance(self.broker, BinanceBroker):
            await self.broker.initialize_account()
            self.user_data_ws = BinanceUserDataWS(
                env=self.env,
                mode=self.mode,
                on_event=self._on_user_event,
                on_status=self._on_user_status,
                rate_limiter=self.rate_limiter,
            )
            await self.user_data_ws.start()
            self.reconciler = PositionReconciler(
                broker=self.broker,
                bus=self.bus,
                get_known_positions=lambda: {
                    p["symbol"]: p for p in (self.last_account_snap.get("positions") or [])
                },
                on_alert=lambda code, _lvl, msg: self._send_alert(f"对账告警 {code}", msg),
                on_position_disappeared=self._on_position_disappeared,
            )
            self._tasks.append(asyncio.create_task(self.reconciler.run_loop(), name="engine-reconciler"))

        self.market_ws = BinanceMarketWS(
            proxy=self.env.effective_proxy or None,
            use_testnet=(self.mode == "TESTNET"),
            watchlist=self.config.watchlist,
            on_trade=self._on_ws_trade,
            on_ticker=self._on_ws_ticker,
            on_kline=self._on_ws_kline,
            on_mark_prices=self._on_ws_mark_prices,
            on_status=self._on_ws_status,
        )
        self.market_ws.subscribe_kline(self.config.symbol, self.config.timeframe, self.config.market)
        await self.market_ws.start()
        if self.health_monitor is not None:
            self.health_monitor.mode = self.mode
            self.health_monitor.rest = self.rest
        await self._emit_log("INFO", f"运行环境已热切换至模式 {self.mode}")

    async def _handle_command(self, cmd: BusCommand) -> BusReply:
        act = cmd.action
        p = cmd.payload
        try:
            if act == "PLACE_ORDER":
                if str(p.get("market") or "futures").lower() == "spot":
                    return BusReply(
                        cmd.cmd_id,
                        False,
                        error_code="SPOT_ORDER_UNSUPPORTED",
                        error_message="当前交易引擎仅支持 U 本位永续合约下单，请切换至永续合约标的",
                    )
                raw_sym = to_binance_symbol(str(p["symbol"]))
                price_map = self._price_map_decimal()
                mark = price_map.get(raw_sym)
                if mark is None or mark <= ZERO:
                    tk = await self.rest.fetch_ticker(raw_sym, "futures")
                    mark = D(tk["last"])
                qty = D(p["quantity"])
                order_px = D(p["price"]) if p.get("price") else mark
                notional = order_px * qty
                reduce_only = bool(p.get("reduceOnly", False))
                raw_side = str(p["side"]).upper()
                norm_side = "LONG" if raw_side in ("BUY", "LONG", "OPEN_LONG") else "SHORT"
                sl_price = D(p["slPrice"]) if p.get("slPrice") else None
                tp_price = D(p["tpPrice"]) if p.get("tpPrice") else None

                # 校验止损/止盈方向与参考价格合法性，避免立即触发或挂反
                if not reduce_only:
                    if sl_price is not None and sl_price > ZERO:
                        if norm_side == "LONG" and sl_price >= order_px:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做多止损价必须低于参考入场价")
                        if norm_side == "SHORT" and sl_price <= order_px:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做空止损价必须高于参考入场价")
                    if tp_price is not None and tp_price > ZERO:
                        if norm_side == "LONG" and tp_price <= order_px:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做多止盈价必须高于参考入场价")
                        if norm_side == "SHORT" and tp_price >= order_px:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做空止盈价必须低于参考入场价")

                if not reduce_only and float(notional) > self.config.max_single_order_usdt:
                    return BusReply(
                        cmd.cmd_id, False, error_code="RISK_LOCKED",
                        error_message=f"单笔名义额 {notional:.2f} USDT 超过上限 {self.config.max_single_order_usdt:.2f} USDT",
                    )

                req = OrderRequest(
                    client_order_id=str(p["clientOrderId"]),
                    symbol=raw_sym,
                    side=str(p["side"]),
                    order_type=str(p.get("type") or "MARKET"),
                    quantity=qty,
                    price=D(p["price"]) if p.get("price") else None,
                    tp_price=tp_price,
                    sl_price=sl_price,
                    reduce_only=reduce_only,
                    leverage=self.config.leverage,
                    strategy="manual",
                    reason="手动下单",
                )
                if not reduce_only:
                    async with self._entry_lock:
                        if self.risk_state.get("system_halted"):
                            return BusReply(
                                cmd.cmd_id, False, error_code="RISK_HALTED",
                                error_message="系统已触发 Kill Switch 熔断停机，禁止开新仓",
                            )
                        if self.risk_state.get("daily_breaker_active"):
                            return BusReply(
                                cmd.cmd_id, False, error_code="DAILY_BREAKER_ACTIVE",
                                error_message="已触发当日最大亏损熔断，禁止开新仓",
                            )
                        snap = await self.broker.fetch_account_snapshot(price_map, force=True)
                        pos_map = snap["raw_positions"]
                        existing_pos = pos_map.get(raw_sym)
                        if existing_pos and str(existing_pos.get("side") or "").upper() != norm_side:
                            return BusReply(
                                cmd.cmd_id, False, error_code="POSITION_SIDE_CONFLICT",
                                error_message=f"{raw_sym} 已持有反向仓位，禁止反向开仓",
                            )
                        if existing_pos is None and len(pos_map) >= int(self.config.max_concurrent_positions):
                            return BusReply(
                                cmd.cmd_id, False, error_code="MAX_POSITIONS_REACHED",
                                error_message=f"已达并发持仓上限 ({self.config.max_concurrent_positions} 仓)",
                            )
                        mp_info = self.mark_prices.get(raw_sym) or {}
                        ok_fund, fund_msg = check_funding_rate_filter(
                            norm_side,
                            mp_info.get("funding_rate"),
                            mp_info.get("next_funding_ms"),
                            int(time.time() * 1000),
                        )
                        if not ok_fund:
                            return BusReply(cmd.cmd_id, False, error_code="FUNDING_BLOCKED", error_message=fund_msg)
                        res = await self.broker.place_order(req, mark)
                else:
                    res = await self.broker.place_order(req, mark)
                if res.ok:
                    self._today_pnl_dirty = True
                await self._publish_account_snapshot(force=True)
                if not res.ok:
                    return BusReply(cmd.cmd_id, False, error_code="ORDER_REJECTED", error_message=res.message)
                await self._emit_log("ORDER", f"手动下单 {res.symbol} {res.side} @ {res.price}", symbol=res.symbol)
                return BusReply(cmd.cmd_id, True, data={"orderId": res.order_id, "status": res.status.value, "price": float(res.price)})

            if act == "CANCEL_ORDER":
                ok = await self.broker.cancel_order(str(p.get("symbol") or ""), str(p["orderId"]))
                await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, ok, error_code="" if ok else "NOT_FOUND", error_message="" if ok else "未找到该委托")

            if act == "CANCEL_ALL_ORDERS":
                cnt = await self.broker.cancel_all_orders(p.get("symbol"))
                await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data={"canceled": cnt})

            if act == "CLOSE_POSITION":
                price_map = self._price_map_decimal()
                if p.get("closeAll"):
                    results = await self.broker.close_all_positions(price_map, "一键全平")
                    self.live_extremes.clear()
                    self.last_oi_check_mono.clear()
                    self._today_pnl_dirty = True
                    await self._publish_account_snapshot(force=True)
                    return BusReply(cmd.cmd_id, True, data={"closed": sum(1 for r in results if r.ok)})
                if not p.get("symbol"):
                    return BusReply(
                        cmd.cmd_id, False, error_code="INVALID_REQUEST", error_message="平仓必须指定 symbol 或 closeAll=true"
                    )
                raw_sym = to_binance_symbol(str(p["symbol"]))
                mark = price_map.get(raw_sym)
                if mark is None or mark <= ZERO:
                    tk = await self.rest.fetch_ticker(raw_sym, "futures")
                    mark = D(tk["last"])
                res = await self.broker.close_position(raw_sym, mark, "手动平仓", ONE, p.get("side"))
                if res.ok:
                    self.live_extremes.pop(raw_sym, None)
                    self.last_oi_check_mono.pop(raw_sym, None)
                    self._today_pnl_dirty = True
                await self._publish_account_snapshot(force=True)
                return BusReply(
                    cmd.cmd_id,
                    res.ok,
                    data={"orderId": res.order_id, "price": float(res.price)},
                    error_code="" if res.ok else "CLOSE_FAILED",
                    error_message="" if res.ok else res.message,
                )

            if act == "UPDATE_TP_SL":
                raw_sym = to_binance_symbol(str(p.get("symbol") or ""))
                if not raw_sym:
                    return BusReply(cmd.cmd_id, False, error_code="INVALID_REQUEST", error_message="缺少交易对 symbol")
                price_map = self._price_map_decimal()
                snap = await self.broker.fetch_account_snapshot(price_map, force=True)
                pos = snap["raw_positions"].get(raw_sym)
                if not pos:
                    return BusReply(cmd.cmd_id, False, error_code="NOT_FOUND", error_message=f"未找到 {raw_sym} 持仓")
                pos_side = str(pos["side"]).upper()
                ref_mark = D(pos.get("mark_price") or price_map.get(raw_sym) or pos.get("entry_price"))
                has_sl = p.get("stopLoss") is not None
                has_tp = p.get("takeProfit") is not None
                sl_in = D(p["stopLoss"]) if has_sl else None
                tp_in = D(p["takeProfit"]) if has_tp else None

                if ref_mark > ZERO:
                    if sl_in is not None and sl_in > ZERO:
                        if pos_side == "LONG" and sl_in >= ref_mark:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做多止损价必须低于当前标记价")
                        if pos_side == "SHORT" and sl_in <= ref_mark:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做空止损价必须高于当前标记价")
                    if tp_in is not None and tp_in > ZERO:
                        if pos_side == "LONG" and tp_in <= ref_mark:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做多止盈价必须高于当前标记价")
                        if pos_side == "SHORT" and tp_in >= ref_mark:
                            return BusReply(cmd.cmd_id, False, error_code="INVALID_PROTECTION", error_message="做空止盈价必须低于当前标记价")

                if has_sl or has_tp:
                    prot = await self.broker.set_protection_orders(
                        raw_sym,
                        pos_side,
                        D(pos["qty"]),
                        sl_in,
                        tp_in,
                        old_stop_order_id=str(pos.get("stop_order_id") or "") or None,
                        old_tp_order_id=str(pos.get("take_profit_order_id") or "") or None,
                    )
                    if not prot.ok:
                        return BusReply(cmd.cmd_id, False, error_code="PROTECTION_FAILED", error_message=prot.message)
                updates: dict[str, Any] = {}
                if sl_in is not None:
                    updates["stop_loss"] = str(sl_in)
                if tp_in is not None:
                    updates["take_profit"] = str(tp_in)
                if updates:
                    await self.broker.update_position_fields(raw_sym, updates)
                await self._emit_log("INFO", f"已更新 {raw_sym} 止损={sl_in} 止盈={tp_in}", symbol=raw_sym)
                dto = await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data=dto)

            if act == "STRATEGY_CONTROL":
                ctrl = str(p["action"]).upper()
                strat_id = p.get("strategyId")
                if ctrl == "START":
                    if self.risk_state.get("system_halted"):
                        return BusReply(cmd.cmd_id, False, error_code="RISK_HALTED", error_message="系统处于 Kill Switch 熔断停机状态，请先解除")
                    if strat_id == "s1_donchian":
                        self.config.enable_s1_donchian = True
                    elif strat_id == "s2a_squeeze_long":
                        self.config.enable_s2a_squeeze_long = True
                    elif strat_id == "s2b_exhaustion_short":
                        self.config.enable_s2b_exhaustion_short = True
                    if not (
                        self.config.enable_s1_donchian
                        or self.config.enable_s2a_squeeze_long
                        or self.config.enable_s2b_exhaustion_short
                    ):
                        return BusReply(cmd.cmd_id, False, error_code="NO_STRATEGY", error_message="请至少开启一个策略")
                    await self.repo.save_bot_config(self.config, source="engine_control")
                    self.running = True
                    await self.repo.set_state("engine_running", True)
                    await self._emit_log("INFO", f"已启动策略运行 ({strat_id or 'ALL'})")
                elif ctrl == "PAUSE":
                    if strat_id == "s1_donchian":
                        self.config.enable_s1_donchian = False
                        await self.repo.save_bot_config(self.config, source="engine_control")
                    elif strat_id == "s2a_squeeze_long":
                        self.config.enable_s2a_squeeze_long = False
                        await self.repo.save_bot_config(self.config, source="engine_control")
                    elif strat_id == "s2b_exhaustion_short":
                        self.config.enable_s2b_exhaustion_short = False
                        await self.repo.save_bot_config(self.config, source="engine_control")
                    else:
                        self.running = False
                        await self.repo.set_state("engine_running", False)
                    await self._emit_log("INFO", f"已暂停策略 ({strat_id or 'ALL'})")
                elif ctrl == "KILL_ALL":
                    await self._trigger_kill_switch("人工触发全局 Kill Switch")
                elif ctrl == "RESUME_HALT":
                    snap = await self.broker.fetch_account_snapshot(self._price_map_decimal(), force=True)
                    eq = float(snap["total_equity"]) or self.config.paper_initial_usdt
                    self.risk_state = {
                        "peak_equity": eq,
                        "daily_start_equity": eq,
                        "daily_utc_date": self._utc_date_str(),
                        "daily_loss_pct": 0.0,
                        "drawdown_pct": 0.0,
                        "daily_breaker_active": False,
                        "system_halted": False,
                        "halt_reason": "",
                        "kill_switch_triggered": False,
                    }
                    await self._save_risk_state()
                    await self._emit_log("INFO", f"已人工解除熔断，净值峰值重置为 {eq:.2f} USDT")
                elif ctrl == "SCAN_ONCE":
                    await self._scan_once(force=True)
                    dto = await self._publish_account_snapshot(force=True)
                    return BusReply(cmd.cmd_id, True, data=dto)
                dto = await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data=dto)

            if act == "UPDATE_SETTINGS":
                new_cfg = BotConfig.model_validate(p["config"])
                new_env = await asyncio.to_thread(self._load_env)
                need_reinit = (
                    new_cfg.mode.upper() != self.mode
                    or new_env.effective_proxy != self.env.effective_proxy
                    or new_env.active_credentials(new_cfg.mode) != self.env.active_credentials(self.mode)
                )
                self.s2_pool_cache = []
                self.s2_pool_updated_mono = 0.0
                if need_reinit:
                    await self._reinit_runtime(new_cfg, new_env)
                else:
                    self.config = new_cfg
                    self.env = new_env
                    await self._sync_watchlist_from_repo()
                    await self._load_active_s1_profile()
                    if isinstance(self.broker, PaperBroker):
                        self.broker.update_params(
                            initial_usdt=new_cfg.paper_initial_usdt,
                            fee_rate=new_cfg.fee_rate,
                            slippage_rate=new_cfg.slippage_rate,
                            leverage=new_cfg.leverage,
                        )
                    elif isinstance(self.broker, BinanceBroker):
                        self.broker.update_leverage(new_cfg.leverage)
                    if self.market_ws is not None:
                        self.market_ws.update_watchlist(self.config.watchlist)
                    if p.get("webhookUrl") is not None:
                        self.notifier.update_webhook(str(p["webhookUrl"]))
                dto = await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data=dto)

            if act == "UPDATE_WATCHLIST":
                existing_items = list(self.config.watchlist or [])
                if p.get("tags") is not None:
                    new_tags = validate_watchlist_tags(p.get("tags"))
                    self.config.watchlist_tags = new_tags
                valid_tag_ids = {t["id"] for t in (self.config.watchlist_tags or [])}
                if p.get("items") is not None:
                    existing_items = validate_watchlist(p.get("items"), valid_tag_ids=valid_tag_ids)

                if p.get("groups") is not None:
                    new_groups = validate_watchlist_groups(p.get("groups"))
                    new_items = flatten_watchlist_groups(new_groups, existing_items=existing_items)
                    self.config.watchlist_groups = new_groups
                    self.config.watchlist = new_items
                else:
                    new_items = existing_items
                    self.config.watchlist = new_items
                    self.config.watchlist_groups = migrate_watchlist_to_groups(
                        new_items, self.config.watchlist_tags or []
                    )
                if not p.get("persisted") and self.repo.is_connected:
                    await self.repo.save_watchlist_state(
                        items=self.config.watchlist,
                        tags=self.config.watchlist_tags or [],
                        groups=self.config.watchlist_groups or [],
                    )
                if self.market_ws is not None:
                    self.market_ws.update_watchlist(new_items)
                dto = await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data=dto)

            if act == "SUBSCRIBE_CHANNEL":
                if self.market_ws is not None:
                    self.market_ws.subscribe_kline(
                        str(p["symbol"]), str(p["interval"]), str(p.get("market") or "futures")
                    )
                return BusReply(cmd.cmd_id, True)

            if act == "UNSUBSCRIBE_CHANNEL":
                if self.market_ws is not None:
                    self.market_ws.unsubscribe_kline(
                        str(p["symbol"]), str(p["interval"]), str(p.get("market") or "futures")
                    )
                return BusReply(cmd.cmd_id, True)

            if act == "ACTIVATE_PROFILE":
                pid = str(p.get("profileId") or "").strip()
                prev_tf = self._s1_timeframe
                if pid:
                    try:
                        doc = await self.profile_store.load_and_verify_profile(pid)
                    except ProfileTamperedError as exc:
                        await self._emit_risk_alert("PROFILE_TAMPERED", "CRITICAL", f"拒绝激活被篡改的参数包：{exc}")
                        return BusReply(cmd.cmd_id, False, error_code="PROFILE_TAMPERED", error_message=str(exc))
                    except (FileNotFoundError, ValueError) as exc:
                        return BusReply(cmd.cmd_id, False, error_code="PROFILE_INVALID", error_message=str(exc))
                    self.config.active_s1_profile_id = pid
                    self._s1_params = S1Params(**(doc.get("params") or {}))
                    self._s1_baseline = dict(doc.get("oosBaseline") or {})
                    next_tf = "4h" if str(self._s1_baseline.get("timeframe") or "1h") == "4h" else "1h"
                else:
                    self.config.active_s1_profile_id = None
                    self._s1_params = S1Params()
                    self._s1_baseline = {}
                    next_tf = "1h"
                if next_tf != prev_tf:
                    self._s1_timeframe = next_tf
                    self.last_s1_hour_key = -1
                    self.last_s1_trail_hour_key = -1
                if not p.get("persisted"):
                    await self.repo.save_bot_config(self.config, source="activate_profile")
                if self.drift_monitor is not None:
                    self.drift_monitor.update_baseline(self._s1_baseline)
                    await self.drift_monitor.reset()
                await self._emit_log(
                    "INFO",
                    f"已校验并激活策略一参数包: {self.config.active_s1_profile_id or 'DEFAULT'} ({self._s1_timeframe})",
                )
                return BusReply(
                    cmd.cmd_id,
                    True,
                    data={"activeProfileId": self.config.active_s1_profile_id, "timeframe": self._s1_timeframe},
                )

            if act == "RESET_DRIFT":
                if self.drift_monitor is not None:
                    st_after = await self.drift_monitor.reset()
                    await self._emit_log("INFO", "已人工重置实盘退化监控状态为 NORMAL")
                    return BusReply(cmd.cmd_id, True, data=st_after)
                return BusReply(cmd.cmd_id, True, data={"level": "NORMAL", "riskScale": 1.0})

            if act == "RESET_PAPER" and isinstance(self.broker, PaperBroker):
                await self.broker.reset(self.config.paper_initial_usdt)
                self.live_extremes.clear()
                self.last_oi_check_mono.clear()
                self.cooldowns.clear()
                await self.repo.set_state(self._cooldowns_key(), {})
                self.running = False
                await self.repo.set_state("engine_running", False)
                self.risk_state = {
                    "peak_equity": self.config.paper_initial_usdt,
                    "daily_start_equity": self.config.paper_initial_usdt,
                    "daily_utc_date": self._utc_date_str(),
                    "daily_loss_pct": 0.0,
                    "drawdown_pct": 0.0,
                    "daily_breaker_active": False,
                    "system_halted": False,
                    "halt_reason": "",
                    "kill_switch_triggered": False,
                }
                await self._save_risk_state()
                self._today_pnl_dirty = True
                dto = await self._publish_account_snapshot(force=True)
                return BusReply(cmd.cmd_id, True, data=dto)

            return BusReply(cmd.cmd_id, False, error_code="UNKNOWN_CMD", error_message=f"未知指令: {act}")
        except Exception as exc:
            self._logger.exception("command_handler_error", action=act, error=str(exc))
            return BusReply(cmd.cmd_id, False, error_code="ENGINE_ERROR", error_message=str(exc))
