from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

S1_COOLDOWN_MS = 4 * 3600 * 1000
S2B_COOLDOWN_MS = 12 * 3600 * 1000
S2A_MAX_HOLD_MS = 4 * 3600 * 1000
S2B_MAX_HOLD_MS = 12 * 3600 * 1000


class StrategyId(StrEnum):
    S1_TREND_BREAKOUT = "s1_donchian"
    S2_CAPITAL_FLOW = "s2_oi_funding"
    S2_BOTH = "s2_both"
    S2A_SQUEEZE_LONG = "s2a_squeeze_long"
    S2B_EXHAUSTION_SHORT = "s2b_exhaustion_short"


class StrategyName(StrEnum):
    S1_TREND_BREAKOUT = "顺势突破追踪"
    S2_CAPITAL_FLOW = "主力资金异动"
    S2A_SQUEEZE_LONG = "主力资金异动 · 轧空做多"
    S2B_EXHAUSTION_SHORT = "主力资金异动 · 撤退做空"


@dataclass
class TradeSignal:
    """策略入场信号结果。"""

    strategy: str
    action: str
    symbol: str
    entry_price: float
    stop_loss: float
    atr: float
    reason: str
    candle_ts: int
    meta: dict = field(default_factory=dict)


@dataclass
class PositionExitDecision:
    """持仓退出或止损更新决策。"""

    action: str
    reason: str
    new_sl: float | None = None
    is_stop_loss: bool = False
    close_ratio: float = 0.5


@dataclass(frozen=True)
class S1Params:
    """策略一（顺势突破追踪）完整可调参数，默认值与原硬编码口径严格一致。"""

    ema_period: int = 200
    dc_entry_period: int = 20
    dc_exit_period: int = 10
    atr_period: int = 14
    adx_period: int = 14
    adx_threshold: float = 20.0
    vol_ma_period: int = 20
    vol_multiplier: float = 1.2
    max_stretch_atr: float = 8.0
    init_sl_atr_mult: float = 2.0
    min_sl_pct: float = 1.5
    max_sl_pct: float = 5.0
    breakeven_r: float = 1.5
    trailing_atr_mult: float = 2.5
    cooldown_hours: float = 4.0

    @property
    def warmup_bars(self) -> int:
        return max(
            self.ema_period,
            self.dc_entry_period,
            self.dc_exit_period,
            self.adx_period * 2,
            self.vol_ma_period,
            self.atr_period,
        )


@dataclass(frozen=True)
class S2Params:
    """策略二（主力资金异动 2A/2B）完整可调参数，默认值与原硬编码口径严格一致。"""

    atr_period: int = 14
    min_quote_volume_24h: float = 30_000_000.0
    s2a_oi_15m_min_pct: float = 5.0
    s2a_oi_1h_min_pct: float = 10.0
    s2a_gain_min_pct: float = 1.5
    s2a_gain_max_pct: float = 5.0
    s2a_breakout_lookback: int = 12
    s2a_taker_ratio_min: float = 1.30
    s2a_funding_max_pct: float = 0.01
    s2a_sl_atr_mult: float = 1.5
    s2a_min_sl_pct: float = 1.2
    s2a_max_sl_pct: float = 3.5
    s2a_trailing_act_pct: float = 3.0
    s2a_trailing_callback_pct: float = 1.8
    s2a_oi_exit_drop_pct: float = 4.0
    s2a_oi_exit_min_profit_pct: float = 1.0
    s2a_max_hold_hours: float = 4.0
    s2a_time_stop_min_profit_pct: float = 0.5
    s2b_change_24h_min_pct: float = 25.0
    s2b_stall_bars: int = 2
    s2b_break_low_lookback: int = 4
    s2b_drop_min_pct: float = 3.0
    s2b_drop_max_pct: float = 8.0
    s2b_oi_drop_min_pct: float = 3.0
    s2b_taker_ratio_max: float = 0.80
    s2b_funding_min_pct: float = -0.10
    s2b_sl_atr_mult: float = 2.0
    s2b_max_sl_pct: float = 4.0
    s2b_partial_r: float = 2.0
    s2b_partial_ratio_pct: float = 50.0
    s2b_trailing_act_pct: float = 6.0
    s2b_trailing_callback_pct: float = 2.5
    s2b_max_hold_hours: float = 12.0
    s2b_time_stop_min_profit_pct: float = 1.0
    s2b_cooldown_hours: float = 12.0


def calc_ema(closes: list[float], period: int) -> list[float | None]:
    """计算指数移动平均线序列。"""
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


def calc_atr(candles: list[dict], period: int = 14) -> list[float | None]:
    """计算 Wilder 平滑真实波幅均值 ATR。"""
    n = len(candles)
    result: list[float | None] = [None] * n
    if period < 1 or n < period:
        return result

    trs: list[float] = [0.0] * n
    trs[0] = max(0.0, float(candles[0]["high"]) - float(candles[0]["low"]))
    for i in range(1, n):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i - 1]["close"])
        trs[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))

    seed = sum(trs[:period]) / period
    result[period - 1] = seed
    prev_atr = seed
    for i in range(period, n):
        curr = (prev_atr * (period - 1) + trs[i]) / period
        result[i] = curr
        prev_atr = curr
    return result


