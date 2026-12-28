"""防过拟合核心护栏极简单测：无未来函数、盲测锁箱隔离、AI 防幻觉与实盘退化三级响应。"""

from __future__ import annotations

import copy
import math
import time
from pathlib import Path

from aiohttp import web

from binance_bot.bus.base import BusCommand
from binance_bot.bus.memory_bus import InMemoryBus
from binance_bot.config import BotConfig
from binance_bot.config.settings import EnvSettings
from binance_bot.core.backtest import simulate_s1_backtest
from binance_bot.core.strategy import S1Params
from binance_bot.data.market_store import _KLINE_COLS, _KLINE_SCHEMA, MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.engine.drift_monitor import PerformanceDriftMonitor
from binance_bot.engine.trading_engine import TradingEngine
from binance_bot.optimizer import chat_agent as chat_mod
from binance_bot.optimizer.ai_schemas import AIOptimizationDecision
from binance_bot.optimizer.chat_agent import QuantChatAgent
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.portfolio_sim import precompute_symbol_cache, run_wfa_evaluation
from binance_bot.optimizer.profiles import StrategyProfileStore
from binance_bot.optimizer.search import build_initial_s1_space
from binance_bot.optimizer.validator import HypothesisValidator
from binance_bot.optimizer.vault import HoldoutVaultError, VaultSealedMarketReader, check_holdout_overlap


