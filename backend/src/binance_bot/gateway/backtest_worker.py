"""基于 ProcessPoolExecutor 的独立进程回测工作池（零网关阻塞 + 协作取消 + 全窗口 K 线对齐）。"""

from __future__ import annotations

import asyncio
import json
import math
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import redis as sync_redis
from redis.exceptions import RedisError

from binance_bot.bus.base import PUB_BACKTEST, BusAdapter
from binance_bot.config.settings import BotConfig, normalize_market, normalize_symbol, to_binance_symbol
from binance_bot.core.backtest import simulate_s1_backtest, simulate_s2_backtest
from binance_bot.core.strategy import S1Params, S2Params
from binance_bot.data.market_store import TIMEFRAME_MS, MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.logging_setup import get_logger


class _BacktestCanceledError(Exception):
    """子进程协作取消信号。"""


S2_ALLOWED_TIMEFRAMES = ("5m", "15m", "1h", "4h")


def _to_s1_params(raw: dict[str, Any] | None) -> S1Params:
    if not raw:
        return S1Params()
    d = S1Params()
    return S1Params(
        ema_period=int(raw.get("emaPeriod", d.ema_period)),
        dc_entry_period=int(raw.get("dcEntryPeriod", d.dc_entry_period)),
        dc_exit_period=int(raw.get("dcExitPeriod", d.dc_exit_period)),
        atr_period=int(raw.get("atrPeriod", d.atr_period)),
        adx_period=int(raw.get("adxPeriod", d.adx_period)),
        adx_threshold=float(raw.get("adxThreshold", d.adx_threshold)),
        vol_ma_period=int(raw.get("volMaPeriod", d.vol_ma_period)),
        vol_multiplier=float(raw.get("volMultiplier", d.vol_multiplier)),
        max_stretch_atr=float(raw.get("maxStretchAtr", d.max_stretch_atr)),
        init_sl_atr_mult=float(raw.get("initSlAtrMult", d.init_sl_atr_mult)),
        min_sl_pct=float(raw.get("minSlPct", d.min_sl_pct)),
        max_sl_pct=float(raw.get("maxSlPct", d.max_sl_pct)),
        breakeven_r=float(raw.get("breakevenR", d.breakeven_r)),
        trailing_atr_mult=float(raw.get("trailingAtrMult", d.trailing_atr_mult)),
        cooldown_hours=float(raw.get("cooldownHours", d.cooldown_hours)),
    )


def _s1_params_to_camel(p: S1Params) -> dict[str, Any]:
    return {
        "emaPeriod": p.ema_period,
        "dcEntryPeriod": p.dc_entry_period,
        "dcExitPeriod": p.dc_exit_period,
        "atrPeriod": p.atr_period,
        "adxPeriod": p.adx_period,
        "adxThreshold": p.adx_threshold,
        "volMaPeriod": p.vol_ma_period,
        "volMultiplier": p.vol_multiplier,
        "maxStretchAtr": p.max_stretch_atr,
        "initSlAtrMult": p.init_sl_atr_mult,
        "minSlPct": p.min_sl_pct,
        "maxSlPct": p.max_sl_pct,
        "breakevenR": p.breakeven_r,
        "trailingAtrMult": p.trailing_atr_mult,
        "cooldownHours": p.cooldown_hours,
    }


