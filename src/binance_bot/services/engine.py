import json
import math
import queue
import threading
import time
from dataclasses import asdict
from datetime import datetime, timezone

from binance_bot.config import (
    ALLOWED_STRATEGIES,
    ALLOWED_TIMEFRAMES,
    MAX_WATCHLIST_SIZE,
    BotConfig,
    format_display_symbol,
    load_config,
    load_env_credentials,
    normalize_market,
    normalize_symbol,
    order_symbol_label,
    save_config,
    symbol_key,
    to_binance_symbol,
    validate_config,
    validate_watchlist,
)
from binance_bot.core.backtest import simulate_s1_backtest, simulate_s2_backtest
from binance_bot.core.risk import check_entry_risk, evaluate_drawdown_guards
from binance_bot.core.strategy import (
    S1_COOLDOWN_MS,
    S2B_COOLDOWN_MS,
    compute_chart_indicators,
    evaluate_position_exit,
    evaluate_s1_entry,
    evaluate_s1_trailing_sl,
    evaluate_s2a_entry,
    evaluate_s2b_entry,
)
from binance_bot.infra.exchange import BinanceFuturesClient
from binance_bot.infra.logger import get_logger
from binance_bot.infra.storage import Storage
from binance_bot.infra.ws_stream import BinanceMarketStream

CHART_CANDLE_LIMIT = 300


