"""防过拟合核心护栏极简单测：无未来函数、盲测锁箱隔离、AI 防幻觉与实盘退化三级响应。"""

from __future__ import annotations

import copy
import math
from pathlib import Path

from binance_bot.bus.memory_bus import InMemoryBus
from binance_bot.config import BotConfig
from binance_bot.core.backtest import simulate_s1_backtest
from binance_bot.data.market_store import MarketDataStore, _KLINE_COLS, _KLINE_SCHEMA
from binance_bot.data.repository import TradingRepository
from binance_bot.engine.drift_monitor import PerformanceDriftMonitor
from binance_bot.optimizer.ai_schemas import AIOptimizationDecision
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.search import build_initial_s1_space
from binance_bot.optimizer.validator import HypothesisValidator
from binance_bot.optimizer.vault import VaultSealedMarketReader


def _make_candles(count: int = 280) -> list[dict]:
    ts0, price, rows = 1_700_000_000_000, 100.0, []
    for i in range(count):
        step = 0.25 if i < 215 else (2.4 if i < 235 else -0.6)
        op, cl = price, price + step + 0.12 * math.sin(i * 0.7)
        rows.append(
            {
                "ts": ts0 + i * 3_600_000,
                "open": op,
                "high": max(op, cl) + 0.7,
                "low": min(op, cl) - 0.5,
                "close": cl,
                "volume": 1000.0 if i < 215 else 2800.0,
            }
        )
        price = cl
    return rows


def test_next_open_no_lookahead() -> None:
    cfg = BotConfig(paper_initial_usdt=500.0, leverage=3, fee_rate=0.0005, slippage_rate=0.001)
    base_bars = _make_candles(280)
    mutated = copy.deepcopy(base_bars)
    cutoff_idx = 240
    cutoff_ts = base_bars[cutoff_idx]["ts"]
    for bar in mutated[cutoff_idx + 1 :]:
        bar["open"] *= 10.0
        bar["high"] *= 10.0
        bar["low"] *= 0.1
        bar["close"] *= 10.0

    r1 = simulate_s1_backtest(base_bars, "ETHUSDT", "1h", 500.0, cfg, execution_model="next_open")
    r2 = simulate_s1_backtest(mutated, "ETHUSDT", "1h", 500.0, cfg, execution_model="next_open")
    early1 = [t for t in r1["trades"] if int(t["ts"]) <= cutoff_ts]
    early2 = [t for t in r2["trades"] if int(t["ts"]) <= cutoff_ts]
    assert early1 and early1 == early2


async def test_vault_sealed_reader_and_single_unseal(tmp_path: Path) -> None:
    store = MarketDataStore(market_dir=tmp_path / "market")
    bars = _make_candles(240)
    base_dir = store._dir("klines_futures", "ETHUSDT", "1h")
    store._write_monthly_parquet(base_dir, bars, _KLINE_SCHEMA, _KLINE_COLS)
    dev_end = bars[190]["ts"]

    dev_reader = VaultSealedMarketReader(store, dev_end, mode="DEV")
    loaded = dev_reader.load_klines("ETHUSDT", "1h", bars[0]["ts"], bars[-1]["ts"], market="futures")
    assert loaded and all(int(b["ts"]) <= dev_end for b in loaded)

    repo = TradingRepository(db_path=tmp_path / "test.db")
    await repo.connect()
    try:
        ledger = OptimizationLedger(repo, artifacts_dir=tmp_path / "artifacts")
        await ledger.create_holdout_audit(
            dataset_fingerprint="fp_1",
            session_id="s1",
            strategy="s1_donchian",
            symbols=["ETHUSDT"],
            dev_end_ms=dev_end,
            holdout_end_ms=bars[-1]["ts"],
        )
        await ledger.consume_holdout_audit(
            dataset_fingerprint="fp_1",
            candidate_trial_id="t1",
            candidate_params={"adx_threshold": 22},
            holdout_metrics={"totalReturnPct": 5.0},
            holdout_stress={},
            holdout_equity=[],
            passed=True,
            reject_reasons=[],
        )
        try:
            await ledger.consume_holdout_audit(
                dataset_fingerprint="fp_1",
                candidate_trial_id="t1",
                candidate_params={},
                holdout_metrics={},
                holdout_stress={},
                holdout_equity=[],
                passed=True,
                reject_reasons=[],
            )
            raise AssertionError("应禁止二次解封")
        except RuntimeError:
            pass

        try:
            await ledger.create_holdout_audit(
                dataset_fingerprint="fp_2",
                session_id="s2",
                strategy="s1_donchian",
                symbols=["ETHUSDT"],
                dev_end_ms=dev_end,
                holdout_end_ms=bars[-1]["ts"],
            )
            raise AssertionError("应拦截重叠超过50%的盲测区间")
        except ValueError:
            pass
    finally:
        await repo.close()