def _to_s2_params(raw: dict[str, Any] | None, fallback_min_vol: float) -> S2Params:
    d = S2Params(min_quote_volume_24h=float(fallback_min_vol))
    if not raw:
        return d
    return S2Params(
        atr_period=int(raw.get("atrPeriod", d.atr_period)),
        min_quote_volume_24h=float(raw.get("minQuoteVolume24h", d.min_quote_volume_24h)),
        s2a_oi_15m_min_pct=float(raw.get("s2aOi15mMinPct", d.s2a_oi_15m_min_pct)),
        s2a_oi_1h_min_pct=float(raw.get("s2aOi1hMinPct", d.s2a_oi_1h_min_pct)),
        s2a_gain_min_pct=float(raw.get("s2aGainMinPct", d.s2a_gain_min_pct)),
        s2a_gain_max_pct=float(raw.get("s2aGainMaxPct", d.s2a_gain_max_pct)),
        s2a_breakout_lookback=int(raw.get("s2aBreakoutLookback", d.s2a_breakout_lookback)),
        s2a_taker_ratio_min=float(raw.get("s2aTakerRatioMin", d.s2a_taker_ratio_min)),
        s2a_funding_max_pct=float(raw.get("s2aFundingMaxPct", d.s2a_funding_max_pct)),
        s2a_sl_atr_mult=float(raw.get("s2aSlAtrMult", d.s2a_sl_atr_mult)),
        s2a_min_sl_pct=float(raw.get("s2aMinSlPct", d.s2a_min_sl_pct)),
        s2a_max_sl_pct=float(raw.get("s2aMaxSlPct", d.s2a_max_sl_pct)),
        s2a_trailing_act_pct=float(raw.get("s2aTrailingActPct", d.s2a_trailing_act_pct)),
        s2a_trailing_callback_pct=float(raw.get("s2aTrailingCallbackPct", d.s2a_trailing_callback_pct)),
        s2a_oi_exit_drop_pct=float(raw.get("s2aOiExitDropPct", d.s2a_oi_exit_drop_pct)),
        s2a_oi_exit_min_profit_pct=float(raw.get("s2aOiExitMinProfitPct", d.s2a_oi_exit_min_profit_pct)),
        s2a_max_hold_hours=float(raw.get("s2aMaxHoldHours", d.s2a_max_hold_hours)),
        s2a_time_stop_min_profit_pct=float(raw.get("s2aTimeStopMinProfitPct", d.s2a_time_stop_min_profit_pct)),
        s2b_change_24h_min_pct=float(raw.get("s2bChange24hMinPct", d.s2b_change_24h_min_pct)),
        s2b_stall_bars=int(raw.get("s2bStallBars", d.s2b_stall_bars)),
        s2b_break_low_lookback=int(raw.get("s2bBreakLowLookback", d.s2b_break_low_lookback)),
        s2b_drop_min_pct=float(raw.get("s2bDropMinPct", d.s2b_drop_min_pct)),
        s2b_drop_max_pct=float(raw.get("s2bDropMaxPct", d.s2b_drop_max_pct)),
        s2b_oi_drop_min_pct=float(raw.get("s2bOiDropMinPct", d.s2b_oi_drop_min_pct)),
        s2b_taker_ratio_max=float(raw.get("s2bTakerRatioMax", d.s2b_taker_ratio_max)),
        s2b_funding_min_pct=float(raw.get("s2bFundingMinPct", d.s2b_funding_min_pct)),
        s2b_sl_atr_mult=float(raw.get("s2bSlAtrMult", d.s2b_sl_atr_mult)),
        s2b_max_sl_pct=float(raw.get("s2bMaxSlPct", d.s2b_max_sl_pct)),
        s2b_partial_r=float(raw.get("s2bPartialR", d.s2b_partial_r)),
        s2b_partial_ratio_pct=float(raw.get("s2bPartialRatioPct", d.s2b_partial_ratio_pct)),
        s2b_trailing_act_pct=float(raw.get("s2bTrailingActPct", d.s2b_trailing_act_pct)),
        s2b_trailing_callback_pct=float(raw.get("s2bTrailingCallbackPct", d.s2b_trailing_callback_pct)),
        s2b_max_hold_hours=float(raw.get("s2bMaxHoldHours", d.s2b_max_hold_hours)),
        s2b_time_stop_min_profit_pct=float(raw.get("s2bTimeStopMinProfitPct", d.s2b_time_stop_min_profit_pct)),
        s2b_cooldown_hours=float(raw.get("s2bCooldownHours", d.s2b_cooldown_hours)),
    )


def _s2_params_to_camel(p: S2Params) -> dict[str, Any]:
    return {
        "atrPeriod": p.atr_period,
        "minQuoteVolume24h": p.min_quote_volume_24h,
        "s2aOi15mMinPct": p.s2a_oi_15m_min_pct,
        "s2aOi1hMinPct": p.s2a_oi_1h_min_pct,
        "s2aGainMinPct": p.s2a_gain_min_pct,
        "s2aGainMaxPct": p.s2a_gain_max_pct,
        "s2aBreakoutLookback": p.s2a_breakout_lookback,
        "s2aTakerRatioMin": p.s2a_taker_ratio_min,
        "s2aFundingMaxPct": p.s2a_funding_max_pct,
        "s2aSlAtrMult": p.s2a_sl_atr_mult,
        "s2aMinSlPct": p.s2a_min_sl_pct,
        "s2aMaxSlPct": p.s2a_max_sl_pct,
        "s2aTrailingActPct": p.s2a_trailing_act_pct,
        "s2aTrailingCallbackPct": p.s2a_trailing_callback_pct,
        "s2aOiExitDropPct": p.s2a_oi_exit_drop_pct,
        "s2aOiExitMinProfitPct": p.s2a_oi_exit_min_profit_pct,
        "s2aMaxHoldHours": p.s2a_max_hold_hours,
        "s2aTimeStopMinProfitPct": p.s2a_time_stop_min_profit_pct,
        "s2bChange24hMinPct": p.s2b_change_24h_min_pct,
        "s2bStallBars": p.s2b_stall_bars,
        "s2bBreakLowLookback": p.s2b_break_low_lookback,
        "s2bDropMinPct": p.s2b_drop_min_pct,
        "s2bDropMaxPct": p.s2b_drop_max_pct,
        "s2bOiDropMinPct": p.s2b_oi_drop_min_pct,
        "s2bTakerRatioMax": p.s2b_taker_ratio_max,
        "s2bFundingMinPct": p.s2b_funding_min_pct,
        "s2bSlAtrMult": p.s2b_sl_atr_mult,
        "s2bMaxSlPct": p.s2b_max_sl_pct,
        "s2bPartialR": p.s2b_partial_r,
        "s2bPartialRatioPct": p.s2b_partial_ratio_pct,
        "s2bTrailingActPct": p.s2b_trailing_act_pct,
        "s2bTrailingCallbackPct": p.s2b_trailing_callback_pct,
        "s2bMaxHoldHours": p.s2b_max_hold_hours,
        "s2bTimeStopMinProfitPct": p.s2b_time_stop_min_profit_pct,
        "s2bCooldownHours": p.s2b_cooldown_hours,
    }