def calc_adx(candles: list[dict], period: int = 14) -> list[float | None]:
    """计算 Wilder 平滑平均趋向指数 ADX。"""
    n = len(candles)
    result: list[float | None] = [None] * n
    if period < 2 or n < period * 2:
        return result

    trs = [0.0] * n
    plus_dms = [0.0] * n
    minus_dms = [0.0] * n

    for i in range(1, n):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_high = float(candles[i - 1]["high"])
        prev_low = float(candles[i - 1]["low"])
        prev_close = float(candles[i - 1]["close"])

        up_move = high - prev_high
        down_move = prev_low - low
        plus_dms[i] = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dms[i] = down_move if (down_move > up_move and down_move > 0) else 0.0
        trs[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))

    tr_s = sum(trs[1 : period + 1])
    plus_s = sum(plus_dms[1 : period + 1])
    minus_s = sum(minus_dms[1 : period + 1])

    dxs: list[float | None] = [None] * n
    for i in range(period, n):
        if i > period:
            tr_s = tr_s - (tr_s / period) + trs[i]
            plus_s = plus_s - (plus_s / period) + plus_dms[i]
            minus_s = minus_s - (minus_s / period) + minus_dms[i]
        plus_di = (100.0 * plus_s / tr_s) if tr_s > 0 else 0.0
        minus_di = (100.0 * minus_s / tr_s) if tr_s > 0 else 0.0
        denom = plus_di + minus_di
        dxs[i] = (100.0 * abs(plus_di - minus_di) / denom) if denom > 0 else 0.0

    seed_start = period
    seed_end = period * 2
    if seed_end > n:
        return result
    first_dxs: list[float] = [v for v in dxs[seed_start:seed_end] if v is not None]
    if len(first_dxs) < period:
        return result

    adx_val = sum(first_dxs) / period
    result[seed_end - 1] = adx_val
    for i in range(seed_end, n):
        dx = dxs[i]
        if dx is None:
            continue
        adx_val = (adx_val * (period - 1) + dx) / period
        result[i] = adx_val
    return result


def calc_donchian(candles: list[dict], period: int) -> tuple[list[float | None], list[float | None]]:
    """计算不包含当前 K 线的前 N 根价格突破通道上下轨（O(N) 单调队列）。"""
    n = len(candles)
    highs: list[float | None] = [None] * n
    lows: list[float | None] = [None] * n
    if period < 1 or n <= period:
        return highs, lows

    raw_highs = [float(c["high"]) for c in candles]
    raw_lows = [float(c["low"]) for c in candles]
    dq_max: deque[int] = deque()
    dq_min: deque[int] = deque()
    for j in range(n):
        if j >= period:
            cutoff = j - period
            if dq_max[0] < cutoff:
                dq_max.popleft()
            if dq_min[0] < cutoff:
                dq_min.popleft()
            highs[j] = raw_highs[dq_max[0]]
            lows[j] = raw_lows[dq_min[0]]
        h = raw_highs[j]
        while dq_max and raw_highs[dq_max[-1]] <= h:
            dq_max.pop()
        dq_max.append(j)
        lo = raw_lows[j]
        while dq_min and raw_lows[dq_min[-1]] >= lo:
            dq_min.pop()
        dq_min.append(j)
    return highs, lows


def calc_vol_ma(candles: list[dict], period: int = 20) -> list[float | None]:
    """计算不包含当前 K 线的前 N 根成交量均值。"""
    n = len(candles)
    result: list[float | None] = [None] * n
    if period < 1 or n <= period:
        return result

    rolling = sum(float(candles[i]["volume"]) for i in range(period))
    result[period] = rolling / period
    for i in range(period + 1, n):
        rolling += float(candles[i - 1]["volume"]) - float(candles[i - 1 - period]["volume"])
        result[i] = rolling / period
    return result


def compute_chart_indicators(
    candles: list[dict],
    *,
    ema_period: int = 200,
    dc_entry_period: int = 20,
    dc_exit_period: int = 10,
    atr_period: int = 14,
    adx_period: int = 14,
    vol_ma_period: int = 20,
) -> dict[str, list[float | None]]:
    """计算盘面与策略一所需的全部基础指标序列（保留原有输出键名）。"""
    closes = [float(c["close"]) for c in candles]
    dc20_high, dc20_low = calc_donchian(candles, dc_entry_period)
    dc10_high, dc10_low = calc_donchian(candles, dc_exit_period)
    return {
        "ema200": calc_ema(closes, ema_period),
        "dc20_high": dc20_high,
        "dc20_low": dc20_low,
        "dc10_high": dc10_high,
        "dc10_low": dc10_low,
        "atr14": calc_atr(candles, atr_period),
        "adx14": calc_adx(candles, adx_period),
        "vol_ma20": calc_vol_ma(candles, vol_ma_period),
    }