async def test_ai_validator_blocks_redlines(tmp_path: Path) -> None:
    repo = TradingRepository(db_path=tmp_path / "val.db")
    await repo.connect()
    try:
        ledger = OptimizationLedger(repo, artifacts_dir=tmp_path / "artifacts")
        await ledger.save_trial(
            {
                "trialId": "t0",
                "sessionId": "s1",
                "roundIndex": 0,
                "params": {"adx_threshold": 20},
                "oosMetrics": {"totalReturnPct": 12.0, "maxDrawdownPct": 14.0},
                "regimeAttribution": [{"regime": "SIDEWAYS", "lossSharePct": 60.0}],
            }
        )
        space = build_initial_s1_space()
        bad = AIOptimizationDecision(
            round_id=0,
            action="REFINE_SEARCH_SPACE",
            diagnosis_summary="测试拦截越权风控修改、伪造交易ID以及单点越界区间建议",
            overfitting_risk_score=0.5,
            loss_attribution=[
                {"root_cause": "横盘震荡阶段假突破止损过多", "affected_regime_or_symbol": "SIDEWAYS", "loss_share_pct": 60.0, "supporting_evidence_ids": ["E1"]}
            ],
            evidence_refs=[
                {"ref_id": "E1", "ref_type": "REGIME_STAT", "trial_id": "t0", "metric_or_field": "SIDEWAYS.lossSharePct", "observed_value": 60.0},
                {"ref_id": "E2", "ref_type": "TRADE_ID", "trial_id": "t0", "trade_id": "fake_999", "metric_or_field": "net_pnl", "observed_value": -10.0},
            ],
            search_space_adjustment=[
                {"param_name": "leverage", "new_min": 5, "new_max": 10, "hypothesis": "尝试放大杠杆提高收益但属于严重违规行为", "supporting_evidence_ids": ["E1"]},
                {"param_name": "adx_threshold", "new_min": 22, "new_max": 22, "hypothesis": "输出单点值且与规范不符应被拒单", "supporting_evidence_ids": ["E1"]},
            ],
        )
        ok, errs, _ = await HypothesisValidator.validate(bad, session_id="s1", current_space=space, ledger=ledger)
        assert ok is False
        assert any("fake_999" in e for e in errs)
        assert any("leverage" in e for e in errs)
        assert any("单点直出" in e for e in errs)
    finally:
        await repo.close()


async def test_drift_monitor_l1_l2_l3_transitions(tmp_path: Path) -> None:
    repo = TradingRepository(db_path=tmp_path / "drift.db")
    bus = InMemoryBus()
    await repo.connect()
    await bus.connect()
    paused: list[str] = []

    async def _on_pause(strat: str) -> None:
        paused.append(strat)

    try:
        mon = PerformanceDriftMonitor(
            mode="PAPER",
            repo=repo,
            bus=bus,
            baseline={"expectancyR": 0.2, "stdR": 1.0, "profitFactor": 1.3, "maxConsecutiveLosses": 5, "assumedSlippageRate": 0.001},
            on_pause_strategy=_on_pause,
        )
        await mon.load_state()
        for i in range(6):
            await repo.add_closed_pnl(
                symbol="ETHUSDT", side="LONG", strategy="s1_donchian",
                open_ts_ms=1000 + i * 1000, close_ts_ms=2000 + i * 1000,
                entry_price=100.0, exit_price=98.0, quantity=1.0,
                gross_pnl=-2.0, fee_total=0.1, net_pnl=-2.1, return_pct=-2.1, mode="PAPER",
            )
        assert (await mon.evaluate_once())["level"] == "WARN" and mon.risk_scale == 1.0

        await repo.add_closed_pnl(
            symbol="ETHUSDT", side="LONG", strategy="s1_donchian",
            open_ts_ms=8000, close_ts_ms=9000, entry_price=100.0, exit_price=98.0,
            quantity=1.0, gross_pnl=-2.0, fee_total=0.1, net_pnl=-2.1, return_pct=-2.1, mode="PAPER",
        )
        s_l2 = await mon.evaluate_once()
        assert s_l2["level"] == "REDUCED_RISK" and mon.risk_scale == 0.5

        for j in range(3):
            await repo.add_closed_pnl(
                symbol="ETHUSDT", side="LONG", strategy="s1_donchian",
                open_ts_ms=10000 + j * 1000, close_ts_ms=11000 + j * 1000,
                entry_price=100.0, exit_price=98.0, quantity=1.0,
                gross_pnl=-2.0, fee_total=0.1, net_pnl=-2.1, return_pct=-2.1, mode="PAPER",
            )
        s_l3 = await mon.evaluate_once()
        assert s_l3["level"] == "PAUSED" and mon.risk_scale == 0.0 and paused == ["s1_donchian"]
    finally:
        await bus.close()
        await repo.close()
