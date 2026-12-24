import time

import ccxt

from binance_bot.config import (
    load_env_credentials,
    normalize_market,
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


class BinanceFuturesClient:
    """币安公开行情/衍生品数据客户端与 U 本位合约逐仓双向本地模拟盘账本。"""

    def __init__(
        self,
        mode: str,
        storage: Storage,
        paper_initial_usdt: float = 500.0,
        fee_rate: float = 0.0005,
        slippage_rate: float = 0.0008,
        market: str = "spot",
    ) -> None:
        self.mode = mode
        self.market = normalize_market(market)
        self.storage = storage
        self.paper_initial_usdt = float(paper_initial_usdt)
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self._public_client = self._build_client()

    @staticmethod
    def _build_client() -> ccxt.binance:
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
        return ccxt.binance(params)

    def update_settings(
        self,
        mode: str,
        market: str,
        paper_initial_usdt: float,
        fee_rate: float,
        slippage_rate: float = 0.0008,
    ) -> None:
        """就地更新运行参数，持续复用 HTTP Keep-Alive 连接池。"""
        self.mode = mode
        self.market = normalize_market(market)
        self.paper_initial_usdt = float(paper_initial_usdt)
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 250,
        market: str | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict]:
        """拉取公开 K 线行情（现货走 api/v3，永续合约走 fapi/v1）。"""
        mkt = normalize_market(market or self.market)
        params: dict = {
            "symbol": to_binance_symbol(symbol),
            "interval": timeframe,
            "limit": int(limit),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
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

    def fetch_ohlcv_range(
        self,
        symbol: str,
        timeframe: str,
        start_time: int,
        end_time: int,
        market: str = "futures",
        step_ms: int = 15 * 60 * 1000,
    ) -> list[dict]:
        """按时间区间分页拉取历史 K 线并去重排序。"""
        result_map: dict[int, dict] = {}
        cursor = int(start_time)
        while cursor < end_time:
            batch = self.fetch_ohlcv(
                symbol,
                timeframe,
                limit=1000,
                market=market,
                start_time=cursor,
                end_time=end_time,
            )
            if not batch:
                break
            for bar in batch:
                result_map[int(bar["ts"])] = bar
            last_ts = int(batch[-1]["ts"])
            if last_ts <= cursor or len(batch) < 1000:
                break
            cursor = last_ts + step_ms
            time.sleep(0.05)
        return [result_map[k] for k in sorted(result_map)]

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

    def fetch_all_futures_tickers(self) -> list[dict]:
        """拉取全市场 U 本位永续合约 24h 行情。"""
        rows = self._public_client.fapiPublicGetTicker24hr()
        if not isinstance(rows, list):
            return []
        result: list[dict] = []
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

    def fetch_open_interest_hist(
        self,
        symbol: str,
        period: str = "5m",
        limit: int = 30,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict]:
        """拉取币安合约历史未平仓量（最近 30 天）。"""
        params: dict = {
            "symbol": to_binance_symbol(symbol),
            "period": period,
            "limit": min(500, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = self._public_client.fapiDataGetOpenInterestHist(params)
        if not isinstance(rows, list):
            return []
        return [
            {
                "ts": int(r["timestamp"]),
                "value": _safe_float(r.get("sumOpenInterestValue")),
            }
            for r in rows
            if r.get("timestamp") is not None
        ]

    def fetch_taker_ratio_hist(
        self,
        symbol: str,
        period: str = "5m",
        limit: int = 12,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict]:
        """拉取币安合约主动买卖比历史（最近 30 天）。"""
        params: dict = {
            "symbol": to_binance_symbol(symbol),
            "period": period,
            "limit": min(500, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = self._public_client.fapiDataGetTakerlongshortRatio(params)
        if not isinstance(rows, list):
            return []
        return [
            {
                "ts": int(r["timestamp"]),
                "ratio": _safe_float(r.get("buySellRatio")),
            }
            for r in rows
            if r.get("timestamp") is not None
        ]

    def fetch_premium_index(self, symbol: str | None = None) -> list[dict]:
        """拉取实时标记价与预测资金费率。"""
        params = {"symbol": to_binance_symbol(symbol)} if symbol else {}
        raw = self._public_client.fapiPublicGetPremiumIndex(params)
        rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        result: list[dict] = []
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

    def fetch_funding_rate_hist(
        self,
        symbol: str,
        limit: int = 100,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[dict]:
        """拉取历史结算资金费率序列。"""
        params: dict = {
            "symbol": to_binance_symbol(symbol),
            "limit": min(1000, max(1, int(limit))),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        rows = self._public_client.fapiPublicGetFundingRate(params)
        if not isinstance(rows, list):
            return []
        return [
            {
                "ts": int(r["fundingTime"]),
                "rate": _safe_float(r.get("fundingRate")),
            }
            for r in rows
            if r.get("fundingTime") is not None
        ]

    def fetch_derivatives_range(
        self, symbol: str, start_time: int, end_time: int
    ) -> tuple[list[dict], list[dict], list[dict]]:
        """按倒序游标分页拉取指定时间范围的 5m OI、5m 主动买卖比与资金费率历史。"""
        # 币安衍生品接口同时传 startTime/endTime 时返回靠近 endTime 的最新 500 条，必须向前翻页
        oi_map: dict[int, dict] = {}
        end_cursor = int(end_time)
        for _ in range(30):
            if end_cursor <= start_time:
                break
            batch = self.fetch_open_interest_hist(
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
            time.sleep(0.03)

        ratio_map: dict[int, dict] = {}
        end_cursor = int(end_time)
        for _ in range(30):
            if end_cursor <= start_time:
                break
            batch = self.fetch_taker_ratio_hist(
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
            time.sleep(0.03)

        fund_hist = self.fetch_funding_rate_hist(
            symbol, limit=1000, start_time=start_time, end_time=end_time
        )
        return (
            [oi_map[k] for k in sorted(oi_map)],
            [ratio_map[k] for k in sorted(ratio_map)],
            fund_hist,
        )

    def get_futures_wallet(self) -> dict:
        """读取本地 U 本位合约模拟钱包。"""
        wallet = self.storage.get_state("futures_paper_wallet")
        if not isinstance(wallet, dict) or "wallet_balance" not in wallet:
            wallet = {
                "wallet_balance": self.paper_initial_usdt,
                "positions": {},
            }
            self.storage.set_state("futures_paper_wallet", wallet)
        wallet.setdefault("positions", {})
        return wallet

    def save_futures_wallet(self, wallet: dict) -> None:
        self.storage.set_state("futures_paper_wallet", wallet)

    def get_futures_account_summary(self, price_map: dict[str, float]) -> dict:
        """按最新价格汇总逐仓合约模拟盘余额、保证金、浮盈与全部持仓。"""
        wallet = self.get_futures_wallet()
        wallet_balance = _safe_float(wallet.get("wallet_balance"))
        pos_map: dict = wallet.get("positions") or {}
        now_ms = int(time.time() * 1000)

        used_margin = 0.0
        total_upnl = 0.0
        positions_list: list[dict] = []

        for raw_sym, pos in pos_map.items():
            entry = _safe_float(pos.get("entry_price"))
            qty = _safe_float(pos.get("qty"))
            margin = _safe_float(pos.get("margin"))
            side = str(pos.get("side") or "LONG").upper()
            mark = _safe_float(price_map.get(raw_sym), entry)
            upnl = (mark - entry) * qty if side == "LONG" else (entry - mark) * qty
            upnl_pct = (upnl / margin * 100.0) if margin > 0 else 0.0
            used_margin += margin
            total_upnl += upnl
            opened_ms = int(pos.get("opened_at_ms") or now_ms)
            positions_list.append(
                {
                    **pos,
                    "symbol": raw_sym,
                    "side": side,
                    "mark_price": mark,
                    "notional": mark * qty,
                    "unrealized_pnl": upnl,
                    "unrealized_pnl_pct": upnl_pct,
                    "hold_minutes": max(0, int((now_ms - opened_ms) / 60000)),
                }
            )

        total_equity = wallet_balance + total_upnl
        available_margin = max(0.0, wallet_balance - used_margin)
        return {
            "wallet_balance": wallet_balance,
            "used_margin": used_margin,
            "available_margin": available_margin,
            "unrealized_pnl": total_upnl,
            "total_equity": total_equity,
            "positions": positions_list,
            "position_map": pos_map,
        }

    def _apply_slippage(self, price: float, side: str, is_open: bool) -> float:
        if is_open:
            return price * (1.0 + self.slippage_rate) if side == "LONG" else price * (1.0 - self.slippage_rate)
        return price * (1.0 - self.slippage_rate) if side == "LONG" else price * (1.0 + self.slippage_rate)

    def open_paper_position(
        self,
        symbol: str,
        side: str,
        notional_usdt: float,
        current_price: float,
        leverage: int,
        stop_loss: float,
        strategy: str,
        reason: str,
        meta: dict | None = None,
    ) -> dict:
        """在本地模拟盘开立 U 本位逐仓合约仓位。"""
        if current_price <= 0 or notional_usdt < 10.0:
            raise ValueError("开仓价格或名义金额无效")

        raw_sym = to_binance_symbol(symbol)
        norm_side = str(side).upper()
        if norm_side not in ("LONG", "SHORT"):
            raise ValueError("开仓方向仅支持 LONG 或 SHORT")

        wallet = self.get_futures_wallet()
        positions = wallet.setdefault("positions", {})
        if raw_sym in positions:
            raise ValueError(f"{raw_sym} 当前已有持仓")

        lev = max(1, int(leverage))
        fill_price = self._apply_slippage(current_price, norm_side, is_open=True)
        qty = notional_usdt / fill_price
        margin = notional_usdt / lev
        fee = notional_usdt * self.fee_rate

        used_margin = sum(_safe_float(p.get("margin")) for p in positions.values())
        avail = _safe_float(wallet.get("wallet_balance")) - used_margin
        if avail < margin + fee:
            raise ValueError(f"可用保证金不足（可用 {avail:.2f}，需 {margin + fee:.2f} USDT）")

        wallet["wallet_balance"] = _safe_float(wallet.get("wallet_balance")) - fee
        now_ms = int(time.time() * 1000)
        extra = meta or {}
        positions[raw_sym] = {
            "symbol": raw_sym,
            "side": norm_side,
            "strategy": strategy,
            "entry_price": fill_price,
            "qty": qty,
            "notional": notional_usdt,
            "margin": margin,
            "leverage": lev,
            "stop_loss": float(stop_loss),
            "init_stop_loss": float(stop_loss),
            "peak_price": fill_price,
            "trough_price": fill_price,
            "entry_fee_share": fee,
            "opened_at_ms": now_ms,
            "partial_closed": False,
            "trailing_activated": False,
            "trailing_activation": _safe_float(extra.get("trailing_activation")),
            "trailing_callback_pct": _safe_float(extra.get("trailing_callback_pct")),
            "peak_oi": _safe_float(extra.get("peak_oi")),
        }
        self.save_futures_wallet(wallet)

        return self.storage.add_order(
            mode="paper",
            symbol=f"{raw_sym} (永续)",
            side=f"OPEN_{norm_side}",
            price=fill_price,
            amount=qty,
            cost=notional_usdt,
            fee=fee,
            pnl=None,
            reason=f"[{strategy}] {reason}",
            exchange_order_id="PAPER",
            status="filled",
        )

    def close_paper_position(
        self,
        symbol: str,
        current_price: float,
        reason: str,
        close_ratio: float = 1.0,
    ) -> dict:
        """在本地模拟盘平仓（支持 100% 全平与 50% 分批止盈）。"""
        if current_price <= 0:
            raise ValueError("平仓价格无效")

        raw_sym = to_binance_symbol(symbol)
        wallet = self.get_futures_wallet()
        positions = wallet.setdefault("positions", {})
        pos = positions.get(raw_sym)
        if not pos:
            raise ValueError(f"{raw_sym} 当前无持仓可平")

        ratio = max(0.05, min(1.0, float(close_ratio)))
        side = str(pos.get("side") or "LONG").upper()
        entry = _safe_float(pos.get("entry_price"))
        full_qty = _safe_float(pos.get("qty"))
        close_qty = full_qty * ratio
        fill_price = self._apply_slippage(current_price, side, is_open=False)
        gross = close_qty * fill_price
        fee = gross * self.fee_rate
        upnl = (fill_price - entry) * close_qty if side == "LONG" else (entry - fill_price) * close_qty
        entry_fee_part = _safe_float(pos.get("entry_fee_share")) * ratio
        net_pnl = upnl - fee - entry_fee_part

        wallet["wallet_balance"] = _safe_float(wallet.get("wallet_balance")) + upnl - fee
        if ratio >= 0.999:
            positions.pop(raw_sym, None)
            side_label = f"CLOSE_{side}"
        else:
            remain_ratio = 1.0 - ratio
            pos["qty"] = full_qty - close_qty
            pos["margin"] = _safe_float(pos.get("margin")) * remain_ratio
            pos["notional"] = _safe_float(pos.get("notional")) * remain_ratio
            pos["entry_fee_share"] = _safe_float(pos.get("entry_fee_share")) - entry_fee_part
            pos["partial_closed"] = True
            positions[raw_sym] = pos
            side_label = f"PARTIAL_{side}"

        self.save_futures_wallet(wallet)
        strategy = str(pos.get("strategy") or "")
        return self.storage.add_order(
            mode="paper",
            symbol=f"{raw_sym} (永续)",
            side=side_label,
            price=fill_price,
            amount=close_qty,
            cost=gross,
            fee=fee,
            pnl=net_pnl,
            reason=f"[{strategy}] {reason}" if strategy else reason,
            exchange_order_id="PAPER",
            status="filled",
        )

    def update_paper_position(self, symbol: str, updates: dict) -> dict | None:
        raw_sym = to_binance_symbol(symbol)
        wallet = self.get_futures_wallet()
        positions = wallet.setdefault("positions", {})
        pos = positions.get(raw_sym)
        if not pos:
            return None
        pos.update(updates)
        positions[raw_sym] = pos
        self.save_futures_wallet(wallet)
        return dict(pos)

    def reset_futures_paper(self, initial_usdt: float) -> dict:
        self.storage.reset_paper_account(initial_usdt)
        wallet = {"wallet_balance": float(initial_usdt), "positions": {}}
        self.storage.set_state("futures_paper_wallet", wallet)
        self.storage.set_state("risk_state", {})
        self.storage.set_state("cooldowns", {})
        return wallet