def _resolve_index(length: int, bar_idx: int) -> int:
    return length + bar_idx if bar_idx < 0 else bar_idx


def _hold_signal(strategy: str, symbol: str, candle_ts: int, reason: str, atr: float = 0.0) -> TradeSignal:
    return TradeSignal(
        strategy=strategy,
        action="HOLD",
        symbol=symbol,
        entry_price=0.0,
        stop_loss=0.0,
        atr=atr,
        reason=reason,
        candle_ts=candle_ts,
    )


def evaluate_s1_entry(
    symbol: str,
    candles: list[dict],
    enable_short: bool = True,
    bar_idx: int = -2,
    indicators: dict[str, list[float | None]] | None = None,
    params: S1Params | None = None,
) -> TradeSignal:
    """策略一（顺势突破追踪）：多币种通道突破入场评估（基于已闭合 K 线）。"""
    p = params or S1Params()
    warmup = p.warmup_bars
    n = len(candles)
    idx = _resolve_index(n, bar_idx)
    if idx < warmup or idx >= n:
        last_ts = int(candles[-1]["ts"]) if candles else 0
        return _hold_signal("s1_donchian", symbol, last_ts, f"K线不足 {warmup + 1} 根，等待预热")

    ind = (
        indicators
        if indicators is not None
        else compute_chart_indicators(
            candles,
            ema_period=p.ema_period,
            dc_entry_period=p.dc_entry_period,
            dc_exit_period=p.dc_exit_period,
            atr_period=p.atr_period,
            adx_period=p.adx_period,
            vol_ma_period=p.vol_ma_period,
        )
    )
    bar = candles[idx]
    close = float(bar["close"])
    volume = float(bar["volume"])
    candle_ts = int(bar["ts"])

    ema200 = ind["ema200"][idx]
    dc20_high = ind["dc20_high"][idx]
    dc20_low = ind["dc20_low"][idx]
    atr14 = ind["atr14"][idx]
    adx14 = ind["adx14"][idx]
    vol_ma20 = ind["vol_ma20"][idx]

    if (
        ema200 is None
        or dc20_high is None
        or dc20_low is None
        or atr14 is None
        or adx14 is None
        or vol_ma20 is None
        or atr14 <= 0
        or close <= 0
    ):
        return _hold_signal("s1_donchian", symbol, candle_ts, "突破通道指标初始化中")

    if p.vol_multiplier > 0 and volume <= p.vol_multiplier * vol_ma20:
        return _hold_signal("s1_donchian", symbol, candle_ts, "未放量，继续观望", atr14)
    if p.adx_threshold > 0 and adx14 <= p.adx_threshold:
        return _hold_signal(
            "s1_donchian", symbol, candle_ts, f"ADX={adx14:.1f}<={p.adx_threshold:g}，趋势偏弱", atr14
        )

    min_sl = p.min_sl_pct / 100.0
    max_sl = p.max_sl_pct / 100.0

    # 做多条件
    if close > ema200 and close > dc20_high:
        stretch = (close - ema200) / atr14
        if p.max_stretch_atr > 0 and stretch >= p.max_stretch_atr:
            return _hold_signal(
                "s1_donchian",
                symbol,
                candle_ts,
                f"偏离EMA{p.ema_period}过远 ({stretch:.1f} ATR)，防追高放弃",
                atr14,
            )
        init_sl = close - p.init_sl_atr_mult * atr14
        sl_pct = abs(close - init_sl) / close
        if sl_pct < min_sl:
            init_sl = close * (1.0 - min_sl)
        elif sl_pct > max_sl:
            return _hold_signal(
                "s1_donchian",
                symbol,
                candle_ts,
                f"止损距离 {sl_pct*100:.2f}%>{p.max_sl_pct:g}%，放弃做多",
                atr14,
            )
        return TradeSignal(
            strategy="s1_donchian",
            action="OPEN_LONG",
            symbol=symbol,
            entry_price=close,
            stop_loss=init_sl,
            atr=atr14,
            reason=f"突破DC{p.dc_entry_period}高点且ADX={adx14:.1f}放量",
            candle_ts=candle_ts,
            meta={"ema200": ema200, "adx14": adx14, "stretch_atr": stretch},
        )

    # 做空条件
    if enable_short and close < ema200 and close < dc20_low:
        stretch = (ema200 - close) / atr14
        if p.max_stretch_atr > 0 and stretch >= p.max_stretch_atr:
            return _hold_signal(
                "s1_donchian",
                symbol,
                candle_ts,
                f"偏离EMA{p.ema_period}过远 ({stretch:.1f} ATR)，防追空放弃",
                atr14,
            )
        init_sl = close + p.init_sl_atr_mult * atr14
        sl_pct = abs(init_sl - close) / close
        if sl_pct < min_sl:
            init_sl = close * (1.0 + min_sl)
        elif sl_pct > max_sl:
            return _hold_signal(
                "s1_donchian",
                symbol,
                candle_ts,
                f"止损距离 {sl_pct*100:.2f}%>{p.max_sl_pct:g}%，放弃做空",
                atr14,
            )
        return TradeSignal(
            strategy="s1_donchian",
            action="OPEN_SHORT",
            symbol=symbol,
            entry_price=close,
            stop_loss=init_sl,
            atr=atr14,
            reason=f"跌破DC{p.dc_entry_period}低点且ADX={adx14:.1f}放量",
            candle_ts=candle_ts,
            meta={"ema200": ema200, "adx14": adx14, "stretch_atr": stretch},
        )

    return _hold_signal("s1_donchian", symbol, candle_ts, "未触发顺势突破", atr14)


