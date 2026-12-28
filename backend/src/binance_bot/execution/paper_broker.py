"""基于 Decimal 精确记账的 3x 逐仓双向异步模拟盘执行器。"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from binance_bot.config.settings import to_binance_symbol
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
from binance_bot.logging_setup import get_logger

WALLET_STATE_KEY = "paper_wallet"


class PaperBroker:
    """异步 U 本位永续合约逐仓双向模拟盘，支持市价/限价、分批平仓、资费结算与幂等防重。"""

    def __init__(
        self,
        repository: TradingRepository,
        initial_usdt: float = 500.0,
        fee_rate: float = 0.0005,
        slippage_rate: float = 0.0008,
        leverage: int = 3,
        rest_client: Any | None = None,
    ) -> None:
        self.repo = repository
        self.initial_usdt = D(initial_usdt, "500")
        self.fee_rate = D(fee_rate, "0.0005")
        self.slippage_rate = D(slippage_rate, "0.0008")
        self.leverage = max(1, int(leverage))
        self.rest = rest_client
        self._logger = get_logger("execution.paper")

    async def _quantize_order(
        self,
        symbol: str,
        qty: Decimal,
        price: Decimal | None = None,
        sl: Decimal | None = None,
        tp: Decimal | None = None,
    ) -> tuple[Decimal, Decimal | None, Decimal | None, Decimal | None]:
        """复用已缓存的交易所步长规则对齐数量与价格，离线时安全回退默认精度。"""
        step = Decimal(0)
        tick = Decimal(0)
        if self.rest is not None:
            rules_cache = getattr(self.rest, "_rules_cache", None)
            if isinstance(rules_cache, dict) and symbol in rules_cache:
                rules = rules_cache[symbol]
                step = D(rules.step_size)
                tick = D(rules.tick_size)
        q_qty = floor_step(qty, step)
        q_price = round_tick(price, tick) if price is not None and D(price) > ZERO else price
        q_sl = round_tick(sl, tick) if sl is not None and D(sl) > ZERO else sl
        q_tp = round_tick(tp, tick) if tp is not None and D(tp) > ZERO else tp
        return q_qty, q_price, q_sl, q_tp

    @staticmethod
    def _frozen_order_margin(wallet: dict[str, Any]) -> Decimal:
        total = ZERO
        for od in (wallet.get("open_orders") or {}).values():
            frozen_m = D(od.get("frozen_margin"))
            frozen_f = D(od.get("frozen_fee"))
            if frozen_m > ZERO or frozen_f > ZERO:
                total += frozen_m + frozen_f
            else:
                od_notional = quantize_usdt(D(od.get("price")) * D(od.get("quantity")))
                od_lev = Decimal(max(1, int(od.get("leverage") or 3)))
                total += quantize_usdt(od_notional / od_lev)
        return total

    def update_params(
        self,
        *,
        initial_usdt: float,
        fee_rate: float,
        slippage_rate: float,
        leverage: int,
    ) -> None:
        self.initial_usdt = D(initial_usdt, "500")
        self.fee_rate = D(fee_rate, "0.0005")
        self.slippage_rate = D(slippage_rate, "0.0008")
        self.leverage = max(1, int(leverage))

    async def _load_wallet(self) -> dict[str, Any]:
        wallet = await self.repo.get_state(WALLET_STATE_KEY)
        if not isinstance(wallet, dict) or "wallet_balance" not in wallet:
            wallet = {
                "wallet_balance": str(quantize_usdt(self.initial_usdt)),
                "open_orders": {},
            }
            await self.repo.set_state(WALLET_STATE_KEY, wallet)
            await self.repo.add_transfer(
                transfer_type="INITIAL",
                amount=self.initial_usdt,
                balance_after=self.initial_usdt,
                note="模拟盘初始资金注入",
                mode="PAPER",
            )
        wallet.setdefault("open_orders", {})
        positions = await self.repo.get_positions("PAPER")
        # 一次性平滑迁移遗留 kv_state["paper_wallet"]["positions"] 到独立 positions 表
        legacy_pos = wallet.get("positions")
        if not positions and isinstance(legacy_pos, dict) and legacy_pos:
            await self.repo.replace_positions("PAPER", legacy_pos)
            positions = await self.repo.get_positions("PAPER")
            cleaned = {
                "wallet_balance": wallet["wallet_balance"],
                "open_orders": wallet["open_orders"],
            }
            await self.repo.set_state(WALLET_STATE_KEY, cleaned)
        return {
            "wallet_balance": wallet["wallet_balance"],
            "positions": positions,
            "open_orders": wallet["open_orders"],
        }

    async def _save_wallet(self, wallet: dict[str, Any]) -> None:
        await self.repo.replace_positions("PAPER", wallet.get("positions") or {})
        await self.repo.set_state(
            WALLET_STATE_KEY,
            {
                "wallet_balance": wallet["wallet_balance"],
                "open_orders": wallet.get("open_orders") or {},
            },
        )

    def _apply_slippage(self, price: Decimal, side: str, is_open: bool) -> Decimal:
        if is_open:
            return price * (ONE + self.slippage_rate) if side == "LONG" else price * (ONE - self.slippage_rate)
        return price * (ONE - self.slippage_rate) if side == "LONG" else price * (ONE + self.slippage_rate)

    @staticmethod
    def _estimate_liq_price(entry: Decimal, leverage: int, side: str) -> Decimal:
        lev = Decimal(max(1, leverage))
        maint = Decimal("0.005")
        if side == "LONG":
            liq = entry * (ONE - (ONE / lev) + maint)
            return max(ZERO, liq)
        return entry * (ONE + (ONE / lev) - maint)

    @staticmethod
    def _normalize_side(raw_side: str) -> str:
        s = str(raw_side or "").upper()
        if s in ("BUY", "LONG", "OPEN_LONG"):
            return "LONG"
        if s in ("SELL", "SHORT", "OPEN_SHORT"):
            return "SHORT"
        raise ValueError(f"不支持的下单方向: {raw_side}")

    async def fetch_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> dict[str, Any] | None:
        _ = symbol
        return await self.repo.get_order_by_client_id(client_order_id)

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> ExecutionResult:
        """执行模拟下单（强制 client_order_id 幂等）。"""
        existing = await self.repo.get_order_by_client_id(req.client_order_id)
        if existing is not None:
            existing_state = OrderState(str(existing["status"]))
            return ExecutionResult(
                ok=existing_state not in (OrderState.FAILED, OrderState.CANCELED),
                order_id=str(existing["exchange_order_id"] or existing["id"]),
                client_order_id=req.client_order_id,
                status=existing_state,
                symbol=str(existing["symbol"]),
                side=str(existing["side"]),
                price=D(existing["price"]),
                quantity=D(existing["quantity"]),
                filled_qty=D(existing["filled_qty"]),
                message="幂等命中已存在订单",
            )

        raw_sym = to_binance_symbol(req.symbol)
        norm_side = self._normalize_side(req.side)
        order_type = str(req.order_type or "MARKET").upper()
        qty, q_price, q_sl, q_tp = await self._quantize_order(
            raw_sym, D(req.quantity), req.price, req.sl_price, req.tp_price
        )
        if qty <= ZERO or mark_price <= ZERO:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=req.client_order_id,
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=req.side,
                message="下单数量与标记价格必须大于 0",
            )

        if req.reduce_only:
            async with self.repo.transaction():
                wallet = await self._load_wallet()
                pos = wallet["positions"].get(raw_sym)
                if not pos:
                    return ExecutionResult(
                        ok=False,
                        order_id="",
                        client_order_id=req.client_order_id,
                        status=OrderState.FAILED,
                        symbol=raw_sym,
                        side=req.side,
                        message=f"{raw_sym} 无持仓可减",
                    )
                pos_side = str(pos["side"]).upper()
                if norm_side == pos_side:
                    return ExecutionResult(
                        ok=False,
                        order_id="",
                        client_order_id=req.client_order_id,
                        status=OrderState.FAILED,
                        symbol=raw_sym,
                        side=req.side,
                        message=f"只减仓订单方向错误: 当前持仓 {pos_side} 不支持同向 {req.side} 减仓",
                    )
                pos_qty = D(pos["qty"])
                ratio = min(ONE, qty / pos_qty) if pos_qty > ZERO else ONE

                if order_type == "LIMIT" and q_price is not None and D(q_price) > ZERO:
                    limit_price = D(q_price)
                    should_fill_now = (pos_side == "LONG" and mark_price >= limit_price) or (
                        pos_side == "SHORT" and mark_price <= limit_price
                    )
                    if not should_fill_now:
                        order_db_id = await self.repo.create_order(
                            client_order_id=req.client_order_id,
                            exchange_order_id="PAPER",
                            symbol=raw_sym,
                            side=f"CLOSE_{pos_side}",
                            order_type="LIMIT",
                            price=limit_price,
                            signal_price=mark_price,
                            quantity=qty,
                            status=OrderState.OPEN.value,
                            reduce_only=True,
                            strategy=req.strategy,
                            reason=req.reason or "限价减仓委托",
                            mode="PAPER",
                        )
                        order_id = f"PAPER-{order_db_id}"
                        await self.repo.update_order_status(
                            req.client_order_id,
                            status=OrderState.OPEN.value,
                            exchange_order_id=order_id,
                        )
                        wallet["open_orders"][order_id] = {
                            "order_id": order_id,
                            "order_db_id": order_db_id,
                            "client_order_id": req.client_order_id,
                            "symbol": raw_sym,
                            "side": norm_side,
                            "pos_side": pos_side,
                            "order_type": "LIMIT",
                            "reduce_only": True,
                            "price": str(limit_price),
                            "quantity": str(qty),
                            "filled_qty": "0",
                            "leverage": int(pos.get("leverage") or self.leverage),
                            "frozen_margin": "0",
                            "frozen_fee": "0",
                            "strategy": req.strategy,
                            "reason": req.reason or "限价减仓委托",
                            "created_at_ms": int(time.time() * 1000),
                        }
                        await self._save_wallet(wallet)
                        return ExecutionResult(
                            ok=True,
                            order_id=order_id,
                            client_order_id=req.client_order_id,
                            status=OrderState.OPEN,
                            symbol=raw_sym,
                            side=f"CLOSE_{pos_side}",
                            price=limit_price,
                            quantity=qty,
                            message="模拟限价减仓挂单成功",
                        )
                    return await self.close_position(
                        raw_sym,
                        limit_price,
                        req.reason or "限价减仓成交",
                        ratio,
                        side=pos_side,
                        client_order_id=req.client_order_id,
                        signal_price=mark_price,
                    )

            return await self.close_position(
                raw_sym,
                mark_price,
                req.reason or "减仓平仓",
                ratio,
                side=pos_side,
                client_order_id=req.client_order_id,
                signal_price=mark_price,
            )

        # 限价挂单（待撮合，冻结所需保证金与预估手续费）
        if order_type == "LIMIT" and q_price is not None and D(q_price) > ZERO:
            limit_price = D(q_price)
            should_fill_now = (norm_side == "LONG" and mark_price <= limit_price) or (
                norm_side == "SHORT" and mark_price >= limit_price
            )
            if not should_fill_now:
                lev = max(1, int(req.leverage or self.leverage))
                notional = quantize_usdt(limit_price * qty)
                if notional < Decimal(10):
                    return ExecutionResult(
                        ok=False,
                        order_id="",
                        client_order_id=req.client_order_id,
                        status=OrderState.FAILED,
                        symbol=raw_sym,
                        side=f"OPEN_{norm_side}",
                        message=f"名义下单额 {notional:.2f} USDT 低于最小限制 10 USDT",
                    )
                frozen_margin = quantize_usdt(notional / Decimal(lev))
                frozen_fee = quantize_usdt(notional * self.fee_rate)
                async with self.repo.transaction():
                    wallet = await self._load_wallet()
                    used_margin = sum((D(p["margin"]) for p in wallet["positions"].values()), ZERO)
                    frozen_total = self._frozen_order_margin(wallet)
                    avail = D(wallet["wallet_balance"]) - used_margin - frozen_total
                    if avail < frozen_margin + frozen_fee:
                        return ExecutionResult(
                            ok=False,
                            order_id="",
                            client_order_id=req.client_order_id,
                            status=OrderState.FAILED,
                            symbol=raw_sym,
                            side=f"OPEN_{norm_side}",
                            message=f"可用保证金不足（可用 {avail:.2f}，挂单需冻结 {frozen_margin + frozen_fee:.2f} USDT）",
                        )
                    order_db_id = await self.repo.create_order(
                        client_order_id=req.client_order_id,
                        exchange_order_id="PAPER",
                        symbol=raw_sym,
                        side=f"OPEN_{norm_side}",
                        order_type="LIMIT",
                        price=limit_price,
                        signal_price=mark_price,
                        quantity=qty,
                        sl_price=q_sl or ZERO,
                        tp_price=q_tp or ZERO,
                        status=OrderState.OPEN.value,
                        strategy=req.strategy,
                        reason=req.reason or "限价委托挂单",
                        mode="PAPER",
                    )
                    order_id = f"PAPER-{order_db_id}"
                    await self.repo.update_order_status(
                        req.client_order_id,
                        status=OrderState.OPEN.value,
                        exchange_order_id=order_id,
                    )
                    wallet["open_orders"][order_id] = {
                        "order_id": order_id,
                        "order_db_id": order_db_id,
                        "client_order_id": req.client_order_id,
                        "symbol": raw_sym,
                        "side": norm_side,
                        "order_type": "LIMIT",
                        "price": str(limit_price),
                        "quantity": str(qty),
                        "filled_qty": "0",
                        "leverage": lev,
                        "frozen_margin": str(frozen_margin),
                        "frozen_fee": str(frozen_fee),
                        "stop_loss": str(q_sl) if q_sl else "",
                        "take_profit": str(q_tp) if q_tp else "",
                        "strategy": req.strategy,
                        "reason": req.reason,
                        "meta": req.meta,
                        "created_at_ms": int(time.time() * 1000),
                    }
                    await self._save_wallet(wallet)
                return ExecutionResult(
                    ok=True,
                    order_id=order_id,
                    client_order_id=req.client_order_id,
                    status=OrderState.OPEN,
                    symbol=raw_sym,
                    side=f"OPEN_{norm_side}",
                    price=limit_price,
                    quantity=qty,
                    message="模拟限价挂单成功",
                )

        slipped = self._apply_slippage(mark_price, norm_side, is_open=True)
        if order_type == "LIMIT" and q_price is not None and D(q_price) > ZERO:
            limit_cap = D(q_price)
            fill_price = min(limit_cap, slipped) if norm_side == "LONG" else max(limit_cap, slipped)
        else:
            fill_price = slipped
        adj_req = OrderRequest(
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            quantity=qty,
            price=q_price,
            tp_price=q_tp,
            sl_price=q_sl,
            reduce_only=req.reduce_only,
            leverage=req.leverage,
            strategy=req.strategy,
            reason=req.reason,
            meta=req.meta,
        )
        return await self._execute_open_fill(
            adj_req, raw_sym, norm_side, fill_price, qty, signal_price=mark_price
        )

    async def _execute_open_fill(
        self,
        req: OrderRequest,
        raw_sym: str,
        norm_side: str,
        fill_price: Decimal,
        qty: Decimal,
        *,
        existing_order_db_id: int | None = None,
        ignore_order_id: str | None = None,
        signal_price: Decimal | None = None,
    ) -> ExecutionResult:
        async with self.repo.transaction():
            wallet = await self._load_wallet()
            if ignore_order_id:
                wallet["open_orders"].pop(ignore_order_id, None)
            positions: dict[str, Any] = wallet["positions"]
            if raw_sym in positions:
                if existing_order_db_id is not None:
                    await self.repo.update_order_status(
                        req.client_order_id,
                        status=OrderState.FAILED.value,
                        reason=f"{raw_sym} 当前已有持仓，限价单取消成交",
                    )
                    await self._save_wallet(wallet)
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=f"OPEN_{norm_side}",
                    message=f"{raw_sym} 当前已有持仓，禁止重复开仓或双向冲突",
                )

            lev = max(1, int(req.leverage or self.leverage))
            notional = quantize_usdt(fill_price * qty)
            if notional < Decimal(10):
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=f"OPEN_{norm_side}",
                    message=f"名义下单额 {notional:.2f} USDT 低于最小限制 10 USDT",
                )

            margin = quantize_usdt(notional / Decimal(lev))
            fee = quantize_usdt(notional * self.fee_rate)
            wallet_bal = D(wallet["wallet_balance"])
            used_margin = sum((D(p["margin"]) for p in positions.values()), ZERO)
            frozen_total = self._frozen_order_margin(wallet)
            avail = wallet_bal - used_margin - frozen_total
            if avail < margin + fee:
                if existing_order_db_id is not None:
                    await self.repo.update_order_status(
                        req.client_order_id,
                        status=OrderState.FAILED.value,
                        reason=f"可用保证金不足（可用 {avail:.2f}，需 {margin + fee:.2f} USDT）",
                    )
                    await self._save_wallet(wallet)
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=f"OPEN_{norm_side}",
                    message=f"可用保证金不足（可用 {avail:.2f}，需 {margin + fee:.2f} USDT）",
                )

            now_ms = int(time.time() * 1000)
            if existing_order_db_id is not None:
                order_db_id = existing_order_db_id
                order_id = f"PAPER-{order_db_id}"
                await self.repo.update_order_status(
                    req.client_order_id,
                    status=OrderState.FILLED.value,
                    exchange_order_id=order_id,
                    price=fill_price,
                    filled_qty=qty,
                    reason="限价委托成交",
                )
            else:
                order_db_id = await self.repo.create_order(
                    client_order_id=req.client_order_id,
                    exchange_order_id="PAPER",
                    symbol=raw_sym,
                    side=f"OPEN_{norm_side}",
                    order_type=str(req.order_type or "MARKET").upper(),
                    price=fill_price,
                    signal_price=signal_price if signal_price is not None else fill_price,
                    quantity=qty,
                    filled_qty=qty,
                    sl_price=req.sl_price or ZERO,
                    tp_price=req.tp_price or ZERO,
                    status=OrderState.FILLED.value,
                    strategy=req.strategy,
                    reason=req.reason,
                    mode="PAPER",
                    ts_ms=now_ms,
                )
                order_id = f"PAPER-{order_db_id}"
                await self.repo.update_order_status(
                    req.client_order_id,
                    status=OrderState.FILLED.value,
                    exchange_order_id=order_id,
                )

            await self.repo.add_fill(
                order_id=order_db_id,
                client_order_id=req.client_order_id,
                symbol=raw_sym,
                side=f"OPEN_{norm_side}",
                price=fill_price,
                quantity=qty,
                quote_amount=notional,
                fee=fee,
                role="MAKER" if existing_order_db_id is not None else "TAKER",
                strategy=req.strategy,
                mode="PAPER",
                ts_ms=now_ms,
            )

            wallet["wallet_balance"] = str(quantize_usdt(wallet_bal - fee))
            extra = req.meta or {}
            sl_val = D(req.sl_price) if req.sl_price else ZERO
            tp_val = D(req.tp_price) if req.tp_price else ZERO
            positions[raw_sym] = {
                "symbol": raw_sym,
                "side": norm_side,
                "strategy": req.strategy,
                "entry_price": str(fill_price),
                "qty": str(qty),
                "notional": str(notional),
                "margin": str(margin),
                "leverage": lev,
                "stop_loss": str(sl_val),
                "init_stop_loss": str(sl_val),
                "take_profit": str(tp_val),
                "peak_price": str(fill_price),
                "trough_price": str(fill_price),
                "entry_fee_share": str(fee),
                "opened_at_ms": now_ms,
                "partial_closed": False,
                "trailing_activated": False,
                "trailing_activation": str(D(extra.get("trailing_activation"))),
                "trailing_callback_pct": str(D(extra.get("trailing_callback_pct"))),
                "peak_oi": str(D(extra.get("peak_oi"))),
            }
            await self._save_wallet(wallet)
            return ExecutionResult(
                ok=True,
                order_id=order_id,
                client_order_id=req.client_order_id,
                status=OrderState.FILLED,
                symbol=raw_sym,
                side=f"OPEN_{norm_side}",
                price=fill_price,
                quantity=qty,
                filled_qty=qty,
                fee=fee,
                message="模拟开仓成交",
            )

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        _ = symbol
        wallet = await self._load_wallet()
        order = wallet["open_orders"].pop(str(order_id), None)
        if not order:
            return False
        await self._save_wallet(wallet)
        await self.repo.update_order_status(
            str(order["client_order_id"]),
            status=OrderState.CANCELED.value,
            reason="用户撤销模拟委托",
        )
        return True

    async def cancel_all_orders(self, symbol: str | None = None) -> int:
        wallet = await self._load_wallet()
        target = to_binance_symbol(symbol) if symbol else None
        removed: list[dict[str, Any]] = []
        for oid, ord_data in list(wallet["open_orders"].items()):
            if target is None or ord_data.get("symbol") == target:
                removed.append(wallet["open_orders"].pop(oid))
        if removed:
            await self._save_wallet(wallet)
            for ord_data in removed:
                await self.repo.update_order_status(
                    str(ord_data["client_order_id"]),
                    status=OrderState.CANCELED.value,
                    reason="批量撤销模拟委托",
                )
        return len(removed)

    async def check_pending_orders(
        self,
        price_map: dict[str, Decimal],
        *,
        can_open: bool = True,
        max_positions: int | None = None,
    ) -> list[ExecutionResult]:
        """检查未成交模拟限价单是否触价成交；开仓挂单受熔断与最大持仓上限约束。"""
        wallet = await self._load_wallet()
        open_orders = dict(wallet["open_orders"])
        if not open_orders:
            return []
        cur_pos_count = len(wallet["positions"])
        results: list[ExecutionResult] = []
        for oid, od in open_orders.items():
            sym = str(od["symbol"])
            mark = price_map.get(sym)
            if mark is None or mark <= ZERO:
                continue
            limit_price = D(od["price"])
            side = str(od["side"]).upper()
            is_reduce_only = bool(od.get("reduce_only", False))
            if is_reduce_only:
                pos_side = str(od.get("pos_side") or ("LONG" if side == "SHORT" else "SHORT")).upper()
                triggered = (pos_side == "LONG" and mark >= limit_price) or (
                    pos_side == "SHORT" and mark <= limit_price
                )
            else:
                if not can_open:
                    continue
                if max_positions is not None and cur_pos_count >= max_positions:
                    continue
                triggered = (side == "LONG" and mark <= limit_price) or (
                    side == "SHORT" and mark >= limit_price
                )
            if not triggered:
                continue
            raw_cid = str(od["client_order_id"])
            db_id = od.get("order_db_id")
            if db_id is None:
                existing_od = await self.repo.get_order_by_client_id(raw_cid)
                db_id = int(existing_od["id"]) if existing_od else 0
            if is_reduce_only:
                pos_now = (await self._load_wallet())["positions"].get(sym)
                if not pos_now:
                    wallet_clean = await self._load_wallet()
                    wallet_clean["open_orders"].pop(oid, None)
                    await self._save_wallet(wallet_clean)
                    await self.repo.update_order_status(
                        raw_cid, status=OrderState.CANCELED.value, reason="持仓已不存在，取消限价减仓单"
                    )
                    continue
                pos_qty = D(pos_now["qty"])
                ratio = min(ONE, D(od["quantity"]) / pos_qty) if pos_qty > ZERO else ONE
                res = await self.close_position(
                    sym,
                    limit_price,
                    str(od.get("reason") or "限价减仓成交"),
                    ratio,
                    side=str(pos_now["side"]).upper(),
                    client_order_id=raw_cid,
                    existing_order_db_id=int(db_id) if db_id else None,
                    ignore_order_id=oid,
                    signal_price=mark,
                )
                if res.ok and ratio >= Decimal("0.999"):
                    cur_pos_count = max(0, cur_pos_count - 1)
                results.append(res)
                continue
            req = OrderRequest(
                client_order_id=raw_cid,
                symbol=sym,
                side=side,
                order_type="LIMIT",
                quantity=D(od["quantity"]),
                price=limit_price,
                sl_price=D(od["stop_loss"]) if od.get("stop_loss") else None,
                tp_price=D(od["take_profit"]) if od.get("take_profit") else None,
                leverage=int(od.get("leverage") or self.leverage),
                strategy=str(od.get("strategy") or "manual"),
                reason=str(od.get("reason") or "限价委托成交"),
                meta=od.get("meta") if isinstance(od.get("meta"), dict) else {},
            )
            res = await self._execute_open_fill(
                req,
                sym,
                side,
                limit_price,
                D(od["quantity"]),
                existing_order_db_id=int(db_id) if db_id else None,
                ignore_order_id=oid,
                signal_price=mark,
            )
            if res.ok:
                cur_pos_count += 1
            results.append(res)
        return results

    async def close_position(
        self,
        symbol: str,
        mark_price: Decimal,
        reason: str = "平仓",
        close_ratio: Decimal = ONE,
        side: str | None = None,
        client_order_id: str | None = None,
        *,
        existing_order_db_id: int | None = None,
        ignore_order_id: str | None = None,
        signal_price: Decimal | None = None,
    ) -> ExecutionResult:
        if client_order_id and existing_order_db_id is None:
            existing = await self.repo.get_order_by_client_id(client_order_id)
            if existing is not None:
                st = OrderState(str(existing["status"]))
                return ExecutionResult(
                    ok=st not in (OrderState.FAILED, OrderState.CANCELED),
                    order_id=str(existing["exchange_order_id"] or existing["id"]),
                    client_order_id=client_order_id,
                    status=st,
                    symbol=str(existing["symbol"]),
                    side=str(existing["side"]),
                    price=D(existing["price"]),
                    quantity=D(existing["quantity"]),
                    filled_qty=D(existing["filled_qty"]),
                    message="幂等命中已存在平仓订单",
                )

        raw_sym = to_binance_symbol(symbol)
        async with self.repo.transaction():
            wallet = await self._load_wallet()
            if ignore_order_id:
                wallet["open_orders"].pop(ignore_order_id, None)
            pos = wallet["positions"].get(raw_sym)
            if not pos:
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=client_order_id or "",
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=side or "",
                    message=f"{raw_sym} 当前无持仓可平",
                )
            if mark_price <= ZERO:
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=client_order_id or "",
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=str(pos["side"]),
                    message="平仓价格无效",
                )

            pos_side = str(pos["side"]).upper()
            if side and str(side).upper() in ("LONG", "SHORT") and str(side).upper() != pos_side:
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=client_order_id or "",
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=pos_side,
                    message=f"持仓方向不匹配: 当前为 {pos_side}，请求平 {side}",
                )

            ratio = max(Decimal("0.05"), min(ONE, D(close_ratio, "1")))
            entry = D(pos["entry_price"])
            full_qty = D(pos["qty"])
            close_qty = full_qty if ratio >= Decimal("0.999") else (full_qty * ratio)
            actual_ratio = close_qty / full_qty if full_qty > ZERO else ONE

            fill_price = self._apply_slippage(mark_price, pos_side, is_open=False)
            gross_notional = quantize_usdt(close_qty * fill_price)
            fee = quantize_usdt(gross_notional * self.fee_rate)
            gross_pnl = quantize_usdt(
                (fill_price - entry) * close_qty if pos_side == "LONG" else (entry - fill_price) * close_qty
            )
            entry_fee_part = quantize_usdt(D(pos.get("entry_fee_share")) * actual_ratio)
            fee_total = quantize_usdt(fee + entry_fee_part)
            net_pnl = quantize_usdt(gross_pnl - fee_total)
            margin_part = quantize_usdt(D(pos.get("margin")) * actual_ratio)
            return_pct = (net_pnl / margin_part * Decimal(100)) if margin_part > ZERO else ZERO

            wallet_bal = D(wallet["wallet_balance"])
            wallet["wallet_balance"] = str(quantize_usdt(wallet_bal + gross_pnl - fee))

            strategy = str(pos.get("strategy") or "")
            open_ts_ms = int(pos.get("opened_at_ms") or int(time.time() * 1000))
            now_ms = int(time.time() * 1000)

            if ratio >= Decimal("0.999"):
                wallet["positions"].pop(raw_sym, None)
                side_label = f"CLOSE_{pos_side}"
            else:
                remain_ratio = ONE - actual_ratio
                pos["qty"] = str(full_qty - close_qty)
                pos["margin"] = str(quantize_usdt(D(pos["margin"]) * remain_ratio))
                pos["notional"] = str(quantize_usdt(D(pos["notional"]) * remain_ratio))
                pos["entry_fee_share"] = str(quantize_usdt(D(pos["entry_fee_share"]) - entry_fee_part))
                pos["partial_closed"] = True
                wallet["positions"][raw_sym] = pos
                side_label = f"PARTIAL_{pos_side}"

            await self._save_wallet(wallet)
            cid = client_order_id or gen_client_order_id(strategy or "cls", "cls")
            if existing_order_db_id is not None:
                order_db_id = existing_order_db_id
                order_id = f"PAPER-{order_db_id}"
                await self.repo.update_order_status(
                    cid,
                    status=OrderState.FILLED.value,
                    exchange_order_id=order_id,
                    price=fill_price,
                    filled_qty=close_qty,
                    reason=reason,
                )
            else:
                order_db_id = await self.repo.create_order(
                    client_order_id=cid,
                    exchange_order_id="PAPER",
                    symbol=raw_sym,
                    side=side_label,
                    order_type="MARKET",
                    price=fill_price,
                    signal_price=signal_price if signal_price is not None else mark_price,
                    quantity=close_qty,
                    filled_qty=close_qty,
                    status=OrderState.FILLED.value,
                    reduce_only=True,
                    strategy=strategy,
                    reason=reason,
                    mode="PAPER",
                    ts_ms=now_ms,
                )
                order_id = f"PAPER-{order_db_id}"
                await self.repo.update_order_status(
                    cid, status=OrderState.FILLED.value, exchange_order_id=order_id
                )
            await self.repo.add_fill(
                order_id=order_db_id,
                client_order_id=cid,
                symbol=raw_sym,
                side=side_label,
                price=fill_price,
                quantity=close_qty,
                quote_amount=gross_notional,
                fee=fee,
                role="TAKER",
                strategy=strategy,
                mode="PAPER",
                ts_ms=now_ms,
            )
            await self.repo.add_closed_pnl(
                symbol=raw_sym,
                side=pos_side,
                strategy=strategy,
                open_ts_ms=open_ts_ms,
                close_ts_ms=now_ms,
                entry_price=entry,
                exit_price=fill_price,
                quantity=close_qty,
                gross_pnl=gross_pnl,
                fee_total=fee_total,
                net_pnl=net_pnl,
                return_pct=return_pct,
                close_reason=reason,
                mode="PAPER",
            )
            return ExecutionResult(
                ok=True,
                order_id=order_id,
                client_order_id=cid,
                status=OrderState.FILLED,
                symbol=raw_sym,
                side=side_label,
                price=fill_price,
                quantity=close_qty,
                filled_qty=close_qty,
                fee=fee,
                pnl=net_pnl,
                message=reason,
            )

    async def close_all_positions(
        self, price_map: dict[str, Decimal], reason: str = "一键全平"
    ) -> list[ExecutionResult]:
        wallet = await self._load_wallet()
        symbols = list(wallet["positions"].keys())
        results: list[ExecutionResult] = []
        for sym in symbols:
            pos = wallet["positions"][sym]
            mark = price_map.get(sym) or D(pos["entry_price"])
            results.append(await self.close_position(sym, mark, reason, ONE))
        return results

    async def update_position_fields(self, symbol: str, updates: dict[str, Any]) -> None:
        raw_sym = to_binance_symbol(symbol)
        wallet = await self._load_wallet()
        pos = wallet["positions"].get(raw_sym)
        if not pos:
            return
        for k, v in updates.items():
            pos[k] = str(v) if isinstance(v, Decimal) else v
        wallet["positions"][raw_sym] = pos
        await self._save_wallet(wallet)

    async def apply_funding_settlement(
        self, symbol: str, funding_rate: Decimal, mark_price: Decimal, ts_ms: int
    ) -> Decimal:
        """为模拟盘持仓结算一次资金费率并记录到 funding_fees 表。"""
        raw_sym = to_binance_symbol(symbol)
        async with self.repo.transaction():
            wallet = await self._load_wallet()
            pos = wallet["positions"].get(raw_sym)
            if not pos:
                return ZERO
            qty = D(pos["qty"])
            side = str(pos["side"]).upper()
            notional = quantize_usdt(qty * mark_price)
            raw_fee = quantize_usdt(notional * funding_rate)
            delta = -raw_fee if side == "LONG" else raw_fee
            wallet["wallet_balance"] = str(quantize_usdt(D(wallet["wallet_balance"]) + delta))
            await self._save_wallet(wallet)
            await self.repo.add_funding_fee(
                symbol=raw_sym,
                side=side,
                notional=notional,
                funding_rate=funding_rate,
                amount=delta,
                mode="PAPER",
                ts_ms=ts_ms,
            )
            return delta

    async def set_protection_orders(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None = None,
        old_stop_order_id: str | None = None,
        old_tp_order_id: str | None = None,
    ) -> ProtectionResult:
        _ = (side, quantity, old_stop_order_id, old_tp_order_id)
        updates: dict[str, Any] = {}
        if stop_loss is not None:
            updates["stop_loss"] = str(stop_loss)
        if take_profit is not None:
            updates["take_profit"] = str(take_profit)
        if updates:
            await self.update_position_fields(symbol, updates)
        return ProtectionResult(
            ok=True,
            stop_order_id="PAPER-SL" if stop_loss and D(stop_loss) > ZERO else "",
            take_profit_order_id="PAPER-TP" if take_profit and D(take_profit) > ZERO else "",
            stop_price=stop_loss,
        )

    async def fetch_account_snapshot(
        self, price_map: dict[str, Decimal], *, force: bool = False
    ) -> dict[str, Any]:
        _ = force
        wallet = await self._load_wallet()
        wallet_bal = D(wallet["wallet_balance"])
        used_margin = ZERO
        total_upnl = ZERO
        positions_out: list[dict[str, Any]] = []
        raw_positions: dict[str, Any] = {}

        for raw_sym, pos in wallet["positions"].items():
            entry = D(pos["entry_price"])
            qty = D(pos["qty"])
            margin = D(pos["margin"])
            lev = int(pos.get("leverage") or self.leverage)
            side = str(pos["side"]).upper()
            mark = price_map.get(raw_sym) or entry
            if mark <= ZERO:
                mark = entry
            upnl = quantize_usdt((mark - entry) * qty if side == "LONG" else (entry - mark) * qty)
            roe_pct = (upnl / margin * Decimal(100)) if margin > ZERO else ZERO
            notional = quantize_usdt(mark * qty)
            liq_price = self._estimate_liq_price(entry, lev, side)
            used_margin += margin
            total_upnl += upnl
            sl_val = D(pos.get("stop_loss"))
            tp_val = D(pos.get("take_profit"))
            positions_out.append(
                {
                    "symbol": raw_sym,
                    "side": side,
                    "leverage": lev,
                    "quantity": dec_to_float(qty, 6),
                    "entryPrice": dec_to_float(entry, 6),
                    "markPrice": dec_to_float(mark, 6),
                    "liquidationPrice": dec_to_float(liq_price, 6),
                    "margin": dec_to_float(margin, 4),
                    "notional": dec_to_float(notional, 4),
                    "unrealizedPnl": dec_to_float(upnl, 4),
                    "roePct": dec_to_float(roe_pct, 2),
                    "stopLoss": dec_to_float(sl_val, 6) if sl_val > ZERO else None,
                    "takeProfit": dec_to_float(tp_val, 6) if tp_val > ZERO else None,
                    "strategy": str(pos.get("strategy") or ""),
                    "openedAtTs": int(pos.get("opened_at_ms") or 0),
                }
            )
            raw_positions[raw_sym] = {
                **pos,
                "entry_price": float(entry),
                "qty": float(qty),
                "margin": float(margin),
                "liquidation_price": float(liq_price),
                "stop_loss": float(sl_val),
                "take_profit": float(tp_val),
                "init_stop_loss": float(D(pos.get("init_stop_loss") or sl_val)),
                "peak_price": float(D(pos.get("peak_price") or entry)),
                "trough_price": float(D(pos.get("trough_price") or entry)),
                "trailing_activation": float(D(pos.get("trailing_activation"))),
                "trailing_callback_pct": float(D(pos.get("trailing_callback_pct"))),
                "peak_oi": float(D(pos.get("peak_oi"))),
                "mark_price": float(mark),
            }

        open_orders_out: list[dict[str, Any]] = []
        for oid, od in wallet["open_orders"].items():
            open_orders_out.append(
                {
                    "orderId": str(oid),
                    "clientOrderId": str(od["client_order_id"]),
                    "symbol": str(od["symbol"]),
                    "side": str(od["side"]),
                    "type": str(od["order_type"]),
                    "price": dec_to_float(D(od["price"]), 6),
                    "quantity": dec_to_float(D(od["quantity"]), 6),
                    "filledQty": dec_to_float(D(od.get("filled_qty")), 6),
                    "status": "OPEN",
                    "reduceOnly": bool(od.get("reduce_only", False)),
                    "strategy": str(od.get("strategy") or ""),
                    "createdAtTs": int(od.get("created_at_ms") or 0),
                    "updatedAtTs": int(od.get("created_at_ms") or 0),
                }
            )

        frozen_margin = self._frozen_order_margin(wallet)
        total_equity = quantize_usdt(wallet_bal + total_upnl)
        available = max(ZERO, quantize_usdt(wallet_bal - used_margin - frozen_margin))
        return {
            "wallet_balance": wallet_bal,
            "available_balance": available,
            "used_margin": quantize_usdt(used_margin + frozen_margin),
            "unrealized_pnl": total_upnl,
            "total_equity": total_equity,
            "positions": positions_out,
            "raw_positions": raw_positions,
            "open_orders": open_orders_out,
        }

    async def reset(self, initial_usdt: float) -> None:
        self.initial_usdt = D(initial_usdt, "500")
        async with self.repo.transaction():
            await self.repo.reset_paper_ledger(self.initial_usdt)
            wallet = {
                "wallet_balance": str(quantize_usdt(self.initial_usdt)),
                "positions": {},
                "open_orders": {},
            }
            await self._save_wallet(wallet)

    async def close(self) -> None:
        self._logger.debug("paper_broker_closed")
