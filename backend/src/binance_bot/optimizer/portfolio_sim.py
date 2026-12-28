"""多币种组合 Walk-Forward 滚动回测与压力测试引擎（严格复用 core.strategy 与 core.risk）。"""

from __future__ import annotations

import bisect
import math
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from binance_bot.config.settings import BotConfig
from binance_bot.core.risk import (
    calc_position_sizing,
    check_funding_rate_filter,
    evaluate_drawdown_guards,
)
from binance_bot.core.strategy import (
    S1Params,
    compute_chart_indicators,
    evaluate_s1_entry,
    evaluate_s1_trailing_sl,
)
from binance_bot.data.market_store import TIMEFRAME_MS
from binance_bot.optimizer.regime import ALL_REGIMES, REGIME_SIDEWAYS, label_bar_regimes
from binance_bot.optimizer.vault import RiskInvariantGuard

_DAY_MS = 86_400_000


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d %H:%M")


def _utc_date(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d")


def _apply_slippage(price: float, side: str, is_open: bool, slippage_rate: float) -> float:
    if is_open:
        return price * (1.0 + slippage_rate) if side == "LONG" else price * (1.0 - slippage_rate)
    return price * (1.0 - slippage_rate) if side == "LONG" else price * (1.0 + slippage_rate)


def _isolated_liq_price(entry: float, side: str, leverage: int) -> float:
    lev = max(1, int(leverage))
    mmr = 0.005
    if side == "LONG":
        return max(0.0, entry * (1.0 - (1.0 / lev) + mmr))
    return entry * (1.0 + (1.0 / lev) - mmr)


def _downsample_curve(curve: list[dict[str, Any]], max_points: int = 360) -> list[dict[str, Any]]:
    if len(curve) <= max_points:
        return curve
    step = (len(curve) - 1) / float(max_points - 1)
    sampled = [curve[round(i * step)] for i in range(max_points)]
    sampled[-1] = curve[-1]
    return sampled


def _compute_metrics(
    *,
    initial_usdt: float,
    final_equity: float,
    max_drawdown_pct: float,
    equity_curve: list[dict[str, Any]],
    closed_trades: list[dict[str, Any]],
    step_ms: int,
    eval_start_ms: int,
    eval_end_ms: int,
) -> dict[str, Any]:
    total_return_pct = ((final_equity - initial_usdt) / initial_usdt * 100.0) if initial_usdt > 0 else 0.0
    years = max(7.0 / 365.0, max(step_ms, eval_end_ms - eval_start_ms) / (365.0 * _DAY_MS))
    if initial_usdt > 0 and final_equity > 0:
        ann_ret = ((final_equity / initial_usdt) ** (1.0 / years) - 1.0) * 100.0
        ann_ret = max(-99.99, min(999.0, ann_ret))
    else:
        ann_ret = -100.0

    returns: list[float] = []
    for idx in range(1, len(equity_curve)):
        prev_eq = float(equity_curve[idx - 1]["equity"])
        cur_eq = float(equity_curve[idx]["equity"])
        if prev_eq > 0:
            returns.append((cur_eq - prev_eq) / prev_eq)

    periods_per_year = max(1.0, (365.0 * _DAY_MS) / float(max(60_000, step_ms)))
    sharpe = 0.0
    sortino = 0.0
    if len(returns) >= 2:
        mean_r = sum(returns) / len(returns)
        var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        std_r = math.sqrt(var_r)
        if std_r > 0:
            sharpe = (mean_r / std_r) * math.sqrt(periods_per_year)
        down_var = sum(min(0.0, r) ** 2 for r in returns) / len(returns)
        down_std = math.sqrt(down_var)
        if down_std > 0:
            sortino = (mean_r / down_std) * math.sqrt(periods_per_year)

    pnls = [float(t["net_pnl"]) for t in closed_trades]
    r_mults = [float(t["r_multiple"]) for t in closed_trades]
    win_pnls = [p for p in pnls if p > 0]
    loss_pnls = [p for p in pnls if p < 0]
    n_closed = len(pnls)
    win_rate = (len(win_pnls) / n_closed * 100.0) if n_closed > 0 else 0.0
    gross_win = sum(win_pnls)
    gross_loss = abs(sum(loss_pnls))
    if gross_loss > 0:
        pf = gross_win / gross_loss
    else:
        pf = 9.99 if gross_win > 0 else 0.0
    avg_win = (gross_win / len(win_pnls)) if win_pnls else 0.0
    avg_loss = (gross_loss / len(loss_pnls)) if loss_pnls else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 0 else (9.99 if avg_win > 0 else 0.0)
    expectancy_r = (sum(r_mults) / len(r_mults)) if r_mults else 0.0
    if len(r_mults) >= 2:
        var_r_m = sum((x - expectancy_r) ** 2 for x in r_mults) / len(r_mults)
        std_r_m = math.sqrt(var_r_m)
    else:
        std_r_m = 1.0

    max_consec_losses = 0
    cur_losses = 0
    for p in pnls:
        if p < 0:
            cur_losses += 1
            max_consec_losses = max(max_consec_losses, cur_losses)
        else:
            cur_losses = 0

    calmar = ann_ret / max(max_drawdown_pct, 5.0)
    return {
        "totalReturnPct": round(total_return_pct, 2),
        "annualizedReturnPct": round(ann_ret, 2),
        "calmarRatio": round(calmar, 3),
        "sharpeRatio": round(sharpe, 3),
        "sortinoRatio": round(sortino, 3),
        "maxDrawdownPct": round(max_drawdown_pct, 2),
        "winRatePct": round(win_rate, 2),
        "payoffRatio": round(payoff, 3),
        "profitFactor": round(min(pf, 9.99), 3),
        "expectancyR": round(expectancy_r, 4),
        "stdR": round(std_r_m, 4),
        "closedTrades": n_closed,
        "maxConsecutiveLosses": max_consec_losses,
        "finalEquity": round(final_equity, 2),
        "initialUsdt": round(initial_usdt, 2),
    }


def _aggregate_attributions(closed_trades: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    gross_pnl = sum(float(t["gross_pnl"]) for t in closed_trades)
    fee_usdt = sum(float(t["fee_usdt"]) for t in closed_trades)
    slippage_usdt = sum(float(t["slippage_usdt"]) for t in closed_trades)
    funding_usdt = sum(float(t["funding_usdt"]) for t in closed_trades)
    net_pnl = sum(float(t["net_pnl"]) for t in closed_trades)
    fee_share = (fee_usdt / abs(gross_pnl) * 100.0) if abs(gross_pnl) > 1e-6 else 0.0
    cost_breakdown = {
        "grossPnlUsdt": round(gross_pnl, 4),
        "feeUsdt": round(fee_usdt, 4),
        "feeShareOfGrossPct": round(min(999.0, fee_share), 2),
        "slippageUsdt": round(slippage_usdt, 4),
        "fundingNetUsdt": round(funding_usdt, 4),
        "netPnlUsdt": round(net_pnl, 4),
    }

    total_loss_abs = sum(abs(float(t["net_pnl"])) for t in closed_trades if float(t["net_pnl"]) < 0)
    regime_buckets: dict[str, list[dict[str, Any]]] = {r: [] for r in ALL_REGIMES}
    for t in closed_trades:
        reg = str(t.get("regime") or REGIME_SIDEWAYS)
        regime_buckets.setdefault(reg, []).append(t)

    regime_attr: list[dict[str, Any]] = []
    for reg in ALL_REGIMES:
        items = regime_buckets.get(reg) or []
        cnt = len(items)
        wins = sum(1 for x in items if float(x["net_pnl"]) > 0)
        net = sum(float(x["net_pnl"]) for x in items)
        g_win = sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) > 0)
        g_loss = abs(sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) < 0))
        loss_share = (g_loss / total_loss_abs * 100.0) if total_loss_abs > 1e-6 else 0.0
        avg_hold = (sum(float(x["hold_hours"]) for x in items) / cnt) if cnt > 0 else 0.0
        sl_cnt = sum(1 for x in items if "止损" in str(x.get("exit_reason") or ""))
        regime_attr.append(
            {
                "regime": reg,
                "trades": cnt,
                "winRatePct": round((wins / cnt * 100.0) if cnt > 0 else 0.0, 2),
                "profitFactor": round(min(9.99, g_win / g_loss) if g_loss > 0 else (9.99 if g_win > 0 else 0.0), 3),
                "netPnlUsdt": round(net, 4),
                "lossSharePct": round(loss_share, 2),
                "avgHoldHours": round(avg_hold, 2),
                "stopLossRatePct": round((sl_cnt / cnt * 100.0) if cnt > 0 else 0.0, 2),
            }
        )

    sym_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in closed_trades:
        sym_buckets[str(t["symbol"])].append(t)

    sym_attr: list[dict[str, Any]] = []
    for sym in sorted(sym_buckets):
        items = sym_buckets[sym]
        cnt = len(items)
        wins = sum(1 for x in items if float(x["net_pnl"]) > 0)
        net = sum(float(x["net_pnl"]) for x in items)
        g_win = sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) > 0)
        g_loss = abs(sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) < 0))
        fund = sum(float(x["funding_usdt"]) for x in items)
        slip = sum(float(x["slippage_usdt"]) for x in items)
        cum = 0.0
        peak = 0.0
        max_sym_dd = 0.0
        for x in sorted(items, key=lambda r: int(r["exit_ts"])):
            cum += float(x["net_pnl"])
            peak = max(peak, cum)
            max_sym_dd = max(max_sym_dd, peak - cum)
        sym_attr.append(
            {
                "symbol": sym,
                "trades": cnt,
                "winRatePct": round((wins / cnt * 100.0) if cnt > 0 else 0.0, 2),
                "netPnlUsdt": round(net, 4),
                "profitFactor": round(min(9.99, g_win / g_loss) if g_loss > 0 else (9.99 if g_win > 0 else 0.0), 3),
                "fundingNetUsdt": round(fund, 4),
                "slippageUsdt": round(slip, 4),
                "maxDrawdownUsdt": round(max_sym_dd, 4),
            }
        )
    sym_attr.sort(key=lambda r: float(r["netPnlUsdt"]), reverse=True)
    return cost_breakdown, regime_attr, sym_attr