def evaluate_s1_trailing_sl(
    position: dict,
    candles: list[dict],
    bar_idx: int = -2,
    indicators: dict[str, list[float | None]] | None = None,
    params: S1Params | None = None,
) -> PositionExitDecision:
    """策略一：保本与通道+ATR 双追踪止损计算（仅向有利方向移动）。"""
    p = params or S1Params()
    n = len(candles)
    idx = _resolve_index(n, bar_idx)
    if idx < max(p.dc_exit_period, p.atr_period) or idx >= n:
        return PositionExitDecision(action="NONE", reason="K线不足，跳过移损")

    ind = (
        indicators
        if indicators is not None
        else compute_chart_indicators(
            candles,
            ema_period=p.ema_period,
            dc_entry_period=p.dc_entry_period,
            dc_exit_period=p.dc_exit_period,
            atr_period=p.atr_period,
            adx_period=p.adx_period,
            vol_ma_period=p.vol_ma_period,
        )
    )
    dc10_high = ind["dc10_high"][idx]
    dc10_low = ind["dc10_low"][idx]
    atr14 = ind["atr14"][idx]
    if dc10_high is None or dc10_low is None or atr14 is None or atr14 <= 0:
        return PositionExitDecision(action="NONE", reason="追踪指标未就绪")

    bar = candles[idx]
    close = float(bar["close"])
    if close <= 0:
        return PositionExitDecision(action="NONE", reason="收盘价无效")
    side = str(position.get("side") or "LONG").upper()
    entry = float(position["entry_price"])
    init_sl = float(position.get("init_stop_loss") or position["stop_loss"])
    current_sl = float(position["stop_loss"])
    init_r = abs(entry - init_sl)
    if init_r <= 0 or entry <= 0:
        return PositionExitDecision(action="NONE", reason="初始风险距离无效")

    if side == "LONG":
        peak_high = max(float(position.get("peak_price") or entry), float(bar["high"]))
        candidate = max(dc10_low, peak_high - p.trailing_atr_mult * atr14)
        breakeven_triggered = p.breakeven_r > 0 and (peak_high - entry) >= p.breakeven_r * init_r
        be_sl = entry * 1.0015
        if breakeven_triggered:
            candidate = max(candidate, be_sl)
        # 止损价必须位于收盘价下方有效保护侧，避免冲高回落产生无效/虚假止损
        candidate = min(candidate, close * 0.999)
        if breakeven_triggered and current_sl < be_sl and candidate >= be_sl:
            return PositionExitDecision(
                action="UPDATE_SL",
                reason=f"浮盈达 {p.breakeven_r:g}R，止损上移至保本/追踪位",
                new_sl=candidate,
            )
        if candidate > current_sl * 1.002:
            return PositionExitDecision(
                action="UPDATE_SL",
                reason="通道+ATR 追踪上移止损",
                new_sl=candidate,
            )
    else:
        trough_low = min(float(position.get("trough_price") or entry), float(bar["low"]))
        candidate = min(dc10_high, trough_low + p.trailing_atr_mult * atr14)
        breakeven_triggered = p.breakeven_r > 0 and (entry - trough_low) >= p.breakeven_r * init_r
        be_sl = entry * 0.9985
        if breakeven_triggered:
            candidate = min(candidate, be_sl)
        # 止损价必须位于收盘价上方有效保护侧
        candidate = max(candidate, close * 1.001)
        if breakeven_triggered and current_sl > be_sl and candidate <= be_sl:
            return PositionExitDecision(
                action="UPDATE_SL",
                reason=f"浮盈达 {p.breakeven_r:g}R，止损下移至保本/追踪位",
                new_sl=candidate,
            )
        if candidate < current_sl * 0.998:
            return PositionExitDecision(
                action="UPDATE_SL",
                reason="通道+ATR 追踪下移止损",
                new_sl=candidate,
            )

    return PositionExitDecision(action="NONE", reason="维持原止损")


