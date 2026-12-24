import math

from binance_bot.config import BotConfig


def check_buy_risk(
    cfg: BotConfig,
    usdt_free: float,
    position_value: float,
    today_pnl: float,
    requested_usdt: float,
) -> tuple[bool, str]:
    """买入前置风控校验。"""
    if (
        not math.isfinite(requested_usdt)
        or not math.isfinite(usdt_free)
        or not math.isfinite(position_value)
    ):
        return False, "下单金额或账户余额数值无效"

    if requested_usdt < 10.0:
        return False, "单笔下单金额低于最小限制 10 USDT"

    if requested_usdt > cfg.max_order_usdt:
        return (
            False,
            f"下单金额 {requested_usdt:.2f} USDT 超过风控单笔上限 {cfg.max_order_usdt:.2f} USDT",
        )

    if cfg.daily_max_loss_usdt > 0 and today_pnl <= -cfg.daily_max_loss_usdt:
        return (
            False,
            f"当日已实现亏损 {abs(today_pnl):.2f} USDT，已触发每日最大亏损熔断",
        )

    if position_value >= 5.0:
        return False, "当前已有持仓，禁止重复买入"

    if usdt_free < requested_usdt:
        return (
            False,
            f"可用 USDT 余额不足（可用 {usdt_free:.2f}，需要 {requested_usdt:.2f}）",
        )

    return True, "风控检查通过"


def check_sell_risk(base_free: float, current_price: float) -> tuple[bool, str]:
    """卖出前置风控校验。"""
    if (
        not math.isfinite(base_free)
        or not math.isfinite(current_price)
        or base_free <= 0
        or current_price <= 0
        or base_free * current_price < 5.0
    ):
        return False, "当前无可卖出持仓或持仓市值低于 5 USDT"
    return True, "风控检查通过"
