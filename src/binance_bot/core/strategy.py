from dataclasses import dataclass


@dataclass
class SignalResult:
    """策略计算信号结果。"""

    action: str
    reason: str
    fast_ema: float | None
    slow_ema: float | None
    candle_ts: int
    trend: str


def calc_ema(closes: list[float], period: int) -> list[float | None]:
    """计算指数移动平均线序列（纯 Python 实现）。"""
    result: list[float | None] = [None] * len(closes)
    if period < 1 or len(closes) < period:
        return result

    sma = sum(closes[:period]) / period
    result[period - 1] = sma
    k = 2.0 / (period + 1)
    prev = sma
    for i in range(period, len(closes)):
        curr = closes[i] * k + prev * (1.0 - k)
        result[i] = curr
        prev = curr
    return result


def step_ema(prev_ema: float | None, price: float, period: int) -> float | None:
    """基于上一期 EMA 值进行单步 O(1) 递推。"""
    if prev_ema is None or period < 1:
        return None
    k = 2.0 / (period + 1)
    return float(price) * k + float(prev_ema) * (1.0 - k)


def evaluate_signal(
    candles: list[dict],
    fast_period: int,
    slow_period: int,
    has_position: bool,
    entry_price: float,
    stop_loss_pct: float,
    take_profit_pct: float,
    current_price: float | None = None,
    fast_series: list[float | None] | None = None,
    slow_series: list[float | None] | None = None,
) -> SignalResult:
    """根据已收盘 K 线评估双均线交叉信号与止盈止损条件。"""
    if len(candles) < slow_period + 3:
        last_ts = int(candles[-1]["ts"]) if candles else 0
        return SignalResult(
            action="HOLD",
            reason="K线数量不足，等待数据累计",
            fast_ema=None,
            slow_ema=None,
            candle_ts=last_ts,
            trend="待确认",
        )

    if fast_series is not None and len(fast_series) == len(candles):
        eff_fast = fast_series
    else:
        closes = [float(c["close"]) for c in candles]
        eff_fast = calc_ema(closes, fast_period)

    if slow_series is not None and len(slow_series) == len(candles):
        eff_slow = slow_series
    else:
        closes = [float(c["close"]) for c in candles]
        eff_slow = calc_ema(closes, slow_period)

    # 使用倒数第2和第3根已收盘 K 线判定金叉/死叉，避免未收盘 K 线信号闪烁
    prev_fast = eff_fast[-3]
    prev_slow = eff_slow[-3]
    curr_fast = eff_fast[-2]
    curr_slow = eff_slow[-2]
    closed_ts = int(candles[-2]["ts"])

    if prev_fast is None or prev_slow is None or curr_fast is None or curr_slow is None:
        return SignalResult(
            action="HOLD",
            reason="均线指标初始化中",
            fast_ema=curr_fast,
            slow_ema=curr_slow,
            candle_ts=closed_ts,
            trend="待确认",
        )

    trend = "多头" if curr_fast > curr_slow else "空头"
    live_price = float(current_price) if current_price is not None else float(candles[-1]["close"])

    if has_position and entry_price > 0:
        pnl_pct = (live_price - entry_price) / entry_price * 100.0
        if stop_loss_pct > 0 and pnl_pct <= -stop_loss_pct:
            return SignalResult(
                action="SELL",
                reason=f"触发止损 ({pnl_pct:.2f}%)",
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                candle_ts=closed_ts,
                trend=trend,
            )
        if take_profit_pct > 0 and pnl_pct >= take_profit_pct:
            return SignalResult(
                action="SELL",
                reason=f"触发止盈 (+{pnl_pct:.2f}%)",
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                candle_ts=closed_ts,
                trend=trend,
            )

    if prev_fast <= prev_slow and curr_fast > curr_slow:
        if not has_position:
            return SignalResult(
                action="BUY",
                reason=f"EMA{fast_period} 上穿 EMA{slow_period} 金叉",
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                candle_ts=closed_ts,
                trend=trend,
            )
        return SignalResult(
            action="HOLD",
            reason="金叉已形成，当前已有持仓",
            fast_ema=curr_fast,
            slow_ema=curr_slow,
            candle_ts=closed_ts,
            trend=trend,
        )

    if prev_fast >= prev_slow and curr_fast < curr_slow:
        if has_position:
            return SignalResult(
                action="SELL",
                reason=f"EMA{fast_period} 下穿 EMA{slow_period} 死叉",
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                candle_ts=closed_ts,
                trend=trend,
            )
        return SignalResult(
            action="HOLD",
            reason="死叉已形成，当前空仓观望",
            fast_ema=curr_fast,
            slow_ema=curr_slow,
            candle_ts=closed_ts,
            trend=trend,
        )

    return SignalResult(
        action="HOLD",
        reason=f"保持{trend}排列，继续观察",
        fast_ema=curr_fast,
        slow_ema=curr_slow,
        candle_ts=closed_ts,
        trend=trend,
    )
