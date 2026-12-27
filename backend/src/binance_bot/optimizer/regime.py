"""确定性行情状态（Regime）标注工具。"""

from __future__ import annotations

from typing import Any

from binance_bot.core.strategy import compute_chart_indicators

REGIME_UPTREND = "UPTREND"
REGIME_DOWNTREND = "DOWNTREND"
REGIME_SIDEWAYS = "SIDEWAYS"
ALL_REGIMES = (REGIME_UPTREND, REGIME_DOWNTREND, REGIME_SIDEWAYS)


def label_bar_regimes(
    candles: list[dict[str, Any]],
    *,
    ema_period: int = 200,
    adx_period: int = 14,
    adx_trend_cutoff: float = 25.0,
) -> list[str]:
    """按 ADX 强度与 EMA200 相对位置确定性标注每根 K 线的行情状态。"""
    n = len(candles)
    if n == 0:
        return []
    ind = compute_chart_indicators(
        candles,
        ema_period=ema_period,
        adx_period=adx_period,
    )
    ema_series = ind["ema200"]
    adx_series = ind["adx14"]
    labels: list[str] = [REGIME_SIDEWAYS] * n
    for i in range(n):
        ema_val = ema_series[i]
        adx_val = adx_series[i]
        if ema_val is None or adx_val is None:
            continue
        if adx_val >= adx_trend_cutoff:
            close = float(candles[i]["close"])
            if close > ema_val:
                labels[i] = REGIME_UPTREND
            elif close < ema_val:
                labels[i] = REGIME_DOWNTREND
    return labels