def precompute_symbol_cache(
    symbol_candles: dict[str, list[dict[str, Any]]],
    symbol_funding: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, dict[int, int]], dict[str, list[str]], dict[str, list[tuple[int, float]]]]:
    """预处理各币种时间戳索引、固定行情状态标签与排序后的资金费率表。"""
    ts_index_map: dict[str, dict[int, int]] = {}
    regime_map: dict[str, list[str]] = {}
    funding_sorted_map: dict[str, list[tuple[int, float]]] = {}
    for sym, bars in symbol_candles.items():
        ts_index_map[sym] = {int(b["ts"]): idx for idx, b in enumerate(bars)}
        regime_map[sym] = label_bar_regimes(bars)
        f_rows = sorted(symbol_funding.get(sym) or [], key=lambda x: int(x["ts"]))
        funding_sorted_map[sym] = [(int(r["ts"]), float(r["rate"])) for r in f_rows]
    return ts_index_map, regime_map, funding_sorted_map


def simulate_s1_portfolio(
    *,
    symbol_candles: dict[str, list[dict[str, Any]]],
    ts_index_map: dict[str, dict[int, int]],
    regime_map: dict[str, list[str]],
    funding_sorted_map: dict[str, list[tuple[int, float]]],
    params: S1Params,
    cfg: BotConfig,
    initial_usdt: float,
    eval_start_ms: int,
    eval_end_ms: int,
    timeframe: str = "1h",
    enable_short: bool = True,
    trade_prefix: str = "p",
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """多币种共享资金池与并发上限的次根开盘成交（next_open）组合回放器。"""
    eff_cfg = RiskInvariantGuard.enforce(cfg, slippage_rate=cfg.slippage_rate)
    step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
    fee_rate = float(eff_cfg.fee_rate)
    slip = float(eff_cfg.slippage_rate)
    cooldown_ms = round(max(0.0, params.cooldown_hours) * 3_600_000)
    warmup_bars = params.warmup_bars

    indicators_by_sym: dict[str, dict[str, list[float | None]]] = {}
    timeline_set: set[int] = set()
    fund_ptrs: dict[str, int] = {}
    cur_funding: dict[str, float | None] = {}

    for sym, bars in symbol_candles.items():
        if len(bars) < warmup_bars + 2:
            continue
        indicators_by_sym[sym] = compute_chart_indicators(
            bars,
            ema_period=params.ema_period,
            dc_entry_period=params.dc_entry_period,
            dc_exit_period=params.dc_exit_period,
            atr_period=params.atr_period,
            adx_period=params.adx_period,
            vol_ma_period=params.vol_ma_period,
        )
        for b in bars:
            ts = int(b["ts"])
            if eval_start_ms <= ts < eval_end_ms:
                timeline_set.add(ts)
        f_list = funding_sorted_map.get(sym) or []
        f_ts = [x[0] for x in f_list]
        pos_idx = bisect.bisect_left(f_ts, eval_start_ms)
        fund_ptrs[sym] = pos_idx
        cur_funding[sym] = f_list[pos_idx - 1][1] if pos_idx > 0 else None

    timeline = sorted(timeline_set)
    if len(timeline) < 2:
        empty_metrics = _compute_metrics(
            initial_usdt=initial_usdt,
            final_equity=initial_usdt,
            max_drawdown_pct=0.0,
            equity_curve=[],
            closed_trades=[],
            step_ms=step_ms,
            eval_start_ms=eval_start_ms,
            eval_end_ms=eval_end_ms,
        )
        cost, reg, sym_a = _aggregate_attributions([])
        return {
            "metrics": empty_metrics,
            "costBreakdown": cost,
            "regimeAttribution": reg,
            "symbolBreakdown": sym_a,
            "equityCurve": [],
            "rawEquityCurve": [],
            "trades": [],
        }

    cash = float(initial_usdt)
    positions: dict[str, dict[str, Any]] = {}
    pending_entries: list[dict[str, Any]] = []
    cooldowns: dict[str, int] = {}
    last_close_by_sym: dict[str, float] = {}
    risk_state: dict[str, Any] = {
        "peak_equity": cash,
        "daily_start_equity": cash,
        "daily_utc_date": "",
        "daily_breaker_active": False,
        "system_halted": False,
        "halt_reason": "",
        "kill_switch_triggered": False,
    }
    peak_equity = cash
    max_drawdown_pct = 0.0
    equity_curve: list[dict[str, Any]] = []
    closed_trades: list[dict[str, Any]] = []
    trade_seq = 0

    def _pos_upnl(pos: dict[str, Any], px: float) -> float:
        qty = float(pos["qty"])
        entry = float(pos["entry_price"])
        return (px - entry) * qty if pos["side"] == "LONG" else (entry - px) * qty

    def _total_equity() -> float:
        eq = cash
        for sym, pos in positions.items():
            px = last_close_by_sym.get(sym, float(pos["entry_price"]))
            eq += _pos_upnl(pos, px)
        return eq

    def _used_margin() -> float:
        return sum(float(p["margin"]) for p in positions.values())

    def _close_position(sym: str, bar_ts: int, raw_price: float, reason: str, is_sl: bool, *, is_liq: bool = False) -> None:
        nonlocal cash
        pos = positions.pop(sym, None)
        if pos is None:
            return
        fill_px = raw_price if is_liq else _apply_slippage(raw_price, pos["side"], False, slip)
        qty = float(pos["qty"])
        gross = qty * fill_px
        fee = gross * fee_rate
        exit_slip = 0.0 if is_liq else abs(fill_px - raw_price) * qty
        entry_fee = float(pos["entry_fee_share"])
        entry_slip = float(pos["entry_slippage_usdt"])
        funding_trade = float(pos["funding_acc"])
        upnl = _pos_upnl(pos, fill_px)
        if is_liq:
            margin_cap = float(pos["margin"])
            loss_delta = max(-margin_cap, upnl - fee)
            net_no_fund = loss_delta - entry_fee
            cash = max(0.0, cash + loss_delta)
        else:
            net_no_fund = upnl - fee - entry_fee
            cash += upnl - fee
        net_with_fund = net_no_fund + funding_trade
        init_r = float(pos["init_r_usdt"])
        r_mult = (net_with_fund / init_r) if init_r > 0 else 0.0
        hold_h = max(0.0, (bar_ts - int(pos["opened_at_ms"])) / 3_600_000.0)
        closed_trades.append(
            {
                "trade_id": str(pos["trade_id"]),
                "symbol": sym,
                "side": str(pos["side"]),
                "regime": str(pos["entry_regime"]),
                "entry_ts": int(pos["opened_at_ms"]),
                "exit_ts": bar_ts,
                "hold_hours": round(hold_h, 2),
                "entry_price": round(float(pos["entry_price"]), 6),
                "exit_price": round(fill_px, 6),
                "qty": round(qty, 6),
                "notional": round(float(pos["notional"]), 4),
                "fee_usdt": round(entry_fee + fee, 6),
                "slippage_usdt": round(entry_slip + exit_slip, 6),
                "funding_usdt": round(funding_trade, 6),
                "gross_pnl": round(upnl, 6),
                "net_pnl": round(net_with_fund, 6),
                "r_multiple": round(r_mult, 4),
                "entry_atr_pct": round(float(pos["entry_atr_pct"]), 4),
                "entry_adx": round(float(pos["entry_adx"]), 2),
                "stretch_atr": round(float(pos["stretch_atr"]), 4),
                "entry_reason": str(pos["entry_reason"]),
                "exit_reason": reason,
            }
        )
        if is_sl and cooldown_ms > 0:
            cooldowns[f"s1:{sym}:{pos['side']}"] = bar_ts + cooldown_ms

    active_symbols = sorted(indicators_by_sym.keys())

    for t_idx, ts in enumerate(timeline):
        if cancel_check is not None and t_idx % 48 == 0 and cancel_check():
            raise RuntimeError("OPTIMIZER_CANCELED")
        bar_close_ts = ts + step_ms
        entered_syms: set[str] = set()

        # 1. 在新 K 线开盘价执行上一根闭合 K 线产生的挂起信号（杜绝未来函数）
        if pending_entries:
            queued = sorted(
                pending_entries,
                key=lambda s: (-float(s["meta"].get("adx14") or 0.0), str(s["symbol"])),
            )
            pending_entries = []
            if not risk_state["system_halted"] and not risk_state["daily_breaker_active"]:
                for sig in queued:
                    sym = str(sig["symbol"])
                    if sym in positions or len(positions) >= int(eff_cfg.max_concurrent_positions):
                        continue
                    bar_idx = ts_index_map[sym].get(ts)
                    if bar_idx is None:
                        continue
                    if ts < int(cooldowns.get(f"s1:{sym}:{sig['side']}") or 0):
                        continue
                    ok_fund, _ = check_funding_rate_filter(
                        sig["side"],
                        cur_funding.get(sym),
                        None,
                        ts,
                        extreme_negative_rate=RiskInvariantGuard.LOCKED_SHORT_FUNDING_BLOCK_RATE,
                    )
                    if not ok_fund:
                        continue
                    raw_open = float(symbol_candles[sym][bar_idx]["open"])
                    fill_px = _apply_slippage(raw_open, sig["side"], True, slip)
                    sl_px = float(sig["stop_loss"])
                    if fill_px <= 0:
                        continue
                    if (sig["side"] == "LONG" and sl_px >= fill_px) or (
                        sig["side"] == "SHORT" and sl_px <= fill_px
                    ):
                        continue
                    if abs(fill_px - sl_px) / fill_px > params.max_sl_pct / 100.0:
                        continue
                    eq_now = _total_equity()
                    avail = max(0.0, cash - _used_margin())
                    ok, notional, margin, _ = calc_position_sizing(
                        total_equity=eq_now,
                        entry_price=fill_px,
                        stop_loss_price=sl_px,
                        cfg=eff_cfg,
                        available_margin=avail,
                    )
                    if not ok:
                        continue
                    qty = notional / fill_px
                    fee = notional * fee_rate
                    entry_slip = abs(fill_px - raw_open) * qty
                    cash -= fee
                    trade_seq += 1
                    positions[sym] = {
                        "trade_id": f"{trade_prefix}_{trade_seq:04d}",
                        "strategy": "s1_donchian",
                        "symbol": sym,
                        "side": sig["side"],
                        "entry_price": fill_px,
                        "qty": qty,
                        "notional": notional,
                        "margin": margin,
                        "stop_loss": sl_px,
                        "init_stop_loss": sl_px,
                        "init_r_usdt": abs(fill_px - sl_px) * qty,
                        "peak_price": fill_px,
                        "trough_price": fill_px,
                        "entry_fee_share": fee,
                        "entry_slippage_usdt": entry_slip,
                        "funding_acc": 0.0,
                        "entry_atr_pct": (float(sig["atr"]) / fill_px * 100.0) if fill_px > 0 else 0.0,
                        "entry_adx": float(sig["meta"].get("adx14") or 0.0),
                        "stretch_atr": float(sig["meta"].get("stretch_atr") or 0.0),
                        "entry_regime": sig["regime"],
                        "entry_reason": sig["reason"],
                        "opened_at_ms": ts,
                    }
                    last_close_by_sym[sym] = raw_open
                    entered_syms.add(sym)

        # 2. 更新价格、结算资金费率、检查强平/止损与追踪移损
        for sym in active_symbols:
            bar_idx = ts_index_map[sym].get(ts)
            if bar_idx is None:
                continue
            bar = symbol_candles[sym][bar_idx]
            bar_open = float(bar["open"])
            high = float(bar["high"])
            low = float(bar["low"])
            close = float(bar["close"])
            last_close_by_sym[sym] = close

            f_list = funding_sorted_map.get(sym) or []
            fptr = fund_ptrs.get(sym, 0)
            while fptr < len(f_list) and f_list[fptr][0] <= bar_close_ts:
                f_rate = f_list[fptr][1]
                cur_funding[sym] = f_rate
                pos = positions.get(sym)
                if pos is not None:
                    amt = float(pos["qty"]) * close * f_rate
                    delta = -amt if pos["side"] == "LONG" else amt
                    cash += delta
                    pos["funding_acc"] = float(pos["funding_acc"]) + delta
                fptr += 1
            fund_ptrs[sym] = fptr

            pos = positions.get(sym)
            if pos is not None:
                liq_px = _isolated_liq_price(float(pos["entry_price"]), pos["side"], int(eff_cfg.leverage))
                hit_liq = (pos["side"] == "LONG" and low <= liq_px) or (
                    pos["side"] == "SHORT" and high >= liq_px
                )
                if hit_liq:
                    _close_position(sym, ts, liq_px, "触发逐仓强平", True, is_liq=True)
                    continue
                sl_px = float(pos["stop_loss"])
                hit_sl = (pos["side"] == "LONG" and low <= sl_px) or (
                    pos["side"] == "SHORT" and high >= sl_px
                )
                if hit_sl:
                    is_loss = (
                        (sl_px < pos["entry_price"])
                        if pos["side"] == "LONG"
                        else (sl_px > pos["entry_price"])
                    )
                    fill_ref = min(bar_open, sl_px) if pos["side"] == "LONG" else max(bar_open, sl_px)
                    _close_position(sym, ts, fill_ref, "触发止损" if is_loss else "触发保本/追踪止盈", is_loss)
                elif sym not in entered_syms:
                    pos["peak_price"] = max(float(pos["peak_price"]), high)
                    pos["trough_price"] = min(float(pos["trough_price"]), low)
                    dec = evaluate_s1_trailing_sl(
                        pos,
                        symbol_candles[sym],
                        bar_idx=bar_idx,
                        indicators=indicators_by_sym[sym],
                        params=params,
                    )
                    if dec.action == "UPDATE_SL" and dec.new_sl is not None:
                        pos["stop_loss"] = dec.new_sl

        # 3. 组合级两级净值回撤熔断
        eq = _total_equity()
        risk_state = evaluate_drawdown_guards(eff_cfg, risk_state, eq, _utc_date(ts))
        if risk_state["kill_switch_triggered"]:
            for sym in list(positions.keys()):
                _close_position(sym, ts, last_close_by_sym.get(sym, float(positions[sym]["entry_price"])), "触发峰值最大回撤熔断全平", False)
            risk_state["system_halted"] = True
            pending_entries = []
            eq = cash

        peak_equity = max(peak_equity, eq)
        if peak_equity > 0:
            max_drawdown_pct = max(max_drawdown_pct, (peak_equity - eq) / peak_equity * 100.0)
        equity_curve.append({"ts": ts, "time": _fmt_ts(ts), "equity": round(eq, 4)})

        # 4. 在当前闭合 K 线上评估新信号，排入下一根开盘执行队列
        if (
            t_idx < len(timeline) - 1
            and not risk_state["system_halted"]
            and not risk_state["daily_breaker_active"]
            and len(positions) < int(eff_cfg.max_concurrent_positions)
        ):
            for sym in active_symbols:
                if sym in positions:
                    continue
                bar_idx = ts_index_map[sym].get(ts)
                if bar_idx is None or bar_idx < warmup_bars:
                    continue
                entry_sig = evaluate_s1_entry(
                    sym,
                    symbol_candles[sym],
                    enable_short=enable_short,
                    bar_idx=bar_idx,
                    indicators=indicators_by_sym[sym],
                    params=params,
                )
                if entry_sig.action in ("OPEN_LONG", "OPEN_SHORT"):
                    side = "LONG" if entry_sig.action == "OPEN_LONG" else "SHORT"
                    entry_regime = regime_map[sym][bar_idx] if bar_idx < len(regime_map[sym]) else REGIME_SIDEWAYS
                    pending_entries.append(
                        {
                            "symbol": sym,
                            "side": side,
                            "stop_loss": entry_sig.stop_loss,
                            "atr": entry_sig.atr,
                            "meta": dict(entry_sig.meta),
                            "regime": entry_regime,
                            "reason": entry_sig.reason,
                        }
                    )

    # 窗口末尾按最新收盘价盯市计入期末净值，不强制伪造平仓记录灌水 closedTrades
    final_equity = _total_equity()
    metrics = _compute_metrics(
        initial_usdt=initial_usdt,
        final_equity=final_equity,
        max_drawdown_pct=max_drawdown_pct,
        equity_curve=equity_curve,
        closed_trades=closed_trades,
        step_ms=step_ms,
        eval_start_ms=eval_start_ms,
        eval_end_ms=eval_end_ms,
    )
    cost_attr, reg_attr, sym_attr = _aggregate_attributions(closed_trades)
    return {
        "metrics": metrics,
        "costBreakdown": cost_attr,
        "regimeAttribution": reg_attr,
        "symbolBreakdown": sym_attr,
        "equityCurve": _downsample_curve(equity_curve),
        "rawEquityCurve": equity_curve,
        "trades": closed_trades,
    }


def build_wfa_folds(
    dev_start_ms: int,
    dev_end_ms: int,
    *,
    is_days: int = 90,
    oos_days: int = 30,
    step_days: int = 30,
    warmup_ms: int = 210 * 3_600_000,
) -> list[tuple[int, int, int, int]]:
    """在 Dev 区间内构造滚动 IS/OOS 窗口；区间偏短时自动缩窗保证至少产出 3 折。"""
    usable_start = int(dev_start_ms) + int(warmup_ms)
    total_days = max(0.0, (int(dev_end_ms) - usable_start) / _DAY_MS)
    eff_is = is_days
    eff_oos = oos_days
    eff_step = step_days

    if total_days < eff_is + eff_oos * 3:
        eff_oos = max(14, int(total_days * 0.16))
        eff_is = max(30, int(total_days * 0.42))
        eff_step = eff_oos

    folds: list[tuple[int, int, int, int]] = []
    cursor = usable_start
    while cursor + (eff_is + eff_oos) * _DAY_MS <= int(dev_end_ms):
        is_s = cursor
        is_e = cursor + eff_is * _DAY_MS
        oos_s = is_e
        oos_e = oos_s + eff_oos * _DAY_MS
        folds.append((int(is_s), int(is_e), int(oos_s), int(oos_e)))
        cursor += eff_step * _DAY_MS
    if not folds and int(dev_end_ms) > usable_start + 30 * _DAY_MS:
        mid = usable_start + int((int(dev_end_ms) - usable_start) * 0.65)
        folds.append((usable_start, mid, mid, int(dev_end_ms)))
    return folds


def _merge_fold_metrics(
    fold_metrics: list[dict[str, Any]],
    initial_usdt: float,
    stitched_curve: list[dict[str, Any]],
    all_trades: list[dict[str, Any]],
    step_ms: int,
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    if not stitched_curve:
        return _compute_metrics(
            initial_usdt=initial_usdt,
            final_equity=initial_usdt,
            max_drawdown_pct=0.0,
            equity_curve=[],
            closed_trades=all_trades,
            step_ms=step_ms,
            eval_start_ms=start_ms,
            eval_end_ms=end_ms,
        )
    peak = initial_usdt
    max_dd = 0.0
    for pt in stitched_curve:
        eq = float(pt["equity"])
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)
    final_eq = float(stitched_curve[-1]["equity"])
    merged = _compute_metrics(
        initial_usdt=initial_usdt,
        final_equity=final_eq,
        max_drawdown_pct=max_dd,
        equity_curve=stitched_curve,
        closed_trades=all_trades,
        step_ms=step_ms,
        eval_start_ms=start_ms,
        eval_end_ms=end_ms,
    )
    if fold_metrics:
        merged["foldCount"] = len(fold_metrics)
    return merged


def run_wfa_evaluation(
    *,
    symbol_candles: dict[str, list[dict[str, Any]]],
    ts_index_map: dict[str, dict[int, int]],
    regime_map: dict[str, list[str]],
    funding_sorted_map: dict[str, list[tuple[int, float]]],
    folds: list[tuple[int, int, int, int]],
    params: S1Params,
    cfg: BotConfig,
    initial_usdt: float = 500.0,
    timeframe: str = "1h",
    enable_short: bool = True,
    trial_id: str = "trial",
    compute_stress: bool = True,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """执行完整 Walk-Forward 滚动验证、拼接样本外曲线与压力测试。"""
    step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
    fold_records: list[dict[str, Any]] = []
    is_metrics_list: list[dict[str, Any]] = []
    oos_metrics_list: list[dict[str, Any]] = []
    oos_trades_all: list[dict[str, Any]] = []
    stitched_oos_curve: list[dict[str, Any]] = []
    stitched_eq = float(initial_usdt)

    for f_idx, (is_s, is_e, oos_s, oos_e) in enumerate(folds):
        is_res = simulate_s1_portfolio(
            symbol_candles=symbol_candles,
            ts_index_map=ts_index_map,
            regime_map=regime_map,
            funding_sorted_map=funding_sorted_map,
            params=params,
            cfg=cfg,
            initial_usdt=initial_usdt,
            eval_start_ms=is_s,
            eval_end_ms=is_e,
            timeframe=timeframe,
            enable_short=enable_short,
            trade_prefix=f"{trial_id}_is_f{f_idx}",
            cancel_check=cancel_check,
        )
        oos_res = simulate_s1_portfolio(
            symbol_candles=symbol_candles,
            ts_index_map=ts_index_map,
            regime_map=regime_map,
            funding_sorted_map=funding_sorted_map,
            params=params,
            cfg=cfg,
            initial_usdt=stitched_eq,
            eval_start_ms=oos_s,
            eval_end_ms=oos_e,
            timeframe=timeframe,
            enable_short=enable_short,
            trade_prefix=f"{trial_id}_oos_f{f_idx}",
            cancel_check=cancel_check,
        )
        is_m = is_res["metrics"]
        oos_m = oos_res["metrics"]
        is_metrics_list.append(is_m)
        oos_metrics_list.append(oos_m)
        stitched_eq = float(oos_m["finalEquity"])
        raw_oos_curve = oos_res.get("rawEquityCurve") or oos_res["equityCurve"]
        if raw_oos_curve:
            stitched_oos_curve.extend(raw_oos_curve)
        for t in oos_res["trades"]:
            t["fold_index"] = f_idx
            oos_trades_all.append(t)

        fold_records.append(
            {
                "fold_index": f_idx,
                "is_start_ms": is_s,
                "is_end_ms": is_e,
                "oos_start_ms": oos_s,
                "oos_end_ms": oos_e,
                "is_return_pct": float(is_m["totalReturnPct"]),
                "oos_return_pct": float(oos_m["totalReturnPct"]),
                "oos_max_dd_pct": float(oos_m["maxDrawdownPct"]),
                "oos_trades": int(oos_m["closedTrades"]),
                "oos_profit_factor": float(oos_m["profitFactor"]),
            }
        )

    # 聚合 IS 指标（均值汇总）
    n_folds = max(1, len(is_metrics_list))
    is_summary = {
        "totalReturnPct": round(sum(float(m["totalReturnPct"]) for m in is_metrics_list) / n_folds, 2),
        "annualizedReturnPct": round(sum(float(m["annualizedReturnPct"]) for m in is_metrics_list) / n_folds, 2),
        "calmarRatio": round(sum(float(m["calmarRatio"]) for m in is_metrics_list) / n_folds, 3),
        "sharpeRatio": round(sum(float(m["sharpeRatio"]) for m in is_metrics_list) / n_folds, 3),
        "sortinoRatio": round(sum(float(m["sortinoRatio"]) for m in is_metrics_list) / n_folds, 3),
        "maxDrawdownPct": round(max((float(m["maxDrawdownPct"]) for m in is_metrics_list), default=0.0), 2),
        "winRatePct": round(sum(float(m["winRatePct"]) for m in is_metrics_list) / n_folds, 2),
        "payoffRatio": round(sum(float(m["payoffRatio"]) for m in is_metrics_list) / n_folds, 3),
        "profitFactor": round(sum(float(m["profitFactor"]) for m in is_metrics_list) / n_folds, 3),
        "closedTrades": sum(int(m["closedTrades"]) for m in is_metrics_list),
        "maxConsecutiveLosses": max((int(m["maxConsecutiveLosses"]) for m in is_metrics_list), default=0),
    }

    oos_start = folds[0][2] if folds else 0
    oos_end = folds[-1][3] if folds else 0
    oos_summary = _merge_fold_metrics(
        oos_metrics_list,
        initial_usdt,
        stitched_oos_curve,
        oos_trades_all,
        step_ms,
        oos_start,
        oos_end,
    )
    cost_attr, reg_attr, sym_attr = _aggregate_attributions(oos_trades_all)

    pos_folds = sum(1 for f in fold_records if float(f["oos_return_pct"]) > 0)
    pos_fold_ratio = pos_folds / max(1, len(fold_records))
    pos_syms = sum(1 for s in sym_attr if float(s["netPnlUsdt"]) > 0)
    pos_sym_ratio = pos_syms / max(1, len(sym_attr)) if sym_attr else 0.0
    total_sym_pos_profit = sum(float(s["netPnlUsdt"]) for s in sym_attr if float(s["netPnlUsdt"]) > 0)
    max_sym_profit_share = (
        max((float(s["netPnlUsdt"]) for s in sym_attr if float(s["netPnlUsdt"]) > 0), default=0.0)
        / total_sym_pos_profit
        if total_sym_pos_profit > 0
        else 1.0
    )

    stress = compute_ex_top5_stress(oos_trades_all, initial_usdt)
    stress.update(
        {
            "positiveFoldRatio": round(pos_fold_ratio, 4),
            "positiveSymbolRatio": round(pos_sym_ratio, 4),
            "maxSymbolProfitShare": round(max_sym_profit_share, 4),
            "doubleSlippageReturnPct": float(oos_summary["totalReturnPct"]),
            "doubleSlippageProfitFactor": float(oos_summary["profitFactor"]),
        }
    )

    if compute_stress and folds:
        cfg_2x = RiskInvariantGuard.enforce(cfg, slippage_rate=max(0.0020, float(cfg.slippage_rate) * 2.0))
        eq_2x = float(initial_usdt)
        trades_2x: list[dict[str, Any]] = []
        for f_idx, (_, _, oos_s, oos_e) in enumerate(folds):
            r2 = simulate_s1_portfolio(
                symbol_candles=symbol_candles,
                ts_index_map=ts_index_map,
                regime_map=regime_map,
                funding_sorted_map=funding_sorted_map,
                params=params,
                cfg=cfg_2x,
                initial_usdt=eq_2x,
                eval_start_ms=oos_s,
                eval_end_ms=oos_e,
                timeframe=timeframe,
                enable_short=enable_short,
                trade_prefix=f"{trial_id}_2x_f{f_idx}",
                cancel_check=cancel_check,
            )
            eq_2x = float(r2["metrics"]["finalEquity"])
            trades_2x.extend(r2["trades"])
        ret_2x = (eq_2x - initial_usdt) / initial_usdt * 100.0 if initial_usdt > 0 else 0.0
        gw = sum(float(t["net_pnl"]) for t in trades_2x if float(t["net_pnl"]) > 0)
        gl = abs(sum(float(t["net_pnl"]) for t in trades_2x if float(t["net_pnl"]) < 0))
        pf_2x = min(9.99, gw / gl) if gl > 0 else (9.99 if gw > 0 else 0.0)
        stress["doubleSlippageReturnPct"] = round(ret_2x, 2)
        stress["doubleSlippageProfitFactor"] = round(pf_2x, 3)

    return {
        "isMetrics": is_summary,
        "oosMetrics": oos_summary,
        "costBreakdown": cost_attr,
        "regimeAttribution": reg_attr,
        "symbolBreakdown": sym_attr,
        "stress": stress,
        "folds": fold_records,
        "equityCurve": _downsample_curve(stitched_oos_curve),
        "oosTrades": oos_trades_all,
    }


def compute_ex_top5_stress(trades: list[dict[str, Any]], initial_usdt: float) -> dict[str, Any]:
    """剔除盈利最高的 5% 交易后重新评估净收益与 Profit Factor（防极端运气依赖）。"""
    if not trades:
        return {"withoutTop5PctTradesReturnPct": 0.0, "withoutTop5PctProfitFactor": 0.0}
    sorted_t = sorted(trades, key=lambda t: float(t["net_pnl"]), reverse=True)
    drop_n = max(1, math.ceil(len(sorted_t) * 0.05))
    kept = sorted_t[drop_n:]
    if not kept:
        return {"withoutTop5PctTradesReturnPct": 0.0, "withoutTop5PctProfitFactor": 0.0}
    net_sum = sum(float(t["net_pnl"]) for t in kept)
    gw = sum(float(t["net_pnl"]) for t in kept if float(t["net_pnl"]) > 0)
    gl = abs(sum(float(t["net_pnl"]) for t in kept if float(t["net_pnl"]) < 0))
    pf = min(9.99, gw / gl) if gl > 0 else (9.99 if gw > 0 else 0.0)
    ret_pct = (net_sum / initial_usdt * 100.0) if initial_usdt > 0 else 0.0
    return {
        "withoutTop5PctTradesReturnPct": round(ret_pct, 2),
        "withoutTop5PctProfitFactor": round(pf, 3),
    }
