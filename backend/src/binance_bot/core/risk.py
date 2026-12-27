import math
from decimal import Decimal, InvalidOperation
from typing import Any

from binance_bot.config import BotConfig

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_TEN = Decimal(10)


def _dec(val: Any, default: str = "0") -> Decimal:
    if isinstance(val, Decimal):
        return val if val.is_finite() else Decimal(default)
    if val is None or val == "":
        return Decimal(default)
    try:
        parsed = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return Decimal(default)
    return parsed if parsed.is_finite() else Decimal(default)


def calc_position_sizing(
    total_equity: float,
    entry_price: float,
    stop_loss_price: float,
    cfg: BotConfig,
    available_margin: float,
) -> tuple[bool, float, float, str]:
    """按以损定仓公式计算合约名义仓位与所需逐仓保证金（内部 Decimal 精度）。"""
    if (
        not math.isfinite(total_equity)
        or not math.isfinite(entry_price)
        or not math.isfinite(stop_loss_price)
        or not math.isfinite(available_margin)
    ):
        return False, 0.0, 0.0, "净值、价格或可用保证金数值无效"

    equity = _dec(total_equity)
    entry = _dec(entry_price)
    stop_loss = _dec(stop_loss_price)
    avail = _dec(available_margin)

    if equity <= _ZERO or entry <= _ZERO or stop_loss <= _ZERO:
        return False, 0.0, 0.0, "净值与价格必须大于 0"

    stop_dist = abs(entry - stop_loss) / entry
    if stop_dist <= _ZERO:
        return False, 0.0, 0.0, "止损价不能等于入场价"

    risk_usdt = equity * (_dec(cfg.risk_per_trade_pct) / _HUNDRED)
    effective_stop_pct = stop_dist + Decimal("0.002")
    raw_notional = risk_usdt / effective_stop_pct
    cap_notional = equity * _dec(cfg.max_notional_equity_ratio)
    final_notional = min(raw_notional, cap_notional)

    leverage = Decimal(max(1, int(cfg.leverage)))
    denom = (_ONE / leverage) + max(_ZERO, _dec(cfg.fee_rate))
    max_by_margin = (max(_ZERO, avail) / denom) * Decimal("0.999")
    final_notional = min(final_notional, max_by_margin)

    if final_notional < _TEN:
        return False, 0.0, 0.0, f"计算名义仓位 {float(final_notional):.2f} USDT 低于最小限制 10 USDT"

    margin_required = final_notional / leverage
    return True, float(final_notional), float(margin_required), "风控与以损定仓通过"


def check_funding_rate_filter(
    side: str,
    funding_rate: float | None,
    next_funding_ms: int | None,
    now_ms: int,
    extreme_negative_rate: float = -0.002,
) -> tuple[bool, str]:
    """极端负资金费率做空拦截阀。"""
    if str(side).upper() != "SHORT" or funding_rate is None:
        return True, "资金费率检查通过"
    if not math.isfinite(funding_rate):
        return True, "资金费率检查通过"

    rate = _dec(funding_rate)
    block_rate = _dec(extreme_negative_rate, "-0.002")
    if rate < block_rate:
        return (
            False,
            f"预测资金费率 {float(rate * _HUNDRED):.4f}%<{float(block_rate * _HUNDRED):.2f}%，禁止做空",
        )

    if rate < Decimal("-0.001") and next_funding_ms:
        remain_ms = int(next_funding_ms) - int(now_ms)
        if 0 <= remain_ms < 60 * 60 * 1000:
            return (
                False,
                f"预测资金费率 {float(rate * _HUNDRED):.4f}%<-0.10% 且距结算不足 60 分钟，拦截做空",
            )

    return True, "资金费率检查通过"