class TradingEngine:
    """双策略自动交易核心引擎：管理 WS 实时流、多币池扫描、以损定仓风控与 SSE 广播。"""

    def __init__(
        self,
        storage: Storage,
        config: BotConfig | None = None,
        enable_stream: bool = True,
    ) -> None:
        self.storage = storage
        self.config = config or load_config()
        self.exchange = BinanceFuturesClient(
            mode=self.config.mode,
            storage=self.storage,
            paper_initial_usdt=self.config.paper_initial_usdt,
            fee_rate=self.config.fee_rate,
            slippage_rate=self.config.slippage_rate,
            market=self.config.market,
        )
        self._logger = get_logger("engine")

        self._state_lock = threading.Lock()
        self._trade_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._trade_wakeup = threading.Event()
        self._thread: threading.Thread | None = None

        self._sse_lock = threading.Lock()
        self._sse_subscribers: set[queue.Queue] = set()
        self._last_tick_emit: dict[str, float] = {}
        self._last_mark_emit: float = 0.0

        self.running = False
        self.last_tick_at: str | None = None
        self.last_error: str | None = None
        self.last_snapshot_at: float = 0.0

        self.cached_candles: list[dict] = []
        self.cached_indicators: dict[str, list[float | None]] = {}
        self.cached_ticker: dict = {}
        self.cached_account: dict = {}
        self.watchlist_quotes: dict[str, dict] = {}
        self.mark_prices: dict[str, dict] = {}
        self._raw_symbol_map: dict[tuple[str, str], str] = {}
        self.ws_status: dict = {
            "spot": "idle",
            "futures": "idle",
            "connected": False,
            "all_connected": False,
            "error": None,
        }

        self._last_s1_hour_key: int = -1
        self._last_s2_quarter_key: int = -1
        self._s2_pool_cache: list[str] = []
        self._s2_pool_updated_at: float = 0.0
        self._live_extremes: dict[str, dict] = {}
        self._last_oi_check_at: dict[str, float] = {}
        self.last_scan_summary: dict = {
            "last_scan_at": None,
            "s1_pool_count": len(self.config.s1_pool),
            "s2_pool_count": 0,
            "note": "尚未扫描",
        }

        self.risk_state: dict = self._load_risk_state()
        self.cooldowns: dict[str, int] = self._load_cooldowns()
        self._rebuild_symbol_map(self.config)

        self.ws_stream: BinanceMarketStream | None = None
        if enable_stream:
            self.ws_stream = BinanceMarketStream(
                on_trade=self._on_ws_trade,
                on_ticker=self._on_ws_ticker,
                on_kline=self._on_ws_kline,
                on_status=self._on_ws_status,
                on_mark_prices=self._on_ws_mark_prices,
            )
            self.ws_stream.start(
                watchlist=self.config.watchlist,
                active_symbol=self.config.symbol,
                active_market=self.config.market,
                timeframe=self.config.timeframe,
            )

        self._log(
            "INFO",
            f"双策略交易引擎初始化完成（模拟盘 {self.config.paper_initial_usdt:.0f}U / {self.config.leverage}x 逐仓）",
        )

    @staticmethod
    def _now_ms_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    @staticmethod
    def _utc_date_str() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    @staticmethod
    def _closed_bar_idx(candles: list[dict], interval_ms: int, now_ms: int) -> int:
        if not candles:
            return -1
        if int(candles[-1]["ts"]) + interval_ms <= now_ms:
            return len(candles) - 1
        return len(candles) - 2

    @staticmethod
    def _to_finite_float(value, name: str) -> float:
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} 必须是数字") from exc
        if not math.isfinite(num):
            raise ValueError(f"{name} 数值无效")
        return num

    def _load_risk_state(self) -> dict:
        saved = self.storage.get_state("risk_state")
        base = {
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
        if isinstance(saved, dict):
            base.update(saved)
        return base

    def _save_risk_state(self, state: dict) -> None:
        self.storage.set_state("risk_state", state)

    def _load_cooldowns(self) -> dict[str, int]:
        saved = self.storage.get_state("cooldowns")
        if not isinstance(saved, dict):
            return {}
        now_ms = int(time.time() * 1000)
        return {str(k): int(v) for k, v in saved.items() if int(v) > now_ms}

    def _save_cooldowns(self, cooldowns: dict[str, int]) -> None:
        now_ms = int(time.time() * 1000)
        cleaned = {k: int(v) for k, v in cooldowns.items() if int(v) > now_ms}
        self.cooldowns = cleaned
        self.storage.set_state("cooldowns", cleaned)

    def _log(self, level: str, message: str) -> None:
        lvl = level.upper()
        self.storage.add_log(lvl, message)
        if lvl == "ERROR":
            self._logger.error(message)
        elif lvl == "WARN":
            self._logger.warning(message)
        else:
            self._logger.info(message)

    def shutdown(self) -> None:
        """优雅停止交易线程、WS 行情流、SSE 订阅与数据库连接。"""
        self.stop()
        if self.ws_stream is not None:
            self.ws_stream.stop()
        with self._sse_lock:
            subscribers = list(self._sse_subscribers)
            self._sse_subscribers.clear()
        for q in subscribers:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
        self.storage.close()

    def _rebuild_symbol_map(self, cfg: BotConfig) -> None:
        mapping: dict[tuple[str, str], str] = {}
        for item in cfg.watchlist:
            mkt = normalize_market(item["market"])
            sym = normalize_symbol(item["symbol"])
            mapping[(mkt, to_binance_symbol(sym))] = sym
        mapping[(normalize_market(cfg.market), to_binance_symbol(cfg.symbol))] = normalize_symbol(
            cfg.symbol
        )
        self._raw_symbol_map = mapping

    def _sync_stream_subscriptions(self, cfg: BotConfig) -> None:
        if self.ws_stream is not None:
            self.ws_stream.update_subscriptions(
                watchlist=cfg.watchlist,
                active_symbol=cfg.symbol,
                active_market=cfg.market,
                timeframe=cfg.timeframe,
            )

    def _build_price_map(self, extra_prices: dict[str, float] | None = None) -> dict[str, float]:
        price_map: dict[str, float] = {}
        with self._state_lock:
            for raw_sym, info in self.mark_prices.items():
                mp = float(info.get("mark_price") or 0.0)
                if mp > 0:
                    price_map[raw_sym] = mp
            for item in self.config.watchlist:
                if item["market"] != "futures":
                    continue
                key = symbol_key(item["symbol"], "futures")
                p = float((self.watchlist_quotes.get(key) or {}).get("price") or 0.0)
                if p > 0:
                    price_map[to_binance_symbol(item["symbol"])] = p
            if self.config.market == "futures":
                active_last = float(self.cached_ticker.get("last") or 0.0)
                if active_last > 0:
                    price_map[to_binance_symbol(self.config.symbol)] = active_last
        if extra_prices:
            for k, v in extra_prices.items():
                if v and v > 0:
                    price_map[str(k).upper()] = float(v)
        return price_map

    def _indicator_tail(self, idx: int) -> dict[str, float | None]:
        ind = self.cached_indicators
        if not ind:
            return {}
        out: dict[str, float | None] = {}
        for key in ("ema200", "dc20_high", "dc20_low", "dc10_high", "dc10_low", "atr14", "adx14"):
            series = ind.get(key)
            out[key] = series[idx] if series and -len(series) <= idx < len(series) else None
        return out

    def _build_watchlist_payload(
        self, cfg: BotConfig, quotes: dict[str, dict]
    ) -> list[dict]:
        items: list[dict] = []
        for item in cfg.watchlist:
            sym = item["symbol"]
            mkt = item["market"]
            key = symbol_key(sym, mkt)
            q = quotes.get(key) or {}
            items.append(
                {
                    "key": key,
                    "symbol": sym,
                    "display_symbol": format_display_symbol(sym, mkt),
                    "raw_symbol": to_binance_symbol(sym),
                    "market": mkt,
                    "label": item.get("label") or "",
                    "price": q.get("price"),
                    "change_pct": q.get("change_pct"),
                    "high": q.get("high"),
                    "low": q.get("low"),
                    "volume": q.get("volume"),
                    "updated_ms": q.get("updated_ms"),
                    "active": (sym == cfg.symbol and mkt == cfg.market),
                }
            )
        return items

    def subscribe_events(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._sse_lock:
            self._sse_subscribers.add(q)
        return q

    def unsubscribe_events(self, q: queue.Queue) -> None:
        with self._sse_lock:
            self._sse_subscribers.discard(q)

    def _publish_event(self, event_type: str, payload: dict) -> None:
        with self._sse_lock:
            subscribers = list(self._sse_subscribers)
        if not subscribers:
            return
        frame = f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        for q in subscribers:
            try:
                q.put_nowait(frame)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    pass

    def _broadcast_full_state(self) -> None:
        with self._sse_lock:
            if not self._sse_subscribers:
                return
        self._publish_event("state", self.get_dashboard_state(force_refresh=False))

    def _on_ws_trade(self, market: str, raw_symbol: str, price: float, event_ts: int) -> None:
        emit_payload = None
        with self._state_lock:
            cfg = self.config
            symbol = self._raw_symbol_map.get((market, raw_symbol))
            if not symbol:
                return

            key = symbol_key(symbol, market)
            quote = self.watchlist_quotes.setdefault(key, {})
            quote["price"] = price
            quote["updated_ms"] = event_ts

            is_active = (market == cfg.market and symbol == cfg.symbol)
            active_candle = None
            tick_time_str = None

            if is_active:
                self.cached_ticker["last"] = price
                self.cached_ticker["event_ms"] = event_ts
                tick_time_str = self._now_ms_str()
                self.last_tick_at = tick_time_str
                if self.cached_candles:
                    last_bar = self.cached_candles[-1]
                    new_last = {
                        **last_bar,
                        "close": price,
                        "high": price if price > last_bar["high"] else last_bar["high"],
                        "low": price if price < last_bar["low"] else last_bar["low"],
                    }
                    self.cached_candles[-1] = new_last
                    active_candle = {**new_last, **self._indicator_tail(-1)}

            now_mono = time.monotonic()
            last_emit = self._last_tick_emit.get(key, 0.0)
            if now_mono - last_emit >= 0.05:
                self._last_tick_emit[key] = now_mono
                emit_payload = {
                    "key": key,
                    "symbol": symbol,
                    "market": market,
                    "price": price,
                    "change_pct": quote.get("change_pct"),
                    "event_ms": event_ts,
                    "is_active": is_active,
                }
                if is_active:
                    emit_payload["last_tick_at"] = tick_time_str
                    if active_candle is not None:
                        emit_payload["candle"] = active_candle

        if emit_payload is not None:
            self._publish_event("tick", emit_payload)

    def _on_ws_ticker(self, market: str, raw_symbol: str, ticker: dict, event_ts: int) -> None:
        with self._state_lock:
            cfg = self.config
            symbol = self._raw_symbol_map.get((market, raw_symbol))
            if not symbol:
                return

            key = symbol_key(symbol, market)
            price = ticker.get("last") or 0.0
            quote = self.watchlist_quotes.setdefault(key, {})
            if price > 0:
                quote["price"] = price
            quote["change_pct"] = ticker.get("change_pct")
            quote["high"] = ticker.get("high")
            quote["low"] = ticker.get("low")
            quote["volume"] = ticker.get("volume")
            quote["updated_ms"] = event_ts

            is_active = (market == cfg.market and symbol == cfg.symbol)
            if is_active:
                self.cached_ticker.update(
                    {
                        "last": price or self.cached_ticker.get("last", 0.0),
                        "bid": ticker.get("bid", 0.0),
                        "ask": ticker.get("ask", 0.0),
                        "change_pct": ticker.get("change_pct", 0.0),
                        "high": ticker.get("high", 0.0),
                        "low": ticker.get("low", 0.0),
                        "volume": ticker.get("volume", 0.0),
                        "event_ms": event_ts,
                    }
                )

            payload = {
                "key": key,
                "symbol": symbol,
                "market": market,
                "price": quote.get("price"),
                "change_pct": quote.get("change_pct"),
                "high": quote.get("high"),
                "low": quote.get("low"),
                "volume": quote.get("volume"),
                "updated_ms": event_ts,
                "is_active": is_active,
            }

        self._publish_event("quote", payload)

    def _on_ws_kline(
        self,
        market: str,
        raw_symbol: str,
        interval: str,
        candle: dict,
        is_closed: bool,
        event_ts: int,
    ) -> None:
        with self._state_lock:
            cfg = self.config
            symbol = self._raw_symbol_map.get((market, raw_symbol))
            if not symbol or market != cfg.market or symbol != cfg.symbol or interval != cfg.timeframe:
                return
            if len(self.cached_candles) < 2:
                return

            last_ts = int(self.cached_candles[-1]["ts"])
            bar_ts = int(candle["ts"])
            appended = False
            if bar_ts == last_ts:
                self.cached_candles[-1] = candle
            elif bar_ts > last_ts:
                self.cached_candles.append(candle)
                appended = True
                if len(self.cached_candles) > CHART_CANDLE_LIMIT:
                    self.cached_candles = self.cached_candles[-CHART_CANDLE_LIMIT:]
            else:
                return

            if appended or is_closed:
                self.cached_indicators = compute_chart_indicators(self.cached_candles)

            merged_bar = {**self.cached_candles[-1], **self._indicator_tail(-1)}
            tick_time_str = self._now_ms_str()
            self.last_tick_at = tick_time_str
            payload = {
                "key": symbol_key(symbol, market),
                "symbol": symbol,
                "market": market,
                "timeframe": interval,
                "candle": merged_bar,
                "is_closed": is_closed,
                "last_tick_at": tick_time_str,
                "event_ms": event_ts,
            }

        self._publish_event("kline", payload)

    def _on_ws_mark_prices(self, items: list[dict]) -> None:
        should_wakeup = False
        emit_mark = None
        now_ms = int(time.time() * 1000)

        with self._state_lock:
            for item in items:
                raw_sym = item["symbol"]
                mp = float(item.get("mark_price") or 0.0)
                if mp > 0:
                    self.mark_prices[raw_sym] = {
                        "mark_price": mp,
                        "funding_rate": float(item.get("funding_rate") or 0.0),
                        "next_funding_ms": int(item.get("next_funding_ms") or 0),
                        "updated_ms": int(item.get("event_ms") or now_ms),
                    }

            cfg = self.config
            positions = self.cached_account.get("positions") or []
            live_account = None
            risk_preview = None
            if positions:
                wallet_bal = float(self.cached_account.get("wallet_balance") or 0.0)
                avail_margin = float(self.cached_account.get("available_margin") or 0.0)
                total_upnl = 0.0
                live_positions = []
                for pos in positions:
                    sym = pos["symbol"]
                    mp_info = self.mark_prices.get(sym)
                    mark = float(mp_info["mark_price"]) if mp_info else float(pos.get("mark_price") or pos["entry_price"])
                    entry = float(pos["entry_price"])
                    qty = float(pos["qty"])
                    margin = float(pos.get("margin") or 0.0)
                    side = pos["side"]
                    strategy = str(pos.get("strategy") or "")
                    upnl = (mark - entry) * qty if side == "LONG" else (entry - mark) * qty
                    upnl_pct = (upnl / margin * 100.0) if margin > 0 else 0.0
                    total_upnl += upnl

                    ext = self._live_extremes.get(sym)
                    if ext is None:
                        ext = {
                            "peak_price": max(float(pos.get("peak_price") or entry), mark),
                            "trough_price": min(float(pos.get("trough_price") or entry), mark),
                            "trailing_activated": bool(pos.get("trailing_activated")),
                        }
                        self._live_extremes[sym] = ext
                    else:
                        ext["peak_price"] = max(float(ext["peak_price"]), float(pos.get("peak_price") or entry), mark)
                        ext["trough_price"] = min(float(ext["trough_price"]), float(pos.get("trough_price") or entry), mark)
                        ext["trailing_activated"] = bool(ext["trailing_activated"] or pos.get("trailing_activated"))

                    act = float(pos.get("trailing_activation") or 0.0)
                    if not ext["trailing_activated"] and act > 0:
                        if side == "LONG" and ext["peak_price"] >= act:
                            ext["trailing_activated"] = True
                        elif (
                            side == "SHORT"
                            and (strategy != "s2b_exhaustion_short" or pos.get("partial_closed"))
                            and ext["trough_price"] <= act
                        ):
                            ext["trailing_activated"] = True

                    if self.running:
                        pos_view = {**pos, **ext}
                        dec = evaluate_position_exit(pos_view, mark, now_ms)
                        if dec.action in ("CLOSE_ALL", "PARTIAL_CLOSE_50"):
                            should_wakeup = True

                    live_positions.append(
                        {
                            "symbol": sym,
                            "mark_price": mark,
                            "unrealized_pnl": upnl,
                            "unrealized_pnl_pct": upnl_pct,
                        }
                    )

                total_eq = wallet_bal + total_upnl
                peak = float(self.risk_state.get("peak_equity") or total_eq)
                daily_start = float(self.risk_state.get("daily_start_equity") or total_eq)
                drawdown_pct = max(0.0, (peak - total_eq) / peak * 100.0) if peak > 0 else 0.0
                daily_loss_pct = max(0.0, (daily_start - total_eq) / daily_start * 100.0) if daily_start > 0 else 0.0
                if self.running and peak > 0 and drawdown_pct >= cfg.max_drawdown_pct:
                    should_wakeup = True

                live_account = {
                    "total_equity": total_eq,
                    "available_margin": avail_margin,
                    "unrealized_pnl": total_upnl,
                    "positions": live_positions,
                }
                risk_preview = {
                    "daily_loss_pct": daily_loss_pct,
                    "drawdown_pct": drawdown_pct,
                }

            now_mono = time.monotonic()
            if now_mono - self._last_mark_emit >= 1.0:
                self._last_mark_emit = now_mono
                active_raw = to_binance_symbol(cfg.symbol)
                active_funding = self.mark_prices.get(active_raw) if cfg.market == "futures" else None
                emit_mark = {
                    "active_symbol": cfg.symbol,
                    "active_market": cfg.market,
                    "active_funding": dict(active_funding) if active_funding else None,
                    "account": live_account,
                    "risk_preview": risk_preview,
                }

        if should_wakeup:
            self._trade_wakeup.set()
        if emit_mark is not None:
            self._publish_event("mark", emit_mark)

    def _on_ws_status(self, status: dict) -> None:
        with self._state_lock:
            self.ws_status = dict(status)
        self._publish_event("ws_status", dict(status))

    def start(self) -> dict:
        with self._state_lock:
            if self.running and self._thread and self._thread.is_alive():
                return {"running": True, "message": "机器人已在运行中"}
            if self.risk_state.get("system_halted"):
                raise ValueError("系统处于 Kill Switch 熔断停机状态，请先人工解除后再启动")
            if not (
                self.config.enable_s1_donchian
                or self.config.enable_s2a_squeeze_long
                or self.config.enable_s2b_exhaustion_short
            ):
                raise ValueError("请至少开启一个策略后再启动自动交易")

            self._stop_event.clear()
            self._trade_wakeup.clear()
            self.running = True
            self._thread = threading.Thread(target=self._loop, name="trading-loop", daemon=True)
            self._thread.start()

        self._log(
            "INFO",
            f"启动双策略引擎 (S1={self.config.enable_s1_donchian}, 2A={self.config.enable_s2a_squeeze_long}, 2B={self.config.enable_s2b_exhaustion_short})",
        )
        self._broadcast_full_state()
        return {"running": True}

    def stop(self) -> dict:
        with self._state_lock:
            was_running = self.running
            self.running = False
            self._stop_event.set()
            self._trade_wakeup.set()
            thread = self._thread

        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=3.0)

        if was_running:
            self._log("INFO", "已停止双策略自动交易循环")
            self._broadcast_full_state()
        return {"running": False}

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once(force_scan=False)
            except Exception as exc:
                msg = f"后台循环异常: {exc}"
                with self._state_lock:
                    self.last_error = msg
                self._log("ERROR", msg)
                self._broadcast_full_state()
            self._trade_wakeup.wait(timeout=self.config.poll_interval_sec)
            self._trade_wakeup.clear()

    def _seed_other_watchlist_quotes(self, cfg: BotConfig) -> None:
        active_key = symbol_key(cfg.symbol, cfg.market)
        for item in cfg.watchlist:
            sym = item["symbol"]
            mkt = item["market"]
            key = symbol_key(sym, mkt)
            if key == active_key:
                continue
            with self._state_lock:
                if (self.watchlist_quotes.get(key) or {}).get("price"):
                    continue
            try:
                ticker = self.exchange.fetch_ticker(sym, market=mkt)
                payload = None
                with self._state_lock:
                    existing = self.watchlist_quotes.get(key) or {}
                    if not existing.get("price"):
                        event_ms = int(time.time() * 1000)
                        self.watchlist_quotes[key] = {
                            "price": ticker.get("last"),
                            "change_pct": ticker.get("change_pct"),
                            "high": ticker.get("high"),
                            "low": ticker.get("low"),
                            "volume": ticker.get("volume"),
                            "updated_ms": event_ms,
                        }
                        payload = {
                            "key": key,
                            "symbol": sym,
                            "market": mkt,
                            "price": ticker.get("last"),
                            "change_pct": ticker.get("change_pct"),
                            "high": ticker.get("high"),
                            "low": ticker.get("low"),
                            "volume": ticker.get("volume"),
                            "updated_ms": event_ms,
                            "is_active": False,
                        }
                if payload is not None:
                    self._publish_event("quote", payload)
            except Exception as exc:
                self._logger.warning("预拉取 %s (%s) 行情失败: %s", sym, mkt, exc)

    def refresh_market(self) -> None:
        cfg = self.config
        candles = self.exchange.fetch_ohlcv(
            cfg.symbol, cfg.timeframe, limit=CHART_CANDLE_LIMIT, market=cfg.market
        )
        ticker = self.exchange.fetch_ticker(cfg.symbol, market=cfg.market)

        if cfg.market == "futures":
            raw_sym = to_binance_symbol(cfg.symbol)
            if raw_sym not in self.mark_prices:
                try:
                    pm = self.exchange.fetch_premium_index(raw_sym)
                    if pm:
                        with self._state_lock:
                            self.mark_prices[raw_sym] = {
                                "mark_price": pm[0]["mark_price"],
                                "funding_rate": pm[0]["funding_rate"],
                                "next_funding_ms": pm[0]["next_funding_ms"],
                                "updated_ms": int(time.time() * 1000),
                            }
                except Exception as exc:
                    self._logger.warning("拉取 %s 资金费率失败: %s", raw_sym, exc)

        acquired = self._trade_lock.acquire(blocking=False)
        account = None
        new_risk = None
        try:
            if acquired:
                price_map = self._build_price_map()
                account = self.exchange.get_futures_account_summary(price_map)
                new_risk = evaluate_drawdown_guards(
                    cfg, self.risk_state, account["total_equity"], self._utc_date_str()
                )
                self._save_risk_state(new_risk)

                now_ts = datetime.now().timestamp()
                if now_ts - self.last_snapshot_at >= 60.0:
                    self.storage.add_equity_snapshot(
                        mode="paper",
                        symbol="PORTFOLIO",
                        usdt_balance=account["available_margin"],
                        base_balance=len(account["positions"]),
                        price=float(ticker.get("last") or 0.0),
                        total_equity=account["total_equity"],
                    )
                    self.last_snapshot_at = now_ts

            active_key = symbol_key(cfg.symbol, cfg.market)
            with self._state_lock:
                if (
                    self.config.symbol != cfg.symbol
                    or self.config.market != cfg.market
                    or self.config.timeframe != cfg.timeframe
                ):
                    return

                merged_candles = list(candles)
                if self.cached_candles and merged_candles:
                    rest_last_ts = int(merged_candles[-1]["ts"])
                    newer_bars = [b for b in self.cached_candles if int(b["ts"]) >= rest_last_ts]
                    if newer_bars:
                        if int(newer_bars[0]["ts"]) == rest_last_ts:
                            merged_candles[-1] = newer_bars[0]
                            merged_candles.extend(newer_bars[1:])
                        else:
                            merged_candles.extend(newer_bars)
                        if len(merged_candles) > CHART_CANDLE_LIMIT:
                            merged_candles = merged_candles[-CHART_CANDLE_LIMIT:]

                self.cached_candles = merged_candles
                self.cached_indicators = compute_chart_indicators(merged_candles)

                prev_event_ms = self.cached_ticker.get("event_ms") or 0
                if (
                    self.ws_status.get(cfg.market) == "connected"
                    and prev_event_ms
                    and self.cached_ticker.get("last")
                ):
                    ticker["last"] = self.cached_ticker["last"]
                    ticker["event_ms"] = prev_event_ms

                self.cached_ticker = ticker
                if account is not None and new_risk is not None:
                    self.cached_account = account
                    self.risk_state = new_risk
                self.watchlist_quotes[active_key] = {
                    "price": ticker.get("last"),
                    "change_pct": ticker.get("change_pct"),
                    "high": ticker.get("high"),
                    "low": ticker.get("low"),
                    "volume": ticker.get("volume"),
                    "updated_ms": prev_event_ms or int(time.time() * 1000),
                }
                self.last_tick_at = self._now_ms_str()
                self.last_error = None
        finally:
            if acquired:
                self._trade_lock.release()

        threading.Thread(
            target=self._seed_other_watchlist_quotes,
            args=(cfg,),
            name="watchlist-seed",
            daemon=True,
        ).start()

    def _get_symbol_price(self, raw_sym: str, fallback: float = 0.0) -> float:
        with self._state_lock:
            mp = self.mark_prices.get(raw_sym)
            if mp and float(mp.get("mark_price") or 0.0) > 0:
                return float(mp["mark_price"])
        try:
            ticker = self.exchange.fetch_ticker(raw_sym, market="futures")
            return float(ticker.get("last") or fallback)
        except Exception:
            return fallback

    def _record_cooldown(self, strategy_group: str, raw_sym: str, side: str, duration_ms: int) -> None:
        expire_ms = int(time.time() * 1000) + duration_ms
        key = f"{strategy_group}:{raw_sym}:{side.upper()}"
        self.cooldowns[key] = expire_ms
        self._save_cooldowns(self.cooldowns)

    def _monitor_open_positions(self, cfg: BotConfig) -> bool:
        changed = False
        now_ms = int(time.time() * 1000)
        price_map = self._build_price_map()
        account = self.exchange.get_futures_account_summary(price_map)

        risk_state = evaluate_drawdown_guards(
            cfg, self.risk_state, account["total_equity"], self._utc_date_str()
        )
        if risk_state["kill_switch_triggered"]:
            halt_reason = (
                f"峰值回撤 {risk_state['drawdown_pct']:.2f}% 达 Kill Switch 阈值 {cfg.max_drawdown_pct:.1f}%"
            )
            self._log("ERROR", f"触发紧急熔断：{halt_reason}，正在全平所有持仓")
            for pos in list(account["positions"]):
                sym = pos["symbol"]
                mark = self._get_symbol_price(sym, float(pos["mark_price"]))
                try:
                    self.exchange.close_paper_position(sym, mark, "Kill Switch 熔断全平", 1.0)
                except Exception as exc:
                    self._log("ERROR", f"熔断平仓 {sym} 失败: {exc}")
                with self._state_lock:
                    self._live_extremes.pop(sym, None)
                    self._last_oi_check_at.pop(sym, None)
            risk_state["system_halted"] = True
            risk_state["halt_reason"] = halt_reason
            risk_state["kill_switch_triggered"] = False
            self._save_risk_state(risk_state)
            with self._state_lock:
                self.risk_state = risk_state
                self.running = False
                self._stop_event.set()
                self.cached_account = self.exchange.get_futures_account_summary(price_map)
            return True

        self._save_risk_state(risk_state)
        with self._state_lock:
            self.risk_state = risk_state

        for pos in list(account["positions"]):
            sym = pos["symbol"]
            mark = float(pos["mark_price"])
            if mark <= 0:
                continue

            with self._state_lock:
                ext = dict(self._live_extremes.get(sym) or {})

            updates: dict = {}
            stored_peak = float(pos.get("peak_price") or pos["entry_price"])
            stored_trough = float(pos.get("trough_price") or pos["entry_price"])
            peak_p = max(stored_peak, float(ext.get("peak_price") or pos["entry_price"]), mark)
            trough_p = min(stored_trough, float(ext.get("trough_price") or pos["entry_price"]), mark)
            if peak_p != float(pos.get("peak_price") or 0.0):
                updates["peak_price"] = peak_p
                pos["peak_price"] = peak_p
            if trough_p != float(pos.get("trough_price") or 0.0):
                updates["trough_price"] = trough_p
                pos["trough_price"] = trough_p

            act = float(pos.get("trailing_activation") or 0.0)
            ext_activated = bool(ext.get("trailing_activated"))
            if not pos.get("trailing_activated") and act > 0:
                if pos["side"] == "LONG" and (peak_p >= act or ext_activated):
                    updates["trailing_activated"] = True
                    pos["trailing_activated"] = True
                elif (
                    pos["side"] == "SHORT"
                    and (pos.get("strategy") != "s2b_exhaustion_short" or pos.get("partial_closed"))
                    and (trough_p <= act or ext_activated)
                ):
                    updates["trailing_activated"] = True
                    pos["trailing_activated"] = True

            current_oi = None
            if pos.get("strategy") == "s2a_squeeze_long":
                now_mono = time.monotonic()
                if now_mono - self._last_oi_check_at.get(sym, 0.0) >= 300.0:
                    self._last_oi_check_at[sym] = now_mono
                    try:
                        oi_rows = self.exchange.fetch_open_interest_hist(sym, period="5m", limit=12)
                        if oi_rows:
                            opened_ms = int(pos.get("opened_at_ms") or 0)
                            post_ois = [float(r["value"]) for r in oi_rows if int(r["ts"]) >= opened_ms]
                            if post_ois:
                                peak_oi = max(float(pos.get("peak_oi") or 0.0), max(post_ois))
                                if peak_oi != float(pos.get("peak_oi") or 0.0):
                                    updates["peak_oi"] = peak_oi
                                    pos["peak_oi"] = peak_oi
                            current_oi = float(oi_rows[-1]["value"])
                    except Exception as exc:
                        self._logger.warning("[2A] 巡检 %s OI 失败: %s", sym, exc)

            dec = evaluate_position_exit(pos, mark, now_ms, current_oi=current_oi)
            if dec.action == "CLOSE_ALL":
                order = self.exchange.close_paper_position(sym, mark, dec.reason, 1.0)
                with self._state_lock:
                    self._live_extremes.pop(sym, None)
                    self._last_oi_check_at.pop(sym, None)
                pnl_val = float(order.get("pnl") or 0.0)
                self._log("TRADE", f"平仓 {sym} {pos['side']} @ {order['price']:.4f} 净盈亏 {pnl_val:+.2f}U ({dec.reason})")
                if dec.is_stop_loss:
                    if pos["strategy"] == "s1_donchian":
                        self._record_cooldown("s1", sym, pos["side"], S1_COOLDOWN_MS)
                    elif pos["strategy"] == "s2b_exhaustion_short":
                        self._record_cooldown("s2b", sym, "SHORT", S2B_COOLDOWN_MS)
                changed = True
            elif dec.action == "PARTIAL_CLOSE_50":
                order = self.exchange.close_paper_position(sym, mark, dec.reason, 0.5)
                if dec.new_sl is not None:
                    updates["stop_loss"] = dec.new_sl
                if act > 0 and trough_p <= act:
                    updates["trailing_activated"] = True
                if updates:
                    self.exchange.update_paper_position(sym, updates)
                pnl_val = float(order.get("pnl") or 0.0)
                self._log("TRADE", f"分批止盈50% {sym} @ {order['price']:.4f} 净盈亏 {pnl_val:+.2f}U ({dec.reason})")
                changed = True
            elif updates:
                self.exchange.update_paper_position(sym, updates)

        account = self.exchange.get_futures_account_summary(self._build_price_map())
        if changed:
            risk_state = evaluate_drawdown_guards(
                cfg, self.risk_state, account["total_equity"], self._utc_date_str()
            )
            self._save_risk_state(risk_state)
        now_ts = datetime.now().timestamp()
        if now_ts - self.last_snapshot_at >= 60.0:
            self.storage.add_equity_snapshot(
                mode="paper",
                symbol="PORTFOLIO",
                usdt_balance=account["available_margin"],
                base_balance=len(account["positions"]),
                price=0.0,
                total_equity=account["total_equity"],
            )
            self.last_snapshot_at = now_ts

        with self._state_lock:
            if changed:
                self.risk_state = risk_state
            self.cached_account = account
            self.last_tick_at = self._now_ms_str()
        return changed

    def _build_s1_candidates(self, cfg: BotConfig, ticker_map: dict[str, dict]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for raw in cfg.s1_pool:
            sym = to_binance_symbol(raw)
            info = ticker_map.get(sym)
            if ticker_map and info is None:
                continue
            if info is not None and float(info.get("quote_volume") or 0.0) < cfg.s1_min_quote_volume:
                continue
            if sym not in seen:
                seen.add(sym)
                result.append(sym)
        if cfg.include_watchlist_in_scan:
            for item in cfg.watchlist:
                if item["market"] != "futures":
                    continue
                sym = to_binance_symbol(item["symbol"])
                if sym not in seen:
                    seen.add(sym)
                    result.append(sym)
        return result

    def _build_s2_candidates(self, cfg: BotConfig, all_tickers: list[dict]) -> list[str]:
        now_sec = time.monotonic()
        if self._s2_pool_cache and (now_sec - self._s2_pool_updated_at) < 300.0:
            pool = list(self._s2_pool_cache)
        else:
            eligible = [
                t
                for t in all_tickers
                if float(t.get("quote_volume") or 0.0) >= cfg.s2_min_quote_volume
            ]
            eligible.sort(key=lambda t: abs(float(t.get("change_pct") or 0.0)), reverse=True)
            pool = [t["symbol"] for t in eligible[:30]]
            self._s2_pool_cache = list(pool)
            self._s2_pool_updated_at = now_sec

        if cfg.include_watchlist_in_scan:
            seen = set(pool)
            for item in cfg.watchlist:
                if item["market"] != "futures":
                    continue
                sym = to_binance_symbol(item["symbol"])
                if sym not in seen:
                    seen.add(sym)
                    pool.append(sym)
        return pool

    def _scan_s1_pool(self, cfg: BotConfig, ticker_map: dict[str, dict], force: bool) -> tuple[bool, int]:
        if not cfg.enable_s1_donchian:
            return False, 0
        hour_key = int((time.time() - 15) // 3600)
        if not force and hour_key == self._last_s1_hour_key:
            return False, self.last_scan_summary.get("s1_pool_count", 0)
        self._last_s1_hour_key = hour_key

        candidates = self._build_s1_candidates(cfg, ticker_map)
        account = self.exchange.get_futures_account_summary(self._build_price_map())
        pos_map = account["position_map"]
        scan_syms = list(dict.fromkeys(candidates + [s for s, p in pos_map.items() if p.get("strategy") == "s1_donchian"]))

        changed = False
        now_ms = int(time.time() * 1000)

        for sym in scan_syms:
            if not force and self._stop_event.is_set():
                break
            pos = pos_map.get(sym)
            if pos is not None and pos.get("strategy") != "s1_donchian":
                continue
            if pos is None and (
                len(pos_map) >= cfg.max_concurrent_positions
                or self.risk_state.get("system_halted")
                or self.risk_state.get("daily_breaker_active")
            ):
                continue
            try:
                candles = self.exchange.fetch_ohlcv(sym, "1h", limit=250, market="futures")
                bar_idx = self._closed_bar_idx(candles, 3600_000, now_ms)
                if bar_idx < 200:
                    continue
                if pos is not None:
                    bar = candles[bar_idx]
                    if int(bar["ts"]) + 3600_000 <= int(pos.get("opened_at_ms") or 0):
                        continue
                    peak_p = max(float(pos.get("peak_price") or pos["entry_price"]), float(bar["high"]))
                    trough_p = min(float(pos.get("trough_price") or pos["entry_price"]), float(bar["low"]))
                    pos["peak_price"] = peak_p
                    pos["trough_price"] = trough_p
                    dec = evaluate_s1_trailing_sl(pos, candles, bar_idx=bar_idx)
                    updates = {"peak_price": peak_p, "trough_price": trough_p}
                    if dec.action == "UPDATE_SL" and dec.new_sl is not None:
                        updates["stop_loss"] = dec.new_sl
                        self._log("INFO", f"[S1] {sym} 止损移至 {dec.new_sl:.4f} ({dec.reason})")
                        changed = True
                    self.exchange.update_paper_position(sym, updates)
                    continue

                sig = evaluate_s1_entry(sym, candles, enable_short=cfg.s1_enable_short, bar_idx=bar_idx)
                if sig.action not in ("OPEN_LONG", "OPEN_SHORT"):
                    continue

                side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
                mp_info = self.mark_prices.get(sym) or {}
                ok, notional, _, msg = check_entry_risk(
                    cfg=cfg,
                    risk_state=self.risk_state,
                    positions=pos_map,
                    symbol=sym,
                    side=side,
                    entry_price=sig.entry_price,
                    stop_loss_price=sig.stop_loss,
                    total_equity=account["total_equity"],
                    available_margin=account["available_margin"],
                    now_ms=now_ms,
                    strategy_group="s1",
                    cooldowns=self.cooldowns,
                    funding_rate=mp_info.get("funding_rate"),
                    next_funding_ms=mp_info.get("next_funding_ms"),
                )
                if not ok:
                    self._log("WARN", f"[S1] {sym} {side} 被风控拦截: {msg}")
                    changed = True
                    continue

                order = self.exchange.open_paper_position(
                    symbol=sym,
                    side=side,
                    notional_usdt=notional,
                    current_price=sig.entry_price,
                    leverage=cfg.leverage,
                    stop_loss=sig.stop_loss,
                    strategy="s1_donchian",
                    reason=sig.reason,
                    meta=sig.meta,
                )
                self._log(
                    "TRADE",
                    f"[S1] 开{('多' if side == 'LONG' else '空')} {sym} 名义 {notional:.1f}U @ {order['price']:.4f} 止损 {sig.stop_loss:.4f}",
                )
                account = self.exchange.get_futures_account_summary(self._build_price_map())
                pos_map = account["position_map"]
                changed = True
            except Exception as exc:
                self._logger.warning("[S1] 扫描 %s 失败: %s", sym, exc)
            time.sleep(0.06)

        return changed, len(candidates)

    def _scan_s2_pool(
        self,
        cfg: BotConfig,
        all_tickers: list[dict],
        ticker_map: dict[str, dict],
        force: bool,
    ) -> tuple[bool, int]:
        if not (cfg.enable_s2a_squeeze_long or cfg.enable_s2b_exhaustion_short):
            return False, 0
        quarter_key = int((time.time() - 15) // 900)
        if not force and quarter_key == self._last_s2_quarter_key:
            return False, self.last_scan_summary.get("s2_pool_count", 0)
        self._last_s2_quarter_key = quarter_key

        candidates = self._build_s2_candidates(cfg, all_tickers)
        account = self.exchange.get_futures_account_summary(self._build_price_map())
        pos_map = account["position_map"]
        scan_syms = list(
            dict.fromkeys(candidates + [s for s, p in pos_map.items() if str(p.get("strategy", "")).startswith("s2")])
        )

        changed = False
        now_ms = int(time.time() * 1000)

        for sym in scan_syms:
            if not force and self._stop_event.is_set():
                break
            try:
                pos = pos_map.get(sym)
                if pos is not None and pos.get("strategy") == "s2a_squeeze_long":
                    self._last_oi_check_at[sym] = time.monotonic()
                    oi_rows = self.exchange.fetch_open_interest_hist(sym, period="5m", limit=12)
                    if oi_rows:
                        opened_ms = int(pos.get("opened_at_ms") or 0)
                        post_ois = [float(r["value"]) for r in oi_rows if int(r["ts"]) >= opened_ms]
                        old_peak_oi = float(pos.get("peak_oi") or 0.0)
                        peak_oi = max(old_peak_oi, max(post_ois)) if post_ois else old_peak_oi
                        latest_oi = float(oi_rows[-1]["value"])
                        pos["peak_oi"] = peak_oi
                        mark = self._get_symbol_price(sym, float(pos["entry_price"]))
                        dec = evaluate_position_exit(pos, mark, now_ms, current_oi=latest_oi)
                        if dec.action == "CLOSE_ALL":
                            order = self.exchange.close_paper_position(sym, mark, dec.reason, 1.0)
                            with self._state_lock:
                                self._live_extremes.pop(sym, None)
                                self._last_oi_check_at.pop(sym, None)
                            pnl_val = float(order.get("pnl") or 0.0)
                            self._log("TRADE", f"[2A] 主动止盈 {sym} @ {order['price']:.4f} 净盈亏 {pnl_val:+.2f}U ({dec.reason})")
                            account = self.exchange.get_futures_account_summary(self._build_price_map())
                            pos_map = account["position_map"]
                            changed = True
                        elif peak_oi > old_peak_oi:
                            self.exchange.update_paper_position(sym, {"peak_oi": peak_oi})
                    continue

                if pos is not None or len(pos_map) >= cfg.max_concurrent_positions:
                    continue
                if self.risk_state.get("system_halted") or self.risk_state.get("daily_breaker_active"):
                    continue

                tinfo = ticker_map.get(sym) or {}
                chg_24h = float(tinfo.get("change_pct") or 0.0)
                qvol_24h = float(tinfo.get("quote_volume") or 0.0)
                if not cfg.enable_s2a_squeeze_long and (
                    chg_24h < 25.0 or qvol_24h < cfg.s2_min_quote_volume
                ):
                    continue

                candles = self.exchange.fetch_ohlcv(sym, "15m", limit=110, market="futures")
                bar_idx = self._closed_bar_idx(candles, 900_000, now_ms)
                if bar_idx < 15:
                    continue

                # 先用已闭合 15m K 线预筛必要条件，避免对无信号币种请求 OI 与买卖比
                bar = candles[bar_idx]
                bar_open = float(bar["open"])
                close = float(bar["close"])
                maybe_2a = False
                if cfg.enable_s2a_squeeze_long and bar_open > 0 and close > 0:
                    gain = (close - bar_open) / bar_open
                    prev_12_high = max(float(c["high"]) for c in candles[bar_idx - 12 : bar_idx])
                    maybe_2a = 0.015 <= gain <= 0.05 and close > prev_12_high
                maybe_2b = False
                if cfg.enable_s2b_exhaustion_short and chg_24h >= 25.0 and qvol_24h >= cfg.s2_min_quote_volume:
                    prev_4_low = min(float(c["low"]) for c in candles[bar_idx - 4 : bar_idx])
                    maybe_2b = close < prev_4_low
                if not (maybe_2a or maybe_2b):
                    continue

                oi_rows = self.exchange.fetch_open_interest_hist(sym, period="5m", limit=30)
                ratio_rows = self.exchange.fetch_taker_ratio_hist(sym, period="5m", limit=12)
                if len(oi_rows) < 4 or len(ratio_rows) < 3:
                    continue

                oi_vals = [float(r["value"]) for r in oi_rows]
                ratio_vals = [float(r["ratio"]) for r in ratio_rows]
                mp_info = self.mark_prices.get(sym)
                if not mp_info:
                    pm = self.exchange.fetch_premium_index(sym)
                    mp_info = pm[0] if pm else {}
                funding_rate = float(mp_info.get("funding_rate") or 0.0)
                next_funding_ms = int(mp_info.get("next_funding_ms") or 0)

                sig = None
                if maybe_2a:
                    cand = evaluate_s2a_entry(sym, candles, oi_vals, ratio_vals, funding_rate, bar_idx=bar_idx)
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
                        min_quote_volume=cfg.s2_min_quote_volume,
                    )
                    if cand.action == "OPEN_SHORT":
                        sig = cand

                if sig is None:
                    continue

                side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
                cd_group = "s2b" if sig.strategy == "s2b_exhaustion_short" else "s2a"
                ok, notional, _, msg = check_entry_risk(
                    cfg=cfg,
                    risk_state=self.risk_state,
                    positions=pos_map,
                    symbol=sym,
                    side=side,
                    entry_price=sig.entry_price,
                    stop_loss_price=sig.stop_loss,
                    total_equity=account["total_equity"],
                    available_margin=account["available_margin"],
                    now_ms=now_ms,
                    strategy_group=cd_group,
                    cooldowns=self.cooldowns,
                    funding_rate=funding_rate,
                    next_funding_ms=next_funding_ms,
                )
                if not ok:
                    self._log("WARN", f"[{sig.strategy}] {sym} {side} 被风控拦截: {msg}")
                    changed = True
                    continue

                order = self.exchange.open_paper_position(
                    symbol=sym,
                    side=side,
                    notional_usdt=notional,
                    current_price=sig.entry_price,
                    leverage=cfg.leverage,
                    stop_loss=sig.stop_loss,
                    strategy=sig.strategy,
                    reason=sig.reason,
                    meta=sig.meta,
                )
                self._log(
                    "TRADE",
                    f"[{sig.strategy}] 开{('多' if side == 'LONG' else '空')} {sym} 名义 {notional:.1f}U @ {order['price']:.4f} 止损 {sig.stop_loss:.4f}",
                )
                account = self.exchange.get_futures_account_summary(self._build_price_map())
                pos_map = account["position_map"]
                changed = True
            except Exception as exc:
                self._logger.warning("[S2] 扫描 %s 失败: %s", sym, exc)
            time.sleep(0.08)

        return changed, len(candidates)

    def run_once(self, force_scan: bool = True) -> dict:
        """执行一次持仓风控巡检及按周期/手动触发的双策略多币池扫描。"""
        with self._trade_lock:
            cfg = self.config
            changed = self._monitor_open_positions(cfg)

            need_tickers = force_scan
            if cfg.enable_s1_donchian and int((time.time() - 15) // 3600) != self._last_s1_hour_key:
                need_tickers = True
            if (cfg.enable_s2a_squeeze_long or cfg.enable_s2b_exhaustion_short) and int(
                (time.time() - 15) // 900
            ) != self._last_s2_quarter_key:
                need_tickers = True

            s1_count = self.last_scan_summary.get("s1_pool_count", 0)
            s2_count = self.last_scan_summary.get("s2_pool_count", 0)
            scanned = False

            if need_tickers:
                try:
                    all_tickers = self.exchange.fetch_all_futures_tickers()
                except Exception as exc:
                    msg = f"拉取全市场合约行情失败: {exc}"
                    with self._state_lock:
                        self.last_error = msg
                    self._log("ERROR", msg)
                    raise RuntimeError(msg) from exc

                ticker_map = {t["symbol"]: t for t in all_tickers}
                c1, s1_count = self._scan_s1_pool(cfg, ticker_map, force=force_scan)
                c2, s2_count = self._scan_s2_pool(cfg, all_tickers, ticker_map, force=force_scan)
                changed = changed or c1 or c2
                scanned = True

                summary = {
                    "last_scan_at": self._now_ms_str(),
                    "s1_pool_count": s1_count,
                    "s2_pool_count": s2_count,
                    "note": f"S1 扫描 {s1_count} 币 / S2 扫描 {s2_count} 币",
                }
                with self._state_lock:
                    self.last_scan_summary = summary
                    self.cached_account = self.exchange.get_futures_account_summary(self._build_price_map())
                    self.last_error = None

            result = {"summary": dict(self.last_scan_summary), "scanned": scanned}

        if changed or scanned:
            self._broadcast_full_state()
        return result

    def manual_open(self, side: str) -> dict:
        norm_side = str(side or "").upper()
        if norm_side not in ("LONG", "SHORT"):
            raise ValueError("开仓方向仅支持 LONG 或 SHORT")

        with self._trade_lock:
            cfg = self.config
            raw_sym = to_binance_symbol(cfg.symbol)
            current_price = self._get_symbol_price(raw_sym, 0.0)
            if current_price <= 0:
                raise ValueError(f"无法获取 {raw_sym} 合约当前价格")

            atr_val = 0.0
            with self._state_lock:
                atr_series = self.cached_indicators.get("atr14") or []
                if len(atr_series) >= 2 and atr_series[-2] is not None:
                    atr_val = float(atr_series[-2])
            if cfg.market == "futures" and atr_val > 0:
                sl_dist = max(0.015, min(0.05, (2.0 * atr_val) / current_price))
            else:
                sl_dist = 0.025
            stop_loss = (
                current_price * (1.0 - sl_dist)
                if norm_side == "LONG"
                else current_price * (1.0 + sl_dist)
            )

            account = self.exchange.get_futures_account_summary(self._build_price_map({raw_sym: current_price}))
            fresh_risk = evaluate_drawdown_guards(
                cfg, self.risk_state, account["total_equity"], self._utc_date_str()
            )
            if fresh_risk["kill_switch_triggered"]:
                raise ValueError("当前净值回撤已达 Kill Switch 阈值，禁止开新仓，请先执行巡检或解除熔断")
            self._save_risk_state(fresh_risk)
            with self._state_lock:
                self.risk_state = fresh_risk

            mp_info = self.mark_prices.get(raw_sym) or {}
            ok, notional, _, msg = check_entry_risk(
                cfg=cfg,
                risk_state=fresh_risk,
                positions=account["position_map"],
                symbol=raw_sym,
                side=norm_side,
                entry_price=current_price,
                stop_loss_price=stop_loss,
                total_equity=account["total_equity"],
                available_margin=account["available_margin"],
                now_ms=int(time.time() * 1000),
                funding_rate=mp_info.get("funding_rate"),
                next_funding_ms=mp_info.get("next_funding_ms"),
            )
            if not ok:
                self._log("WARN", f"手动开仓被风控拦截: {msg}")
                raise ValueError(msg)

            order = self.exchange.open_paper_position(
                symbol=raw_sym,
                side=norm_side,
                notional_usdt=notional,
                current_price=current_price,
                leverage=cfg.leverage,
                stop_loss=stop_loss,
                strategy="manual",
                reason=f"手动开{'多' if norm_side == 'LONG' else '空'}",
            )
            self._log(
                "TRADE",
                f"手动开{'多' if norm_side == 'LONG' else '空'} {raw_sym} 名义 {notional:.1f}U @ {order['price']:.4f} 止损 {stop_loss:.4f}",
            )
            refreshed = self.exchange.get_futures_account_summary(self._build_price_map({raw_sym: current_price}))
            with self._state_lock:
                self.cached_account = refreshed

        self._broadcast_full_state()
        return order

    def manual_close(self, symbol: str | None = None) -> dict:
        with self._trade_lock:
            cfg = self.config
            raw_sym = to_binance_symbol(symbol) if symbol else to_binance_symbol(cfg.symbol)
            current_price = self._get_symbol_price(raw_sym, 0.0)
            if current_price <= 0:
                raise ValueError(f"无法获取 {raw_sym} 当前价格")
            order = self.exchange.close_paper_position(raw_sym, current_price, "手动平仓", 1.0)
            pnl_val = float(order.get("pnl") or 0.0)
            self._log("TRADE", f"手动平仓 {raw_sym} @ {order['price']:.4f} 净盈亏 {pnl_val:+.2f}U")
            refreshed = self.exchange.get_futures_account_summary(self._build_price_map())
            fresh_risk = evaluate_drawdown_guards(
                cfg, self.risk_state, refreshed["total_equity"], self._utc_date_str()
            )
            self._save_risk_state(fresh_risk)
            with self._state_lock:
                self._live_extremes.pop(raw_sym, None)
                self._last_oi_check_at.pop(raw_sym, None)
                self.risk_state = fresh_risk
                self.cached_account = refreshed

        self._broadcast_full_state()
        return order

    def resume_from_halt(self) -> dict:
        with self._trade_lock:
            account = self.exchange.get_futures_account_summary(self._build_price_map())
            equity = float(account["total_equity"] or self.config.paper_initial_usdt)
            new_state = {
                "peak_equity": equity,
                "daily_start_equity": equity,
                "daily_utc_date": self._utc_date_str(),
                "daily_loss_pct": 0.0,
                "drawdown_pct": 0.0,
                "daily_breaker_active": False,
                "system_halted": False,
                "halt_reason": "",
                "kill_switch_triggered": False,
            }
            self._save_risk_state(new_state)
            with self._state_lock:
                self.risk_state = new_state
                self.cached_account = account
        self._log("INFO", f"已人工解除 Kill Switch 熔断，重置净值峰值基准为 {equity:.2f} USDT")
        self._broadcast_full_state()
        return new_state

    def run_backtest(self, params: dict) -> dict:
        """统一执行策略一或策略二（2A/2B）的历史回测。"""
        cfg = self.config
        strategy = str(params.get("strategy") or "s1_donchian").strip()
        if strategy == "s2_oi_funding":
            enable_2a = bool(params.get("enable_2a", True))
            enable_2b = bool(params.get("enable_2b", True))
            if enable_2a and enable_2b:
                strategy = "s2_both"
            elif enable_2a:
                strategy = "s2a_squeeze_long"
            elif enable_2b:
                strategy = "s2b_exhaustion_short"
            else:
                raise ValueError("策略二至少需勾选 2A 或 2B 中的一个子策略")
        elif strategy not in ALLOWED_STRATEGIES:
            raise ValueError(f"策略不支持，仅支持: {', '.join(ALLOWED_STRATEGIES)}")

        symbol = normalize_symbol(params.get("symbol") or "ETH/USDT")
        market = normalize_market(params.get("market") or "futures")
        initial_usdt = self._to_finite_float(
            params.get("initial_usdt") if params.get("initial_usdt") is not None else cfg.paper_initial_usdt,
            "初始资金",
        )
        display_sym = format_display_symbol(symbol, market)

        if strategy == "s1_donchian":
            timeframe = str(params.get("timeframe") or "1h").strip()
            if timeframe not in ALLOWED_TIMEFRAMES:
                raise ValueError(f"K线周期不支持，仅支持: {', '.join(ALLOWED_TIMEFRAMES)}")
            try:
                limit = max(220, min(int(params.get("limit") or 720), 1000))
            except (TypeError, ValueError) as exc:
                raise ValueError("回测 K 线根数必须是整数") from exc
            enable_short = bool(params["enable_short"]) if "enable_short" in params else cfg.s1_enable_short
            candles = self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit, market=market)
            return simulate_s1_backtest(
                candles=candles,
                symbol=display_sym,
                timeframe=timeframe,
                initial_usdt=initial_usdt,
                cfg=cfg,
                enable_short=enable_short,
            )

        # 策略二仅支持 U 本位合约公开衍生品历史回测，并额外向前补足预热窗口
        try:
            days = max(2, min(int(params.get("days") or 7), 28))
        except (TypeError, ValueError) as exc:
            raise ValueError("回测天数必须是整数") from exc
        end_ms = int(time.time() * 1000)
        eval_start_ms = end_ms - days * 24 * 3600 * 1000
        kline_start_ms = eval_start_ms - 24 * 3600 * 1000
        deriv_start_ms = eval_start_ms - 2 * 3600 * 1000
        candles_15m = self.exchange.fetch_ohlcv_range(
            symbol, "15m", start_time=kline_start_ms, end_time=end_ms, market="futures"
        )
        oi_hist, ratio_hist, fund_hist = self.exchange.fetch_derivatives_range(
            symbol, start_time=deriv_start_ms, end_time=end_ms
        )
        return simulate_s2_backtest(
            candles_15m=candles_15m,
            oi_hist=oi_hist,
            taker_ratio_hist=ratio_hist,
            funding_hist=fund_hist,
            symbol=format_display_symbol(symbol, "futures"),
            sub_strategy=strategy,
            initial_usdt=initial_usdt,
            cfg=cfg,
        )

    def select_symbol(self, symbol: str, market: str) -> BotConfig:
        norm_sym = normalize_symbol(symbol)
        norm_mkt = normalize_market(market)

        with self._trade_lock:
            new_watchlist = validate_watchlist(self.config.watchlist, norm_sym, norm_mkt)
            new_cfg = BotConfig(
                **{
                    **asdict(self.config),
                    "symbol": norm_sym,
                    "market": norm_mkt,
                    "watchlist": new_watchlist,
                }
            )
            save_config(new_cfg)
            self.exchange.update_settings(
                mode=new_cfg.mode,
                market=new_cfg.market,
                paper_initial_usdt=new_cfg.paper_initial_usdt,
                fee_rate=new_cfg.fee_rate,
                slippage_rate=new_cfg.slippage_rate,
            )
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                self.cached_candles = []
                self.cached_indicators = {}
                self.cached_ticker = {}
                self.last_error = None
            self._sync_stream_subscriptions(new_cfg)

        try:
            self.refresh_market()
        except Exception as exc:
            with self._state_lock:
                self.last_error = f"刷新数据失败: {exc}"

        self._log(
            "INFO",
            f"切换盘面标的: {format_display_symbol(norm_sym, norm_mkt)} ({'永续合约' if norm_mkt == 'futures' else '现货'})",
        )
        self._broadcast_full_state()
        return new_cfg

    def add_watchlist_item(self, symbol: str, market: str, label: str = "") -> list[dict]:
        norm_sym = normalize_symbol(symbol)
        norm_mkt = normalize_market(market)
        clean_label = str(label or "").strip()[:24]

        existing_pairs = {(item["symbol"], item["market"]) for item in self.config.watchlist}
        if (norm_sym, norm_mkt) in existing_pairs:
            raise ValueError("该标的已在币种列表中")
        if len(self.config.watchlist) >= MAX_WATCHLIST_SIZE:
            raise ValueError(f"币种列表最多支持 {MAX_WATCHLIST_SIZE} 个标的")

        mkt_name = "永续合约" if norm_mkt == "futures" else "现货"
        try:
            ticker = self.exchange.fetch_ticker(norm_sym, market=norm_mkt)
        except Exception as exc:
            raise ValueError(
                f"无法在币安{mkt_name}市场验证 {format_display_symbol(norm_sym, norm_mkt)}: {exc}"
            ) from exc

        if not ticker.get("last"):
            raise ValueError(
                f"币安{mkt_name}市场未返回 {format_display_symbol(norm_sym, norm_mkt)} 的有效价格"
            )

        with self._trade_lock:
            updated_list = list(self.config.watchlist) + [
                {"symbol": norm_sym, "market": norm_mkt, "label": clean_label}
            ]
            new_cfg = BotConfig(**{**asdict(self.config), "watchlist": updated_list})
            save_config(new_cfg)
            key = symbol_key(norm_sym, norm_mkt)
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                self.watchlist_quotes[key] = {
                    "price": ticker.get("last"),
                    "change_pct": ticker.get("change_pct"),
                    "high": ticker.get("high"),
                    "low": ticker.get("low"),
                    "volume": ticker.get("volume"),
                    "updated_ms": int(time.time() * 1000),
                }
                quotes_copy = {k: dict(v) for k, v in self.watchlist_quotes.items()}
            self._sync_stream_subscriptions(new_cfg)

        payload = self._build_watchlist_payload(new_cfg, quotes_copy)
        self._log("INFO", f"已添加关注标的: {format_display_symbol(norm_sym, norm_mkt)} ({mkt_name})")
        self._publish_event("watchlist", {"watchlist": payload})
        return payload

    def remove_watchlist_item(self, symbol: str, market: str) -> list[dict]:
        norm_sym = normalize_symbol(symbol)
        norm_mkt = normalize_market(market)

        if norm_sym == self.config.symbol and norm_mkt == self.config.market:
            raise ValueError("不能删除当前正在展示的标的，请先切换到其他币种")
        if len(self.config.watchlist) <= 1:
            raise ValueError("币种列表至少保留 1 个标的")

        filtered = [
            item
            for item in self.config.watchlist
            if not (item["symbol"] == norm_sym and item["market"] == norm_mkt)
        ]
        if len(filtered) == len(self.config.watchlist):
            raise ValueError("未在币种列表中找到该标的")

        with self._trade_lock:
            new_cfg = BotConfig(**{**asdict(self.config), "watchlist": filtered})
            save_config(new_cfg)
            key = symbol_key(norm_sym, norm_mkt)
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                self.watchlist_quotes.pop(key, None)
                quotes_copy = {k: dict(v) for k, v in self.watchlist_quotes.items()}
            self._sync_stream_subscriptions(new_cfg)

        payload = self._build_watchlist_payload(new_cfg, quotes_copy)
        self._log(
            "INFO",
            f"已移除关注标的: {format_display_symbol(norm_sym, norm_mkt)} ({'永续合约' if norm_mkt == 'futures' else '现货'})",
        )
        self._publish_event("watchlist", {"watchlist": payload})
        return payload

    def update_config(self, raw: dict, confirm_live: bool = False) -> BotConfig:
        merged = {**asdict(self.config), **(raw or {})}
        new_cfg = validate_config(merged)
        chart_changed = (
            new_cfg.symbol != self.config.symbol
            or new_cfg.market != self.config.market
            or new_cfg.timeframe != self.config.timeframe
        )

        with self._trade_lock:
            save_config(new_cfg)
            self.exchange.update_settings(
                mode=new_cfg.mode,
                market=new_cfg.market,
                paper_initial_usdt=new_cfg.paper_initial_usdt,
                fee_rate=new_cfg.fee_rate,
                slippage_rate=new_cfg.slippage_rate,
            )
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                self._s2_pool_cache = []
                self._s2_pool_updated_at = 0.0
                if chart_changed:
                    self.cached_candles = []
                    self.cached_indicators = {}
                    self.cached_ticker = {}
                    self.last_error = None
            self._sync_stream_subscriptions(new_cfg)

        self._log(
            "INFO",
            f"配置已更新: S1={new_cfg.enable_s1_donchian}, 2A={new_cfg.enable_s2a_squeeze_long}, 2B={new_cfg.enable_s2b_exhaustion_short}, 杠杆={new_cfg.leverage}x, 周期={new_cfg.timeframe}",
        )
        self._broadcast_full_state()
        return new_cfg

    def reset_paper(self) -> dict:
        if self.running:
            self.stop()
        with self._trade_lock:
            wallet = self.exchange.reset_futures_paper(self.config.paper_initial_usdt)
            new_risk = {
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
            self._save_risk_state(new_risk)
            self.cooldowns = {}
            self._last_s1_hour_key = -1
            self._last_s2_quarter_key = -1
            self._s2_pool_cache = []
            self._s2_pool_updated_at = 0.0
            with self._state_lock:
                self._live_extremes.clear()
                self._last_oi_check_at.clear()
                self.risk_state = new_risk
                self.cached_account = self.exchange.get_futures_account_summary(self._build_price_map())
        self._logger.info("已重置合约模拟账户，初始资金 %.2f USDT", self.config.paper_initial_usdt)
        self._broadcast_full_state()
        return wallet

    def get_dashboard_state(self, force_refresh: bool = False) -> dict:
        if force_refresh or not self.cached_candles:
            try:
                self.refresh_market()
            except Exception as exc:
                with self._state_lock:
                    self.last_error = f"刷新数据失败: {exc}"

        creds = load_env_credentials()
        cfg = self.config
        account = self.exchange.get_futures_account_summary(self._build_price_map())
        active_raw = to_binance_symbol(cfg.symbol)

        with self._state_lock:
            candles = self.cached_candles[-CHART_CANDLE_LIMIT:]
            ind = self.cached_indicators
            offset = max(0, len(self.cached_candles) - len(candles))
            merged_candles = []
            for i, bar in enumerate(candles):
                src_i = offset + i
                item = dict(bar)
                for key in ("ema200", "dc20_high", "dc20_low", "dc10_high", "dc10_low", "atr14", "adx14"):
                    series = ind.get(key)
                    item[key] = series[src_i] if series and src_i < len(series) else None
                merged_candles.append(item)

            ticker = dict(self.cached_ticker)
            last_tick_at = self.last_tick_at
            last_error = self.last_error
            running = self.running
            ws_status = dict(self.ws_status)
            quotes_copy = {k: dict(v) for k, v in self.watchlist_quotes.items()}
            active_funding = dict(self.mark_prices[active_raw]) if (cfg.market == "futures" and active_raw in self.mark_prices) else None
            risk_copy = dict(self.risk_state)
            scan_copy = dict(self.last_scan_summary)
            self.cached_account = account

        return {
            "running": running,
            "config": asdict(cfg),
            "api_configured": creds["configured"],
            "proxy_configured": bool(creds["proxy"]),
            "ws_status": ws_status,
            "watchlist": self._build_watchlist_payload(cfg, quotes_copy),
            "active_display_symbol": format_display_symbol(cfg.symbol, cfg.market),
            "active_order_symbol": order_symbol_label(cfg.symbol, cfg.market),
            "active_funding": active_funding,
            "last_tick_at": last_tick_at,
            "last_error": last_error,
            "ticker": ticker,
            "account": {
                "wallet_balance": account["wallet_balance"],
                "used_margin": account["used_margin"],
                "available_margin": account["available_margin"],
                "unrealized_pnl": account["unrealized_pnl"],
                "total_equity": account["total_equity"],
                "positions": account["positions"],
            },
            "risk_state": risk_copy,
            "scan_summary": scan_copy,
            "candles": merged_candles,
            "orders": self.storage.get_orders(mode="paper", limit=80),
            "logs": self.storage.get_logs(limit=100),
            "equity_snapshots": self.storage.get_equity_snapshots(mode="paper", limit=180),
        }