def _make_candles(count: int = 280) -> list[dict]:
    ts0, price, rows = 1_700_000_000_000, 100.0, []
    for i in range(count):
        if i < 210:
            # 围绕 100 震荡预热，确保突破时偏离 EMA200 < 8 ATR
            cl = 100.0 + 1.2 * math.sin(i * 0.35)
            op = price
            vol = 1000.0
        elif i < 236:
            # 温和放量单边上行触发唐奇安突破与 ADX > 20
            op = price
            cl = price + 0.55
            vol = 2800.0
        else:
            op = price
            cl = price - 0.35
            vol = 1600.0
        rows.append(
            {
                "ts": ts0 + i * 3_600_000,
                "open": op,
                "high": max(op, cl) + 0.6,
                "low": min(op, cl) - 0.6,
                "close": cl,
                "volume": vol,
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


async def test_holdout_overlap_symmetric_blocks_6m_to_24m_reuse_and_atomic_unseal(tmp_path: Path) -> None:
    day_ms = 86_400_000
    t0 = 1_700_000_000_000
    # 6m 盲测 36 天完全落入 24m 盲测 144 天内部，对称重叠率必须为 1.0
    assert check_holdout_overlap(t0, t0 + 144 * day_ms, t0 + 108 * day_ms, t0 + 144 * day_ms) == 1.0

    repo = TradingRepository(db_path=tmp_path / "vault_atomic.db")
    await repo.connect()
    try:
        ledger = OptimizationLedger(repo, artifacts_dir=tmp_path / "artifacts")
        await ledger.create_holdout_audit(
            dataset_fingerprint="fp_atomic",
            session_id="s_atomic",
            strategy="s1_donchian",
            symbols=["ETHUSDT"],
            dev_end_ms=t0,
            holdout_end_ms=t0 + 36 * day_ms,
        )
        await ledger.begin_unseal_holdout_audit("fp_atomic")
        try:
            await ledger.begin_unseal_holdout_audit("fp_atomic")
            raise AssertionError("并发第二次占锁必须抛出 HoldoutVaultError")
        except HoldoutVaultError:
            pass
    finally:
        await repo.close()


def test_wfa_sharpe_consistent_without_downsample_inflation() -> None:
    bars = _make_candles(320)
    ts0 = bars[0]["ts"]
    sym_candles = {"ETHUSDT": bars}
    ts_idx, reg_map, fund_map = precompute_symbol_cache(sym_candles, {"ETHUSDT": []})
    folds = [
        (ts0, ts0 + 210 * 3_600_000, ts0 + 210 * 3_600_000, ts0 + 260 * 3_600_000),
        (ts0 + 50 * 3_600_000, ts0 + 260 * 3_600_000, ts0 + 260 * 3_600_000, ts0 + 310 * 3_600_000),
    ]
    res = run_wfa_evaluation(
        symbol_candles=sym_candles,
        ts_index_map=ts_idx,
        regime_map=reg_map,
        funding_sorted_map=fund_map,
        folds=folds,
        params=S1Params(),
        cfg=BotConfig(paper_initial_usdt=500.0),
        initial_usdt=500.0,
        timeframe="1h",
        compute_stress=False,
    )
    assert len(res["equityCurve"]) == 100
    assert len({p["ts"] for p in res["equityCurve"]}) == 100


async def test_profile_single_active_and_tamper_rejected(tmp_path: Path) -> None:
    repo = TradingRepository(db_path=tmp_path / "prof.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        store = StrategyProfileStore(repo)
        p1 = await store.issue_candidate_profile(
            strategy="s1_donchian",
            session_id="s1",
            trial_id="t1",
            s1_params=S1Params(),
            oos_metrics={},
            holdout_metrics={},
            holdout_stress={},
            dataset_fingerprint="fp1",
        )
        p2 = await store.issue_candidate_profile(
            strategy="s1_donchian",
            session_id="s2",
            trial_id="t2",
            s1_params=S1Params(),
            oos_metrics={},
            holdout_metrics={},
            holdout_stress={},
            dataset_fingerprint="fp2",
        )
        await store.mark_profile_active(p1["profileId"])
        await store.mark_profile_active(p2["profileId"])
        profiles = await store.list_profiles(p2["profileId"])
        active_cnt = sum(1 for item in profiles if item["status"] == "ACTIVE")
        assert active_cnt == 1

        # 篡改参数后引擎指令必须拒绝且不落库
        conn = repo._require_conn()
        await conn.execute(
            "UPDATE strategy_profiles SET params_json = '{\"dc_entry_period\": 99}' WHERE profile_id = ?",
            (p1["profileId"],),
        )
        engine = TradingEngine(env=EnvSettings(run_mode="PAPER"), bus=bus, repository=repo, config=BotConfig())
        reply = await engine._handle_command(
            BusCommand.new("ACTIVATE_PROFILE", {"profileId": p1["profileId"]})
        )
        assert reply.ok is False
        assert reply.error_code == "PROFILE_TAMPERED"
        assert engine.config.active_s1_profile_id != p1["profileId"]
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_drift_monitor_real_slippage_dynamic_equity_and_reset_watermark(tmp_path: Path) -> None:
    repo = TradingRepository(db_path=tmp_path / "drift_v2.db")
    bus = InMemoryBus()
    await repo.connect()
    await bus.connect()
    try:
        now_ms = int(time.time() * 1000)
        await repo.add_equity_snapshot(
            mode="LIVE",
            wallet_balance=1500.0,
            available_balance=1500.0,
            used_margin=0.0,
            unrealized_pnl=0.0,
            total_equity=1500.0,
            ts_ms=now_ms - 10_000,
        )
        await repo.create_order(
            client_order_id="slip_ord_1",
            symbol="ETHUSDT",
            side="OPEN_LONG",
            order_type="MARKET",
            price=2020.0,
            signal_price=2000.0,
            quantity=0.1,
            filled_qty=0.1,
            status="FILLED",
            strategy="s1_donchian",
            mode="LIVE",
            ts_ms=now_ms - 5_000,
        )
        await repo.add_fill(
            order_id=1,
            client_order_id="slip_ord_1",
            symbol="ETHUSDT",
            side="OPEN_LONG",
            price=2020.0,
            quantity=0.1,
            quote_amount=202.0,
            fee=0.1,
            strategy="s1_donchian",
            mode="LIVE",
            ts_ms=now_ms - 4_000,
        )
        await repo.add_closed_pnl(
            symbol="ETHUSDT",
            side="LONG",
            strategy="s1_donchian",
            open_ts_ms=now_ms - 4_000,
            close_ts_ms=now_ms - 3_000,
            entry_price=2000.0,
            exit_price=1900.0,
            quantity=1.0,
            gross_pnl=-100.0,
            fee_total=1.0,
            net_pnl=-101.0,
            return_pct=-6.7,
            mode="LIVE",
        )
        mon = PerformanceDriftMonitor(mode="LIVE", repo=repo, bus=bus)
        await mon.load_state()
        res = await mon.evaluate_once()
        # 真实 1.0% 滑点必须被检出；1500U 账户回撤 ~6.3% 不应误触发 500U 口径下的 L3 停策略
        assert abs(res["metrics"]["avgSlippageRate"] - 0.01) < 1e-4
        assert res["metrics"]["strategyDrawdownPct"] < 10.0
        assert res["level"] != "PAUSED"

        await mon.reset()
        after_reset = await mon.evaluate_once()
        assert after_reset["level"] == "NORMAL"
        assert after_reset["metrics"]["sampleTrades"] == 0
    finally:
        await bus.close()
        await repo.close()


async def test_backtest_drawdown_guard_disabled_and_sse_utf8_multibyte_stream(tmp_path: Path, monkeypatch) -> None:
    cfg = BotConfig(paper_initial_usdt=500.0, leverage=3)
    bars = _make_candles(260)
    res = simulate_s1_backtest(
        bars, "ETHUSDT", "1h", 500.0, cfg, enable_drawdown_guard=False
    )
    assert res["summary"]["bar_count"] > 0

    raw_bytes = 'data: {"choices":[{"delta":{"content":"量化审计中"}}]}\n\ndata: [DONE]\n\n'.encode()
    split_at = raw_bytes.index("量".encode()) + 1

    async def _sse_handler(_request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(_request)
        await resp.write(raw_bytes[:split_at])
        await resp.write(raw_bytes[split_at:])
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/v1/chat/completions", _sse_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    repo = TradingRepository(db_path=tmp_path / "sse_utf8.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        monkeypatch.setattr(
            chat_mod,
            "load_env_settings",
            lambda: EnvSettings(
                opt_llm_base_url=f"http://127.0.0.1:{port}/v1",
                opt_llm_api_key="test_key",
                opt_llm_model="mock-model",
            ),
        )
        agent = QuantChatAgent(repo, bus)
        chunks: list[str] = []
        async for evt_name, evt_data in agent.stream_chat(thread_id=None, message="测试中文"):
            if evt_name == "delta":
                chunks.append(str(evt_data["text"]))
        assert "".join(chunks) == "量化审计中"
    finally:
        await runner.cleanup()
        await bus.close()
        await repo.close()