def _compute_advanced_stats(
    equity_curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    candles: list[dict[str, Any]],
    initial_usdt: float,
    timeframe: str,
) -> dict[str, Any]:
    """补充年化收益、夏普、索提诺、水下回撤序列、月度收益热力图与盈亏分布。"""
    step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
    periods_per_year = max(1.0, (365.0 * 86_400_000.0) / float(step_ms))

    drawdown_curve: list[dict[str, Any]] = []
    returns: list[float] = []
    peak = initial_usdt
    candle_close_map = {int(c["ts"]): float(c["close"]) for c in candles}
    # 以净值曲线首点对应的评估起始价作为买入持有基准，保证首点 benchmark == initial_usdt
    first_ts = int(equity_curve[0].get("ts") or 0) if equity_curve else 0
    base_close = candle_close_map.get(first_ts) or (float(candles[0]["close"]) if candles else 0.0)

    eq_out: list[dict[str, Any]] = []
    for idx, pt in enumerate(equity_curve):
        eq = float(pt["equity"])
        ts = int(pt.get("ts") or 0)
        peak = max(peak, eq)
        dd_pct = max(0.0, (peak - eq) / peak * 100.0) if peak > 0 else 0.0
        drawdown_curve.append({"ts": ts, "time": pt["time"], "drawdownPct": round(-dd_pct, 4)})
        if idx > 0:
            prev_eq = float(equity_curve[idx - 1]["equity"])
            if prev_eq > 0:
                returns.append((eq - prev_eq) / prev_eq)
        bm = None
        if base_close > 0 and ts in candle_close_map:
            bm = round(initial_usdt * (candle_close_map[ts] / base_close), 4)
        eq_out.append({"ts": ts, "time": pt["time"], "equity": round(eq, 4), "benchmark": bm})

    final_eq = float(equity_curve[-1]["equity"]) if equity_curve else initial_usdt
    bars = len(equity_curve)
    years = max(1.0 / 365.0, (bars * step_ms) / (365.0 * 86_400_000.0))
    if initial_usdt > 0 and final_eq > 0:
        ann_ret = ((final_eq / initial_usdt) ** (1.0 / years) - 1.0) * 100.0
        ann_ret = max(-99.99, min(9999.0, ann_ret))
    else:
        ann_ret = -100.0

    sharpe = 0.0
    sortino = 0.0
    if len(returns) >= 2:
        mean_r = sum(returns) / len(returns)
        var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        std_r = math.sqrt(var_r)
        if std_r > 0:
            sharpe = (mean_r / std_r) * math.sqrt(periods_per_year)
        downside = [min(0.0, r) for r in returns]
        down_var = sum(d * d for d in downside) / len(downside)
        down_std = math.sqrt(down_var)
        if down_std > 0:
            sortino = (mean_r / down_std) * math.sqrt(periods_per_year)

    month_bounds: dict[str, list[float]] = defaultdict(list)
    for pt in eq_out:
        ts = int(pt["ts"])
        if ts <= 0:
            continue
        dt = datetime.fromtimestamp(ts / 1000.0, tz=UTC)
        mk = f"{dt.year:04d}-{dt.month:02d}"
        month_bounds[mk].append(float(pt["equity"]))
    monthly_returns = []
    for mk in sorted(month_bounds):
        vals = month_bounds[mk]
        if vals and vals[0] > 0:
            ret_pct = (vals[-1] - vals[0]) / vals[0] * 100.0
            monthly_returns.append({"month": mk, "returnPct": round(ret_pct, 2)})

    chrono_trades = list(reversed(trades))
    closed_pnls: list[float] = []
    holding_scatter: list[dict[str, Any]] = []
    open_ts_by_side: list[int] = []
    for t in chrono_trades:
        side = str(t.get("side") or "")
        if side.startswith("OPEN_"):
            open_ts_by_side.append(int(t.get("ts") or 0))
        elif t.get("pnl") is not None:
            pnl_val = float(t["pnl"])
            closed_pnls.append(pnl_val)
            close_ts = int(t.get("ts") or 0)
            open_ts = open_ts_by_side[0] if open_ts_by_side else close_ts
            if side.startswith("CLOSE_") and open_ts_by_side:
                open_ts_by_side.pop(0)
            hold_hours = max(0.0, (close_ts - open_ts) / 3_600_000.0)
            holding_scatter.append({"hours": round(hold_hours, 2), "pnl": round(pnl_val, 4), "side": side})

    pnl_dist: list[dict[str, Any]] = []
    if closed_pnls:
        min_p = min(closed_pnls)
        max_p = max(closed_pnls)
        buckets = 10
        span = max_p - min_p
        if span <= 0:
            pnl_dist.append({"range": f"{min_p:.1f}", "count": len(closed_pnls)})
        else:
            step = span / buckets
            counts = [0] * buckets
            for p in closed_pnls:
                idx = min(buckets - 1, int((p - min_p) / step))
                counts[idx] += 1
            for i, c in enumerate(counts):
                lo = min_p + i * step
                hi = lo + step
                pnl_dist.append({"range": f"{lo:.1f}~{hi:.1f}", "count": c})

    return {
        "annualizedReturnPct": round(ann_ret, 2),
        "sharpeRatio": round(sharpe, 2),
        "sortinoRatio": round(sortino, 2),
        "equityCurve": eq_out,
        "drawdownCurve": drawdown_curve,
        "monthlyReturns": monthly_returns,
        "pnlDistribution": pnl_dist,
        "holdingScatter": holding_scatter,
    }