def _check_derivatives_freshness(
    bar_close_ms: int,
    oi_timestamps: list[int] | None,
    ratio_timestamps: list[int] | None,
) -> tuple[bool, str]:
    """校验 OI 与主动买卖比时间戳新鲜度与短窗口连续性。"""
    max_stale_ms = 30 * 60 * 1000
    max_gap_ms = 25 * 60 * 1000
    if oi_timestamps is not None:
        if len(oi_timestamps) < 4:
            return False, "OI 历史数据不足"
        if bar_close_ms - int(oi_timestamps[-1]) > max_stale_ms:
            return False, "OI 数据已陈旧超过 30 分钟"
        if int(oi_timestamps[-1]) - int(oi_timestamps[-4]) > max_gap_ms:
            return False, "OI 数据短窗口断档"
    if ratio_timestamps is not None:
        if len(ratio_timestamps) < 3:
            return False, "主动买卖比数据不足"
        if bar_close_ms - int(ratio_timestamps[-1]) > max_stale_ms:
            return False, "主动买卖比数据已陈旧超过 30 分钟"
    return True, ""


def evaluate_s2a_entry(
    symbol: str,
    candles_15m: list[dict],
    oi_values: list[float],
    taker_ratios: list[float],
    funding_rate: float,
    bar_idx: int = -2,
    atr_series: list[float | None] | None = None,
    oi_timestamps: list[int] | None = None,
    ratio_timestamps: list[int] | None = None,
    params: S2Params | None = None,
    bar_step_ms: int = 900_000,
) -> TradeSignal:
    """策略二 2A：主力建仓轧空加速（多周期可调，默认 15m 做多）。"""
    p = params or S2Params()
    n = len(candles_15m)
    idx = _resolve_index(n, bar_idx)
    if idx < max(p.s2a_breakout_lookback, p.atr_period) or idx >= n:
        last_ts = int(candles_15m[-1]["ts"]) if candles_15m else 0
        return _hold_signal("s2a_squeeze_long", symbol, last_ts, "K线数量不足")

    bar = candles_15m[idx]
    candle_ts = int(bar["ts"])
    bar_open = float(bar["open"])
    bar_low = float(bar["low"])
    close = float(bar["close"])
    if bar_open <= 0 or close <= 0:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, "K线价格无效")

    if len(oi_values) < 4 or oi_values[-4] <= 0:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, "OI 历史数据不足")
    if len(taker_ratios) < 3:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, "主动买卖比数据不足")
    fresh_ok, fresh_msg = _check_derivatives_freshness(
        candle_ts + max(60_000, int(bar_step_ms)), oi_timestamps, ratio_timestamps
    )
    if not fresh_ok:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, fresh_msg)

    latest_oi = float(oi_values[-1])
    oi_15m_chg = (latest_oi - float(oi_values[-4])) / float(oi_values[-4])
    oi_1h_chg = (
        (latest_oi - float(oi_values[-13])) / float(oi_values[-13])
        if len(oi_values) >= 13 and float(oi_values[-13]) > 0
        else 0.0
    )
    if (
        oi_15m_chg < p.s2a_oi_15m_min_pct / 100.0
        and oi_1h_chg < p.s2a_oi_1h_min_pct / 100.0
    ):
        return _hold_signal(
            "s2a_squeeze_long",
            symbol,
            candle_ts,
            f"OI 增幅不足 (15m:{oi_15m_chg*100:.1f}%, 1h:{oi_1h_chg*100:.1f}%)",
        )

    bar_gain = (close - bar_open) / bar_open
    if bar_gain < p.s2a_gain_min_pct / 100.0 or bar_gain > p.s2a_gain_max_pct / 100.0:
        return _hold_signal(
            "s2a_squeeze_long",
            symbol,
            candle_ts,
            f"15m 涨幅 {bar_gain*100:.2f}% 不在 {p.s2a_gain_min_pct:g}%~{p.s2a_gain_max_pct:g}% 区间",
        )

    lookback = max(1, p.s2a_breakout_lookback)
    prev_high = max(float(c["high"]) for c in candles_15m[idx - lookback : idx])
    if close <= prev_high:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, f"收盘价未突破近 {lookback} 根新高")

    ratio_avg = sum(float(x) for x in taker_ratios[-3:]) / 3.0
    if ratio_avg <= p.s2a_taker_ratio_min:
        return _hold_signal(
            "s2a_squeeze_long",
            symbol,
            candle_ts,
            f"主动买卖比均值 {ratio_avg:.2f}<={p.s2a_taker_ratio_min:.2f}",
        )

    if funding_rate > p.s2a_funding_max_pct / 100.0:
        return _hold_signal(
            "s2a_squeeze_long",
            symbol,
            candle_ts,
            f"资金费率 {funding_rate*100:.4f}%>{p.s2a_funding_max_pct:g}% 偏拥挤",
        )

    eff_atr = (
        atr_series
        if atr_series is not None and len(atr_series) == n
        else calc_atr(candles_15m, p.atr_period)
    )
    atr14 = eff_atr[idx]
    if atr14 is None or atr14 <= 0:
        return _hold_signal("s2a_squeeze_long", symbol, candle_ts, "ATR 未就绪")

    init_sl = min(bar_low * 0.998, close - p.s2a_sl_atr_mult * atr14)
    sl_pct = (close - init_sl) / close
    min_sl = p.s2a_min_sl_pct / 100.0
    max_sl = p.s2a_max_sl_pct / 100.0
    if sl_pct < min_sl:
        init_sl = close * (1.0 - min_sl)
    elif sl_pct > max_sl:
        return _hold_signal(
            "s2a_squeeze_long",
            symbol,
            candle_ts,
            f"止损距离 {sl_pct*100:.2f}%>{p.s2a_max_sl_pct:g}%，放弃轧空做多",
            atr14,
        )

    return TradeSignal(
        strategy="s2a_squeeze_long",
        action="OPEN_LONG",
        symbol=symbol,
        entry_price=close,
        stop_loss=init_sl,
        atr=atr14,
        reason=(
            f"OI激增(15m+{oi_15m_chg*100:.1f}%/1h+{oi_1h_chg*100:.1f}%) "
            f"买卖比{ratio_avg:.2f} 突破{lookback}根新高"
        ),
        candle_ts=candle_ts,
        meta={
            "trailing_activation": close * (1.0 + p.s2a_trailing_act_pct / 100.0),
            "trailing_callback_pct": p.s2a_trailing_callback_pct,
            "peak_oi": latest_oi,
            "funding_rate": funding_rate,
        },
    )


