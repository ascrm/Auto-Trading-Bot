"""币安 U 本位永续合约实盘/测试网执行器（幂等下单 + 2026 Algo 条件保护单 + 无空窗移损）。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import aiohttp

from binance_bot.config.settings import EnvSettings, to_binance_symbol
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.base import (
    ONE,
    ZERO,
    D,
    ExecutionResult,
    OrderRequest,
    OrderState,
    ProtectionResult,
    dec_to_float,
    floor_step,
    gen_client_order_id,
    quantize_usdt,
    round_tick,
)
from binance_bot.execution.binance_rest import (
    FUTURES_REST_BASE,
    TESTNET_FUTURES_REST_BASE,
    BinanceRestClient,
)
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger


class BinanceBroker:
    """实盘与测试网 U 本位永续合约执行器，严格区分 /fapi/v1/order 与 /fapi/v1/algoOrder。"""

    def __init__(
        self,
        *,
        env: EnvSettings,
        mode: str,
        repository: TradingRepository,
        rest_client: BinanceRestClient,
        rate_limiter: BinanceRateLimiter,
        leverage: int = 3,
    ) -> None:
        self.env = env
        self.mode = mode.upper()
        self.use_testnet = self.mode == "TESTNET"
        self.base_url = TESTNET_FUTURES_REST_BASE if self.use_testnet else FUTURES_REST_BASE
        self.api_key, self.api_secret = env.active_credentials(self.mode)
        self.proxy = env.effective_proxy or None
        self.repo = repository
        self.rest = rest_client
        self.rate_limiter = rate_limiter
        self.leverage = max(1, int(leverage))
        self._session: aiohttp.ClientSession | None = None
        self._margin_ready: set[str] = set()
        self._logger = get_logger("execution.binance_broker")

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15, sock_connect=10, sock_read=12)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def _sign(self, params: dict[str, Any]) -> str:
        query = urlencode(params)
        sig = hmac.new(self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{query}&signature={sig}"

    async def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        weight: int = 1,
        priority: str = "normal",
    ) -> Any:
        if not self.api_key or not self.api_secret:
            raise RuntimeError(f"{self.mode} 模式未配置币安 API Key / Secret")

        req_params = {k: v for k, v in (params or {}).items() if v is not None}
        req_params["timestamp"] = int(time.time() * 1000)
        req_params["recvWindow"] = 5000
        signed_query = self._sign(req_params)
        url = f"{self.base_url}{path}?{signed_query}"
        headers = {"X-MBX-APIKEY": self.api_key}

        await self.rate_limiter.acquire(weight=weight, priority=priority)
        session = await self._get_session()
        async with session.request(method.upper(), url, headers=headers, proxy=self.proxy) as resp:
            self.rate_limiter.update_from_headers(resp.headers)
            text = await resp.text()
            if resp.status == 429:
                raise RuntimeError(f"币安限频 429 ({path}): {text[:200]}")
            if resp.status == 418:
                self.rate_limiter.record_ban(120.0)
                raise RuntimeError(f"币安 IP 封禁 418 ({path}): {text[:200]}")
            if resp.status >= 400:
                raise RuntimeError(f"币安私有接口报错 HTTP {resp.status} ({path}): {text[:300]}")
            return await resp.json()

    async def initialize_account(self) -> None:
        """强制切换单向持仓模式（dualSidePosition=false）并预热交易规则。"""
        await self.rest.fetch_exchange_info_rules(force=False)
        try:
            await self._signed_request(
                "POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}, priority="high"
            )
        except RuntimeError as exc:
            # -4059 表示已是单向持仓模式，属正常状态
            if "-4059" not in str(exc):
                self._logger.warning("init_position_mode_warning", error=str(exc))

    async def _ensure_isolated_and_leverage(self, symbol: str, leverage: int) -> None:
        raw_sym = to_binance_symbol(symbol)
        if raw_sym in self._margin_ready:
            return
        try:
            await self._signed_request(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": raw_sym, "marginType": "ISOLATED"},
                priority="high",
            )
        except RuntimeError as exc:
            if "-4046" not in str(exc):
                self._logger.warning("set_margin_type_warning", symbol=raw_sym, error=str(exc))
        await self._signed_request(
            "POST",
            "/fapi/v1/leverage",
            {"symbol": raw_sym, "leverage": max(1, int(leverage))},
            priority="high",
        )
        self._margin_ready.add(raw_sym)

    async def fetch_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> dict[str, Any] | None:
        raw_sym = to_binance_symbol(symbol)
        try:
            data = await self._signed_request(
                "GET",
                "/fapi/v1/order",
                {"symbol": raw_sym, "origClientOrderId": client_order_id},
                priority="high",
            )
            return data if isinstance(data, dict) else None
        except RuntimeError as exc:
            if "-2013" in str(exc):
                return None
            raise

    @staticmethod
    def _map_status(raw_status: str) -> OrderState:
        s = str(raw_status or "").upper()
        if s == "FILLED":
            return OrderState.FILLED
        if s == "PARTIALLY_FILLED":
            return OrderState.PARTIAL
        if s in ("CANCELED", "EXPIRED", "REJECTED"):
            return OrderState.CANCELED
        if s == "NEW":
            return OrderState.OPEN
        return OrderState.PENDING

    @staticmethod
    def _api_side(side: str) -> str:
        s = str(side or "").upper()
        if s in ("BUY", "LONG", "OPEN_LONG"):
            return "BUY"
        return "SELL"

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> ExecutionResult:
        """幂等下单：先落库 PENDING，超时必须反查确认状态，严禁盲目重发。"""
        raw_sym = to_binance_symbol(req.symbol)
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(req.quantity, rules.step_size)
        if qty < rules.min_qty:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=req.client_order_id,
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=req.side,
                message=f"向下对齐 stepSize 后数量 {qty} 小于最小下单量 {rules.min_qty}",
            )

        check_px = round_tick(req.price, rules.tick_size) if req.price else mark_price
        if not req.reduce_only and check_px * qty < max(rules.min_notional, Decimal("10")):
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=req.client_order_id,
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=req.side,
                message=f"名义下单额低于最小限制 {max(rules.min_notional, Decimal('10'))} USDT",
            )

        await self._ensure_isolated_and_leverage(raw_sym, req.leverage or self.leverage)
        api_side = self._api_side(req.side)
        order_type = str(req.order_type or "MARKET").upper()
        params: dict[str, Any] = {
            "symbol": raw_sym,
            "side": api_side,
            "type": order_type,
            "quantity": str(qty),
            "newClientOrderId": req.client_order_id[:36],
        }
        if req.reduce_only:
            params["reduceOnly"] = "true"
        if order_type == "LIMIT" and req.price:
            params["price"] = str(round_tick(req.price, rules.tick_size))
            params["timeInForce"] = "GTC"

        await self.repo.create_order(
            client_order_id=req.client_order_id,
            symbol=raw_sym,
            side=req.side,
            order_type=order_type,
            price=check_px,
            quantity=qty,
            status=OrderState.PENDING.value,
            reduce_only=req.reduce_only,
            strategy=req.strategy,
            reason=req.reason,
        )

        try:
            raw = await self._signed_request(
                "POST", "/fapi/v1/order", params, weight=1, priority="high" if req.reduce_only else "normal"
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as exc:
            self._logger.warning(
                "order_submit_uncertain_rechecking",
                symbol=raw_sym,
                client_order_id=req.client_order_id,
                error=str(exc),
            )
            checked = await self.fetch_order_by_client_id(raw_sym, req.client_order_id)
            if checked is None:
                await self.repo.update_order_status(
                    req.client_order_id, status=OrderState.FAILED.value, reason=str(exc)
                )
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=req.side,
                    message=str(exc),
                )
            raw = checked

        state = self._map_status(str(raw.get("status") or ""))
        avg_price = D(raw.get("avgPrice") or raw.get("price") or check_px)
        filled_qty = D(raw.get("executedQty") or "0")
        ex_id = str(raw.get("orderId") or "")
        await self.repo.update_order_status(
            req.client_order_id,
            status=state.value,
            exchange_order_id=ex_id,
            price=avg_price,
            filled_qty=filled_qty,
        )

        # 开仓成交后必须立刻挂出交易所端 STOP_MARKET 保护单，连续 3 次失败立即市价平仓兜底
        if not req.reduce_only and req.sl_price and filled_qty > ZERO and state in (OrderState.FILLED, OrderState.PARTIAL):
            pos_side = "LONG" if api_side == "BUY" else "SHORT"
            prot = await self.set_protection_orders(
                raw_sym, pos_side, filled_qty, D(req.sl_price), D(req.tp_price) if req.tp_price else None
            )
            if not prot.ok:
                self._logger.error(
                    "protection_failed_emergency_close",
                    symbol=raw_sym,
                    client_order_id=req.client_order_id,
                    error=prot.message,
                )
                await self.close_position(raw_sym, avg_price, "挂止损单连续失败，紧急市价平仓", ONE, pos_side)
                return ExecutionResult(
                    ok=False,
                    order_id=ex_id,
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=req.side,
                    price=avg_price,
                    quantity=qty,
                    filled_qty=filled_qty,
                    message=f"止损保护单失败已紧急平仓: {prot.message}",
                    raw=raw,
                )

        return ExecutionResult(
            ok=True,
            order_id=ex_id,
            client_order_id=req.client_order_id,
            status=state,
            symbol=raw_sym,
            side=req.side,
            price=avg_price,
            quantity=qty,
            filled_qty=filled_qty,
            message="下单成功",
            raw=raw,
        )

    async def set_protection_orders(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        stop_loss: Decimal,
        take_profit: Decimal | None = None,
        old_stop_order_id: str | None = None,
    ) -> ProtectionResult:
        """通过 2026 Algo 接口挂 STOP_MARKET 保护单；移损时先挂新单再撤旧单（无空窗）。"""
        raw_sym = to_binance_symbol(symbol)
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(quantity, rules.step_size)
        trigger_px = round_tick(stop_loss, rules.tick_size)
        close_side = "SELL" if str(side).upper() == "LONG" else "BUY"

        new_algo_id = ""
        last_err = ""
        for attempt in range(3):
            cid = gen_client_order_id("prot", f"sl{attempt}")
            try:
                resp = await self._signed_request(
                    "POST",
                    "/fapi/v1/algoOrder",
                    {
                        "algoType": "CONDITIONAL",
                        "symbol": raw_sym,
                        "side": close_side,
                        "type": "STOP_MARKET",
                        "triggerPrice": str(trigger_px),
                        "quantity": str(qty),
                        "workingType": "MARK_PRICE",
                        "reduceOnly": "true",
                        "clientAlgoId": cid,
                    },
                    priority="high",
                )
                new_algo_id = str(resp.get("algoId") or resp.get("clientAlgoId") or "")
                break
            except Exception as exc:
                last_err = str(exc)
                self._logger.warning("algo_sl_retry", symbol=raw_sym, attempt=attempt + 1, error=last_err)
                await asyncio.sleep(0.5 * (attempt + 1))

        if not new_algo_id:
            return ProtectionResult(ok=False, message=last_err or "挂止损 Algo 单失败")

        if old_stop_order_id and old_stop_order_id != new_algo_id:
            try:
                await self.cancel_algo_order(raw_sym, old_stop_order_id)
            except Exception as exc:
                self._logger.warning("cancel_old_algo_sl_failed", symbol=raw_sym, algo_id=old_stop_order_id, error=str(exc))

        tp_id = ""
        if take_profit is not None and D(take_profit) > ZERO:
            tp_px = round_tick(take_profit, rules.tick_size)
            try:
                tp_resp = await self._signed_request(
                    "POST",
                    "/fapi/v1/algoOrder",
                    {
                        "algoType": "CONDITIONAL",
                        "symbol": raw_sym,
                        "side": close_side,
                        "type": "TAKE_PROFIT_MARKET",
                        "triggerPrice": str(tp_px),
                        "quantity": str(qty),
                        "workingType": "MARK_PRICE",
                        "reduceOnly": "true",
                        "clientAlgoId": gen_client_order_id("prot", "tp"),
                    },
                    priority="high",
                )
                tp_id = str(tp_resp.get("algoId") or "")
            except Exception as exc:
                self._logger.warning("algo_tp_failed", symbol=raw_sym, error=str(exc))

        return ProtectionResult(
            ok=True,
            stop_order_id=new_algo_id,
            take_profit_order_id=tp_id,
            stop_price=trigger_px,
        )

    async def get_open_algo_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = {"symbol": to_binance_symbol(symbol)} if symbol else None
        rows = await self._signed_request("GET", "/fapi/v1/openAlgoOrders", params=params, priority="high")
        if isinstance(rows, list):
            return rows
        if isinstance(rows, dict) and isinstance(rows.get("orders"), list):
            return rows["orders"]
        return []

    async def cancel_algo_order(self, symbol: str, algo_id: str) -> bool:
        await self._signed_request(
            "DELETE",
            "/fapi/v1/algoOrder",
            {"symbol": to_binance_symbol(symbol), "algoId": algo_id},
            priority="high",
        )
        return True

    async def cancel_all_algo_orders(self, symbol: str) -> None:
        await self._signed_request(
            "DELETE",
            "/fapi/v1/algoOpenOrders",
            {"symbol": to_binance_symbol(symbol)},
            priority="high",
        )

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        raw_sym = to_binance_symbol(symbol)
        await self._signed_request(
            "DELETE", "/fapi/v1/order", {"symbol": raw_sym, "orderId": order_id}, priority="high"
        )
        return True

    async def cancel_all_orders(self, symbol: str | None = None) -> int:
        count = 0
        if symbol:
            targets = [to_binance_symbol(symbol)]
        else:
            open_rows = await self._signed_request("GET", "/fapi/v1/openOrders", priority="high")
            targets = sorted({str(r["symbol"]) for r in (open_rows or []) if r.get("symbol")})
        for sym in targets:
            await self._signed_request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": sym}, priority="high")
            try:
                await self.cancel_all_algo_orders(sym)
            except RuntimeError as exc:
                self._logger.debug("cancel_algo_all_skip", symbol=sym, error=str(exc))
            count += 1
        return count

    async def close_position(
        self,
        symbol: str,
        mark_price: Decimal,
        reason: str = "平仓",
        close_ratio: Decimal = ONE,
        side: str | None = None,
    ) -> ExecutionResult:
        raw_sym = to_binance_symbol(symbol)
        snap = await self.fetch_account_snapshot({})
        pos = snap["raw_positions"].get(raw_sym)
        if not pos:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id="",
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=side or "",
                message=f"{raw_sym} 交易所无持仓可平",
            )
        pos_side = str(pos["side"]).upper()
        full_qty = D(pos["qty"])
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(full_qty * D(close_ratio, "1"), rules.step_size)
        if qty <= ZERO:
            qty = floor_step(full_qty, rules.step_size)
        close_order_side = "SELL" if pos_side == "LONG" else "BUY"
        req = OrderRequest(
            client_order_id=gen_client_order_id("cls", "mkt"),
            symbol=raw_sym,
            side=close_order_side,
            order_type="MARKET",
            quantity=qty,
            reduce_only=True,
            strategy=str(pos.get("strategy") or "manual"),
            reason=reason,
        )
        res = await self.place_order(req, mark_price)
        if res.ok and D(close_ratio, "1") >= Decimal("0.999"):
            try:
                await self.cancel_all_algo_orders(raw_sym)
            except RuntimeError as exc:
                self._logger.warning("cleanup_algo_after_close_failed", symbol=raw_sym, error=str(exc))
        return res

    async def close_all_positions(
        self, price_map: dict[str, Decimal], reason: str = "一键全平"
    ) -> list[ExecutionResult]:
        snap = await self.fetch_account_snapshot(price_map)
        results: list[ExecutionResult] = []
        for sym, pos in snap["raw_positions"].items():
            mark = price_map.get(sym) or D(pos["mark_price"])
            results.append(await self.close_position(sym, mark, reason, ONE, str(pos["side"])))
        return results

    async def fetch_account_snapshot(self, price_map: dict[str, Decimal]) -> dict[str, Any]:
        acc = await self._signed_request("GET", "/fapi/v2/account", weight=5, priority="high")
        pos_risk = await self._signed_request("GET", "/fapi/v2/positionRisk", weight=5, priority="high")
        open_orders = await self._signed_request("GET", "/fapi/v1/openOrders", weight=1, priority="high")

        wallet_bal = quantize_usdt(D(acc.get("totalWalletBalance")))
        avail_bal = quantize_usdt(D(acc.get("availableBalance")))
        used_margin = quantize_usdt(D(acc.get("totalPositionInitialMargin")))
        total_upnl = quantize_usdt(D(acc.get("totalUnrealizedProfit")))
        total_equity = quantize_usdt(D(acc.get("totalMarginBalance") or (wallet_bal + total_upnl)))

        positions_out: list[dict[str, Any]] = []
        raw_positions: dict[str, Any] = {}
        for p in pos_risk or []:
            amt = D(p.get("positionAmt"))
            if amt == ZERO:
                continue
            sym = str(p.get("symbol") or "").upper()
            side = "LONG" if amt > ZERO else "SHORT"
            qty = abs(amt)
            entry = D(p.get("entryPrice"))
            mark = price_map.get(sym) or D(p.get("markPrice") or entry)
            liq = D(p.get("liquidationPrice"))
            lev = int(D(p.get("leverage"), str(self.leverage)))
            margin = D(p.get("isolatedMargin") or (qty * mark / Decimal(max(1, lev))))
            upnl = D(p.get("unRealizedProfit"))
            roe = (upnl / margin * Decimal("100")) if margin > ZERO else ZERO
            positions_out.append(
                {
                    "symbol": sym,
                    "side": side,
                    "leverage": lev,
                    "quantity": dec_to_float(qty, 6),
                    "entryPrice": dec_to_float(entry, 6),
                    "markPrice": dec_to_float(mark, 6),
                    "liquidationPrice": dec_to_float(liq, 6),
                    "margin": dec_to_float(margin, 4),
                    "notional": dec_to_float(qty * mark, 4),
                    "unrealizedPnl": dec_to_float(upnl, 4),
                    "roePct": dec_to_float(roe, 2),
                    "stopLoss": None,
                    "takeProfit": None,
                    "strategy": "live",
                    "openedAtTs": int(p.get("updateTime") or 0),
                }
            )
            raw_positions[sym] = {
                "symbol": sym,
                "side": side,
                "qty": float(qty),
                "entry_price": float(entry),
                "mark_price": float(mark),
                "margin": float(margin),
                "stop_loss": 0.0,
                "init_stop_loss": 0.0,
                "strategy": "live",
                "opened_at_ms": int(p.get("updateTime") or 0),
            }

        open_orders_out: list[dict[str, Any]] = []
        for od in open_orders or []:
            open_orders_out.append(
                {
                    "orderId": str(od.get("orderId") or ""),
                    "clientOrderId": str(od.get("clientOrderId") or ""),
                    "symbol": str(od.get("symbol") or ""),
                    "side": str(od.get("side") or ""),
                    "type": str(od.get("type") or ""),
                    "price": dec_to_float(D(od.get("price")), 6),
                    "quantity": dec_to_float(D(od.get("origQty")), 6),
                    "filledQty": dec_to_float(D(od.get("executedQty")), 6),
                    "status": str(od.get("status") or "OPEN"),
                    "reduceOnly": bool(od.get("reduceOnly")),
                    "strategy": "",
                    "createdAtTs": int(od.get("time") or 0),
                    "updatedAtTs": int(od.get("updateTime") or 0),
                }
            )

        return {
            "wallet_balance": wallet_bal,
            "available_balance": avail_bal,
            "used_margin": used_margin,
            "unrealized_pnl": total_upnl,
            "total_equity": total_equity,
            "positions": positions_out,
            "raw_positions": raw_positions,
            "open_orders": open_orders_out,
        }

    async def test_auth(self) -> bool:
        await self._signed_request("GET", "/fapi/v2/balance", weight=5, priority="high")
        return True

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
