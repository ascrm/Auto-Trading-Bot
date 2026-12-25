"""Decimal 精度工具、订单状态机与统一 ExecutionAdapter 异步协议。"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from typing import Any, Protocol

ZERO = Decimal(0)
ONE = Decimal(1)


class OrderState(str, Enum):
    """订单生命周期状态机。"""

    PENDING = "PENDING"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    FAILED = "FAILED"


def D(value: Any, default: str = "0") -> Decimal:
    """将任意数值安全转换为 Decimal，禁止浮点二进制误差扩散。"""
    if isinstance(value, Decimal):
        return value if value.is_finite() else Decimal(default)
    if value is None or value == "":
        return Decimal(default)
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)
    return dec if dec.is_finite() else Decimal(default)


def floor_step(qty: Decimal | float | str, step_size: Decimal | float | str) -> Decimal:
    """按交易对 stepSize 向下取整数量，避免下单数量超限或报错。"""
    q = D(qty)
    step = D(step_size)
    if q <= ZERO:
        return ZERO
    if step <= ZERO:
        return q.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
    units = (q / step).to_integral_value(rounding=ROUND_DOWN)
    return (units * step).normalize()


def round_tick(price: Decimal | float | str, tick_size: Decimal | float | str) -> Decimal:
    """按交易对 tickSize 四舍五入对齐价格。"""
    p = D(price)
    tick = D(tick_size)
    if p <= ZERO:
        return ZERO
    if tick <= ZERO:
        return p.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    units = (p / tick).to_integral_value(rounding=ROUND_HALF_UP)
    return (units * tick).normalize()


def quantize_usdt(value: Decimal | float | str) -> Decimal:
    """USDT 金额量化至 6 位小数（内部精确记账）。"""
    return D(value).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def dec_to_float(value: Decimal | float | str, places: int = 8) -> float:
    """将 Decimal 量化后转换为标准 float 供 JSON 序列化。"""
    q = Decimal(10) ** (-places)
    return float(D(value).quantize(q, rounding=ROUND_HALF_UP))


def gen_client_order_id(strategy: str, action: str = "ord") -> str:
    """生成符合币安 <=36 字符限制的全局唯一客户端幂等单号。"""
    strat = "".join(ch for ch in str(strategy or "bot").lower() if ch.isalnum())[:8] or "bot"
    act = "".join(ch for ch in str(action or "ord").lower() if ch.isalnum())[:4] or "ord"
    ts_ms = int(time.time() * 1000)
    rand = secrets.token_hex(2)
    return f"b_{strat}_{act}_{ts_ms}_{rand}"[:36]


@dataclass
class SymbolRules:
    """币安交易对精度与最小名义下单额规则。"""

    symbol: str
    tick_size: Decimal = Decimal("0.01")
    step_size: Decimal = Decimal("0.001")
    min_notional: Decimal = Decimal(10)
    min_qty: Decimal = Decimal("0.001")


@dataclass
class OrderRequest:
    """统一执行层下单请求。"""

    client_order_id: str
    symbol: str
    side: str
    order_type: str = "MARKET"
    quantity: Decimal = ZERO
    price: Decimal | None = None
    tp_price: Decimal | None = None
    sl_price: Decimal | None = None
    reduce_only: bool = False
    leverage: int = 3
    strategy: str = "manual"
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """下单/平仓/撤单统一返回结果。"""

    ok: bool
    order_id: str
    client_order_id: str
    status: OrderState
    symbol: str
    side: str
    price: Decimal = ZERO
    quantity: Decimal = ZERO
    filled_qty: Decimal = ZERO
    fee: Decimal = ZERO
    pnl: Decimal | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProtectionResult:
    """交易所端条件保护单（STOP_MARKET / TAKE_PROFIT_MARKET）结果。"""

    ok: bool
    stop_order_id: str = ""
    take_profit_order_id: str = ""
    stop_price: Decimal | None = None
    message: str = ""


class ExecutionAdapter(Protocol):
    """模拟盘、测试网与实盘共用的异步执行适配器协议。"""

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> ExecutionResult: ...
    async def cancel_order(self, symbol: str, order_id: str) -> bool: ...
    async def cancel_all_orders(self, symbol: str | None = None) -> int: ...
    async def close_position(
        self,
        symbol: str,
        mark_price: Decimal,
        reason: str = "平仓",
        close_ratio: Decimal = ONE,
        side: str | None = None,
        client_order_id: str | None = None,
    ) -> ExecutionResult: ...
    async def close_all_positions(
        self, price_map: dict[str, Decimal], reason: str = "一键全平"
    ) -> list[ExecutionResult]: ...
    async def fetch_account_snapshot(
        self, price_map: dict[str, Decimal], *, force: bool = False
    ) -> dict[str, Any]: ...
    async def update_position_fields(self, symbol: str, updates: dict[str, Any]) -> None: ...
    async def set_protection_orders(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None = None,
        old_stop_order_id: str | None = None,
        old_tp_order_id: str | None = None,
    ) -> ProtectionResult: ...
    async def fetch_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> dict[str, Any] | None: ...
    async def close(self) -> None: ...