def evaluate_s2b_entry(
    symbol: str,
    candles_15m: list[dict],
    oi_values: list[float],
    taker_ratios: list[float],
    funding_rate: float,
    change_24h_pct: float,
    quote_volume_24h: float,
    bar_idx: int = -2,
    atr_series: list[float | None] | None = None,
    min_quote_volume: float | None = None,
    oi_timestamps: list[int] | None = None,
    ratio_timestamps: list[int] | None = None,
    params: S2Params | None = None,
    bar_step_ms: int = 900_000,
) -> TradeSignal:
    """策略二 2B：暴涨山寨币主力撤退确认做空（多周期可调，默认 15m）。"""
    p = params or S2Params()
    n = len(candles_15m)
    idx = _resolve_index(n, bar_idx)
    if idx < max(p.s2b_break_low_lookback, p.s2b_stall_bars, p.atr_period) or idx >= n:
        last_ts = int(candles_15m[-1]["ts"]) if candles_15m else 0
        return _hold_signal("s2b_exhaustion_short", symbol, last_ts, "K线数量不足")

    bar = candles_15m[idx]
    candle_ts = int(bar["ts"])
    close = float(bar["close"])
    if close <= 0:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "K线价格无效")

    eff_min_vol = float(min_quote_volume) if min_quote_volume is not None else float(p.min_quote_volume_24h)
    if change_24h_pct < p.s2b_change_24h_min_pct or quote_volume_24h < eff_min_vol:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "未达 24h 涨幅/成交额监控门槛")

    if len(oi_values) < 4:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "OI 历史数据不足")
    if len(taker_ratios) < 3:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "主动买卖比数据不足")
    step_ms = max(60_000, int(bar_step_ms))
    fresh_ok, fresh_msg = _check_derivatives_freshness(
        candle_ts + step_ms, oi_timestamps, ratio_timestamps
    )
    if not fresh_ok:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, fresh_msg)

    bars_24h = max(2, round(86_400_000 / step_ms))
    h_window = candles_15m[max(0, idx - (bars_24h - 1)) : idx + 1]
    h_max = max(float(c["high"]) for c in h_window)
    if h_max <= 0:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "最高价异常")

    stall_bars = max(1, p.s2b_stall_bars)
    if any(float(candles_15m[idx - k]["high"]) >= h_max for k in range(stall_bars)):
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, f"尚未形成连续 {stall_bars} 根滞涨")

    low_lookback = max(1, p.s2b_break_low_lookback)
    prev_low = min(float(c["low"]) for c in candles_15m[idx - low_lookback : idx])
    if close >= prev_low:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, f"未跌破前 {low_lookback} 根低点")

    drop_pct = (h_max - close) / h_max
    if drop_pct < p.s2b_drop_min_pct / 100.0 or drop_pct > p.s2b_drop_max_pct / 100.0:
        return _hold_signal(
            "s2b_exhaustion_short",
            symbol,
            candle_ts,
            f"较24h高点回落 {drop_pct*100:.2f}% 不在 {p.s2b_drop_min_pct:g}%~{p.s2b_drop_max_pct:g}% 区间",
        )

    oi_window = [float(x) for x in oi_values[-24:] if float(x) > 0]
    if not oi_window:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "OI 峰值数据无效")
    oi_peak = max(oi_window)
    latest_oi = float(oi_values[-1])
    oi_drop = (oi_peak - latest_oi) / oi_peak
    if oi_drop < p.s2b_oi_drop_min_pct / 100.0:
        return _hold_signal(
            "s2b_exhaustion_short",
            symbol,
            candle_ts,
            f"OI 回落 {oi_drop*100:.2f}%<{p.s2b_oi_drop_min_pct:g}%",
        )

    ratio_avg = sum(float(x) for x in taker_ratios[-3:]) / 3.0
    if ratio_avg >= p.s2b_taker_ratio_max:
        return _hold_signal(
            "s2b_exhaustion_short",
            symbol,
            candle_ts,
            f"主动买卖比均值 {ratio_avg:.2f}>={p.s2b_taker_ratio_max:.2f}",
        )

    if funding_rate <= p.s2b_funding_min_pct / 100.0:
        return _hold_signal(
            "s2b_exhaustion_short",
            symbol,
            candle_ts,
            f"资金费率 {funding_rate*100:.4f}%<={p.s2b_funding_min_pct:g}%，防抽血拦截",
        )

    eff_atr = (
        atr_series
        if atr_series is not None and len(atr_series) == n
        else calc_atr(candles_15m, p.atr_period)
    )
    atr14 = eff_atr[idx]
    if atr14 is None or atr14 <= 0:
        return _hold_signal("s2b_exhaustion_short", symbol, candle_ts, "ATR 未就绪")

    init_sl = min(h_max * 1.005, close + p.s2b_sl_atr_mult * atr14)
    sl_pct = (init_sl - close) / close
    if sl_pct <= 0 or sl_pct > p.s2b_max_sl_pct / 100.0:
        return _hold_signal(
            "s2b_exhaustion_short",
            symbol,
            candle_ts,
            f"止损距离 {sl_pct*100:.2f}%>{p.s2b_max_sl_pct:g}%，放弃做空",
            atr14,
        )

    return TradeSignal(
        strategy="s2b_exhaustion_short",
        action="OPEN_SHORT",
        symbol=symbol,
        entry_price=close,
        stop_loss=init_sl,
        atr=atr14,
        reason=f"滞涨破位(回落{drop_pct*100:.1f}%) OI降{oi_drop*100:.1f}% 买卖比{ratio_avg:.2f}",
        candle_ts=candle_ts,
        meta={
            "trailing_activation": close * (1.0 - p.s2b_trailing_act_pct / 100.0),
            "trailing_callback_pct": p.s2b_trailing_callback_pct,
            "h_max": h_max,
            "funding_rate": funding_rate,
        },
    )


