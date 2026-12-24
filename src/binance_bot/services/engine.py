import json
import math
import queue
import threading
import time
from dataclasses import asdict
from datetime import datetime

from binance_bot.config import (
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
from binance_bot.core.backtest import simulate_ema_backtest
from binance_bot.core.risk import check_buy_risk, check_sell_risk
from binance_bot.core.strategy import SignalResult, calc_ema, evaluate_signal, step_ema
from binance_bot.infra.exchange import BinanceSpotClient
from binance_bot.infra.logger import get_logger
from binance_bot.infra.storage import Storage
from binance_bot.infra.ws_stream import BinanceMarketStream

CHART_CANDLE_LIMIT = 300


class TradingEngine:
    """自动交易核心引擎：管理 WS 实时行情、币种列表、策略风控下单与 SSE 广播。"""

    def __init__(
        self,
        storage: Storage,
        config: BotConfig | None = None,
        enable_stream: bool = True,
    ) -> None:
        self.storage = storage
        self.config = config or load_config()
        self.exchange = self._create_exchange(self.config)
        self._logger = get_logger("engine")

        self._state_lock = threading.Lock()
        self._trade_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._trade_wakeup = threading.Event()
        self._thread: threading.Thread | None = None

        self._sse_lock = threading.Lock()
        self._sse_subscribers: set[queue.Queue] = set()
        self._last_tick_emit: dict[str, float] = {}

        self.running = False
        self.last_tick_at: str | None = None
        self.last_error: str | None = None
        self.last_signal: dict | None = None
        self.last_handled_candle_ts: int | None = None
        self.last_snapshot_at: float = 0.0

        self.cached_candles: list[dict] = []
        self.cached_fast_ema: list[float | None] = []
        self.cached_slow_ema: list[float | None] = []
        self.cached_ticker: dict = {}
        self.cached_account: dict = {}
        self.watchlist_quotes: dict[str, dict] = {}
        self._raw_symbol_map: dict[tuple[str, str], str] = {}
        self.ws_status: dict = {
            "spot": "idle",
            "futures": "idle",
            "connected": False,
            "all_connected": False,
            "error": None,
        }
        self._rebuild_symbol_map(self.config)

        self.ws_stream: BinanceMarketStream | None = None
        if enable_stream:
            self.ws_stream = BinanceMarketStream(
                on_trade=self._on_ws_trade,
                on_ticker=self._on_ws_ticker,
                on_kline=self._on_ws_kline,
                on_status=self._on_ws_status,
            )
            self.ws_stream.start(
                watchlist=self.config.watchlist,
                active_symbol=self.config.symbol,
                active_market=self.config.market,
                timeframe=self.config.timeframe,
            )

        self._log(
            "INFO",
            f"交易引擎初始化完成，当前模式: {self.config.mode}，标的: {format_display_symbol(self.config.symbol, self.config.market)} ({self.config.market})",
        )

    @staticmethod
    def _now_ms_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    @staticmethod
    def _to_finite_float(value, name: str) -> float:
        try:
            num = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} 必须是数字") from exc
        if not math.isfinite(num):
            raise ValueError(f"{name} 数值无效")
        return num

    def _update_tail_ema(self, cfg: BotConfig, price: float, appended: bool) -> None:
        candles = self.cached_candles
        n = len(candles)
        if not n:
            self.cached_fast_ema = []
            self.cached_slow_ema = []
            return

        def _update_one(series: list[float | None], period: int) -> list[float | None]:
            if not appended:
                if len(series) == n and n > period and series[-2] is not None:
                    series[-1] = step_ema(series[-2], price, period)
                    return series
                return calc_ema([float(c["close"]) for c in candles], period)
            if len(series) == n - 1 and n > period and series[-1] is not None:
                series.append(step_ema(series[-1], price, period))
                return series
            return calc_ema([float(c["close"]) for c in candles], period)

        self.cached_fast_ema = _update_one(self.cached_fast_ema, cfg.fast_period)
        self.cached_slow_ema = _update_one(self.cached_slow_ema, cfg.slow_period)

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

    def _log(self, level: str, message: str) -> None:
        lvl = level.upper()
        self.storage.add_log(lvl, message)
        if lvl == "ERROR":
            self._logger.error(message)
        elif lvl == "WARN":
            self._logger.warning(message)
        else:
            self._logger.info(message)

    def _create_exchange(self, cfg: BotConfig) -> BinanceSpotClient:
        return BinanceSpotClient(
            mode=cfg.mode,
            storage=self.storage,
            paper_initial_usdt=cfg.paper_initial_usdt,
            fee_rate=cfg.fee_rate,
            market=cfg.market,
        )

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

    @staticmethod
    def _recalc_live_account(account: dict, current_price: float) -> dict:
        updated = dict(account)
        usdt_free = float(updated.get("usdt_free") or 0.0)
        base_free = float(updated.get("base_free") or 0.0)
        cost_usdt = float(updated.get("cost_usdt") or 0.0)
        position_value = base_free * current_price
        unrealized_pnl = (
            position_value - cost_usdt
            if base_free > 0 and cost_usdt > 0 and position_value >= 1.0
            else 0.0
        )
        unrealized_pnl_pct = (
            unrealized_pnl / cost_usdt * 100.0
            if cost_usdt > 0 and position_value >= 1.0
            else 0.0
        )
        updated["position_value"] = position_value
        updated["unrealized_pnl"] = unrealized_pnl
        updated["unrealized_pnl_pct"] = unrealized_pnl_pct
        updated["total_equity"] = usdt_free + position_value
        return updated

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
        should_wakeup = False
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
            active_account = None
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
                    self._update_tail_ema(cfg, price, appended=False)
                    active_candle = {
                        **new_last,
                        "fast_ema": self.cached_fast_ema[-1],
                        "slow_ema": self.cached_slow_ema[-1],
                    }

                if self.cached_account:
                    self.cached_account = self._recalc_live_account(self.cached_account, price)
                    active_account = dict(self.cached_account)
                    if (
                        self.running
                        and active_account["position_value"] >= 5.0
                        and active_account["avg_entry_price"] > 0
                    ):
                        entry = active_account["avg_entry_price"]
                        pnl_pct = (price - entry) / entry * 100.0
                        if (cfg.stop_loss_pct > 0 and pnl_pct <= -cfg.stop_loss_pct) or (
                            cfg.take_profit_pct > 0 and pnl_pct >= cfg.take_profit_pct
                        ):
                            should_wakeup = True

            # 后端内存与止损止盈检测零延迟生效，对前端按 50ms 合并广播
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
                    if active_account is not None:
                        emit_payload["account"] = active_account

        if should_wakeup:
            self._trade_wakeup.set()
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
        should_wakeup = False
        with self._state_lock:
            cfg = self.config
            symbol = self._raw_symbol_map.get((market, raw_symbol))
            if not symbol or market != cfg.market or symbol != cfg.symbol or interval != cfg.timeframe:
                return
            # 历史 K 线尚未完成首次 REST 初始化时忽略单根推送，防止覆盖完整序列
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
            else:
                return

            self._update_tail_ema(cfg, float(candle["close"]), appended=appended)
            if len(self.cached_candles) > CHART_CANDLE_LIMIT:
                self.cached_candles = self.cached_candles[-CHART_CANDLE_LIMIT:]
                self.cached_fast_ema = self.cached_fast_ema[-CHART_CANDLE_LIMIT:]
                self.cached_slow_ema = self.cached_slow_ema[-CHART_CANDLE_LIMIT:]

            merged_bar = {
                **self.cached_candles[-1],
                "fast_ema": self.cached_fast_ema[-1],
                "slow_ema": self.cached_slow_ema[-1],
            }
            tick_time_str = self._now_ms_str()
            self.last_tick_at = tick_time_str

            ticker_price = self.cached_ticker.get("last") or candle["close"]
            has_pos = (self.cached_account.get("position_value") or 0.0) >= 5.0
            sig = evaluate_signal(
                candles=self.cached_candles,
                fast_period=cfg.fast_period,
                slow_period=cfg.slow_period,
                has_position=has_pos,
                entry_price=self.cached_account.get("avg_entry_price", 0.0),
                stop_loss_pct=cfg.stop_loss_pct,
                take_profit_pct=cfg.take_profit_pct,
                current_price=ticker_price,
                fast_series=self.cached_fast_ema,
                slow_series=self.cached_slow_ema,
            )
            sig_dict = asdict(sig)
            self.last_signal = sig_dict
            should_wakeup = bool(is_closed and self.running)

            payload = {
                "key": symbol_key(symbol, market),
                "symbol": symbol,
                "market": market,
                "timeframe": interval,
                "candle": merged_bar,
                "last_signal": sig_dict,
                "is_closed": is_closed,
                "last_tick_at": tick_time_str,
                "event_ms": event_ts,
            }

        if should_wakeup:
            self._trade_wakeup.set()
        self._publish_event("kline", payload)

    def _on_ws_status(self, status: dict) -> None:
        with self._state_lock:
            self.ws_status = dict(status)
        self._publish_event("ws_status", dict(status))

    def start(self) -> dict:
        with self._state_lock:
            if self.running and self._thread and self._thread.is_alive():
                return {"running": True, "message": "机器人已在运行中"}

            if self.config.mode in ("demo", "live"):
                if self.config.market == "futures":
                    raise ValueError("永续合约品种当前仅支持本地模拟盘与历史回测，暂不支持 Demo/实盘下单")
                if not load_env_credentials()["configured"]:
                    raise ValueError("当前模式需要先在 .env 中配置 BINANCE_API_KEY 和 BINANCE_API_SECRET")

            self._stop_event.clear()
            self._trade_wakeup.clear()
            self.running = True
            self._thread = threading.Thread(target=self._loop, name="trading-loop", daemon=True)
            self._thread.start()

        self._log(
            "INFO",
            f"启动自动交易 [{self.config.mode}] {format_display_symbol(self.config.symbol, self.config.market)} ({self.config.market}/{self.config.timeframe})",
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
            self._log("INFO", "已停止自动交易循环")
            self._broadcast_full_state()
        return {"running": False}

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once(force_rest=False)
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
        current_price = ticker.get("last") or (candles[-1]["close"] if candles else 0.0)

        account_error = None
        try:
            account = self.exchange.get_account_summary(cfg.symbol, current_price)
        except Exception as exc:
            account_error = f"账户同步失败: {exc}"
            account = self._empty_account(cfg.symbol)

        now_ts = datetime.now().timestamp()
        if account_error is None and now_ts - self.last_snapshot_at >= 60.0:
            self.storage.add_equity_snapshot(
                mode=cfg.mode,
                symbol=order_symbol_label(cfg.symbol, cfg.market),
                usdt_balance=account["usdt_free"],
                base_balance=account["base_free"],
                price=current_price,
                total_equity=account["total_equity"],
            )
            self.last_snapshot_at = now_ts

        active_key = symbol_key(cfg.symbol, cfg.market)
        with self._state_lock:
            # 防止请求期间已切换标的或周期时被旧响应覆盖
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

            closes = [float(c["close"]) for c in merged_candles]
            self.cached_candles = merged_candles
            self.cached_fast_ema = calc_ema(closes, cfg.fast_period)
            self.cached_slow_ema = calc_ema(closes, cfg.slow_period)

            prev_event_ms = self.cached_ticker.get("event_ms") or 0
            if (
                self.ws_status.get(cfg.market) == "connected"
                and prev_event_ms
                and self.cached_ticker.get("last")
            ):
                # WS 实时流在线时保留请求期间已推送的最新成交价
                ticker["last"] = self.cached_ticker["last"]
                ticker["event_ms"] = prev_event_ms
                current_price = ticker["last"]
                if account_error is None:
                    account = self._recalc_live_account(account, current_price)

            self.cached_ticker = ticker
            self.cached_account = account
            self.watchlist_quotes[active_key] = {
                "price": ticker.get("last"),
                "change_pct": ticker.get("change_pct"),
                "high": ticker.get("high"),
                "low": ticker.get("low"),
                "volume": ticker.get("volume"),
                "updated_ms": prev_event_ms or int(time.time() * 1000),
            }
            self.last_tick_at = self._now_ms_str()
            self.last_error = account_error
            if self.cached_candles:
                has_pos = (account.get("position_value") or 0.0) >= 5.0
                sig = evaluate_signal(
                    candles=self.cached_candles,
                    fast_period=cfg.fast_period,
                    slow_period=cfg.slow_period,
                    has_position=has_pos,
                    entry_price=account.get("avg_entry_price", 0.0),
                    stop_loss_pct=cfg.stop_loss_pct,
                    take_profit_pct=cfg.take_profit_pct,
                    current_price=current_price,
                    fast_series=self.cached_fast_ema,
                    slow_series=self.cached_slow_ema,
                )
                self.last_signal = asdict(sig)

        threading.Thread(
            target=self._seed_other_watchlist_quotes,
            args=(cfg,),
            name="watchlist-seed",
            daemon=True,
        ).start()

    @staticmethod
    def _empty_account(symbol: str) -> dict:
        base, quote = symbol.split("/")
        return {
            "base": base,
            "quote": quote,
            "usdt_free": 0.0,
            "base_free": 0.0,
            "avg_entry_price": 0.0,
            "cost_usdt": 0.0,
            "position_value": 0.0,
            "unrealized_pnl": 0.0,
            "unrealized_pnl_pct": 0.0,
            "total_equity": 0.0,
        }

    def run_once(self, force_rest: bool = True) -> dict:
        """执行一次完整检查：使用 WS 实时行情或刷新 REST -> 策略信号 -> 风控校验 -> 下单。"""
        with self._trade_lock:
            cfg = self.config
            with self._state_lock:
                use_ws_cache = (
                    not force_rest
                    and self.ws_status.get(cfg.market) == "connected"
                    and len(self.cached_candles) >= cfg.slow_period + 3
                )

            if use_ws_cache:
                with self._state_lock:
                    candles = list(self.cached_candles)
                    fast_series = list(self.cached_fast_ema)
                    slow_series = list(self.cached_slow_ema)
                    ticker = dict(self.cached_ticker)
                    current_price = ticker.get("last") or (candles[-1]["close"] if candles else 0.0)
                    account = dict(self.cached_account) if self.cached_account else {}

                if cfg.mode != "paper" or not account:
                    try:
                        account = self.exchange.get_account_summary(cfg.symbol, current_price)
                        with self._state_lock:
                            self.cached_account = account
                            self.last_error = None
                    except Exception as exc:
                        msg = f"账户同步失败: {exc}"
                        with self._state_lock:
                            self.last_error = msg
                        self._log("ERROR", msg)
                        raise RuntimeError(msg) from exc

                now_ts = datetime.now().timestamp()
                if now_ts - self.last_snapshot_at >= 60.0:
                    self.storage.add_equity_snapshot(
                        mode=cfg.mode,
                        symbol=order_symbol_label(cfg.symbol, cfg.market),
                        usdt_balance=account["usdt_free"],
                        base_balance=account["base_free"],
                        price=current_price,
                        total_equity=account["total_equity"],
                    )
                    self.last_snapshot_at = now_ts
            else:
                try:
                    self.refresh_market()
                except Exception as exc:
                    msg = f"拉取行情失败: {exc}"
                    with self._state_lock:
                        self.last_error = msg
                    self._log("ERROR", msg)
                    raise RuntimeError(msg) from exc

                if self.last_error:
                    raise RuntimeError(self.last_error)

                with self._state_lock:
                    candles = list(self.cached_candles)
                    fast_series = list(self.cached_fast_ema)
                    slow_series = list(self.cached_slow_ema)
                    ticker = dict(self.cached_ticker)
                    account = dict(self.cached_account)
                current_price = ticker.get("last") or (candles[-1]["close"] if candles else 0.0)

            has_position = account["position_value"] >= 5.0
            sig: SignalResult = evaluate_signal(
                candles=candles,
                fast_period=cfg.fast_period,
                slow_period=cfg.slow_period,
                has_position=has_position,
                entry_price=account["avg_entry_price"],
                stop_loss_pct=cfg.stop_loss_pct,
                take_profit_pct=cfg.take_profit_pct,
                current_price=current_price,
                fast_series=fast_series,
                slow_series=slow_series,
            )
            sig_dict = asdict(sig)
            with self._state_lock:
                signal_changed = sig_dict != self.last_signal
                self.last_signal = sig_dict

            executed_order = None
            risk_blocked = False
            is_risk_exit = "止损" in sig.reason or "止盈" in sig.reason
            display_sym = format_display_symbol(cfg.symbol, cfg.market)

            if sig.action == "BUY":
                if self.last_handled_candle_ts == sig.candle_ts:
                    result = {"signal": sig_dict, "order": None, "note": "当前K线已处理过信号"}
                    should_broadcast = signal_changed
                else:
                    today_pnl = self.storage.get_today_realized_pnl(cfg.mode)
                    allowed, risk_msg = check_buy_risk(
                        cfg=cfg,
                        usdt_free=account["usdt_free"],
                        position_value=account["position_value"],
                        today_pnl=today_pnl,
                        requested_usdt=cfg.order_usdt,
                    )
                    if allowed:
                        executed_order = self.exchange.execute_buy(
                            symbol=cfg.symbol,
                            usdt_amount=cfg.order_usdt,
                            current_price=current_price,
                            reason=sig.reason,
                        )
                        self.last_handled_candle_ts = sig.candle_ts
                        self._log(
                            "TRADE",
                            f"自动买入 {display_sym} 金额 {cfg.order_usdt:.2f} USDT @ {executed_order['price']:.2f} ({sig.reason})",
                        )
                    else:
                        self.last_handled_candle_ts = sig.candle_ts
                        risk_blocked = True
                        self._log("WARN", f"买入信号被风控拦截: {risk_msg}")
                    result = None
                    should_broadcast = False

            elif sig.action == "SELL":
                if not is_risk_exit and self.last_handled_candle_ts == sig.candle_ts:
                    result = {"signal": sig_dict, "order": None, "note": "当前K线已处理过信号"}
                    should_broadcast = signal_changed
                else:
                    allowed, risk_msg = check_sell_risk(account["base_free"], current_price)
                    if allowed:
                        executed_order = self.exchange.execute_sell(
                            symbol=cfg.symbol,
                            base_amount=account["base_free"],
                            current_price=current_price,
                            reason=sig.reason,
                        )
                        self.last_handled_candle_ts = sig.candle_ts
                        pnl_val = executed_order.get("pnl")
                        pnl_text = f" 盈亏 {pnl_val:+.2f} USDT" if pnl_val is not None else ""
                        self._log(
                            "TRADE",
                            f"自动卖出 {display_sym} 数量 {executed_order['amount']:.6f} @ {executed_order['price']:.2f}{pnl_text} ({sig.reason})",
                        )
                    else:
                        self.last_handled_candle_ts = sig.candle_ts
                        risk_blocked = True
                        self._log("WARN", f"卖出信号被风控拦截: {risk_msg}")
                    result = None
                    should_broadcast = False
            else:
                result = None
                should_broadcast = False

            if result is None:
                if executed_order:
                    refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
                    self.storage.add_equity_snapshot(
                        mode=cfg.mode,
                        symbol=order_symbol_label(cfg.symbol, cfg.market),
                        usdt_balance=refreshed["usdt_free"],
                        base_balance=refreshed["base_free"],
                        price=current_price,
                        total_equity=refreshed["total_equity"],
                    )
                    self.last_snapshot_at = datetime.now().timestamp()
                    with self._state_lock:
                        self.cached_account = refreshed
                    should_broadcast = True
                elif signal_changed or risk_blocked:
                    should_broadcast = True

                result = {"signal": sig_dict, "order": executed_order}

        if should_broadcast:
            self._broadcast_full_state()
        return result

    def manual_buy(self, usdt_amount: float | None = None) -> dict:
        with self._trade_lock:
            cfg = self.config
            target_usdt = (
                self._to_finite_float(usdt_amount, "下单金额")
                if usdt_amount is not None
                else cfg.order_usdt
            )
            with self._state_lock:
                ws_live = self.ws_status.get(cfg.market) == "connected"
                cached_last = float(self.cached_ticker.get("last") or 0.0)
            if ws_live and cached_last > 0:
                ticker = None
                current_price = cached_last
            else:
                ticker = self.exchange.fetch_ticker(cfg.symbol, market=cfg.market)
                current_price = float(ticker.get("last") or 0.0)
            if current_price <= 0:
                raise ValueError("无法获取当前有效行情价格")

            account = self.exchange.get_account_summary(cfg.symbol, current_price)
            today_pnl = self.storage.get_today_realized_pnl(cfg.mode)
            allowed, risk_msg = check_buy_risk(
                cfg=cfg,
                usdt_free=account["usdt_free"],
                position_value=account["position_value"],
                today_pnl=today_pnl,
                requested_usdt=target_usdt,
            )
            if not allowed:
                self._log("WARN", f"手动买入被风控拦截: {risk_msg}")
                raise ValueError(risk_msg)

            display_sym = format_display_symbol(cfg.symbol, cfg.market)
            order = self.exchange.execute_buy(
                symbol=cfg.symbol,
                usdt_amount=target_usdt,
                current_price=current_price,
                reason="手动买入",
            )
            self._log(
                "TRADE",
                f"手动买入 {display_sym} {target_usdt:.2f} USDT @ {order['price']:.2f}",
            )
            refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
            self.storage.add_equity_snapshot(
                mode=cfg.mode,
                symbol=order_symbol_label(cfg.symbol, cfg.market),
                usdt_balance=refreshed["usdt_free"],
                base_balance=refreshed["base_free"],
                price=current_price,
                total_equity=refreshed["total_equity"],
            )
            with self._state_lock:
                if ticker is not None and not (
                    self.ws_status.get(cfg.market) == "connected"
                    and (self.cached_ticker.get("event_ms") or 0) > 0
                ):
                    self.cached_ticker = ticker
                self.cached_account = refreshed

        self._broadcast_full_state()
        return order

    def manual_sell(self) -> dict:
        with self._trade_lock:
            cfg = self.config
            with self._state_lock:
                ws_live = self.ws_status.get(cfg.market) == "connected"
                cached_last = float(self.cached_ticker.get("last") or 0.0)
            if ws_live and cached_last > 0:
                ticker = None
                current_price = cached_last
            else:
                ticker = self.exchange.fetch_ticker(cfg.symbol, market=cfg.market)
                current_price = float(ticker.get("last") or 0.0)
            if current_price <= 0:
                raise ValueError("无法获取当前有效行情价格")

            account = self.exchange.get_account_summary(cfg.symbol, current_price)
            allowed, risk_msg = check_sell_risk(account["base_free"], current_price)
            if not allowed:
                self._log("WARN", f"手动卖出被风控拦截: {risk_msg}")
                raise ValueError(risk_msg)

            display_sym = format_display_symbol(cfg.symbol, cfg.market)
            order = self.exchange.execute_sell(
                symbol=cfg.symbol,
                base_amount=account["base_free"],
                current_price=current_price,
                reason="手动卖出",
            )
            pnl_val = order.get("pnl")
            pnl_text = f" 盈亏 {pnl_val:+.2f} USDT" if pnl_val is not None else ""
            self._log(
                "TRADE",
                f"手动卖出 {display_sym} {order['amount']:.6f} @ {order['price']:.2f}{pnl_text}",
            )
            refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
            self.storage.add_equity_snapshot(
                mode=cfg.mode,
                symbol=order_symbol_label(cfg.symbol, cfg.market),
                usdt_balance=refreshed["usdt_free"],
                base_balance=refreshed["base_free"],
                price=current_price,
                total_equity=refreshed["total_equity"],
            )
            with self._state_lock:
                if ticker is not None and not (
                    self.ws_status.get(cfg.market) == "connected"
                    and (self.cached_ticker.get("event_ms") or 0) > 0
                ):
                    self.cached_ticker = ticker
                self.cached_account = refreshed

        self._broadcast_full_state()
        return order

    def run_backtest(self, params: dict) -> dict:
        """拉取历史 K 线并调用纯核心回测引擎。"""
        cfg = self.config
        symbol = normalize_symbol(params.get("symbol") or cfg.symbol)
        market = normalize_market(params.get("market") or cfg.market)
        timeframe = str(params.get("timeframe") or cfg.timeframe).strip()
        if timeframe not in ALLOWED_TIMEFRAMES:
            raise ValueError(f"K线周期不支持，仅支持: {', '.join(ALLOWED_TIMEFRAMES)}")

        try:
            limit = max(60, min(int(params.get("limit") or 500), 1000))
            fast_period = int(params.get("fast_period") or cfg.fast_period)
            slow_period = int(params.get("slow_period") or cfg.slow_period)
        except (TypeError, ValueError) as exc:
            raise ValueError("回测根数与均线周期必须是整数") from exc

        initial_usdt = self._to_finite_float(
            params.get("initial_usdt") if params.get("initial_usdt") is not None else cfg.paper_initial_usdt,
            "初始资金",
        )
        order_usdt = self._to_finite_float(
            params.get("order_usdt") if params.get("order_usdt") is not None else cfg.order_usdt,
            "单笔金额",
        )
        stop_loss_pct = self._to_finite_float(
            params["stop_loss_pct"] if "stop_loss_pct" in params else cfg.stop_loss_pct,
            "止损比例",
        )
        take_profit_pct = self._to_finite_float(
            params["take_profit_pct"] if "take_profit_pct" in params else cfg.take_profit_pct,
            "止盈比例",
        )
        fee_rate = self._to_finite_float(
            params["fee_rate"] if "fee_rate" in params else cfg.fee_rate,
            "手续费率",
        )
        if stop_loss_pct < 0.0 or stop_loss_pct > 50.0:
            raise ValueError("止损比例须在 0% 到 50% 之间")
        if take_profit_pct < 0.0 or take_profit_pct > 200.0:
            raise ValueError("止盈比例须在 0% 到 200% 之间")
        if fee_rate < 0.0 or fee_rate > 0.05:
            raise ValueError("手续费率须在 0 到 0.05 之间")

        candles = self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit, market=market)
        return simulate_ema_backtest(
            candles=candles,
            symbol=format_display_symbol(symbol, market),
            timeframe=timeframe,
            fast_period=fast_period,
            slow_period=slow_period,
            initial_usdt=initial_usdt,
            order_usdt=order_usdt,
            stop_loss_pct=stop_loss_pct,
            take_profit_pct=take_profit_pct,
            fee_rate=fee_rate,
        )

    def select_symbol(self, symbol: str, market: str) -> BotConfig:
        norm_sym = normalize_symbol(symbol)
        norm_mkt = normalize_market(market)

        if self.config.mode in ("demo", "live") and norm_mkt == "futures":
            raise ValueError("永续合约品种当前仅支持本地模拟盘与历史回测，暂不支持 Demo/实盘下单")

        changed = (norm_sym != self.config.symbol or norm_mkt != self.config.market)
        if changed and self.running:
            self.stop()

        with self._trade_lock:
            new_watchlist = validate_watchlist(self.config.watchlist, norm_sym, norm_mkt)
            new_cfg = BotConfig(**{**asdict(self.config), "symbol": norm_sym, "market": norm_mkt, "watchlist": new_watchlist})
            save_config(new_cfg)
            self.exchange.update_settings(
                mode=new_cfg.mode,
                market=new_cfg.market,
                paper_initial_usdt=new_cfg.paper_initial_usdt,
                fee_rate=new_cfg.fee_rate,
            )
            self.last_handled_candle_ts = None
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                self.cached_candles = []
                self.cached_fast_ema = []
                self.cached_slow_ema = []
                self.cached_ticker = {}
                self.cached_account = {}
                self.last_signal = None
                self.last_error = None
            self._sync_stream_subscriptions(new_cfg)

        try:
            self.refresh_market()
        except Exception as exc:
            with self._state_lock:
                self.last_error = f"刷新数据失败: {exc}"

        self._log(
            "INFO",
            f"切换当前标的: {format_display_symbol(norm_sym, norm_mkt)} ({'永续合约' if norm_mkt == 'futures' else '现货'})",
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
            raise ValueError(f"无法在币安{mkt_name}市场验证 {format_display_symbol(norm_sym, norm_mkt)}: {exc}") from exc

        if not ticker.get("last"):
            raise ValueError(f"币安{mkt_name}市场未返回 {format_display_symbol(norm_sym, norm_mkt)} 的有效价格")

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
            raise ValueError("不能删除当前正在展示或交易的标的，请先切换到其他币种")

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
        creds = load_env_credentials()

        if new_cfg.mode in ("demo", "live") and new_cfg.market == "futures":
            raise ValueError("永续合约品种当前仅支持本地模拟盘与历史回测，暂不支持 Demo/实盘下单")

        if new_cfg.mode == "live" and self.config.mode != "live":
            if not confirm_live:
                raise ValueError("切换到实盘模式必须勾选实盘风险确认")
        if new_cfg.mode == "live" and not creds["configured"]:
            raise ValueError("切换到实盘模式前，请先在 .env 配置真实币安 API Key")
        elif new_cfg.mode == "demo" and not creds["configured"]:
            raise ValueError("切换到币安 Demo 模式前，请先在 .env 配置 Demo API Key")

        old_fast = self.config.fast_period
        old_slow = self.config.slow_period
        old_sl = self.config.stop_loss_pct
        old_tp = self.config.take_profit_pct
        target_changed = (
            new_cfg.mode != self.config.mode
            or new_cfg.symbol != self.config.symbol
            or new_cfg.market != self.config.market
            or new_cfg.timeframe != self.config.timeframe
        )
        if target_changed and self.running:
            self.stop()

        with self._trade_lock:
            save_config(new_cfg)
            self.exchange.update_settings(
                mode=new_cfg.mode,
                market=new_cfg.market,
                paper_initial_usdt=new_cfg.paper_initial_usdt,
                fee_rate=new_cfg.fee_rate,
            )
            self.last_handled_candle_ts = None
            with self._state_lock:
                self.config = new_cfg
                self._rebuild_symbol_map(new_cfg)
                if target_changed:
                    self.cached_candles = []
                    self.cached_fast_ema = []
                    self.cached_slow_ema = []
                    self.cached_ticker = {}
                    self.cached_account = {}
                    self.last_signal = None
                    self.last_error = None
                elif self.cached_candles and (
                    new_cfg.fast_period != old_fast
                    or new_cfg.slow_period != old_slow
                    or new_cfg.stop_loss_pct != old_sl
                    or new_cfg.take_profit_pct != old_tp
                ):
                    if new_cfg.fast_period != old_fast or new_cfg.slow_period != old_slow:
                        closes = [float(c["close"]) for c in self.cached_candles]
                        self.cached_fast_ema = calc_ema(closes, new_cfg.fast_period)
                        self.cached_slow_ema = calc_ema(closes, new_cfg.slow_period)
                    ticker_price = self.cached_ticker.get("last") or self.cached_candles[-1]["close"]
                    has_pos = (self.cached_account.get("position_value") or 0.0) >= 5.0
                    sig = evaluate_signal(
                        candles=self.cached_candles,
                        fast_period=new_cfg.fast_period,
                        slow_period=new_cfg.slow_period,
                        has_position=has_pos,
                        entry_price=self.cached_account.get("avg_entry_price", 0.0),
                        stop_loss_pct=new_cfg.stop_loss_pct,
                        take_profit_pct=new_cfg.take_profit_pct,
                        current_price=ticker_price,
                        fast_series=self.cached_fast_ema,
                        slow_series=self.cached_slow_ema,
                    )
                    self.last_signal = asdict(sig)
            self._sync_stream_subscriptions(new_cfg)

        self._log(
            "INFO",
            f"配置已更新: 模式={new_cfg.mode}, 市场={new_cfg.market}, 交易对={format_display_symbol(new_cfg.symbol, new_cfg.market)}, 周期={new_cfg.timeframe}, EMA({new_cfg.fast_period}/{new_cfg.slow_period})",
        )
        self._broadcast_full_state()
        return new_cfg

    def reset_paper(self) -> dict:
        if self.config.mode != "paper":
            raise ValueError("仅在本地模拟盘模式下支持重置模拟资金")
        if self.running:
            self.stop()
        with self._trade_lock:
            wallet = self.storage.reset_paper_account(self.config.paper_initial_usdt)
            self.last_handled_candle_ts = None
            with self._state_lock:
                self.cached_account = {}
        self._logger.info("已重置本地模拟账户，初始资金 %.2f USDT", self.config.paper_initial_usdt)
        self._broadcast_full_state()
        return wallet

    def get_dashboard_state(self, force_refresh: bool = False) -> dict:
        if force_refresh or not self.cached_candles:
            try:
                self.refresh_market()
                if self.last_signal is None and self.cached_candles:
                    ticker_price = self.cached_ticker.get("last") or self.cached_candles[-1]["close"]
                    has_pos = (self.cached_account.get("position_value") or 0.0) >= 5.0
                    sig = evaluate_signal(
                        candles=self.cached_candles,
                        fast_period=self.config.fast_period,
                        slow_period=self.config.slow_period,
                        has_position=has_pos,
                        entry_price=self.cached_account.get("avg_entry_price", 0.0),
                        stop_loss_pct=self.config.stop_loss_pct,
                        take_profit_pct=self.config.take_profit_pct,
                        current_price=ticker_price,
                    )
                    with self._state_lock:
                        self.last_signal = asdict(sig)
            except Exception as exc:
                with self._state_lock:
                    self.last_error = f"刷新数据失败: {exc}"

        creds = load_env_credentials()
        cfg = self.config
        today_pnl = self.storage.get_today_realized_pnl(cfg.mode)
        circuit_breaker = (
            cfg.daily_max_loss_usdt > 0 and today_pnl <= -cfg.daily_max_loss_usdt
        )

        with self._state_lock:
            candles = self.cached_candles[-CHART_CANDLE_LIMIT:]
            fast_tail = self.cached_fast_ema[-len(candles):] if candles else []
            slow_tail = self.cached_slow_ema[-len(candles):] if candles else []
            merged_candles = [
                {
                    **bar,
                    "fast_ema": fast_tail[i] if i < len(fast_tail) else None,
                    "slow_ema": slow_tail[i] if i < len(slow_tail) else None,
                }
                for i, bar in enumerate(candles)
            ]
            account = self.cached_account or self._empty_account(cfg.symbol)
            ticker = dict(self.cached_ticker)
            last_signal = dict(self.last_signal) if self.last_signal else None
            last_tick_at = self.last_tick_at
            last_error = self.last_error
            running = self.running
            ws_status = dict(self.ws_status)
            quotes_copy = {k: dict(v) for k, v in self.watchlist_quotes.items()}

        return {
            "running": running,
            "config": asdict(cfg),
            "api_configured": creds["configured"],
            "proxy_configured": bool(creds["proxy"]),
            "ws_status": ws_status,
            "watchlist": self._build_watchlist_payload(cfg, quotes_copy),
            "active_display_symbol": format_display_symbol(cfg.symbol, cfg.market),
            "active_order_symbol": order_symbol_label(cfg.symbol, cfg.market),
            "last_tick_at": last_tick_at,
            "last_error": last_error,
            "last_signal": last_signal,
            "ticker": ticker,
            "account": account,
            "today_pnl": today_pnl,
            "circuit_breaker_active": circuit_breaker,
            "candles": merged_candles,
            "orders": self.storage.get_orders(mode=cfg.mode, limit=50),
            "logs": self.storage.get_logs(limit=80),
            "equity_snapshots": self.storage.get_equity_snapshots(mode=cfg.mode, limit=120),
        }