def _empty_metrics(initial_usdt: float) -> dict[str, Any]:
    return {
        "initialUsdt": initial_usdt,
        "finalEquity": initial_usdt,
        "totalReturnPct": 0.0,
        "annualizedReturnPct": 0.0,
        "buyAndHoldPct": 0.0,
        "maxDrawdownPct": 0.0,
        "sharpeRatio": 0.0,
        "sortinoRatio": 0.0,
        "winRatePct": 0.0,
        "profitFactor": 0.0,
        "maxConsecutiveLosses": 0,
        "tradeCount": 0,
        "closedTrades": 0,
        "winTrades": 0,
        "lossTrades": 0,
        "totalFees": 0.0,
        "slippageLoss": 0.0,
        "fundingPnl": 0.0,
        "barCount": 0,
        "startTime": "",
        "endTime": "",
    }


def _execute_backtest_core(
    payload: dict[str, Any],
    emit_progress: Callable[[int, str, str], None],
    is_canceled: Callable[[], bool],
) -> dict[str, Any]:
    job_id = str(payload["job_id"])
    run_id = str(payload["run_id"])
    market_dir = Path(str(payload["market_dir"]))
    cfg = BotConfig.model_validate(payload["config"])

    strategy = str(payload["strategy"])
    symbol = str(payload["symbol"])
    market = str(payload["market"])
    timeframe = str(payload["timeframe"])
    start_ms = int(payload["start_ms"])
    end_ms = int(payload["end_ms"])
    initial_usdt = float(payload["initial_usdt"])
    enable_short = bool(payload.get("enable_short", True))
    enable_drawdown_guard = bool(payload.get("enable_drawdown_guard", True))
    short_funding_block_rate = float(payload.get("short_funding_block_rate", -0.002))
    raw_s1 = payload.get("s1_params")
    raw_s2 = payload.get("s2_params")
    s1_params = S1Params(**raw_s1) if isinstance(raw_s1, dict) else S1Params()
    s2_params = S2Params(**raw_s2) if isinstance(raw_s2, dict) else S2Params(
        min_quote_volume_24h=cfg.s2_min_quote_volume
    )

    try:
        store = MarketDataStore(market_dir=market_dir)
        candles = store.load_klines(symbol, timeframe, start_ms, end_ms, market=market)
        step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
        # 剔除尚未收盘的尾部 K 线，避免回测末尾引入未来数据或丢弃有效已收盘柱
        now_ms = int(time.time() * 1000)
        while candles and int(candles[-1]["ts"]) + step_ms > now_ms:
            candles.pop()
        if not candles:
            raise ValueError(f"本地数据湖未找到 {symbol} ({market}/{timeframe}) K线数据")

        def _on_progress(frac: float) -> None:
            if is_canceled():
                raise _BacktestCanceledError
            pct = 20 + int(max(0.0, min(1.0, frac)) * 70)
            emit_progress(pct, "事件驱动回放中", "RUNNING")

        if strategy == "s1_donchian":
            funding_hist: list[dict[str, Any]] = []
            if market == "futures":
                _, _, funding_hist = store.load_derivatives(symbol, start_ms, end_ms)
            raw_res = simulate_s1_backtest(
                candles=candles,
                symbol=symbol,
                timeframe=timeframe,
                initial_usdt=initial_usdt,
                cfg=cfg,
                enable_short=enable_short,
                progress_cb=_on_progress,
                funding_hist=funding_hist,
                cancel_check=is_canceled,
                market=market,
                enable_drawdown_guard=enable_drawdown_guard,
                short_funding_block_rate=short_funding_block_rate,
                s1_params=s1_params,
                eval_start_ts=payload.get("eval_start_ts"),
            )
        else:
            oi_hist, ratio_hist, fund_hist = store.load_derivatives(
                symbol, start_ms - 2 * 3600 * 1000, end_ms
            )
            raw_res = simulate_s2_backtest(
                candles_15m=candles,
                oi_hist=oi_hist,
                taker_ratio_hist=ratio_hist,
                funding_hist=fund_hist,
                symbol=symbol,
                sub_strategy=strategy,
                initial_usdt=initial_usdt,
                cfg=cfg,
                progress_cb=_on_progress,
                cancel_check=is_canceled,
                timeframe=timeframe,
                enable_drawdown_guard=enable_drawdown_guard,
                short_funding_block_rate=short_funding_block_rate,
                s2_params=s2_params,
            )

        emit_progress(92, "计算高级绩效指标", "RUNNING")
        summary = raw_res["summary"]
        trades = raw_res["trades"]
        adv = _compute_advanced_stats(raw_res["equity_curve"], trades, candles, initial_usdt, timeframe)
        slippage_loss = sum(float(t.get("cost") or 0.0) * float(cfg.slippage_rate) for t in trades)

        first_eq_ts = int(adv["equityCurve"][0]["ts"]) if adv["equityCurve"] else 0
        start_idx = 0
        if first_eq_ts > 0:
            for i, c in enumerate(candles):
                if int(c["ts"]) >= first_eq_ts:
                    start_idx = max(0, i - 20)
                    break
        aligned_klines = candles[start_idx:]

        markers = [
            {
                "ts": int(t.get("ts") or 0),
                "side": str(t.get("side") or ""),
                "price": float(t.get("price") or 0.0),
                "quantity": float(t.get("amount") or 0.0),
                "pnl": t.get("pnl"),
                "reason": str(t.get("reason") or ""),
            }
            for t in reversed(trades)
        ]

        result = {
            "runId": run_id,
            "jobId": job_id,
            "status": "DONE",
            "config": payload["request_meta"],
            "metrics": {
                "initialUsdt": float(summary["initial_usdt"]),
                "finalEquity": float(summary["final_equity"]),
                "totalReturnPct": float(summary["total_return_pct"]),
                "annualizedReturnPct": adv["annualizedReturnPct"],
                "buyAndHoldPct": float(summary["buy_and_hold_pct"]),
                "maxDrawdownPct": float(summary["max_drawdown_pct"]),
                "sharpeRatio": adv["sharpeRatio"],
                "sortinoRatio": adv["sortinoRatio"],
                "winRatePct": float(summary["win_rate_pct"]),
                "profitFactor": float(summary["profit_factor"]),
                "maxConsecutiveLosses": int(summary["max_consecutive_losses"]),
                "tradeCount": int(summary["trade_count"]),
                "closedTrades": int(summary["closed_trades"]),
                "winTrades": int(summary["win_trades"]),
                "lossTrades": int(summary["loss_trades"]),
                "totalFees": float(summary["total_fees"]),
                "slippageLoss": round(slippage_loss, 4),
                "fundingPnl": float(summary["funding_pnl"]),
                "barCount": int(summary["bar_count"]),
                "startTime": str(summary["start_time"]),
                "endTime": str(summary["end_time"]),
                "oiPoints": summary.get("oi_points"),
                "ratioPoints": summary.get("ratio_points"),
            },
            "klines": aligned_klines,
            "markers": markers,
            "equityCurve": adv["equityCurve"],
            "drawdownCurve": adv["drawdownCurve"],
            "monthlyReturns": adv["monthlyReturns"],
            "pnlDistribution": adv["pnlDistribution"],
            "holdingScatter": adv["holdingScatter"],
            "trades": trades,
            "note": str(summary.get("note") or ""),
            "createdAtTs": int(time.time() * 1000),
        }
        emit_progress(100, "回测完成", "DONE")
        return result
    except (_BacktestCanceledError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and str(exc) != "BACKTEST_CANCELED":
            raise
        emit_progress(0, "回测已取消", "CANCELED")
        return {
            "runId": run_id,
            "jobId": job_id,
            "status": "CANCELED",
            "config": payload["request_meta"],
            "metrics": _empty_metrics(initial_usdt),
            "klines": [],
            "markers": [],
            "equityCurve": [],
            "drawdownCurve": [],
            "monthlyReturns": [],
            "pnlDistribution": [],
            "holdingScatter": [],
            "trades": [],
            "note": "任务已取消",
            "createdAtTs": int(time.time() * 1000),
        }


def execute_backtest_job(payload: dict[str, Any]) -> dict[str, Any]:
    """模块顶层可序列化回测任务函数（Windows spawn 安全），在独立进程中执行。"""
    job_id = str(payload["job_id"])
    redis_url = str(payload.get("redis_url") or "")
    cancel_file = Path(str(payload["cancel_file"]))

    logger = get_logger("backtest.worker")
    redis_client: Any = None
    if redis_url:
        try:
            redis_client = sync_redis.from_url(redis_url, decode_responses=True, socket_timeout=1.5)
        except (RedisError, OSError) as exc:
            logger.debug("worker_redis_connect_skipped", error=str(exc))

    def _emit_progress(pct: int, stage: str, status: str) -> None:
        if redis_client is None:
            return
        try:
            redis_client.publish(
                PUB_BACKTEST,
                json.dumps({"jobId": job_id, "progress": pct, "stage": stage, "status": status}, ensure_ascii=False),
            )
        except (RedisError, OSError) as exc:
            logger.debug("worker_progress_publish_failed", error=str(exc))

    try:
        return _execute_backtest_core(payload, _emit_progress, cancel_file.exists)
    finally:
        if redis_client is not None:
            redis_client.close()


class BacktestManager:
    """网关侧托管的异步回测进程池管理器。"""

    def __init__(
        self,
        *,
        bus: BusAdapter,
        redis_url: str,
        rest: BinanceRestClient,
        store: MarketDataStore,
        repo: TradingRepository,
        max_workers: int = 2,
    ) -> None:
        self.bus = bus
        self.redis_url = redis_url
        self.rest = rest
        self.store = store
        self.repo = repo
        self._max_workers = max_workers
        self._executor: ProcessPoolExecutor | None = None
        self._jobs: dict[str, tuple[Future[dict[str, Any]] | None, Path, threading.Event]] = {}
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._logger = get_logger("gateway.backtest")

    async def _publish_progress(self, job_id: str, pct: int, stage: str, status: str = "RUNNING") -> None:
        try:
            await self.bus.publish(
                PUB_BACKTEST,
                {"jobId": job_id, "progress": pct, "stage": stage, "status": status},
            )
        except (OSError, RuntimeError, RedisError) as exc:
            self._logger.debug("publish_progress_failed", job_id=job_id, error=str(exc))

    async def shutdown(self) -> None:
        for task in list(self._active_tasks.values()):
            task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks.values(), return_exceptions=True)
            self._active_tasks.clear()
        for fut, marker, cancel_ev in list(self._jobs.values()):
            cancel_ev.set()
            try:
                marker.touch(exist_ok=True)
            except OSError:
                pass
            if fut is not None:
                fut.cancel()
        self._jobs.clear()
        if self._executor is not None:
            executor = self._executor
            self._executor = None
            await asyncio.to_thread(executor.shutdown, wait=True, cancel_futures=True)

    async def cancel(self, job_id: str) -> bool:
        entry = self._jobs.get(job_id)
        if entry is None:
            return False
        fut, marker, cancel_ev = entry
        cancel_ev.set()
        try:
            marker.touch(exist_ok=True)
        except OSError as exc:
            self._logger.warning("cancel_marker_touch_failed", job_id=job_id, error=str(exc))
        if fut is not None:
            fut.cancel()
        task = self._active_tasks.get(job_id)
        if task is not None:
            task.cancel()
        await self._publish_progress(job_id, 0, "回测已取消", status="CANCELED")
        return True

    async def _execute_and_persist(
        self,
        *,
        job_id: str,
        run_id: str,
        canonical_strategy: str,
        symbol: str,
        market: str,
        timeframe: str,
        req: dict[str, Any],
        payload: dict[str, Any],
        cancel_file: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        try:
            if self.redis_url:
                if self._executor is None:
                    self._executor = ProcessPoolExecutor(max_workers=self._max_workers)
                std_fut = self._executor.submit(execute_backtest_job, payload)
                self._jobs[job_id] = (std_fut, cancel_file, cancel_ev)
                result = await asyncio.wrap_future(std_fut, loop=loop)
            else:
                # 零 Redis 内存模式下使用线程回放并直接向 InMemoryBus 推送进度
                def _emit_mem(pct: int, stage: str, status: str) -> None:
                    asyncio.run_coroutine_threadsafe(
                        self._publish_progress(job_id, pct, stage, status), loop
                    )

                result = await asyncio.to_thread(
                    _execute_backtest_core, payload, _emit_mem, cancel_ev.is_set
                )
        finally:
            self._jobs.pop(job_id, None)
            self._active_tasks.pop(job_id, None)
            if cancel_file.exists():
                try:
                    cancel_file.unlink()
                except OSError:
                    pass

        if result.get("status") == "DONE":
            await self.repo.save_backtest_run(
                run_id=run_id,
                strategy=canonical_strategy,
                symbol=symbol,
                market=market,
                timeframe=timeframe,
                config=req,
                metrics=result["metrics"],
                result=result,
                created_at_ms=result["createdAtTs"],
            )
        return result

    async def run(self, req: dict[str, Any], base_cfg: BotConfig) -> dict[str, Any]:
        """先在协程中增量同步缺失行情数据，再提交进程池（或内存线程）执行回测。"""
        job_id = uuid.uuid4().hex[:16]
        run_id = f"bt_{int(time.time())}_{job_id[:6]}"
        cancel_file = Path(tempfile.gettempdir()) / f"bt_cancel_{job_id}.flag"
        cancel_ev = threading.Event()

        raw_strategy = str(req.get("strategy") or "s1_donchian").strip()
        canonical_strategy = raw_strategy
        exec_strategy = raw_strategy
        if raw_strategy == "s2_oi_funding":
            e2a = bool(req.get("enable2a", True))
            e2b = bool(req.get("enable2b", True))
            if e2a and e2b:
                exec_strategy = "s2_both"
            elif e2a:
                exec_strategy = "s2a_squeeze_long"
            elif e2b:
                exec_strategy = "s2b_exhaustion_short"
            else:
                raise ValueError("策略二至少需勾选 2A 或 2B 中的一个子策略")
        elif raw_strategy in ("s2_both", "s2a_squeeze_long", "s2b_exhaustion_short"):
            canonical_strategy = "s2_oi_funding"

        symbol = to_binance_symbol(normalize_symbol(str(req.get("symbol") or "ETHUSDT")))
        market = "futures" if exec_strategy != "s1_donchian" else normalize_market(str(req.get("market") or "futures"))
        if exec_strategy == "s1_donchian":
            timeframe = str(req.get("timeframe") or "1h")
        else:
            raw_tf = str(req.get("timeframe") or "15m")
            if raw_tf not in S2_ALLOWED_TIMEFRAMES:
                raise ValueError(
                    f"策略二不支持的周期: {raw_tf}，仅支持 {', '.join(S2_ALLOWED_TIMEFRAMES)}"
                )
            timeframe = raw_tf
        initial_usdt = float(req.get("initialUsdt") or base_cfg.paper_initial_usdt)
        is_spot = market == "spot"

        s1_params = _to_s1_params(req.get("s1Params") if isinstance(req.get("s1Params"), dict) else None)
        s2_params = _to_s2_params(
            req.get("s2Params") if isinstance(req.get("s2Params"), dict) else None,
            fallback_min_vol=base_cfg.s2_min_quote_volume,
        )

        eff_leverage = 1 if is_spot else int(req["leverage"]) if req.get("leverage") is not None else base_cfg.leverage
        eff_ratio = (
            float(req["maxNotionalEquityRatio"])
            if req.get("maxNotionalEquityRatio") is not None
            else base_cfg.max_notional_equity_ratio
        )
        if is_spot:
            eff_ratio = min(eff_ratio, 1.0)
        eff_enable_short = False if is_spot else bool(req.get("enableShort", base_cfg.s1_enable_short))
        enable_drawdown_guard = bool(req.get("enableDrawdownGuard", True))
        short_funding_block_pct = float(
            req["shortFundingBlockPct"] if req.get("shortFundingBlockPct") is not None else -0.20
        )

        cfg_updates: dict[str, Any] = {
            "fee_rate": float(req["feeRate"]) if req.get("feeRate") is not None else base_cfg.fee_rate,
            "slippage_rate": float(req["slippageRate"]) if req.get("slippageRate") is not None else base_cfg.slippage_rate,
            "leverage": eff_leverage,
            "risk_per_trade_pct": (
                float(req["riskPerTradePct"])
                if req.get("riskPerTradePct") is not None
                else base_cfg.risk_per_trade_pct
            ),
            "max_notional_equity_ratio": eff_ratio,
            "daily_max_loss_pct": (
                float(req["dailyMaxLossPct"])
                if req.get("dailyMaxLossPct") is not None
                else base_cfg.daily_max_loss_pct
            ),
            "max_drawdown_pct": (
                float(req["maxDrawdownPct"])
                if req.get("maxDrawdownPct") is not None
                else base_cfg.max_drawdown_pct
            ),
            "s2_min_quote_volume": s2_params.min_quote_volume_24h,
        }
        cfg = base_cfg.model_copy(update=cfg_updates)

        if (
            req.get("startTs") is not None
            and req.get("endTs") is not None
            and int(req["startTs"]) >= int(req["endTs"])
        ):
            raise ValueError("回测开始时间必须早于结束时间")

        end_ms = int(req.get("endTs") or int(time.time() * 1000))
        if exec_strategy == "s1_donchian":
            limit = max(220, min(int(req.get("limit") or 720), 5000))
            step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
            warmup_bars = s1_params.warmup_bars + 5
            # 指定 startTs 时按动态指标预热长度前置补拉 K 线，避免吞掉用户选择的起始区间
            if req.get("startTs"):
                start_ms = int(req["startTs"]) - warmup_bars * step_ms
            else:
                eff_limit = min(5000, max(limit, warmup_bars + 15))
                start_ms = end_ms - eff_limit * step_ms
            await self._publish_progress(job_id, 5, "增量同步历史 K 线")
            await self.store.sync_klines(self.rest, symbol, timeframe, start_ms, end_ms, market=market)
            if market == "futures":
                try:
                    await self.store.sync_derivatives(self.rest, symbol, start_ms, end_ms)
                except (aiohttp.ClientError, TimeoutError, RuntimeError, OSError) as exc:
                    self._logger.debug("s1_funding_sync_skipped", symbol=symbol, error=str(exc))
        else:
            days = max(2, min(int(req.get("days") or 7), 180))
            eval_start_ms = int(req["startTs"]) if req.get("startTs") else (end_ms - days * 86_400_000)
            step_ms = TIMEFRAME_MS.get(timeframe, 900_000)
            bars_24h = max(2, round(86_400_000 / step_ms))
            s2_warmup_bars = (
                max(
                    bars_24h,
                    s2_params.atr_period + 2,
                    s2_params.s2a_breakout_lookback + 2,
                    s2_params.s2b_break_low_lookback + 2,
                    s2_params.s2b_stall_bars + 2,
                )
                + 4
            )
            start_ms = eval_start_ms - s2_warmup_bars * step_ms
            deriv_start = eval_start_ms - max(2 * 3_600_000, step_ms * 2)
            await self._publish_progress(job_id, 5, f"增量同步 {timeframe} K 线与衍生品数据")
            await self.store.sync_klines(self.rest, symbol, timeframe, start_ms, end_ms, market="futures")
            await self.store.sync_derivatives(self.rest, symbol, deriv_start, end_ms)

        req_meta: dict[str, Any] = {
            **req,
            "market": market,
            "timeframe": timeframe,
            "initialUsdt": initial_usdt,
            "feeRate": cfg.fee_rate,
            "slippageRate": cfg.slippage_rate,
            "leverage": cfg.leverage,
            "riskPerTradePct": cfg.risk_per_trade_pct,
            "maxNotionalEquityRatio": cfg.max_notional_equity_ratio,
            "enableDrawdownGuard": enable_drawdown_guard,
            "dailyMaxLossPct": cfg.daily_max_loss_pct,
            "maxDrawdownPct": cfg.max_drawdown_pct,
            "shortFundingBlockPct": short_funding_block_pct,
            "enableShort": eff_enable_short,
        }
        if canonical_strategy == "s2_oi_funding":
            req_meta["subStrategy"] = exec_strategy
            req_meta["s2Params"] = _s2_params_to_camel(s2_params)
        else:
            req_meta["s1Params"] = _s1_params_to_camel(s1_params)

        payload = {
            "job_id": job_id,
            "run_id": run_id,
            "redis_url": self.redis_url,
            "market_dir": str(self.store.market_dir),
            "cancel_file": str(cancel_file),
            "config": cfg.model_dump(mode="json"),
            "strategy": exec_strategy,
            "symbol": symbol,
            "market": market,
            "timeframe": timeframe,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "eval_start_ts": int(req["startTs"]) if req.get("startTs") is not None else None,
            "initial_usdt": initial_usdt,
            "enable_short": eff_enable_short,
            "enable_drawdown_guard": enable_drawdown_guard,
            "short_funding_block_rate": short_funding_block_pct / 100.0,
            "s1_params": asdict(s1_params),
            "s2_params": asdict(s2_params),
            "request_meta": req_meta,
        }
        self._jobs[job_id] = (None, cancel_file, cancel_ev)

        if req.get("asyncMode"):
            async def _run_async_job() -> None:
                try:
                    await self._execute_and_persist(
                        job_id=job_id,
                        run_id=run_id,
                        canonical_strategy=canonical_strategy,
                        symbol=symbol,
                        market=market,
                        timeframe=timeframe,
                        req=req_meta,
                        payload=payload,
                        cancel_file=cancel_file,
                        cancel_ev=cancel_ev,
                    )
                except asyncio.CancelledError:
                    await self._publish_progress(job_id, 0, "回测已取消", status="CANCELED")
                    raise
                except Exception as exc:
                    self._logger.exception("async_backtest_failed", job_id=job_id, error=str(exc))
                    await self._publish_progress(job_id, 0, f"回测失败: {exc}", status="FAILED")

            task = asyncio.create_task(_run_async_job(), name=f"bt-{job_id}")
            self._active_tasks[job_id] = task
            return {
                "runId": run_id,
                "jobId": job_id,
                "status": "RUNNING",
                "config": req_meta,
                "metrics": _empty_metrics(initial_usdt),
                "klines": [],
                "markers": [],
                "equityCurve": [],
                "drawdownCurve": [],
                "monthlyReturns": [],
                "pnlDistribution": [],
                "holdingScatter": [],
                "trades": [],
                "note": "回测任务已提交后台执行",
                "createdAtTs": int(time.time() * 1000),
            }

        return await self._execute_and_persist(
            job_id=job_id,
            run_id=run_id,
            canonical_strategy=canonical_strategy,
            symbol=symbol,
            market=market,
            timeframe=timeframe,
            req=req_meta,
            payload=payload,
            cancel_file=cancel_file,
            cancel_ev=cancel_ev,
        )
