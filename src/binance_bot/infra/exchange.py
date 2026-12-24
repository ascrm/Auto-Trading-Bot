import ccxt

from binance_bot.config import (
    load_env_credentials,
    normalize_market,
    order_symbol_label,
    to_binance_symbol,
)
from binance_bot.infra.storage import Storage


def _safe_float(value, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return num


class BinanceSpotClient:
    """币安交易客户端封装，支持现货与 U 本位永续公开行情及本地模拟盘。"""

    def __init__(
        self,
        mode: str,
        storage: Storage,
        paper_initial_usdt: float = 1000.0,
        fee_rate: float = 0.001,
        market: str = "spot",
    ) -> None:
        self.mode = mode
        self.market = normalize_market(market)
        self.storage = storage
        self.paper_initial_usdt = float(paper_initial_usdt)
        self.fee_rate = float(fee_rate)
        self._markets_loaded = False
        self._public_client = self._build_client(with_auth=False, enable_demo=False)
        self._trade_client = None
        if self.mode in ("demo", "live") and self.market == "spot":
            self._trade_client = self._build_client(
                with_auth=True,
                enable_demo=(self.mode == "demo"),
            )

    def update_settings(
        self,
        mode: str,
        market: str,
        paper_initial_usdt: float,
        fee_rate: float,
    ) -> None:
        """就地更新运行参数，复用公开行情 HTTP 连接池与已加载市场缓存。"""
        next_market = normalize_market(market)
        mode_or_market_changed = (mode != self.mode or next_market != self.market)
        self.mode = mode
        self.market = next_market
        self.paper_initial_usdt = float(paper_initial_usdt)
        self.fee_rate = float(fee_rate)
        if mode_or_market_changed:
            self._markets_loaded = False
            if self.mode in ("demo", "live") and self.market == "spot":
                self._trade_client = self._build_client(
                    with_auth=True,
                    enable_demo=(self.mode == "demo"),
                )
            else:
                self._trade_client = None

    @staticmethod
    def _build_client(with_auth: bool, enable_demo: bool) -> ccxt.binance:
        creds = load_env_credentials()
        params: dict = {
            "enableRateLimit": True,
            "timeout": 15000,
            "options": {"defaultType": "spot"},
        }
        if creds["proxy"]:
            params["proxies"] = {
                "http": creds["proxy"],
                "https": creds["proxy"],
            }
        if with_auth:
            params["apiKey"] = creds["api_key"]
            params["secret"] = creds["api_secret"]

        client = ccxt.binance(params)
        if enable_demo:
            if hasattr(client, "enable_demo_trading"):
                client.enable_demo_trading(True)
            else:
                client.set_sandbox_mode(True)
        return client

    def _require_trade_client(self) -> ccxt.binance:
        if self.market == "futures":
            raise ValueError("永续合约品种当前仅支持本地模拟盘与历史回测，暂不支持 Demo/实盘下单")
        creds = load_env_credentials()
        if not creds["configured"]:
            raise ValueError("未配置 BINANCE_API_KEY / BINANCE_API_SECRET，请先在 .env 中填写")
        if self._trade_client is None:
            self._trade_client = self._build_client(
                with_auth=True,
                enable_demo=(self.mode == "demo"),
            )
        return self._trade_client

    def _ensure_markets(self) -> ccxt.binance:
        client = self._require_trade_client()
        if not self._markets_loaded:
            client.load_markets()
            self._markets_loaded = True
        return client

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 120, market: str | None = None
    ) -> list[dict]:
        """拉取公开 K 线行情（现货走 api/v3，永续合约走 fapi/v1）。"""
        mkt = normalize_market(market or self.market)
        params = {
            "symbol": to_binance_symbol(symbol),
            "interval": timeframe,
            "limit": int(limit),
        }
        if mkt == "futures":
            raw = self._public_client.fapiPublicGetKlines(params)
        else:
            raw = self._public_client.publicGetKlines(params)
        return [
            {
                "ts": int(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
            }
            for row in raw
        ]

    def fetch_ticker(self, symbol: str, market: str | None = None) -> dict:
        """拉取实时 24h 行情（现货走 api/v3，永续合约走 fapi/v1）。"""
        mkt = normalize_market(market or self.market)
        params = {"symbol": to_binance_symbol(symbol)}
        if mkt == "futures":
            raw = self._public_client.fapiPublicGetTicker24hr(params)
        else:
            raw = self._public_client.publicGetTicker24hr(params)
        return {
            "last": _safe_float(raw.get("lastPrice")),
            "bid": _safe_float(raw.get("bidPrice")),
            "ask": _safe_float(raw.get("askPrice")),
            "change_pct": _safe_float(raw.get("priceChangePercent")),
            "high": _safe_float(raw.get("highPrice")),
            "low": _safe_float(raw.get("lowPrice")),
            "volume": _safe_float(raw.get("quoteVolume") or raw.get("volume")),
        }

    def _paper_pos_key(self, symbol: str) -> str:
        return f"{symbol}:PERP" if self.market == "futures" else symbol

    def _get_paper_wallet(self) -> dict:
        wallet = self.storage.get_state("paper_wallet")
        if not isinstance(wallet, dict) or "usdt" not in wallet:
            wallet = {"usdt": self.paper_initial_usdt, "positions": {}}
            self.storage.set_state("paper_wallet", wallet)
        wallet.setdefault("positions", {})
        return wallet

    def _save_paper_wallet(self, wallet: dict) -> None:
        self.storage.set_state("paper_wallet", wallet)

    def _position_meta_key(self, symbol: str) -> str:
        return f"pos_meta_{self.mode}_{symbol}"

    def get_account_summary(self, symbol: str, current_price: float) -> dict:
        """读取当前模式下的账户可用余额、持仓与浮动盈亏。"""
        base, quote = symbol.split("/")

        if self.mode == "paper":
            wallet = self._get_paper_wallet()
            usdt_free = _safe_float(wallet.get("usdt"))
            pos = wallet.get("positions", {}).get(self._paper_pos_key(symbol)) or {}
            base_free = _safe_float(pos.get("amount"))
            cost_usdt = _safe_float(pos.get("cost_usdt"))
            avg_entry_price = _safe_float(pos.get("avg_price"))
        else:
            client = self._require_trade_client()
            balance = client.fetch_balance()
            free_map = balance.get("free") or {}
            usdt_free = _safe_float(free_map.get(quote))
            base_free = _safe_float(free_map.get(base))
            meta = self.storage.get_state(self._position_meta_key(symbol), {}) or {}
            if base_free * current_price < 1.0:
                avg_entry_price = 0.0
                cost_usdt = 0.0
                if meta:
                    self.storage.set_state(self._position_meta_key(symbol), {})
            else:
                avg_entry_price = _safe_float(meta.get("avg_price"))
                cost_usdt = _safe_float(meta.get("cost_usdt"))
                if cost_usdt <= 0 and avg_entry_price > 0:
                    cost_usdt = base_free * avg_entry_price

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
        total_equity = usdt_free + position_value

        return {
            "base": base,
            "quote": quote,
            "usdt_free": usdt_free,
            "base_free": base_free,
            "avg_entry_price": avg_entry_price,
            "cost_usdt": cost_usdt,
            "position_value": position_value,
            "unrealized_pnl": unrealized_pnl,
            "unrealized_pnl_pct": unrealized_pnl_pct,
            "total_equity": total_equity,
        }

    def _extract_order_fill(
        self, order: dict, fallback_price: float, fallback_qty: float, fallback_cost: float
    ) -> tuple[float, float, float, float, str]:
        filled = _safe_float(order.get("filled"), fallback_qty)
        if filled <= 0:
            filled = fallback_qty
        cost = _safe_float(order.get("cost"), fallback_cost)
        price = _safe_float(order.get("average") or order.get("price"), fallback_price)
        if price <= 0 and filled > 0 and cost > 0:
            price = cost / filled
        if cost <= 0 and price > 0 and filled > 0:
            cost = price * filled

        fee_cost = 0.0
        fee_obj = order.get("fee")
        if isinstance(fee_obj, dict):
            fee_cost = _safe_float(fee_obj.get("cost"))
            fee_currency = fee_obj.get("currency")
            if fee_currency and fee_currency != "USDT" and price > 0:
                fee_cost = fee_cost * price
        elif isinstance(order.get("fees"), list):
            for item in order["fees"]:
                if isinstance(item, dict):
                    fc = _safe_float(item.get("cost"))
                    cur = item.get("currency")
                    fee_cost += fc * price if cur and cur != "USDT" and price > 0 else fc

        if fee_cost <= 0:
            fee_cost = cost * self.fee_rate

        exchange_order_id = str(order.get("id") or "")
        return price, filled, cost, fee_cost, exchange_order_id

    def execute_buy(
        self, symbol: str, usdt_amount: float, current_price: float, reason: str
    ) -> dict:
        """执行市价买入并落库成交记录。"""
        if current_price <= 0:
            raise ValueError("当前行情价格无效，无法下单")

        if self.mode == "paper":
            wallet = self._get_paper_wallet()
            if _safe_float(wallet.get("usdt")) < usdt_amount:
                raise ValueError("模拟盘 USDT 余额不足")

            fee = usdt_amount * self.fee_rate
            qty = (usdt_amount - fee) / current_price
            wallet["usdt"] = _safe_float(wallet["usdt"]) - usdt_amount

            pos_key = self._paper_pos_key(symbol)
            positions = wallet.setdefault("positions", {})
            prev = positions.get(pos_key) or {"amount": 0.0, "cost_usdt": 0.0, "avg_price": 0.0}
            new_amount = _safe_float(prev.get("amount")) + qty
            new_cost = _safe_float(prev.get("cost_usdt")) + usdt_amount
            avg_price = (
                (_safe_float(prev.get("amount")) * _safe_float(prev.get("avg_price")) + qty * current_price)
                / new_amount
                if new_amount > 0
                else current_price
            )
            positions[pos_key] = {
                "amount": new_amount,
                "cost_usdt": new_cost,
                "avg_price": avg_price,
            }
            self._save_paper_wallet(wallet)
            return self.storage.add_order(
                mode=self.mode,
                symbol=order_symbol_label(symbol, self.market),
                side="BUY",
                price=current_price,
                amount=qty,
                cost=usdt_amount,
                fee=fee,
                pnl=None,
                reason=reason,
                exchange_order_id="PAPER",
                status="filled",
            )

        client = self._ensure_markets()
        raw_qty = usdt_amount / current_price
        qty = float(client.amount_to_precision(symbol, raw_qty))
        if qty <= 0:
            raise ValueError("下单数量经过币安精度规整后为 0，请提高下单金额")

        order = client.create_market_buy_order(symbol, qty)
        fill_price, fill_qty, fill_cost, fee, ex_id = self._extract_order_fill(
            order, current_price, qty, usdt_amount
        )

        meta = self.storage.get_state(self._position_meta_key(symbol), {}) or {}
        prev_amt = _safe_float(meta.get("amount"))
        prev_cost = _safe_float(meta.get("cost_usdt"))
        total_amt = prev_amt + fill_qty
        total_cost = prev_cost + fill_cost
        avg_price = total_cost / total_amt if total_amt > 0 else fill_price
        self.storage.set_state(
            self._position_meta_key(symbol),
            {"amount": total_amt, "cost_usdt": total_cost, "avg_price": avg_price},
        )

        return self.storage.add_order(
            mode=self.mode,
            symbol=order_symbol_label(symbol, self.market),
            side="BUY",
            price=fill_price,
            amount=fill_qty,
            cost=fill_cost,
            fee=fee,
            pnl=None,
            reason=reason,
            exchange_order_id=ex_id,
            status="filled",
        )

    def execute_sell(
        self, symbol: str, base_amount: float, current_price: float, reason: str
    ) -> dict:
        """执行市价卖出并计算已实现盈亏。"""
        if current_price <= 0:
            raise ValueError("当前行情价格无效，无法卖出")

        if self.mode == "paper":
            wallet = self._get_paper_wallet()
            pos_key = self._paper_pos_key(symbol)
            positions = wallet.setdefault("positions", {})
            pos = positions.get(pos_key)
            if not pos or _safe_float(pos.get("amount")) <= 0:
                raise ValueError("模拟盘当前无持仓可卖出")

            held_qty = _safe_float(pos.get("amount"))
            held_cost = _safe_float(pos.get("cost_usdt"))
            sell_qty = min(base_amount, held_qty)
            gross = sell_qty * current_price
            fee = gross * self.fee_rate
            net_usdt = gross - fee
            cost_portion = held_cost * (sell_qty / held_qty) if held_qty > 0 else 0.0
            realized_pnl = net_usdt - cost_portion

            wallet["usdt"] = _safe_float(wallet.get("usdt")) + net_usdt
            remaining_qty = held_qty - sell_qty
            if remaining_qty < 1e-10:
                positions.pop(pos_key, None)
            else:
                positions[pos_key] = {
                    "amount": remaining_qty,
                    "cost_usdt": max(0.0, held_cost - cost_portion),
                    "avg_price": _safe_float(pos.get("avg_price")),
                }
            self._save_paper_wallet(wallet)
            return self.storage.add_order(
                mode=self.mode,
                symbol=order_symbol_label(symbol, self.market),
                side="SELL",
                price=current_price,
                amount=sell_qty,
                cost=gross,
                fee=fee,
                pnl=realized_pnl,
                reason=reason,
                exchange_order_id="PAPER",
                status="filled",
            )

        client = self._ensure_markets()
        qty = float(client.amount_to_precision(symbol, base_amount))
        if qty <= 0:
            raise ValueError("卖出数量经过币安精度规整后为 0")

        order = client.create_market_sell_order(symbol, qty)
        fill_price, fill_qty, fill_cost, fee, ex_id = self._extract_order_fill(
            order, current_price, qty, qty * current_price
        )

        meta = self.storage.get_state(self._position_meta_key(symbol), {}) or {}
        meta_cost = _safe_float(meta.get("cost_usdt"))
        realized_pnl = (fill_cost - fee - meta_cost) if meta_cost > 0 else None
        self.storage.set_state(self._position_meta_key(symbol), {})

        return self.storage.add_order(
            mode=self.mode,
            symbol=order_symbol_label(symbol, self.market),
            side="SELL",
            price=fill_price,
            amount=fill_qty,
            cost=fill_cost,
            fee=fee,
            pnl=realized_pnl,
            reason=reason,
            exchange_order_id=ex_id,
            status="filled",
        )
