"""30 秒定时全量对账器（实盘/测试网核对本地状态与交易所真实持仓/条件保护单）。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import aiohttp

from binance_bot.bus.base import PUB_RISK, BusAdapter
from binance_bot.execution.base import D
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.logging_setup import get_logger

AlertCallback = Callable[[str, str, str], Awaitable[Any]]
DriftCallback = Callable[[list[str]], Awaitable[Any]]


class PositionReconciler:
    """比对交易所真实持仓、挂单与 Algo 保护单：补挂裸奔止损并清理孤儿条件单。"""

    def __init__(
        self,
        *,
        broker: BinanceBroker,
        bus: BusAdapter,
        get_known_positions: Callable[[], dict[str, Any]],
        on_alert: AlertCallback | None = None,
        on_position_disappeared: DriftCallback | None = None,
        fallback_stop_pct: float = 0.03,
    ) -> None:
        self.broker = broker
        self.bus = bus
        self._get_known_positions = get_known_positions
        self._on_alert = on_alert
        self._on_position_disappeared = on_position_disappeared
        self.fallback_stop_pct = Decimal(str(fallback_stop_pct))
        self._last_known_positions: set[str] = set()
        self._logger = get_logger("engine.reconciler")

    async def reconcile_once(self) -> dict[str, Any]:
        snap = await self.broker.fetch_account_snapshot({}, force=True)
        live_positions: dict[str, Any] = snap["raw_positions"]
        algo_orders = await self.broker.get_open_algo_orders()
        known = set(self._get_known_positions().keys()) | self._last_known_positions

        sl_by_sym: dict[str, list[dict[str, Any]]] = {}
        all_algo_syms: set[str] = set()
        for od in algo_orders:
            sym = str(od.get("symbol") or "").upper()
            if not sym:
                continue
            all_algo_syms.add(sym)
            otype = str(od.get("orderType") or od.get("type") or "").upper()
            if otype == "STOP_MARKET":
                sl_by_sym.setdefault(sym, []).append(od)

        actions: list[str] = []

        # 1. 检测交易所与本地持仓差异，并触发引擎刷新
        disappeared = sorted(known - set(live_positions.keys()))
        for sym in disappeared:
            msg = f"对账发现 {sym} 在交易所已平仓或强平，本地状态将对齐归零"
            actions.append(msg)
            await self._emit_alert("RECONCILE_DRIFT", "WARN", msg)
        if disappeared and self._on_position_disappeared is not None:
            await self._on_position_disappeared(disappeared)
        self._last_known_positions = set(live_positions.keys())

        # 2. 检查每个真实持仓是否具有足额 STOP_MARKET 保护单（以 mark/entry 较不利侧兜底防 -2021）
        for sym, pos in live_positions.items():
            entry = D(pos["entry_price"])
            mark = D(pos.get("mark_price") or entry)
            qty = D(pos["qty"])
            side = str(pos["side"]).upper()
            if entry <= 0 or qty <= 0:
                continue
            existing_sls = sl_by_sym.get(sym) or []
            has_close_all_sl = any(bool(od.get("closePosition")) for od in existing_sls)
            covered_qty = sum(
                (D(od.get("quantity") or od.get("origQty") or "0") for od in existing_sls),
                Decimal(0),
            )
            if has_close_all_sl or covered_qty >= qty * Decimal("0.99"):
                continue
            saved_sl = D(pos.get("stop_loss"))
            if side == "LONG":
                if saved_sl > 0 and mark > 0 and saved_sl < mark:
                    sl_price = saved_sl
                else:
                    base_px = min(entry, mark) if mark > 0 else entry
                    sl_price = base_px * (Decimal(1) - self.fallback_stop_pct)
            else:
                if saved_sl > 0 and mark > 0 and saved_sl > mark:
                    sl_price = saved_sl
                else:
                    base_px = max(entry, mark) if mark > 0 else entry
                    sl_price = base_px * (Decimal(1) + self.fallback_stop_pct)
            old_ids = [str(od.get("algoId") or "") for od in existing_sls if od.get("algoId")]
            prot = await self.broker.set_protection_orders(
                sym,
                side,
                qty,
                sl_price,
                old_stop_order_id=old_ids[0] if old_ids else None,
            )
            if prot.ok and len(old_ids) > 1:
                for extra_id in old_ids[1:]:
                    if extra_id != prot.stop_order_id:
                        try:
                            await self.broker.cancel_algo_order(sym, extra_id)
                        except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                            self._logger.warning("reconcile_cancel_stale_sl_failed", symbol=sym, algo_id=extra_id, error=str(exc))
            reason_prefix = "止损单数量不足" if existing_sls else "缺少 STOP_MARKET 保护单"
            msg = (
                f"对账发现 {sym} {side} {reason_prefix}，已按全量 {qty} 补挂 "
                f"({'成功' if prot.ok else '失败: ' + prot.message})"
            )
            actions.append(msg)
            await self._emit_alert("NAKED_POSITION_PROTECTED", "CRITICAL" if not prot.ok else "WARN", msg)

        # 3. 清理仓位归零但残留的全部孤儿条件单（涵盖 SL 与 TP）
        for sym in sorted(all_algo_syms - set(live_positions.keys())):
            try:
                await self.broker.cancel_all_algo_orders(sym)
                msg = f"对账清理 {sym} 孤儿条件单"
                actions.append(msg)
                self._logger.info("reconcile_orphan_cleaned", symbol=sym)
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                self._logger.warning("reconcile_clean_orphan_failed", symbol=sym, error=str(exc))

        return {"positions": len(live_positions), "actions": actions}

    async def _emit_alert(self, code: str, level: str, message: str) -> None:
        self._logger.warning("reconcile_alert", code=code, level=level, message=message)
        await self.bus.publish(
            PUB_RISK, {"code": code, "level": level, "message": message, "ts": int(time.time() * 1000)}
        )
        if self._on_alert is not None:
            await self._on_alert(code, level, message)

    async def run_loop(self) -> None:
        while True:
            await asyncio.sleep(30.0)
            try:
                await self.reconcile_once()
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                self._logger.warning("reconcile_loop_error", error=str(exc))