def evaluate_position_exit(
    position: dict,
    current_price: float,
    now_ms: int,
    current_oi: float | None = None,
    bar_high: float | None = None,
    bar_low: float | None = None,
    s2_params: S2Params | None = None,
) -> PositionExitDecision:
    """统一评估持仓硬止损、2B 分批止盈、追踪止盈、OI 撤退与时间止损。"""
    p = s2_params or S2Params()
    side = str(position.get("side") or "LONG").upper()
    strategy = str(position.get("strategy") or "")
    entry = float(position.get("entry_price") or 0.0)
    sl = float(position.get("stop_loss") or 0.0)
    init_sl = float(position.get("init_stop_loss") or sl)
    opened_ms = int(position.get("opened_at_ms") or now_ms)
    if entry <= 0 or current_price <= 0:
        return PositionExitDecision(action="NONE", reason="")

    low_check = float(bar_low) if bar_low is not None else current_price
    high_check = float(bar_high) if bar_high is not None else current_price

    # 1. 硬止损（优先触发）
    if sl > 0:
        if side == "LONG" and low_check <= sl:
            pnl_pct = (sl - entry) / entry * 100.0
            is_loss = sl < entry
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=f"触发{'止损' if is_loss else '保本/移动止盈'} ({pnl_pct:+.2f}%)",
                is_stop_loss=is_loss,
            )
        if side == "SHORT" and high_check >= sl:
            pnl_pct = (entry - sl) / entry * 100.0
            is_loss = sl > entry
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=f"触发{'止损' if is_loss else '保本/移动止盈'} ({pnl_pct:+.2f}%)",
                is_stop_loss=is_loss,
            )

    # 1.5 固定止盈价（takeProfit）触发检查
    tp = float(position.get("take_profit") or 0.0)
    if tp > 0:
        if side == "LONG" and high_check >= tp:
            pnl_pct = (tp - entry) / entry * 100.0
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=f"触发固定止盈 ({pnl_pct:+.2f}%)",
            )
        if side == "SHORT" and low_check <= tp:
            pnl_pct = (entry - tp) / entry * 100.0
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=f"触发固定止盈 ({pnl_pct:+.2f}%)",
            )

    init_r = abs(entry - init_sl)
    pnl_pct = ((current_price - entry) / entry * 100.0) if side == "LONG" else ((entry - current_price) / entry * 100.0)
    hold_ms = max(0, now_ms - opened_ms)

    # 2. 策略二 2B 分批止盈 + 追踪止盈 + 时间止损
    if strategy == "s2b_exhaustion_short" and side == "SHORT":
        partial_closed = bool(position.get("partial_closed"))
        if not partial_closed and init_r > 0 and (entry - low_check) >= p.s2b_partial_r * init_r:
            be_sl = entry * 0.9985
            close_ratio = max(0.1, min(0.9, p.s2b_partial_ratio_pct / 100.0))
            return PositionExitDecision(
                action="PARTIAL_CLOSE_50",
                reason=(
                    f"2B 浮盈达 {p.s2b_partial_r:g}R，"
                    f"分批止盈 {p.s2b_partial_ratio_pct:g}% 并移保本"
                ),
                new_sl=min(sl, be_sl) if sl > 0 else be_sl,
                close_ratio=close_ratio,
            )

        # 仅在分批止盈后，才对剩余仓位启用追踪止盈
        if partial_closed:
            activation = float(position.get("trailing_activation") or 0.0)
            callback_pct = float(position.get("trailing_callback_pct") or p.s2b_trailing_callback_pct)
            prev_trough = float(position.get("trough_price") or entry)
            prev_activated = bool(position.get("trailing_activated"))
            if prev_activated:
                if callback_pct > 0 and high_check >= prev_trough * (1.0 + callback_pct / 100.0):
                    return PositionExitDecision(
                        action="CLOSE_ALL",
                        reason=f"2B 触发追踪止盈 (回撤 {callback_pct:.1f}%)",
                    )
            else:
                trough = min(prev_trough, low_check)
                if (
                    activation > 0
                    and trough <= activation
                    and callback_pct > 0
                    and current_price >= trough * (1.0 + callback_pct / 100.0)
                ):
                    return PositionExitDecision(
                        action="CLOSE_ALL",
                        reason=f"2B 触发追踪止盈 (回撤 {callback_pct:.1f}%)",
                    )

        max_hold_ms = round(max(0.0, p.s2b_max_hold_hours) * 3_600_000)
        if max_hold_ms > 0 and hold_ms >= max_hold_ms and pnl_pct < p.s2b_time_stop_min_profit_pct:
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=(
                    f"2B 持仓满 {p.s2b_max_hold_hours:g}h "
                    f"浮盈 {pnl_pct:+.2f}%<{p.s2b_time_stop_min_profit_pct:g}%，时间止损"
                ),
            )

    # 3. 策略二 2A 追踪止盈 + OI 撤退 + 时间止损
    elif strategy == "s2a_squeeze_long" and side == "LONG":
        activation = float(position.get("trailing_activation") or 0.0)
        callback_pct = float(position.get("trailing_callback_pct") or p.s2a_trailing_callback_pct)
        prev_peak = float(position.get("peak_price") or entry)
        prev_activated = bool(position.get("trailing_activated"))
        if prev_activated:
            if callback_pct > 0 and low_check <= prev_peak * (1.0 - callback_pct / 100.0):
                return PositionExitDecision(
                    action="CLOSE_ALL",
                    reason=f"2A 触发追踪止盈 (回撤 {callback_pct:.1f}%)",
                )
        else:
            # 同根 K 线内刚触发激活时仅用收盘价判定回撤，避免前视偏差
            peak = max(prev_peak, high_check)
            if (
                activation > 0
                and peak >= activation
                and callback_pct > 0
                and current_price <= peak * (1.0 - callback_pct / 100.0)
            ):
                return PositionExitDecision(
                    action="CLOSE_ALL",
                    reason=f"2A 触发追踪止盈 (回撤 {callback_pct:.1f}%)",
                )

        peak_oi = float(position.get("peak_oi") or 0.0)
        if (
            current_oi is not None
            and peak_oi > 0
            and p.s2a_oi_exit_drop_pct > 0
            and pnl_pct >= p.s2a_oi_exit_min_profit_pct
        ):
            oi_drop = (peak_oi - float(current_oi)) / peak_oi
            if oi_drop >= p.s2a_oi_exit_drop_pct / 100.0:
                return PositionExitDecision(
                    action="CLOSE_ALL",
                    reason=f"2A 盈利 {pnl_pct:+.2f}% 且 OI 回落 {oi_drop*100:.1f}%，主动止盈",
                )

        max_hold_ms = round(max(0.0, p.s2a_max_hold_hours) * 3_600_000)
        if max_hold_ms > 0 and hold_ms >= max_hold_ms and pnl_pct < p.s2a_time_stop_min_profit_pct:
            return PositionExitDecision(
                action="CLOSE_ALL",
                reason=(
                    f"2A 持仓满 {p.s2a_max_hold_hours:g}h "
                    f"浮盈 {pnl_pct:+.2f}%<{p.s2a_time_stop_min_profit_pct:g}%，时间止损"
                ),
            )

    return PositionExitDecision(action="NONE", reason="")
