import math

from binance_bot.config import BotConfig


def calc_position_sizing(
    total_equity: float,
    entry_price: float,
    stop_loss_price: float,
    cfg: BotConfig,
    available_margin: float,
) -> tuple[bool, float, float, str]:
    """按以损定仓公式计算合约名义仓位与所需逐仓保证金。"""
    if (
        not math.isfinite(total_equity)
        or not math.isfinite(entry_price)
        or not math.isfinite(stop_loss_price)
        or not math.isfinite(available_margin)
    ):
        return False, 0.0, 0.0, "净值、价格或可用保证金数值无效"

    if total_equity <= 0 or entry_price <= 0 or stop_loss_price <= 0:
        return False, 0.0, 0.0, "净值与价格必须大于 0"

    stop_dist = abs(entry_price - stop_loss_price) / entry_price
    if stop_dist <= 0:
        return False, 0.0, 0.0, "止损价不能等于入场价"

    risk_usdt = total_equity * (cfg.risk_per_trade_pct / 100.0)
    effective_stop_pct = stop_dist + 0.002
    raw_notional = risk_usdt / effective_stop_pct
    cap_notional = total_equity * cfg.max_notional_equity_ratio
    final_notional = min(raw_notional, cap_notional)

    leverage = max(1, int(cfg.leverage))
    denom = (1.0 / leverage) + max(0.0, float(cfg.fee_rate))
    max_by_margin = (max(0.0, available_margin) / denom) * 0.999
    if final_notional > max_by_margin:
        final_notional = max_by_margin

    if final_notional < 10.0:
        return False, 0.0, 0.0, f"计算名义仓位 {final_notional:.2f} USDT 低于最小限制 10 USDT"

    margin_required = final_notional / leverage
    return True, final_notional, margin_required, "风控与以损定仓通过"


def check_funding_rate_filter(
    side: str,
    funding_rate: float | None,
    next_funding_ms: int | None,
    now_ms: int,
) -> tuple[bool, str]:
    """极端负资金费率做空拦截阀。"""
    if str(side).upper() != "SHORT" or funding_rate is None:
        return True, "资金费率检查通过"
    if not math.isfinite(funding_rate):
        return True, "资金费率检查通过"

    if funding_rate < -0.002:
        return False, f"预测资金费率 {funding_rate*100:.4f}%<-0.20%，禁止做空"

    if funding_rate < -0.001 and next_funding_ms:
        remain_ms = int(next_funding_ms) - int(now_ms)
        if 0 <= remain_ms < 60 * 60 * 1000:
            return (
                False,
                f"预测资金费率 {funding_rate*100:.4f}%<-0.10% 且距结算不足 60 分钟，拦截做空",
            )

    return True, "资金费率检查通过"


def evaluate_drawdown_guards(
    cfg: BotConfig,
    risk_state: dict,
    total_equity: float,
    utc_date_str: str,
) -> dict:
    """更新并评估单日亏损熔断与历史峰值最大回撤熔断。"""
    updated = dict(risk_state) if isinstance(risk_state, dict) else {}
    equity = float(total_equity) if math.isfinite(total_equity) and total_equity > 0 else 0.0

    peak = float(updated.get("peak_equity") or equity)
    if equity > peak:
        peak = equity

    saved_date = str(updated.get("daily_utc_date") or "")
    daily_start = float(updated.get("daily_start_equity") or equity)
    if saved_date != utc_date_str or daily_start <= 0:
        daily_start = equity if equity > 0 else float(cfg.paper_initial_usdt)
        saved_date = utc_date_str

    daily_loss_pct = (
        max(0.0, (daily_start - equity) / daily_start * 100.0) if daily_start > 0 else 0.0
    )
    drawdown_pct = max(0.0, (peak - equity) / peak * 100.0) if peak > 0 else 0.0

    daily_breaker_active = daily_loss_pct >= cfg.daily_max_loss_pct
    system_halted = bool(updated.get("system_halted"))
    kill_switch_triggered = (not system_halted) and (drawdown_pct >= cfg.max_drawdown_pct)

    updated.update(
        {
            "peak_equity": peak,
            "daily_start_equity": daily_start,
            "daily_utc_date": saved_date,
            "daily_loss_pct": daily_loss_pct,
            "drawdown_pct": drawdown_pct,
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

    ok_fund, fund_msg = check_funding_rate_filter(side, funding_rate, next_funding_ms, now_ms)
    if not ok_fund:
        return False, 0.0, 0.0, fund_msg

    return calc_position_sizing(
        total_equity=total_equity,
        entry_price=entry_price,
        stop_loss_price=stop_loss_price,
        cfg=cfg,
        available_margin=available_margin,
    )