def evaluate_drawdown_guards(
    cfg: BotConfig,
    risk_state: dict,
    total_equity: float,
    utc_date_str: str,
) -> dict:
    """更新并评估单日亏损熔断与历史峰值最大回撤熔断（内部 Decimal 精度）。"""
    updated = dict(risk_state) if isinstance(risk_state, dict) else {}
    equity = _dec(total_equity) if math.isfinite(total_equity) and total_equity > 0 else _ZERO
    saved_peak = _dec(updated.get("peak_equity"))
    peak = max(saved_peak, equity)

    saved_date = str(updated.get("daily_utc_date") or "")
    daily_start = _dec(updated.get("daily_start_equity"))
    if equity > _ZERO and (saved_date != utc_date_str or daily_start <= _ZERO):
        daily_start = equity
        saved_date = utc_date_str

    if equity <= _ZERO and peak <= _ZERO:
        updated.update(
            {
                "peak_equity": 0.0,
                "daily_start_equity": float(daily_start),
                "daily_utc_date": saved_date or utc_date_str,
                "daily_loss_pct": 0.0,
                "drawdown_pct": 0.0,
                "daily_breaker_active": False,
                "system_halted": bool(updated.get("system_halted")),
                "halt_reason": str(updated.get("halt_reason") or ""),
                "kill_switch_triggered": False,
            }
        )
        return updated

    daily_loss_pct = (
        max(_ZERO, (daily_start - equity) / daily_start * _HUNDRED)
        if daily_start > _ZERO and equity > _ZERO
        else _ZERO
    )
    drawdown_pct = max(_ZERO, (peak - equity) / peak * _HUNDRED) if peak > _ZERO else _ZERO

    daily_breaker_active = daily_loss_pct >= _dec(cfg.daily_max_loss_pct)
    system_halted = bool(updated.get("system_halted"))
    kill_switch_triggered = (not system_halted) and (drawdown_pct >= _dec(cfg.max_drawdown_pct))

    updated.update(
        {
            "peak_equity": float(peak),
            "daily_start_equity": float(daily_start),
            "daily_utc_date": saved_date or utc_date_str,
            "daily_loss_pct": float(daily_loss_pct),
            "drawdown_pct": float(drawdown_pct),
            "daily_breaker_active": daily_breaker_active,
            "system_halted": system_halted,
            "halt_reason": str(updated.get("halt_reason") or ""),
            "kill_switch_triggered": kill_switch_triggered,
        }
    )
    return updated


def check_entry_risk(
    cfg: BotConfig,
    risk_state: dict,
    positions: dict,
    symbol: str,
    side: str,
    entry_price: float,
    stop_loss_price: float,
    total_equity: float,
    available_margin: float,
    now_ms: int,
    strategy_group: str = "",
    cooldowns: dict[str, int] | None = None,
    funding_rate: float | None = None,
    next_funding_ms: int | None = None,
    extreme_negative_rate: float = -0.002,
) -> tuple[bool, float, float, str]:
    """开仓前置综合风控审批。"""
    if risk_state.get("system_halted"):
        return False, 0.0, 0.0, "系统已触发 Kill Switch 熔断停机，需人工解除"

    if risk_state.get("daily_breaker_active"):
        return (
            False,
            0.0,
            0.0,
            f"当日净值回撤已达 {float(risk_state.get('daily_loss_pct') or 0.0):.2f}%，停止开新仓",
        )

    if cooldowns and strategy_group:
        cd_key = f"{strategy_group}:{symbol}:{str(side).upper()}"
        expire_ms = int(cooldowns.get(cd_key) or 0)
        if now_ms < expire_ms:
            remain_min = max(1, int((expire_ms - now_ms) / 60000))
            return False, 0.0, 0.0, f"{symbol} 处于冷却期，剩余约 {remain_min} 分钟"

    if symbol in positions:
        return False, 0.0, 0.0, f"{symbol} 当前已有持仓，禁止重复开仓或双向冲突"

    if len(positions) >= int(cfg.max_concurrent_positions):
        return (
            False,
            0.0,
            0.0,
            f"已达全账户并发持仓上限 ({cfg.max_concurrent_positions} 仓)",
        )

    ok_fund, fund_msg = check_funding_rate_filter(
        side,
        funding_rate,
        next_funding_ms,
        now_ms,
        extreme_negative_rate=extreme_negative_rate,
    )
    if not ok_fund:
        return False, 0.0, 0.0, fund_msg

    return calc_position_sizing(
        total_equity=total_equity,
        entry_price=entry_price,
        stop_loss_price=stop_loss_price,
        cfg=cfg,
        available_margin=available_margin,
    )
