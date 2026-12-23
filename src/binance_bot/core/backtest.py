from datetime import datetime

from binance_bot.core.strategy import calc_ema


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d %H:%M")


def simulate_ema_backtest(
    candles: list[dict],
    symbol: str,
    timeframe: str,
    fast_period: int,
    slow_period: int,
    initial_usdt: float,
    order_usdt: float,
    stop_loss_pct: float,
    take_profit_pct: float,
    fee_rate: float,
) -> dict:
    """基于历史 K 线序列纯内存模拟现货双均线策略表现。"""
    if fast_period < 2 or slow_period > 200 or fast_period >= slow_period:
        raise ValueError("均线周期须满足 2 <= 快线 < 慢线 <= 200")
    if initial_usdt < 10.0 or order_usdt < 10.0:
        raise ValueError("初始资金与单笔金额不能低于 10 USDT")
    if len(candles) < slow_period + 5:
        raise ValueError("历史 K 线数量不足，无法完成回测")

    closes = [float(c["close"]) for c in candles]
    fast_series = calc_ema(closes, fast_period)
    slow_series = calc_ema(closes, slow_period)

    cash = float(initial_usdt)
    qty = 0.0
    entry_price = 0.0
    entry_cost = 0.0
    peak_equity = cash
    max_drawdown_pct = 0.0
    total_fees = 0.0
    win_trades = 0
    loss_trades = 0
    trades: list[dict] = []
    equity_curve: list[dict] = []

    start_idx = slow_period + 1
    end_idx = len(candles) - 2
    base_price = closes[start_idx]

    for i in range(start_idx, end_idx + 1):
        bar = candles[i]
        price = float(bar["close"])
        ts = int(bar["ts"])
        prev_fast = fast_series[i - 1]
        prev_slow = slow_series[i - 1]
        curr_fast = fast_series[i]
        curr_slow = slow_series[i]

        if (
            prev_fast is not None
            and prev_slow is not None
            and curr_fast is not None
            and curr_slow is not None
        ):
            if qty > 0:
                pnl_pct = (price - entry_price) / entry_price * 100.0 if entry_price > 0 else 0.0
                sell_reason = None
                if stop_loss_pct > 0 and pnl_pct <= -stop_loss_pct:
                    sell_reason = f"止损 ({pnl_pct:.2f}%)"
                elif take_profit_pct > 0 and pnl_pct >= take_profit_pct:
                    sell_reason = f"止盈 (+{pnl_pct:.2f}%)"
                elif prev_fast >= prev_slow and curr_fast < curr_slow:
                    sell_reason = "均线死叉"

                if sell_reason:
                    gross = qty * price
                    fee = gross * fee_rate
                    net = gross - fee
                    realized_pnl = net - entry_cost
                    total_fees += fee
                    cash += net
                    if realized_pnl >= 0:
                        win_trades += 1
                    else:
                        loss_trades += 1
                    trades.append(
                        {
                            "time": _fmt_ts(ts),
                            "side": "SELL",
                            "price": price,
                            "amount": qty,
                            "cost": gross,
                            "fee": fee,
                            "pnl": realized_pnl,
                            "reason": sell_reason,
                        }
                    )
                    qty = 0.0
                    entry_price = 0.0
                    entry_cost = 0.0
            else:
                if prev_fast <= prev_slow and curr_fast > curr_slow:
                    spend = min(cash, float(order_usdt))
                    if spend >= 10.0 and price > 0:
                        fee = spend * fee_rate
                        bought_qty = (spend - fee) / price
                        cash -= spend
                        qty = bought_qty
                        entry_price = price
                        entry_cost = spend
                        total_fees += fee
                        trades.append(
                            {
                                "time": _fmt_ts(ts),
                                "side": "BUY",
                                "price": price,
                                "amount": bought_qty,
                                "cost": spend,
                                "fee": fee,
                                "pnl": None,
                                "reason": "均线金叉",
                            }
                        )

        equity = cash + qty * price
        if equity > peak_equity:
            peak_equity = equity
        if peak_equity > 0:
            dd = (peak_equity - equity) / peak_equity * 100.0
            if dd > max_drawdown_pct:
                max_drawdown_pct = dd

        equity_curve.append({"time": _fmt_ts(ts), "equity": round(equity, 4)})

    final_price = float(candles[end_idx]["close"])
    final_equity = cash + qty * final_price
    total_return_pct = (final_equity - initial_usdt) / initial_usdt * 100.0
    buy_and_hold_pct = (final_price - base_price) / base_price * 100.0 if base_price > 0 else 0.0
    closed_trades = win_trades + loss_trades
    win_rate_pct = (win_trades / closed_trades * 100.0) if closed_trades > 0 else 0.0

    return {
        "summary": {
            "symbol": symbol,
            "timeframe": timeframe,
            "bar_count": end_idx - start_idx + 1,
            "start_time": _fmt_ts(int(candles[start_idx]["ts"])),
            "end_time": _fmt_ts(int(candles[end_idx]["ts"])),
            "initial_usdt": round(initial_usdt, 2),
            "final_equity": round(final_equity, 2),
            "total_return_pct": round(total_return_pct, 2),
            "buy_and_hold_pct": round(buy_and_hold_pct, 2),
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "win_rate_pct": round(win_rate_pct, 2),
            "trade_count": len(trades),
            "closed_trades": closed_trades,
            "win_trades": win_trades,
            "loss_trades": loss_trades,
            "total_fees": round(total_fees, 4),
            "open_position_qty": round(qty, 8),
        },
        "equity_curve": equity_curve,
        "trades": list(reversed(trades)),
    }
