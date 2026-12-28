from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from binance_bot.config import BotConfig
from binance_bot.core.risk import calc_position_sizing, check_funding_rate_filter, evaluate_drawdown_guards
from binance_bot.core.strategy import (
    S1Params,
    S2Params,
    calc_atr,
    compute_chart_indicators,
    evaluate_position_exit,
    evaluate_s1_entry,
    evaluate_s1_trailing_sl,
    evaluate_s2a_entry,
    evaluate_s2b_entry,
)
from binance_bot.execution.base import floor_step, round_tick

_STEP_MS_MAP = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d %H:%M")


def _utc_date(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d")


def _isolated_liq_price(entry: float, side: str, leverage: int) -> float:
    lev = max(1, int(leverage))
    mmr = 0.005
    if side == "LONG":
        return max(0.0, entry * (1.0 - (1.0 / lev) + mmr))
    return entry * (1.0 + (1.0 / lev) - mmr)


def _short_reject_label(reason: str) -> str:
    if "OI 增幅不足" in reason:
        return "OI增幅不足"
    if "15m 涨幅" in reason:
        return "15m涨幅不符"
    if "近 12 根新高" in reason:
        return "未破3h新高"
    if "根新高" in reason:
        return "未破新高"
    if "主动买卖比" in reason:
        return "买卖比不达标"
    if "24h 涨幅/成交额" in reason:
        return "24h涨幅/量不足"
    if "前 4 根低点" in reason:
        return "未破4根低点"
    if "根低点" in reason:
        return "未破低点"
    if "回落" in reason:
        return "高点回落不符"
    if "资金费率" in reason:
        return "资金费率拦截"
    if "OI 历史数据不足" in reason:
        return "OI数据不足"
    return reason[:12]


def _finalize_summary(
    symbol: str,
    strategy: str,
    timeframe: str,
    candles: list[dict],
    start_idx: int,
    end_idx: int,
    initial_usdt: float,
    final_equity: float,
    max_drawdown_pct: float,
    total_fees: float,
    funding_pnl: float,
    trades: list[dict],
    equity_curve: list[dict],
    closed_pnls: list[float],
    open_position: dict | None,
    oi_points: int | None = None,
    ratio_points: int | None = None,
    note: str = "",
    closed_trade_records: list[dict] | None = None,
    exact_slippage_loss: float | None = None,
) -> dict:
    base_price = float(candles[start_idx]["close"])
    final_price = float(candles[end_idx]["close"])
    total_return_pct = (final_equity - initial_usdt) / initial_usdt * 100.0
    buy_and_hold_pct = (final_price - base_price) / base_price * 100.0 if base_price > 0 else 0.0

    win_trades = sum(1 for p in closed_pnls if p >= 0)
    loss_trades = sum(1 for p in closed_pnls if p < 0)
    closed_count = len(closed_pnls)
    win_rate_pct = (win_trades / closed_count * 100.0) if closed_count > 0 else 0.0

    gross_win = sum(p for p in closed_pnls if p > 0)
    gross_loss = abs(sum(p for p in closed_pnls if p < 0))
    if gross_loss > 0:
        profit_factor = round(gross_win / gross_loss, 2)
    else:
        profit_factor = 99.99 if gross_win > 0 else 0.0

    max_consec_losses = 0
    cur_losses = 0
    for p in closed_pnls:
        if p < 0:
            cur_losses += 1
            max_consec_losses = max(max_consec_losses, cur_losses)
        else:
            cur_losses = 0

    out: dict = {
        "summary": {
            "symbol": symbol,
            "strategy": strategy,
            "timeframe": timeframe,
            "bar_count": max(0, end_idx - start_idx + 1),
            "start_time": _fmt_ts(int(candles[start_idx]["ts"])),
            "end_time": _fmt_ts(int(candles[end_idx]["ts"])),
            "initial_usdt": round(initial_usdt, 2),
            "final_equity": round(final_equity, 2),
            "total_return_pct": round(total_return_pct, 2),
            "buy_and_hold_pct": round(buy_and_hold_pct, 2),
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "win_rate_pct": round(win_rate_pct, 2),
            "profit_factor": profit_factor,
            "max_consecutive_losses": max_consec_losses,
            "trade_count": len(trades),
            "closed_trades": closed_count,
            "win_trades": win_trades,
            "loss_trades": loss_trades,
            "total_fees": round(total_fees, 4),
            "funding_pnl": round(funding_pnl, 4),
            "open_position_qty": round(float(open_position["qty"]), 6) if open_position else 0.0,
            "oi_points": oi_points,
            "ratio_points": ratio_points,
            "note": note,
        },
        "equity_curve": equity_curve,
        "trades": list(reversed(trades)),
    }
    if closed_trade_records is not None:
        out["closed_trade_records"] = closed_trade_records
    if exact_slippage_loss is not None:
        out["exact_slippage_loss"] = round(exact_slippage_loss, 4)
    return out


def _apply_slippage(price: float, side: str, is_open: bool, slippage_rate: float) -> float:
    if is_open:
        return price * (1.0 + slippage_rate) if side == "LONG" else price * (1.0 - slippage_rate)
    return price * (1.0 - slippage_rate) if side == "LONG" else price * (1.0 + slippage_rate)


def _unrealized_pnl(pos: dict | None, price: float) -> float:
    if not pos:
        return 0.0
    qty = float(pos["qty"])
    entry = float(pos["entry_price"])
    return (price - entry) * qty if pos["side"] == "LONG" else (entry - price) * qty


def simulate_s1_backtest(
    candles: list[dict],
    symbol: str,
    timeframe: str,
    initial_usdt: float,
    cfg: BotConfig,
    enable_short: bool = True,
    progress_cb: Callable[[float], None] | None = None,
    funding_hist: list[dict] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    *,
    market: str = "futures",
    enable_drawdown_guard: bool = True,
    short_funding_block_rate: float = -0.002,
    s1_params: S1Params | None = None,
    execution_model: str = "close",
    eval_start_ts: int | None = None,
    regime_labels: list[str] | None = None,
    symbol_rules: Any | None = None,
) -> dict:
    """策略一历史回测：与实盘共用唐奇安指标、以损定仓、滑点手续费、资金费率与两级回撤风控。"""
    if initial_usdt < 10.0:
        raise ValueError("初始资金不能低于 10 USDT")
    exec_mode = str(execution_model or "close").lower()
    if exec_mode not in ("close", "next_open"):
        raise ValueError(f"不支持的成交模型: {execution_model}")
    p = s1_params or S1Params()
    warmup_idx = p.warmup_bars
    if len(candles) < warmup_idx + 10:
        raise ValueError(f"策略一回测至少需要 {warmup_idx + 10} 根历史 K 线预热指标")

    start_idx = warmup_idx
    if eval_start_ts is not None:
        found = next(
            (i for i in range(warmup_idx, len(candles)) if int(candles[i]["ts"]) >= int(eval_start_ts)),
            None,
        )
        if found is None:
            raise ValueError("评估起始时间晚于可用 K 线范围")
        start_idx = found
        if len(candles) - start_idx < 2:
            raise ValueError("评估窗口 K 线数量不足")

    is_spot = str(market or "futures").lower() == "spot"
    eff_enable_short = False if is_spot else enable_short
    eff_cfg = (
        cfg.model_copy(
            update={
                "leverage": 1,
                "max_notional_equity_ratio": min(float(cfg.max_notional_equity_ratio), 1.0),
            }
        )
        if is_spot
        else cfg
    )
    cooldown_ms = round(max(0.0, p.cooldown_hours) * 3_600_000)

    ind = compute_chart_indicators(
        candles,
        ema_period=p.ema_period,
        dc_entry_period=p.dc_entry_period,
        dc_exit_period=p.dc_exit_period,
        atr_period=p.atr_period,
        adx_period=p.adx_period,
        vol_ma_period=p.vol_ma_period,
    )
    fund_sorted = sorted(funding_hist or [], key=lambda x: int(x["ts"]))
    fund_ptr = 0
    cur_funding_rate: float | None = None
    first_eval_ts = int(candles[start_idx]["ts"])
    while fund_ptr < len(fund_sorted) and int(fund_sorted[fund_ptr]["ts"]) < first_eval_ts:
        cur_funding_rate = float(fund_sorted[fund_ptr]["rate"])
        fund_ptr += 1

    step_ms = int(candles[1]["ts"]) - int(candles[0]["ts"]) if len(candles) > 1 else 3_600_000
    step_ms = max(60_000, step_ms)

    cash = float(initial_usdt)
    pos: dict | None = None
    pending_signal: dict | None = None
    risk_state = {
        "peak_equity": cash,
        "daily_start_equity": cash,
        "daily_utc_date": "",
        "daily_breaker_active": False,
        "system_halted": False,
        "halt_reason": "",
        "kill_switch_triggered": False,
    }
    cooldowns: dict[str, int] = {}
    peak_equity = cash
    max_drawdown_pct = 0.0
    total_fees = 0.0
    funding_pnl = 0.0
    total_slippage_loss = 0.0
    trade_seq = 0
    trades: list[dict] = []
    closed_pnls: list[float] = []
    closed_trade_records: list[dict] = []
    equity_curve: list[dict] = []

    end_idx = len(candles) - 1
    fee_rate = float(eff_cfg.fee_rate)
    slip = float(eff_cfg.slippage_rate)

    def _open_pos(
        bar_ts: int,
        raw_price: float,
        side: str,
        action: str,
        stop_loss: float,
        reason: str,
        sig_meta: dict,
        entry_atr: float,
        entry_regime: str,
        equity_ref: float,
        *,
        is_next_open: bool,
    ) -> bool:
        nonlocal cash, pos, total_fees, total_slippage_loss, trade_seq
        fill_price = _apply_slippage(raw_price, side, True, slip)
        if fill_price <= 0:
            return False
        if is_next_open:
            if (side == "LONG" and stop_loss >= fill_price) or (
                side == "SHORT" and stop_loss <= fill_price
            ):
                return False
            sl_pct = abs(fill_price - stop_loss) / fill_price
            if sl_pct > p.max_sl_pct / 100.0:
                return False
        ok, notional, margin, _ = calc_position_sizing(
            total_equity=equity_ref,
            entry_price=fill_price,
            stop_loss_price=stop_loss,
            cfg=eff_cfg,
            available_margin=cash,
        )
        if not ok:
            return False
        qty = notional / fill_price
        if symbol_rules is not None:
            fill_price = float(round_tick(fill_price, symbol_rules.tick_size))
            if fill_price <= 0:
                return False
            qty = float(floor_step(qty, symbol_rules.step_size))
            min_qty = float(symbol_rules.min_qty)
            min_notional = max(float(symbol_rules.min_notional), 10.0)
            if qty < min_qty or qty * fill_price < min_notional:
                return False
            notional = qty * fill_price
            margin = notional / float(max(1, int(eff_cfg.leverage)))
        fee = notional * fee_rate
        entry_slip = abs(fill_price - raw_price) * qty
        cash -= fee
        total_fees += fee
        total_slippage_loss += entry_slip
        trade_seq += 1
        init_r_usdt = abs(fill_price - stop_loss) * qty
        pos = {
            "trade_id": f"t{trade_seq:04d}",
            "strategy": "s1_donchian",
            "symbol": symbol,
            "side": side,
            "entry_price": fill_price,
            "entry_ref_price": raw_price,
            "qty": qty,
            "notional": notional,
            "margin": margin,
            "stop_loss": stop_loss,
            "init_stop_loss": stop_loss,
            "init_r_usdt": init_r_usdt,
            "peak_price": fill_price,
            "trough_price": fill_price,
            "entry_fee_share": fee,
            "entry_slippage_usdt": entry_slip,
            "funding_acc": 0.0,
            "entry_atr_pct": (entry_atr / fill_price * 100.0) if fill_price > 0 else 0.0,
            "entry_adx": float(sig_meta.get("adx14") or 0.0),
            "stretch_atr": float(sig_meta.get("stretch_atr") or 0.0),
            "entry_regime": entry_regime,
            "entry_reason": reason,
            "opened_at_ms": bar_ts,
        }
        trades.append(
            {
                "ts": bar_ts,
                "time": _fmt_ts(bar_ts),
                "side": action,
                "price": fill_price,
                "amount": qty,
                "cost": notional,
                "fee": fee,
                "pnl": None,
                "reason": reason,
            }
        )
        return True

    def _close_pos(bar_ts: int, raw_price: float, reason: str, is_sl: bool, *, is_liq: bool = False) -> None:
        nonlocal cash, pos, total_fees, total_slippage_loss
        if pos is None:
            return
        fill_price = raw_price if is_liq else _apply_slippage(raw_price, pos["side"], False, slip)
        qty = float(pos["qty"])
        gross = qty * fill_price
        fee = gross * fee_rate
        exit_slip = 0.0 if is_liq else abs(fill_price - raw_price) * qty
        entry_fee = float(pos.get("entry_fee_share") or 0.0)
        entry_slip = float(pos.get("entry_slippage_usdt") or 0.0)
        funding_trade = float(pos.get("funding_acc") or 0.0)
        upnl = _unrealized_pnl(pos, fill_price)
        if is_liq:
            margin_cap = float(pos.get("margin") or 0.0)
            loss_delta = max(-margin_cap, upnl - fee)
            net_pnl = loss_delta - entry_fee
            cash = max(0.0, cash + loss_delta)
        else:
            net_pnl = upnl - fee - entry_fee
            cash += upnl - fee
        # funding_acc 已在各资金费率结算点实时计入 cash，仅在交易归因层合并计算净盈亏
        net_pnl_with_funding = net_pnl + funding_trade
        total_fees += fee
        total_slippage_loss += exit_slip
        closed_pnls.append(net_pnl_with_funding)
        side_label = "CLOSE_LONG" if pos["side"] == "LONG" else "CLOSE_SHORT"
        trades.append(
            {
                "ts": bar_ts,
                "time": _fmt_ts(bar_ts),
                "side": side_label,
                "price": fill_price,
                "amount": qty,
                "cost": gross,
                "fee": fee,
                "pnl": net_pnl_with_funding,
                "reason": reason,
            }
        )
        init_r_usdt = float(pos.get("init_r_usdt") or 0.0)
        r_mult = (net_pnl_with_funding / init_r_usdt) if init_r_usdt > 0 else 0.0
        hold_hours = max(0.0, (bar_ts - int(pos["opened_at_ms"])) / 3_600_000.0)
        closed_trade_records.append(
            {
                "trade_id": str(pos["trade_id"]),
                "symbol": symbol,
                "side": str(pos["side"]),
                "regime": str(pos.get("entry_regime") or "SIDEWAYS"),
                "entry_ts": int(pos["opened_at_ms"]),
                "exit_ts": bar_ts,
                "hold_hours": round(hold_hours, 2),
                "entry_price": float(pos["entry_price"]),
                "exit_price": fill_price,
                "qty": qty,
                "notional": float(pos.get("notional") or gross),
                "fee_usdt": round(entry_fee + fee, 6),
                "slippage_usdt": round(entry_slip + exit_slip, 6),
                "funding_usdt": round(funding_trade, 6),
                "gross_pnl": round(upnl, 6),
                "net_pnl": round(net_pnl_with_funding, 6),
                "init_r_usdt": round(init_r_usdt, 6),
                "r_multiple": round(r_mult, 4),
                "entry_atr_pct": round(float(pos.get("entry_atr_pct") or 0.0), 4),
                "entry_adx": round(float(pos.get("entry_adx") or 0.0), 2),
                "stretch_atr": round(float(pos.get("stretch_atr") or 0.0), 4),
                "entry_reason": str(pos.get("entry_reason") or ""),
                "exit_reason": reason,
            }
        )
        if is_sl and cooldown_ms > 0:
            cooldowns[f"s1:{symbol}:{pos['side']}"] = bar_ts + cooldown_ms
        pos = None

    total_steps = max(1, end_idx - start_idx + 1)
    last_reported = -1.0
    for i in range(start_idx, end_idx + 1):
        if cancel_check is not None and i % 32 == 0 and cancel_check():
            raise RuntimeError("BACKTEST_CANCELED")
        bar = candles[i]
        ts = int(bar["ts"])
        bar_close_ts = ts + step_ms
        bar_open = float(bar["open"])
        high = float(bar["high"])
        low = float(bar["low"])
        close = float(bar["close"])
        entered_this_bar = False

        if exec_mode == "next_open" and pending_signal is not None:
            ps = pending_signal
            pending_signal = None
            if (
                pos is None
                and not risk_state.get("system_halted")
                and not risk_state.get("daily_breaker_active")
                and ts >= int(cooldowns.get(f"s1:{symbol}:{ps['side']}") or 0)
            ):
                ok_fund = True
                if not is_spot:
                    ok_fund, _ = check_funding_rate_filter(
                        ps["side"],
                        cur_funding_rate,
                        None,
                        ts,
                        extreme_negative_rate=short_funding_block_rate,
                    )
                if ok_fund:
                    entered_this_bar = _open_pos(
                        ts,
                        bar_open,
                        ps["side"],
                        ps["action"],
                        ps["stop_loss"],
                        ps["reason"],
                        ps["meta"],
                        ps["atr"],
                        ps["regime"],
                        cash,
                        is_next_open=True,
                    )

        if not is_spot:
            while fund_ptr < len(fund_sorted) and int(fund_sorted[fund_ptr]["ts"]) <= bar_close_ts:
                f_rate = float(fund_sorted[fund_ptr]["rate"])
                cur_funding_rate = f_rate
                if pos is not None:
                    fee_amt = float(pos["qty"]) * close * f_rate
                    delta = -fee_amt if pos["side"] == "LONG" else fee_amt
                    cash += delta
                    funding_pnl += delta
                    pos["funding_acc"] = float(pos.get("funding_acc") or 0.0) + delta
                fund_ptr += 1

        if pos is not None:
            hit_liq = False
            liq_px = 0.0
            if not is_spot:
                liq_px = _isolated_liq_price(float(pos["entry_price"]), pos["side"], int(eff_cfg.leverage))
                hit_liq = (pos["side"] == "LONG" and low <= liq_px) or (pos["side"] == "SHORT" and high >= liq_px)
            if hit_liq:
                _close_pos(ts, liq_px, "触发逐仓强平", True, is_liq=True)
            else:
                # 先按当前 K 线极值校验硬止损，跳空开盘按开盘价成交
                sl_price = float(pos["stop_loss"])
                hit_sl = (pos["side"] == "LONG" and low <= sl_price) or (
                    pos["side"] == "SHORT" and high >= sl_price
                )
                if hit_sl:
                    is_loss = (sl_price < pos["entry_price"]) if pos["side"] == "LONG" else (sl_price > pos["entry_price"])
                    fill_ref = min(bar_open, sl_price) if pos["side"] == "LONG" else max(bar_open, sl_price)
                    _close_pos(ts, fill_ref, "触发止损" if is_loss else "触发保本/追踪止盈", is_loss)
                elif not entered_this_bar:
                    pos["peak_price"] = max(float(pos["peak_price"]), high)
                    pos["trough_price"] = min(float(pos["trough_price"]), low)
                    dec = evaluate_s1_trailing_sl(pos, candles, bar_idx=i, indicators=ind, params=p)
                    if dec.action == "UPDATE_SL" and dec.new_sl is not None:
                        pos["stop_loss"] = dec.new_sl

        equity = cash + _unrealized_pnl(pos, close)
        if enable_drawdown_guard:
            risk_state = evaluate_drawdown_guards(eff_cfg, risk_state, equity, _utc_date(ts))
            if risk_state["kill_switch_triggered"]:
                if pos is not None:
                    _close_pos(ts, close, "触发峰值最大回撤熔断全平", False)
                risk_state["system_halted"] = True
                pending_signal = None
                equity = cash

        if (
            pos is None
            and not risk_state.get("system_halted")
            and not risk_state.get("daily_breaker_active")
        ):
            sig = evaluate_s1_entry(
                symbol,
                candles,
                enable_short=eff_enable_short,
                bar_idx=i,
                indicators=ind,
                params=p,
            )
            if sig.action in ("OPEN_LONG", "OPEN_SHORT"):
                side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
                cd_key = f"s1:{symbol}:{side}"
                bar_regime = (
                    regime_labels[i]
                    if regime_labels is not None and 0 <= i < len(regime_labels)
                    else "SIDEWAYS"
                )
                if exec_mode == "next_open":
                    if i < end_idx and ts >= int(cooldowns.get(cd_key) or 0):
                        pending_signal = {
                            "side": side,
                            "action": sig.action,
                            "stop_loss": sig.stop_loss,
                            "reason": sig.reason,
                            "meta": dict(sig.meta),
                            "atr": sig.atr,
                            "regime": bar_regime,
                        }
                else:
                    ok_fund = True
                    if not is_spot:
                        ok_fund, _ = check_funding_rate_filter(
                            side,
                            cur_funding_rate,
                            None,
                            bar_close_ts,
                            extreme_negative_rate=short_funding_block_rate,
                        )
                    if ts >= int(cooldowns.get(cd_key) or 0) and ok_fund:
                        _open_pos(
                            ts,
                            sig.entry_price,
                            side,
                            sig.action,
                            sig.stop_loss,
                            sig.reason,
                            dict(sig.meta),
                            sig.atr,
                            bar_regime,
                            equity,
                            is_next_open=False,
                        )

        equity = cash + _unrealized_pnl(pos, close)
        peak_equity = max(peak_equity, equity)
        if peak_equity > 0:
            dd = (peak_equity - equity) / peak_equity * 100.0
            max_drawdown_pct = max(max_drawdown_pct, dd)
        equity_curve.append({"ts": ts, "time": _fmt_ts(ts), "equity": round(equity, 4)})
        if progress_cb is not None:
            pct = (i - start_idx + 1) / total_steps
            if pct - last_reported >= 0.05 or pct >= 1.0:
                last_reported = pct
                progress_cb(pct)

    final_equity = cash + _unrealized_pnl(pos, float(candles[end_idx]["close"]))
    start_t = _fmt_ts(int(candles[start_idx]["ts"]))
    end_t = _fmt_ts(int(candles[end_idx]["ts"]))
    bars = max(0, end_idx - start_idx + 1)
    if trades:
        note = f"区间 {start_t} ~ {end_t} · 评估 {bars} 根 {timeframe} K线 · 触发 {len(trades)} 笔成交"
    else:
        note = f"区间 {start_t} ~ {end_t} · 评估 {bars} 根 {timeframe} K线 · 未触发唐奇安突破信号"
    return _finalize_summary(
        symbol=symbol,
        strategy="s1_donchian",
        timeframe=timeframe,
        candles=candles,
        start_idx=start_idx,
        end_idx=end_idx,
        initial_usdt=initial_usdt,
        final_equity=final_equity,
        max_drawdown_pct=max_drawdown_pct,
        total_fees=total_fees,
        funding_pnl=funding_pnl,
        trades=trades,
        equity_curve=equity_curve,
        closed_pnls=closed_pnls,
        open_position=pos,
        note=note,
        closed_trade_records=closed_trade_records,
        exact_slippage_loss=total_slippage_loss,
    )


def simulate_s2_backtest(
    candles_15m: list[dict],
    oi_hist: list[dict],
    taker_ratio_hist: list[dict],
    funding_hist: list[dict],
    symbol: str,
    sub_strategy: str,
    initial_usdt: float,
    cfg: BotConfig,
    progress_cb: Callable[[float], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    *,
    timeframe: str = "15m",
    enable_drawdown_guard: bool = True,
    short_funding_block_rate: float = -0.002,
    s2_params: S2Params | None = None,
) -> dict:
    """策略二历史回测：支持多周期 K 线，并严格按时间戳向前对齐 OI、主动买卖比与资金费率结算。"""
    if initial_usdt < 10.0:
        raise ValueError("初始资金不能低于 10 USDT")
    p = s2_params or S2Params()
    step_ms = _STEP_MS_MAP.get(timeframe, 900_000)
    bars_24h = max(2, round(86_400_000 / step_ms))
    start_idx = max(
        bars_24h,
        p.atr_period + 2,
        p.s2a_breakout_lookback + 2,
        p.s2b_break_low_lookback + 2,
        p.s2b_stall_bars + 2,
    )
    min_eval_bars = max(6, min(24, bars_24h))
    if len(candles_15m) < start_idx + min_eval_bars:
        raise ValueError(f"策略二回测至少需要 {start_idx + min_eval_bars} 根 {timeframe} 历史 K 线")

    s2b_cooldown_ms = round(max(0.0, p.s2b_cooldown_hours) * 3_600_000)
    oi_sorted = sorted(oi_hist, key=lambda x: int(x["ts"]))
    ratio_sorted = sorted(taker_ratio_hist, key=lambda x: int(x["ts"]))
    fund_sorted = sorted(funding_hist, key=lambda x: int(x["ts"]))
    atr_series = calc_atr(candles_15m, p.atr_period)

    cash = float(initial_usdt)
    pos: dict | None = None
    risk_state = {
        "peak_equity": cash,
        "daily_start_equity": cash,
        "daily_utc_date": "",
        "daily_breaker_active": False,
        "system_halted": False,
        "halt_reason": "",
        "kill_switch_triggered": False,
    }
    cooldowns: dict[str, int] = {}
    peak_equity = cash
    max_drawdown_pct = 0.0
    total_fees = 0.0
    funding_pnl = 0.0
    trades: list[dict] = []
    closed_pnls: list[float] = []
    equity_curve: list[dict] = []
    reject_counts: Counter = Counter()

    oi_ptr = 0
    oi_vals: list[float] = []
    oi_ts: list[int] = []
    ratio_ptr = 0
    ratio_vals: list[float] = []
    ratio_ts: list[int] = []
    fund_ptr = 0
    cur_funding_rate = 0.0

    end_idx = len(candles_15m) - 1
    fee_rate = float(cfg.fee_rate)
    slip = float(cfg.slippage_rate)
    run_2a = sub_strategy in ("s2a_squeeze_long", "s2_both")
    run_2b = sub_strategy in ("s2b_exhaustion_short", "s2_both")

    def _close_part(
        bar_ts: int, raw_price: float, ratio: float, reason: str, is_sl: bool, *, is_liq: bool = False
    ) -> None:
        nonlocal cash, pos, total_fees
        if pos is None:
            return
        fill_price = raw_price if is_liq else _apply_slippage(raw_price, pos["side"], False, slip)
        full_qty = float(pos["qty"])
        close_qty = full_qty * ratio
        gross = close_qty * fill_price
        fee = gross * fee_rate
        upnl = (
            (fill_price - pos["entry_price"]) * close_qty
            if pos["side"] == "LONG"
            else (pos["entry_price"] - fill_price) * close_qty
        )
        entry_fee_part = float(pos.get("entry_fee_share") or 0.0) * ratio
        if is_liq:
            margin_cap = float(pos.get("margin") or 0.0) * ratio
            loss_delta = max(-margin_cap, upnl - fee)
            net_pnl = loss_delta - entry_fee_part
            cash = max(0.0, cash + loss_delta)
        else:
            net_pnl = upnl - fee - entry_fee_part
            cash += upnl - fee
        total_fees += fee
        closed_pnls.append(net_pnl)

        if ratio >= 0.999:
            side_label = "CLOSE_LONG" if pos["side"] == "LONG" else "CLOSE_SHORT"
        else:
            side_label = "PARTIAL_SHORT" if pos["side"] == "SHORT" else "PARTIAL_LONG"

        trades.append(
            {
                "ts": bar_ts,
                "time": _fmt_ts(bar_ts),
                "side": side_label,
                "price": fill_price,
                "amount": close_qty,
                "cost": gross,
                "fee": fee,
                "pnl": net_pnl,
                "reason": reason,
            }
        )
        if ratio >= 0.999:
            if is_sl and pos["strategy"] == "s2b_exhaustion_short" and s2b_cooldown_ms > 0:
                cooldowns[f"s2b:{symbol}:SHORT"] = bar_ts + s2b_cooldown_ms
            pos = None
        else:
            pos["qty"] = full_qty - close_qty
            pos["entry_fee_share"] = float(pos.get("entry_fee_share") or 0.0) - entry_fee_part
            pos["partial_closed"] = True

    total_steps = max(1, end_idx - start_idx + 1)
    last_reported = -1.0
    for i in range(end_idx + 1):
        if cancel_check is not None and i >= start_idx and i % 32 == 0 and cancel_check():
            raise RuntimeError("BACKTEST_CANCELED")
        bar = candles_15m[i]
        ts = int(bar["ts"])
        bar_close_ts = ts + step_ms
        bar_open = float(bar["open"])
        high = float(bar["high"])
        low = float(bar["low"])
        close = float(bar["close"])

        while oi_ptr < len(oi_sorted) and int(oi_sorted[oi_ptr]["ts"]) <= bar_close_ts:
            oi_vals.append(float(oi_sorted[oi_ptr]["value"]))
            oi_ts.append(int(oi_sorted[oi_ptr]["ts"]))
            oi_ptr += 1
        while ratio_ptr < len(ratio_sorted) and int(ratio_sorted[ratio_ptr]["ts"]) <= bar_close_ts:
            ratio_vals.append(float(ratio_sorted[ratio_ptr]["ratio"]))
            ratio_ts.append(int(ratio_sorted[ratio_ptr]["ts"]))
            ratio_ptr += 1
        while fund_ptr < len(fund_sorted) and int(fund_sorted[fund_ptr]["ts"]) <= bar_close_ts:
            cur_funding_rate = float(fund_sorted[fund_ptr]["rate"])
            if pos is not None and i >= start_idx:
                notional_now = float(pos["qty"]) * close
                fee_amt = notional_now * cur_funding_rate
                delta = -fee_amt if pos["side"] == "LONG" else fee_amt
                cash += delta
                funding_pnl += delta
            fund_ptr += 1

        if i < start_idx:
            continue

        latest_oi = oi_vals[-1] if oi_vals else None
        if pos is not None:
            liq_px = _isolated_liq_price(float(pos["entry_price"]), pos["side"], int(cfg.leverage))
            hit_liq = (pos["side"] == "LONG" and low <= liq_px) or (pos["side"] == "SHORT" and high >= liq_px)
            if hit_liq:
                _close_part(ts, liq_px, 1.0, "触发逐仓强平", True, is_liq=True)
        if pos is not None:
            if latest_oi is not None:
                pos["peak_oi"] = max(float(pos.get("peak_oi") or 0.0), latest_oi)

            prev_peak = float(pos["peak_price"])
            prev_trough = float(pos["trough_price"])
            prev_activated = bool(pos.get("trailing_activated"))

            # 先评估出场再更新当根 K 线极值，避免破坏同根 K 线先后顺序判定
            dec = evaluate_position_exit(
                pos,
                current_price=close,
                now_ms=bar_close_ts,
                current_oi=latest_oi,
                bar_high=high,
                bar_low=low,
                s2_params=p,
            )
            if dec.action == "CLOSE_ALL":
                if dec.reason.startswith("触发") and float(pos["stop_loss"]) > 0:
                    sl_val = float(pos["stop_loss"])
                    exit_raw = min(bar_open, sl_val) if pos["side"] == "LONG" else max(bar_open, sl_val)
                elif "追踪止盈" in dec.reason:
                    if prev_activated:
                        cb = float(pos.get("trailing_callback_pct") or 0.0)
                        trig = (
                            min(bar_open, prev_peak * (1.0 - cb / 100.0))
                            if pos["side"] == "LONG"
                            else max(bar_open, prev_trough * (1.0 + cb / 100.0))
                        )
                        exit_raw = max(low, min(high, trig))
                    else:
                        exit_raw = close
                else:
                    exit_raw = close
                _close_part(ts, exit_raw, 1.0, dec.reason, dec.is_stop_loss)
            elif dec.action == "PARTIAL_CLOSE_50":
                target_px = float(pos["entry_price"]) - p.s2b_partial_r * abs(
                    float(pos["entry_price"]) - float(pos["init_stop_loss"])
                )
                exit_raw = max(low, min(high, min(bar_open, target_px)))
                if dec.new_sl is not None:
                    pos["stop_loss"] = dec.new_sl
                _close_part(ts, exit_raw, dec.close_ratio, dec.reason, False)
                if pos is not None:
                    pos["trough_price"] = min(float(pos["trough_price"]), low)
                    act = float(pos.get("trailing_activation") or 0.0)
                    if act > 0 and pos["trough_price"] <= act:
                        pos["trailing_activated"] = True

            if pos is not None:
                pos["peak_price"] = max(float(pos["peak_price"]), high)
                pos["trough_price"] = min(float(pos["trough_price"]), low)
                act = float(pos.get("trailing_activation") or 0.0)
                if act > 0 and (
                    (pos["side"] == "LONG" and pos["peak_price"] >= act)
                    or (
                        pos["side"] == "SHORT"
                        and (pos["strategy"] != "s2b_exhaustion_short" or pos.get("partial_closed"))
                        and pos["trough_price"] <= act
                    )
                ):
                    pos["trailing_activated"] = True

        equity = cash + _unrealized_pnl(pos, close)
        if enable_drawdown_guard:
            risk_state = evaluate_drawdown_guards(cfg, risk_state, equity, _utc_date(ts))
            if risk_state["kill_switch_triggered"]:
                if pos is not None:
                    _close_part(ts, close, 1.0, "触发峰值最大回撤熔断全平", False)
                risk_state["system_halted"] = True
                equity = cash

        if (
            pos is None
            and not risk_state.get("system_halted")
            and not risk_state.get("daily_breaker_active")
        ):
            sig = None
            if run_2a:
                cand = evaluate_s2a_entry(
                    symbol,
                    candles_15m,
                    oi_vals,
                    ratio_vals,
                    cur_funding_rate,
                    bar_idx=i,
                    atr_series=atr_series,
                    oi_timestamps=oi_ts,
                    ratio_timestamps=ratio_ts,
                    params=p,
                    bar_step_ms=step_ms,
                )
                if cand.action == "OPEN_LONG":
                    sig = cand
                else:
                    reject_counts[_short_reject_label(cand.reason)] += 1
            if sig is None and run_2b:
                base_24h = float(candles_15m[i - bars_24h]["close"])
                chg_24h = ((close - base_24h) / base_24h * 100.0) if base_24h > 0 else 0.0
                qvol_24h = sum(
                    float(c["close"]) * float(c["volume"])
                    for c in candles_15m[i - (bars_24h - 1) : i + 1]
                )
                cand = evaluate_s2b_entry(
                    symbol,
                    candles_15m,
                    oi_vals,
                    ratio_vals,
                    cur_funding_rate,
                    chg_24h,
                    qvol_24h,
                    bar_idx=i,
                    atr_series=atr_series,
                    min_quote_volume=p.min_quote_volume_24h,
                    oi_timestamps=oi_ts,
                    ratio_timestamps=ratio_ts,
                    params=p,
                    bar_step_ms=step_ms,
                )
                if cand.action == "OPEN_SHORT":
                    sig = cand
                else:
                    reject_counts[_short_reject_label(cand.reason)] += 1

            if sig is not None:
                side = "LONG" if sig.action == "OPEN_LONG" else "SHORT"
                cd_key = f"s2b:{symbol}:SHORT"
                ok_cd = (sig.strategy != "s2b_exhaustion_short") or (ts >= int(cooldowns.get(cd_key) or 0))
                ok_fund, _ = check_funding_rate_filter(
                    side,
                    cur_funding_rate,
                    None,
                    bar_close_ts,
                    extreme_negative_rate=short_funding_block_rate,
                )
                if ok_cd and ok_fund:
                    fill_price = _apply_slippage(sig.entry_price, side, True, slip)
                    ok, notional, margin, _ = calc_position_sizing(
                        total_equity=equity,
                        entry_price=fill_price,
                        stop_loss_price=sig.stop_loss,
                        cfg=cfg,
                        available_margin=cash,
                    )
                    if ok:
                        qty = notional / fill_price
                        fee = notional * fee_rate
                        cash -= fee
                        total_fees += fee
                        pos = {
                            "strategy": sig.strategy,
                            "symbol": symbol,
                            "side": side,
                            "entry_price": fill_price,
                            "qty": qty,
                            "margin": margin,
                            "stop_loss": sig.stop_loss,
                            "init_stop_loss": sig.stop_loss,
                            "peak_price": fill_price,
                            "trough_price": fill_price,
                            "entry_fee_share": fee,
                            "opened_at_ms": bar_close_ts,
                            "partial_closed": False,
                            "trailing_activated": False,
                            "trailing_activation": sig.meta.get("trailing_activation", 0.0),
                            "trailing_callback_pct": sig.meta.get("trailing_callback_pct", 0.0),
                            "peak_oi": sig.meta.get("peak_oi", 0.0),
                        }
                        trades.append(
                            {
                                "ts": ts,
                                "time": _fmt_ts(ts),
                                "side": sig.action,
                                "price": fill_price,
                                "amount": qty,
                                "cost": notional,
                                "fee": fee,
                                "pnl": None,
                                "reason": sig.reason,
                            }
                        )

        equity = cash + _unrealized_pnl(pos, close)
        peak_equity = max(peak_equity, equity)
        if peak_equity > 0:
            dd = (peak_equity - equity) / peak_equity * 100.0
            max_drawdown_pct = max(max_drawdown_pct, dd)
        equity_curve.append({"ts": ts, "time": _fmt_ts(ts), "equity": round(equity, 4)})
        if progress_cb is not None:
            pct = (i - start_idx + 1) / total_steps
            if pct - last_reported >= 0.05 or pct >= 1.0:
                last_reported = pct
                progress_cb(pct)

    final_equity = cash + _unrealized_pnl(pos, float(candles_15m[end_idx]["close"]))
    start_t = _fmt_ts(int(candles_15m[start_idx]["ts"]))
    end_t = _fmt_ts(int(candles_15m[end_idx]["ts"]))
    bars = max(0, end_idx - start_idx + 1)
    if trades:
        note = (
            f"区间 {start_t} ~ {end_t} · 评估 {bars} 根 {timeframe} K线 · "
            f"OI {len(oi_sorted)} 条 / 买卖比 {len(ratio_sorted)} 条 · 触发 {len(trades)} 笔成交"
        )
    elif len(oi_sorted) < 4 or len(ratio_sorted) < 3:
        note = (
            f"区间 {start_t} ~ {end_t} · 该合约缺少衍生品历史数据"
            f"（OI {len(oi_sorted)} 条 / 买卖比 {len(ratio_sorted)} 条），无法触发策略二信号"
        )
    else:
        top_reasons = "、".join(f"{k}({v}次)" for k, v in reject_counts.most_common(3))
        note = (
            f"区间 {start_t} ~ {end_t} · 评估 {bars} 根 {timeframe} K线（OI {len(oi_sorted)} 条）未触发信号；"
            f"主要过滤：{top_reasons}。策略二专注高波动异动币，可换波动更大的合约或拉长天数"
        )
    return _finalize_summary(
        symbol=symbol,
        strategy=sub_strategy,
        timeframe=timeframe,
        candles=candles_15m,
        start_idx=start_idx,
        end_idx=end_idx,
        initial_usdt=initial_usdt,
        final_equity=final_equity,
        max_drawdown_pct=max_drawdown_pct,
        total_fees=total_fees,
        funding_pnl=funding_pnl,
        trades=trades,
        equity_curve=equity_curve,
        closed_pnls=closed_pnls,
        open_position=pos,
        oi_points=len(oi_sorted),
        ratio_points=len(ratio_sorted),
        note=note,
    )
