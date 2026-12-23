import threading
from dataclasses import asdict
from datetime import datetime

from binance_bot.config import (
    BotConfig,
    load_config,
    load_env_credentials,
    save_config,
    validate_config,
)
from binance_bot.core.backtest import simulate_ema_backtest
from binance_bot.core.risk import check_buy_risk, check_sell_risk
from binance_bot.core.strategy import SignalResult, calc_ema, evaluate_signal
from binance_bot.infra.exchange import BinanceSpotClient
from binance_bot.infra.logger import get_logger
from binance_bot.infra.storage import Storage


class TradingEngine:
    """自动交易核心引擎：管理行情刷新、策略评估、风控下单与后台循环。"""

    def __init__(self, storage: Storage, config: BotConfig | None = None) -> None:
        self.storage = storage
        self.config = config or load_config()
        self.exchange = self._create_exchange(self.config)
        self._logger = get_logger("engine")

        self._state_lock = threading.Lock()
        self._trade_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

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

        self._log("INFO", f"交易引擎初始化完成，当前模式: {self.config.mode}")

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
        )

    def start(self) -> dict:
        with self._state_lock:
            if self.running and self._thread and self._thread.is_alive():
                return {"running": True, "message": "机器人已在运行中"}

            if self.config.mode in ("demo", "live") and not load_env_credentials()["configured"]:
                raise ValueError("当前模式需要先在 .env 中配置 BINANCE_API_KEY 和 BINANCE_API_SECRET")

            self._stop_event.clear()
            self.running = True
            self._thread = threading.Thread(target=self._loop, name="trading-loop", daemon=True)
            self._thread.start()

        self._log(
            "INFO",
            f"启动自动交易 [{self.config.mode}] {self.config.symbol} ({self.config.timeframe})",
        )
        return {"running": True}

    def stop(self) -> dict:
        with self._state_lock:
            was_running = self.running
            self.running = False
            self._stop_event.set()
            thread = self._thread

        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=3.0)

        if was_running:
            self._log("INFO", "已停止自动交易循环")
        return {"running": False}

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:
                msg = f"后台循环异常: {exc}"
                with self._state_lock:
                    self.last_error = msg
                self._log("ERROR", msg)
            self._stop_event.wait(self.config.poll_interval_sec)

    def refresh_market(self) -> None:
        cfg = self.config
        candles = self.exchange.fetch_ohlcv(cfg.symbol, cfg.timeframe, limit=120)
        ticker = self.exchange.fetch_ticker(cfg.symbol)
        current_price = ticker.get("last") or (candles[-1]["close"] if candles else 0.0)
        closes = [float(c["close"]) for c in candles]
        fast_ema = calc_ema(closes, cfg.fast_period)
        slow_ema = calc_ema(closes, cfg.slow_period)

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
                symbol=cfg.symbol,
                usdt_balance=account["usdt_free"],
                base_balance=account["base_free"],
                price=current_price,
                total_equity=account["total_equity"],
            )
            self.last_snapshot_at = now_ts

        with self._state_lock:
            self.cached_candles = candles
            self.cached_fast_ema = fast_ema
            self.cached_slow_ema = slow_ema
            self.cached_ticker = ticker
            self.cached_account = account
            self.last_tick_at = self.storage.now_str()
            self.last_error = account_error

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

    def run_once(self) -> dict:
        """执行一次完整检查：刷新行情 -> 策略信号 -> 风控校验 -> 下单执行。"""
        with self._trade_lock:
            cfg = self.config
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

            candles = self.cached_candles
            ticker = self.cached_ticker
            account = self.cached_account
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
            )

            with self._state_lock:
                self.last_signal = asdict(sig)

            executed_order = None
            is_risk_exit = "止损" in sig.reason or "止盈" in sig.reason

            if sig.action == "BUY":
                if self.last_handled_candle_ts == sig.candle_ts:
                    return {"signal": asdict(sig), "order": None, "note": "当前K线已处理过信号"}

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
                        f"自动买入 {cfg.symbol} 金额 {cfg.order_usdt:.2f} USDT @ {executed_order['price']:.2f} ({sig.reason})",
                    )
                else:
                    self.last_handled_candle_ts = sig.candle_ts
                    self._log("WARN", f"买入信号被风控拦截: {risk_msg}")

            elif sig.action == "SELL":
                if not is_risk_exit and self.last_handled_candle_ts == sig.candle_ts:
                    return {"signal": asdict(sig), "order": None, "note": "当前K线已处理过信号"}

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
                        f"自动卖出 {cfg.symbol} 数量 {executed_order['amount']:.6f} @ {executed_order['price']:.2f}{pnl_text} ({sig.reason})",
                    )
                else:
                    self.last_handled_candle_ts = sig.candle_ts
                    self._log("WARN", f"卖出信号被风控拦截: {risk_msg}")

            if executed_order:
                refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
                self.storage.add_equity_snapshot(
                    mode=cfg.mode,
                    symbol=cfg.symbol,
                    usdt_balance=refreshed["usdt_free"],
                    base_balance=refreshed["base_free"],
                    price=current_price,
                    total_equity=refreshed["total_equity"],
                )
                self.last_snapshot_at = datetime.now().timestamp()
                with self._state_lock:
                    self.cached_account = refreshed

            return {"signal": asdict(sig), "order": executed_order}

    def manual_buy(self, usdt_amount: float | None = None) -> dict:
        with self._trade_lock:
            cfg = self.config
            target_usdt = float(usdt_amount) if usdt_amount is not None else cfg.order_usdt
            ticker = self.exchange.fetch_ticker(cfg.symbol)
            current_price = ticker.get("last") or 0.0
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

            order = self.exchange.execute_buy(
                symbol=cfg.symbol,
                usdt_amount=target_usdt,
                current_price=current_price,
                reason="手动买入",
            )
            self._log(
                "TRADE",
                f"手动买入 {cfg.symbol} {target_usdt:.2f} USDT @ {order['price']:.2f}",
            )
            refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
            self.storage.add_equity_snapshot(
                mode=cfg.mode,
                symbol=cfg.symbol,
                usdt_balance=refreshed["usdt_free"],
                base_balance=refreshed["base_free"],
                price=current_price,
                total_equity=refreshed["total_equity"],
            )
            with self._state_lock:
                self.cached_ticker = ticker
                self.cached_account = refreshed
            return order

    def manual_sell(self) -> dict:
        with self._trade_lock:
            cfg = self.config
            ticker = self.exchange.fetch_ticker(cfg.symbol)
            current_price = ticker.get("last") or 0.0
            if current_price <= 0:
                raise ValueError("无法获取当前有效行情价格")

            account = self.exchange.get_account_summary(cfg.symbol, current_price)
            allowed, risk_msg = check_sell_risk(account["base_free"], current_price)
            if not allowed:
                self._log("WARN", f"手动卖出被风控拦截: {risk_msg}")
                raise ValueError(risk_msg)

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
                f"手动卖出 {cfg.symbol} {order['amount']:.6f} @ {order['price']:.2f}{pnl_text}",
            )
            refreshed = self.exchange.get_account_summary(cfg.symbol, current_price)
            self.storage.add_equity_snapshot(
                mode=cfg.mode,
                symbol=cfg.symbol,
                usdt_balance=refreshed["usdt_free"],
                base_balance=refreshed["base_free"],
                price=current_price,
                total_equity=refreshed["total_equity"],
            )
            with self._state_lock:
                self.cached_ticker = ticker
                self.cached_account = refreshed
            return order

    def run_backtest(self, params: dict) -> dict:
        """拉取历史 K 线并调用纯核心回测引擎。"""
        cfg = self.config
        symbol = str(params.get("symbol") or cfg.symbol).strip().upper()
        timeframe = str(params.get("timeframe") or cfg.timeframe).strip()
        limit = max(60, min(int(params.get("limit") or 500), 1000))
        fast_period = int(params.get("fast_period") or cfg.fast_period)
        slow_period = int(params.get("slow_period") or cfg.slow_period)
        initial_usdt = float(params.get("initial_usdt") or cfg.paper_initial_usdt)
        order_usdt = float(params.get("order_usdt") or cfg.order_usdt)
        stop_loss_pct = float(
            params["stop_loss_pct"] if "stop_loss_pct" in params else cfg.stop_loss_pct
        )
        take_profit_pct = float(
            params["take_profit_pct"] if "take_profit_pct" in params else cfg.take_profit_pct
        )
        fee_rate = float(params["fee_rate"] if "fee_rate" in params else cfg.fee_rate)

        candles = self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        return simulate_ema_backtest(
            candles=candles,
            symbol=symbol,
            timeframe=timeframe,
            fast_period=fast_period,
            slow_period=slow_period,
            initial_usdt=initial_usdt,
            order_usdt=order_usdt,
            stop_loss_pct=stop_loss_pct,
            take_profit_pct=take_profit_pct,
            fee_rate=fee_rate,
        )

    def update_config(self, raw: dict, confirm_live: bool = False) -> BotConfig:
        new_cfg = validate_config(raw)
        creds = load_env_credentials()

        if new_cfg.mode == "live":
            if not confirm_live:
                raise ValueError("切换到实盘模式必须勾选实盘风险确认")
            if not creds["configured"]:
                raise ValueError("切换到实盘模式前，请先在 .env 配置真实币安 API Key")
        elif new_cfg.mode == "demo" and not creds["configured"]:
            raise ValueError("切换到币安 Demo 模式前，请先在 .env 配置 Demo API Key")

        mode_or_symbol_changed = (
            new_cfg.mode != self.config.mode or new_cfg.symbol != self.config.symbol
        )
        if mode_or_symbol_changed and self.running:
            self.stop()

        with self._trade_lock:
            self.config = new_cfg
            save_config(new_cfg)
            self.exchange = self._create_exchange(new_cfg)
            self.last_handled_candle_ts = None
            with self._state_lock:
                self.cached_candles = []
                self.cached_fast_ema = []
                self.cached_slow_ema = []
                self.cached_ticker = {}
                self.cached_account = {}
                self.last_signal = None
                self.last_error = None

        self._log(
            "INFO",
            f"配置已更新: 模式={new_cfg.mode}, 交易对={new_cfg.symbol}, 周期={new_cfg.timeframe}, EMA({new_cfg.fast_period}/{new_cfg.slow_period})",
        )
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
            candles = self.cached_candles[-100:]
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

        return {
            "running": running,
            "config": asdict(cfg),
            "api_configured": creds["configured"],
            "proxy_configured": bool(creds["proxy"]),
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
