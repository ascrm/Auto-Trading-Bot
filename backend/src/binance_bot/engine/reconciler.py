"""30 秒定时全量对账器（实盘/测试网核对本地状态与交易所真实持仓/条件保护单）。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from binance_bot.bus.base import PUB_RISK, BusAdapter
from binance_bot.execution.base import D
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.logging_setup import get_logger

AlertCallback = Callable[[str, str, str], Awaitable[Any]]


class PositionReconciler:
    """比对交易所真实持仓、挂单与 Algo 保护单：补挂裸奔止损并清理孤儿条件单。"""

    def __init__(
        self,
        *,
        broker: BinanceBroker,
        bus: BusAdapter,
        get_known_positions: Callable[[], dict[str, Any]],
        on_alert: AlertCallback | None = None,
        fallback_stop_pct: float = 0.03,
    ) -> None:
        self.broker = broker
        self.bus = bus
        self._get_known_positions = get_known_positions
        self._on_alert = on_alert
        self.fallback_stop_pct = Decimal(str(fallback_stop_pct))
        self._logger = get_logger("engine.reconciler")

    async def reconcile_once(self) -> dict[str, Any]:
        snap = await self.broker.fetch_account_snapshot({}, force=True)
        live_positions: dict[str, Any] = snap["raw_positions"]
        algo_orders = await self.broker.get_open_algo_orders()
        known = self._get_known_positions()

        sl_by_sym: dict[str, list[dict[str, Any]]] = {}
        for od in algo_orders:
            sym = str(od.get("symbol") or "").upper()
            otype = str(od.get("orderType") or od.get("type") or "").upper()
            if sym and otype == "STOP_MARKET":
                sl_by_sym.setdefault(sym, []).append(od)

        actions: list[str] = []

        # 1. 检测交易所与本地持仓差异
        for sym in set(known.keys()) - set(live_positions.keys()):
            msg = f"对账发现 {sym} 在交易所已平仓或强平，本地状态将对齐归零"
            actions.append(msg)
            await self._emit_alert("RECONCILE_DRIFT", "WARN", msg)

        # 2. 检查每个真实持仓是否具有 STOP_MARKET 保护单
        for sym, pos in live_positions.items():
            if sym in sl_by_sym:
                continue
            entry = D(pos["entry_price"])
            qty = D(pos["qty"])
            side = str(pos["side"]).upper()
            if entry <= 0 or qty <= 0:
                continue
            sl_price = (
                entry * (Decimal(1) - self.fallback_stop_pct)
                if side == "LONG"
                else entry * (Decimal(1) + self.fallback_stop_pct)
            )
            prot = await self.broker.set_protection_orders(sym, side, qty, sl_price)
            msg = (
                f"对账发现 {sym} {side} 缺少 STOP_MARKET 保护单，已按兜底 {self.fallback_stop_pct*100:.1f}% "
                f"补挂 ({'成功' if prot.ok else '失败: ' + prot.message})"
            )
            actions.append(msg)
            await self._emit_alert("NAKED_POSITION_PROTECTED", "CRITICAL" if not prot.ok else "WARN", msg)

        # 3. 清理仓位归零但残留的孤儿保护单
        for sym in set(sl_by_sym.keys()) - set(live_positions.keys()):
            try:
                await self.broker.cancel_all_algo_orders(sym)
                msg = f"对账清理 {sym} 孤儿条件单"
                actions.append(msg)
                self._logger.info("reconcile_orphan_cleaned", symbol=sym)
            except Exception as exc:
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
            except Exception as exc:
                self._logger.warning("reconcile_loop_error", error=str(exc))
