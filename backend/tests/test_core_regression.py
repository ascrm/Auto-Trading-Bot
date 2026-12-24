"""核心策略、风控与回测基线回归单元测试。"""

from __future__ import annotations

import math

from binance_bot.config import BotConfig
from binance_bot.core.backtest import simulate_s1_backtest
from binance_bot.core.risk import (
    calc_position_sizing,
    check_entry_risk,
    check_funding_rate_filter,
    evaluate_drawdown_guards,
)
from binance_bot.core.strategy import (
    calc_adx,
    calc_atr,
    calc_donchian,
    calc_ema,
    evaluate_position_exit,
    evaluate_s1_entry,
)


def _make_trending_candles(count: int = 260, base: float = 100.0) -> list[dict]:
    candles = []
    ts0 = 1_700_000_000_000
    price = base
    for i in range(count):
        step = 0.25 if i < 220 else 1.8
        op = price
        cl = price + step + 0.15 * math.sin(i * 0.7)
        hi = max(op, cl) + 0.8
        lo = min(op, cl) - 0.6
        vol = 1000.0 if i < 225 else 2500.0
        candles.append(
            {
                "ts": ts0 + i * 3600_000,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": vol,
            }
        )
        price = cl
    return candles


def test_core_indicators_alignment() -> None:
    candles = _make_trending_candles(240)
    closes = [c["close"] for c in candles]
    ema = calc_ema(closes, 200)
    atr = calc_atr(candles, 14)
    adx = calc_adx(candles, 14)
    dc_hi, dc_lo = calc_donchian(candles, 20)
    assert len(ema) == len(candles)
    assert ema[198] is None and ema[199] is not None
    assert atr[-1] is not None and atr[-1] > 0
    assert adx[-1] is not None and adx[-1] > 0
    assert dc_hi[19] is None and dc_hi[20] is not None and dc_lo[20] is not None


def test_position_sizing_accounts_for_fee_and_cap() -> None:
    cfg = BotConfig(
        paper_initial_usdt=500.0,
        leverage=3,
        risk_per_trade_pct=2.0,
        max_notional_equity_ratio=0.8,
        fee_rate=0.0005,
    )
    ok, notional, margin, _ = calc_position_sizing(
        total_equity=500.0,
        entry_price=100.0,
        stop_loss_price=98.0,
        cfg=cfg,
        available_margin=500.0,
    )
    assert ok is True
    assert notional <= 400.0
    assert margin + notional * cfg.fee_rate < 500.0


def test_funding_rate_and_concurrency_guards() -> None:
    now_ms = 1_700_000_000_000
    ok_extreme, _ = check_funding_rate_filter("SHORT", -0.0025, now_ms + 7200_000, now_ms)
    assert ok_extreme is False
    ok_soon, _ = check_funding_rate_filter("SHORT", -0.0012, now_ms + 1800_000, now_ms)
    assert ok_soon is False
    ok_long, _ = check_funding_rate_filter("LONG", -0.005, now_ms + 1000, now_ms)
    assert ok_long is True

    cfg = BotConfig(max_concurrent_positions=3)
    full_pos = {"ETHUSDT": {}, "SOLUSDT": {}, "BNBUSDT": {}}
    allowed, _, _, msg = check_entry_risk(
        cfg=cfg,
        risk_state={},
        positions=full_pos,
        symbol="XRPUSDT",
        side="LONG",
        entry_price=1.0,
        stop_loss_price=0.97,
        total_equity=500.0,
        available_margin=300.0,
        now_ms=now_ms,
    )
    assert allowed is False
    assert "上限" in msg


def test_drawdown_breakers() -> None:
    cfg = BotConfig(daily_max_loss_pct=6.0, max_drawdown_pct=20.0)
    st = evaluate_drawdown_guards(
        cfg,
        {"peak_equity": 1000.0, "daily_start_equity": 1000.0, "daily_utc_date": "2026-12-24"},
        total_equity=935.0,
        utc_date_str="2026-12-24",
    )
    assert st["daily_breaker_active"] is True
    assert st["kill_switch_triggered"] is False

    st2 = evaluate_drawdown_guards(cfg, st, total_equity=790.0, utc_date_str="2026-12-24")
    assert st2["kill_switch_triggered"] is True


def test_s2b_trailing_requires_partial_close() -> None:
    pos = {
        "strategy": "s2b_exhaustion_short",
        "side": "SHORT",
        "entry_price": 100.0,
        "stop_loss": 104.0,
        "init_stop_loss": 104.0,
        "trough_price": 93.0,
        "trailing_activation": 94.0,
        "trailing_callback_pct": 2.5,
        "trailing_activated": False,
        "partial_closed": False,
        "opened_at_ms": 1_700_000_000_000,
    }
    dec_before = evaluate_position_exit(pos, 96.0, 1_700_000_060_000, bar_high=96.5, bar_low=92.5)
    assert dec_before.action == "NONE"
    dec_hit = evaluate_position_exit(pos, 96.0, 1_700_000_060_000, bar_high=96.5, bar_low=91.8)
    assert dec_hit.action == "PARTIAL_CLOSE_50"


def test_s1_entry_and_backtest_deterministic() -> None:
    candles = _make_trending_candles(260)
    sig = evaluate_s1_entry("ETHUSDT", candles, enable_short=True, bar_idx=230)
    assert sig.strategy == "s1_donchian"
    cfg = BotConfig(paper_initial_usdt=500.0)
    res1 = simulate_s1_backtest(candles, "ETHUSDT", "1h", 500.0, cfg, enable_short=True)
    res2 = simulate_s1_backtest(candles, "ETHUSDT", "1h", 500.0, cfg, enable_short=True)
    assert res1["summary"] == res2["summary"]
    assert len(res1["equity_curve"]) > 0
    assert "ts" in res1["equity_curve"][0]
