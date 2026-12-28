"""优化闭环编排器（数据切分 -> WFA 搜索 -> 高原检验 -> AI 诊断 -> 门禁 -> 一次性盲测解封）。"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import aiohttp
from redis.exceptions import RedisError

from binance_bot.bus.base import PUB_OPTIMIZER, BusAdapter
from binance_bot.config.settings import BotConfig, load_config, load_env_settings, to_binance_symbol
from binance_bot.core.strategy import S1Params
from binance_bot.data.market_store import TIMEFRAME_MS, MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.logging_setup import get_logger
from binance_bot.optimizer.ai_advisor import AIOptimizerAdvisor
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.portfolio_sim import (
    build_wfa_folds,
    compute_ex_top5_stress,
    precompute_symbol_cache,
    run_wfa_evaluation,
    simulate_s1_portfolio,
)
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.scoring import (
    PromotionGate,
    compute_plateau_score,
    compute_single_utility,
    evaluate_hard_gate,
    generate_neighbors,
)
from binance_bot.optimizer.search import (
    S1_PARAM_SPECS,
    apply_search_space_override,
    build_initial_s1_space,
    build_s1_params,
    clone_space,
    sample_candidates,
    space_is_converged,
)
from binance_bot.optimizer.vault import (
    DatasetSplitter,
    HoldoutVaultError,
    RiskInvariantGuard,
    VaultSealedMarketReader,
)


def _fmt_date(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d")


class OptimizerManager:
    """网关侧托管的异步防过拟合优化会话管理器。"""

    def __init__(
        self,
        *,
        bus: BusAdapter,
        rest: BinanceRestClient,
        store: MarketDataStore,
        repo: TradingRepository,
        profile_store: StrategyProfileStore | None = None,
    ) -> None:
        self.bus = bus
        self.rest = rest
        self.store = store
        self.repo = repo
        self.ledger = OptimizationLedger(repo)
        self.profile_store = profile_store or StrategyProfileStore(repo)
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._live_progress: dict[str, dict[str, Any]] = {}
        self._logger = get_logger("optimizer.orchestrator")

    def get_live_progress(self, session_id: str) -> dict[str, Any] | None:
        snap = self._live_progress.get(session_id)
        return dict(snap) if snap is not None else None

    async def resolve_active_s1_params(self, cfg: BotConfig) -> tuple[dict[str, Any], str]:
        active_id = (cfg.active_s1_profile_id or "").strip()
        active_params = asdict(S1Params())
        if not active_id:
            return active_params, "DEFAULT"
        try:
            prof = await self.profile_store.load_and_verify_profile(active_id)
            merged = dict(active_params)
            for k, v in (prof.get("params") or {}).items():
                if k in merged:
                    merged[k] = v
            return merged, f"VERIFIED:{active_id}"
        except ProfileTamperedError as exc:
            return active_params, f"TAMPERED:{exc}"
        except FileNotFoundError:
            return active_params, f"MISSING:{active_id}"

    async def get_meta(self, cfg: BotConfig) -> dict[str, Any]:
        active_params, status = await self.resolve_active_s1_params(cfg)
        return {
            "strategy": "s1_donchian",
            "tunableParamSpecs": build_initial_s1_space(),
            "lockedRiskInvariants": RiskInvariantGuard.locked_dict(),
            "activeS1ProfileId": (cfg.active_s1_profile_id or "").strip(),
            "activeS1ProfileStatus": status,
            "activeS1Params": active_params,
            "defaultPool": list(cfg.s1_pool or []),
        }

    async def shutdown(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._cancel_events.clear()
        self._live_progress.clear()

    async def _publish(
        self,
        session_id: str,
        *,
        status: str,
        round_index: int,
        max_rounds: int,
        progress: int,
        stage: str,
        best_score: float | None = None,
        best_trial_id: str = "",
    ) -> None:
        payload = {
            "sessionId": session_id,
            "status": status,
            "roundIndex": round_index,
            "maxRounds": max_rounds,
            "progress": max(0, min(100, int(progress))),
            "stage": stage,
            "bestScore": best_score,
            "bestTrialId": best_trial_id,
            "ts": int(time.time() * 1000),
        }
        if status == "RUNNING":
            self._live_progress[session_id] = dict(payload)
        else:
            self._live_progress.pop(session_id, None)
        try:
            await self.bus.publish(PUB_OPTIMIZER, payload)
        except (OSError, RuntimeError, RedisError) as exc:
            self._logger.debug("publish_optimizer_progress_failed", error=str(exc))

    async def cancel_session(self, session_id: str) -> bool:
        ev = self._cancel_events.get(session_id)
        if ev is None:
            return False
        ev.set()
        task = self._tasks.get(session_id)
        if task is not None:
            task.cancel()
        self._live_progress.pop(session_id, None)
        await self.ledger.update_session(session_id, status="CANCELED", error_message="用户手动取消")
        await self._publish(session_id, status="CANCELED", round_index=0, max_rounds=0, progress=0, stage="已取消")
        return True

    async def start_session(self, req: dict[str, Any], base_cfg: BotConfig | None = None) -> dict[str, Any]:
        cfg = base_cfg or await self.repo.ensure_bot_config_seeded(await asyncio.to_thread(load_config))
        strategy = str(req.get("strategy") or "s1_donchian")
        if strategy != "s1_donchian":
            raise ValueError("首期仅支持 s1_donchian 策略优化（S2 待接入 6~12 个月历史归档 metrics 后开放）")

        timeframe = str(req.get("timeframe") or "1h")
        if timeframe != "1h":
            raise ValueError("首期 s1_donchian 优化固定使用 1h 周期")

        raw_symbols = req.get("symbols") or list(cfg.s1_pool[:8])
        symbols = sorted({to_binance_symbol(str(s)) for s in raw_symbols if str(s).strip()})
        if len(symbols) < 3:
            raise ValueError("防过拟合要求跨币池验证，请至少选择 3 个永续合约标的")

        lookback_months = max(6, min(int(req.get("lookbackMonths") or 12), 24))
        max_rounds = max(1, min(int(req.get("maxRounds") or 4), 5))
        trials_per_round = max(8, min(int(req.get("trialsPerRound") or 24), 60))
        is_days = max(30, min(int(req.get("isDays") or 90), 180))
        oos_days = max(14, min(int(req.get("oosDays") or 30), 60))
        min_oos_trades = max(20, min(int(req.get("minOosTrades") or 80), 200))
        use_ai = bool(req.get("useAi", True))
        enable_short = bool(req.get("enableShort", cfg.s1_enable_short))
        initial_usdt = max(100.0, float(req.get("initialUsdt") or cfg.paper_initial_usdt or 500.0))
        thread_id = str(req.get("threadId") or "").strip()

        raw_override = req.get("searchSpaceOverride")
        try:
            merged_space, space_diffs = apply_search_space_override(build_initial_s1_space(), raw_override)
        except TypeError as exc:
            raise ValueError(str(exc)) from exc
        clean_override = (
            {d["param"]: {"min": d["min"], "max": d["max"]} for d in space_diffs}
            if space_diffs
            else {}
        )

        now_ms = int(time.time() * 1000)
        step_ms = TIMEFRAME_MS[timeframe]
        end_ms = (now_ms // step_ms) * step_ms - step_ms
        start_ms = end_ms - lookback_months * 30 * 86_400_000

        split_spec = DatasetSplitter.split(
            strategy=strategy,
            symbols=symbols,
            timeframe=timeframe,
            start_ms=start_ms,
            end_ms=end_ms,
            holdout_ratio=0.20,
            warmup_bars=210,
        )

        session_id = f"opt_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}_{uuid.uuid4().hex[:6]}"
        session_cfg = {
            "symbols": symbols,
            "lookbackMonths": lookback_months,
            "maxRounds": max_rounds,
            "trialsPerRound": trials_per_round,
            "isDays": is_days,
            "oosDays": oos_days,
            "minOosTrades": min_oos_trades,
            "useAi": use_ai,
            "enableShort": enable_short,
            "initialUsdt": initial_usdt,
            "searchSpaceOverride": clean_override,
            "threadId": thread_id,
            "lockedRisk": RiskInvariantGuard.locked_dict(),
        }

        # 先检查盲测区间防重叠锁并建封，杜绝反复偷看同一历史盲测段
        await self.ledger.create_holdout_audit(
            dataset_fingerprint=split_spec.dataset_fingerprint,
            session_id=session_id,
            strategy=strategy,
            symbols=symbols,
            dev_end_ms=split_spec.dev_end_ms,
            holdout_end_ms=split_spec.holdout_end_ms,
        )
        await self.ledger.create_session(
            session_id=session_id,
            strategy=strategy,
            timeframe=timeframe,
            symbols=symbols,
            config=session_cfg,
            dataset_fingerprint=split_spec.dataset_fingerprint,
            dev_start_ms=split_spec.start_ms,
            dev_end_ms=split_spec.dev_end_ms,
            holdout_end_ms=split_spec.holdout_end_ms,
            max_rounds=max_rounds,
        )

        if thread_id:
            try:
                await self.repo.link_session_to_chat_thread(
                    thread_id,
                    session_id,
                    append_card=True,
                    card_type="session_launched",
                    summary=f"已启动优化会话 {session_id}",
                )
            except ValueError as exc:
                self._logger.debug("link_session_to_thread_skipped", thread_id=thread_id, error=str(exc))

        self._live_progress[session_id] = {
            "sessionId": session_id,
            "status": "RUNNING",
            "roundIndex": 0,
            "maxRounds": max_rounds,
            "progress": 1,
            "stage": "任务已入队，准备拉取行情...",
            "bestScore": None,
            "bestTrialId": "",
            "ts": int(time.time() * 1000),
        }

        cancel_ev = threading.Event()
        self._cancel_events[session_id] = cancel_ev
        task = asyncio.create_task(
            self._run_session_loop(session_id, split_spec, session_cfg, cfg, cancel_ev),
            name=f"opt-{session_id}",
        )
        self._tasks[session_id] = task
        return {
            "sessionId": session_id,
            "status": "RUNNING",
            "datasetFingerprint": split_spec.dataset_fingerprint,
            "symbols": symbols,
            "maxRounds": max_rounds,
            "searchSpace": merged_space,
        }

    async def _sync_pool_data(
        self,
        symbols: list[str],
        timeframe: str,
        start_ms: int,
        end_ms: int,
        session_id: str,
        max_rounds: int,
    ) -> list[str]:
        ready: list[str] = []
        for idx, sym in enumerate(symbols):
            pct = 4 + int((idx / max(1, len(symbols))) * 12)
            await self._publish(
                session_id,
                status="RUNNING",
                round_index=0,
                max_rounds=max_rounds,
                progress=pct,
                stage=f"增量同步历史数据 ({idx + 1}/{len(symbols)}): {sym}",
            )
            try:
                bars = await self.store.sync_klines(self.rest, sym, timeframe, start_ms, end_ms, market="futures")
                if len(bars) >= 300:
                    try:
                        await self.store.sync_derivatives(self.rest, sym, start_ms, end_ms)
                    except (aiohttp.ClientError, TimeoutError, RuntimeError, OSError):
                        pass
                    ready.append(sym)
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                self._logger.warning("optimizer_sync_symbol_failed", symbol=sym, error=str(exc))
        return ready

    def _build_ai_context(
        self,
        *,
        session_id: str,
        symbols: list[str],
        split_spec: Any,
        round_index: int,
        max_rounds: int,
        current_space: dict[str, dict[str, Any]],
        best_trial: dict[str, Any],
        worst_trades: list[dict[str, Any]],
        round_history: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "sessionMeta": {
                "sessionId": session_id,
                "strategy": split_spec.strategy,
                "timeframe": split_spec.timeframe,
                "symbols": symbols,
                "devPeriod": {
                    "start": _fmt_date(split_spec.start_ms),
                    "end": _fmt_date(split_spec.dev_end_ms),
                    "holdoutStatus": "SEALED",
                },
                "roundIndex": round_index,
                "maxRounds": max_rounds,
            },
            "lockedRiskInvariants": RiskInvariantGuard.locked_dict(),
            "currentSearchSpace": current_space,
            "bestCandidate": {
                "trialId": best_trial["trialId"],
                "params": best_trial["params"],
                "compositeScore": best_trial.get("compositeScore"),
                "plateauScore": best_trial.get("plateauScore"),
                "singleScore": best_trial.get("singleScore"),
                "isMetrics": best_trial.get("isMetrics") or {},
                "oosMetrics": best_trial.get("oosMetrics") or {},
                "costBreakdownOos": best_trial.get("costBreakdown") or {},
                "stressTestsOos": best_trial.get("stress") or {},
            },
            "regimeAttributionOos": best_trial.get("regimeAttribution") or [],
            "symbolSummaryOos": (best_trial.get("symbolBreakdown") or [])[:15],
            "worstTradesPreviewOos": worst_trades[:8],
            "neighborhoodSummary": {
                k: v
                for k, v in (best_trial.get("neighborhood") or {}).items()
                if k != "points"
            },
            "roundHistory": round_history,
        }

    async def _run_session_loop(
        self,
        session_id: str,
        split_spec: Any,
        session_cfg: dict[str, Any],
        base_cfg: BotConfig,
        cancel_ev: threading.Event,
    ) -> None:
        max_rounds = int(session_cfg["maxRounds"])
        trials_per_round = int(session_cfg["trialsPerRound"])
        is_days = int(session_cfg["isDays"])
        oos_days = int(session_cfg["oosDays"])
        min_oos_trades = int(session_cfg["minOosTrades"])
        enable_short = bool(session_cfg["enableShort"])
        initial_usdt = float(session_cfg["initialUsdt"])
        use_ai = bool(session_cfg["useAi"])

        try:
            ready_symbols = await self._sync_pool_data(
                list(split_spec.symbols),
                split_spec.timeframe,
                split_spec.start_ms - split_spec.warmup_ms,
                split_spec.holdout_end_ms,
                session_id,
                max_rounds,
            )
            if len(ready_symbols) < 3:
                raise ValueError(f"有效历史数据币种不足 3 个（仅 {len(ready_symbols)} 个），中止优化")

            # 物理防泄露：所有 WFA / 高原 / AI 阶段强制通过 mode="DEV" 读取网关并在线程中读盘
            dev_reader = VaultSealedMarketReader(self.store, split_spec.dev_end_ms, mode="DEV")

            def _load_dev_data() -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
                candles_map: dict[str, list[dict[str, Any]]] = {}
                funding_map: dict[str, list[dict[str, Any]]] = {}
                for sym in ready_symbols:
                    candles_map[sym] = dev_reader.load_klines(
                        sym,
                        split_spec.timeframe,
                        split_spec.start_ms - split_spec.warmup_ms,
                        split_spec.dev_end_ms,
                        market="futures",
                    )
                    _, _, f_hist = dev_reader.load_derivatives(
                        sym,
                        split_spec.start_ms - split_spec.warmup_ms,
                        split_spec.dev_end_ms,
                    )
                    funding_map[sym] = f_hist
                return candles_map, funding_map

            sym_candles, sym_funding = await asyncio.to_thread(_load_dev_data)

            ts_index_map, regime_map, funding_sorted_map = await asyncio.to_thread(
                precompute_symbol_cache, sym_candles, sym_funding
            )
            folds = build_wfa_folds(
                split_spec.start_ms,
                split_spec.dev_end_ms,
                is_days=is_days,
                oos_days=oos_days,
                step_days=oos_days,
                warmup_ms=split_spec.warmup_ms,
            )
            if not folds:
                raise ValueError("无法切分有效的 WFA 滚动窗口，请拉长历史回溯月数")

            eff_cfg = RiskInvariantGuard.enforce(base_cfg, slippage_rate=0.0010)
            current_space, _ = apply_search_space_override(
                build_initial_s1_space(), session_cfg.get("searchSpaceOverride")
            )
            all_evaluated: list[dict[str, Any]] = []
            global_best: dict[str, Any] | None = None
            prev_best_score: float | None = None
            stagnant_rounds = 0

            env = await asyncio.to_thread(load_env_settings)
            advisor = AIOptimizerAdvisor(env, self.ledger)

            for r_idx in range(max_rounds):
                if cancel_ev.is_set():
                    raise RuntimeError("OPTIMIZER_CANCELED")
                await self.ledger.update_session(session_id, current_round=r_idx)
                base_pct = 18 + int((r_idx / max_rounds) * 70)

                candidates = sample_candidates(
                    current_space,
                    trials_per_round,
                    seed=100 + r_idx * 31,
                    past_trials=all_evaluated,
                )
                if r_idx == 0:
                    default_p = {k: spec["default"] for k, spec in S1_PARAM_SPECS.items()}
                    in_space = all(
                        float(current_space[k]["min"]) <= float(default_p[k]) <= float(current_space[k]["max"])
                        for k in current_space
                    )
                    default_key = tuple(round(float(default_p[k]), 6) for k in sorted(current_space))
                    existing_keys = {
                        tuple(round(float(c[k]), 6) for k in sorted(current_space))
                        for c in candidates
                        if all(k in c for k in current_space)
                    }
                    if in_space and default_key not in existing_keys:
                        candidates.insert(0, default_p)

                round_trials: list[dict[str, Any]] = []
                for c_idx, cand_params in enumerate(candidates):
                    if cancel_ev.is_set():
                        raise RuntimeError("OPTIMIZER_CANCELED")
                    t_id = f"{session_id}_r{r_idx}_t{c_idx:03d}"
                    trial_kind = "BASELINE" if (r_idx == 0 and c_idx == 0) else "SEARCH"
                    if c_idx % 4 == 0:
                        sub_pct = base_pct + int((c_idx / max(1, len(candidates))) * (50 / max_rounds))
                        await self._publish(
                            session_id,
                            status="RUNNING",
                            round_index=r_idx,
                            max_rounds=max_rounds,
                            progress=sub_pct,
                            stage=f"第 {r_idx + 1}/{max_rounds} 轮 WFA 搜索 ({c_idx + 1}/{len(candidates)})",
                            best_score=global_best.get("compositeScore") if global_best else None,
                            best_trial_id=global_best["trialId"] if global_best else "",
                        )

                    s1_p = build_s1_params(cand_params)
                    eval_res = await asyncio.to_thread(
                        run_wfa_evaluation,
                        symbol_candles=sym_candles,
                        ts_index_map=ts_index_map,
                        regime_map=regime_map,
                        funding_sorted_map=funding_sorted_map,
                        folds=folds,
                        params=s1_p,
                        cfg=eff_cfg,
                        initial_usdt=initial_usdt,
                        timeframe=split_spec.timeframe,
                        enable_short=enable_short,
                        trial_id=t_id,
                        compute_stress=True,
                        cancel_check=cancel_ev.is_set,
                    )
                    hard_ok, rej = evaluate_hard_gate(
                        eval_res["isMetrics"],
                        eval_res["oosMetrics"],
                        eval_res["stress"],
                        min_oos_trades=min_oos_trades,
                    )
                    u_score = compute_single_utility(
                        eval_res["isMetrics"],
                        eval_res["oosMetrics"],
                        eval_res["stress"],
                        min_oos_trades=min_oos_trades,
                    )
                    u_score_no_2x = compute_single_utility(
                        eval_res["isMetrics"],
                        eval_res["oosMetrics"],
                        eval_res["stress"],
                        min_oos_trades=min_oos_trades,
                        include_2x_stress=False,
                    )
                    trial_doc = {
                        "trialId": t_id,
                        "sessionId": session_id,
                        "roundIndex": r_idx,
                        "trialKind": trial_kind,
                        "parentTrialId": "",
                        "params": cand_params,
                        "isMetrics": eval_res["isMetrics"],
                        "oosMetrics": eval_res["oosMetrics"],
                        "costBreakdown": eval_res["costBreakdown"],
                        "stress": eval_res["stress"],
                        "regimeAttribution": eval_res["regimeAttribution"],
                        "symbolBreakdown": eval_res["symbolBreakdown"],
                        "neighborhood": {},
                        "equityCurve": eval_res["equityCurve"],
                        "singleScore": u_score,
                        "plateauScore": None,
                        "compositeScore": None,
                        "passedHardGate": hard_ok,
                        "rejectReasons": rej,
                        "_singleScoreNo2x": u_score_no_2x,
                        "_folds": eval_res["folds"],
                        "_oosTrades": eval_res["oosTrades"],
                    }
                    round_trials.append(trial_doc)

                # 对本轮 Top-5 候选执行 ±15%/±20% 邻域高原检验
                round_trials.sort(
                    key=lambda x: (1 if x["passedHardGate"] else 0, float(x["singleScore"] or -999)),
                    reverse=True,
                )
                top_k = round_trials[:5]
                for k_idx, cand_doc in enumerate(top_k):
                    if cancel_ev.is_set():
                        raise RuntimeError("OPTIMIZER_CANCELED")
                    await self._publish(
                        session_id,
                        status="RUNNING",
                        round_index=r_idx,
                        max_rounds=max_rounds,
                        progress=base_pct + int(52 / max_rounds) + k_idx,
                        stage=f"第 {r_idx + 1}/{max_rounds} 轮 参数高原检验 ({k_idx + 1}/{len(top_k)})",
                        best_score=global_best.get("compositeScore") if global_best else None,
                        best_trial_id=global_best["trialId"] if global_best else "",
                    )
                    neighbors = generate_neighbors(
                        cand_doc["params"],
                        S1_PARAM_SPECS,
                        seed=500 + r_idx * 17 + k_idx,
                        max_neighbors=12,
                    )
                    nb_evals: list[dict[str, Any]] = []
                    for n_idx, nb in enumerate(neighbors):
                        nb_p = build_s1_params(nb["params"])
                        nb_res = await asyncio.to_thread(
                            run_wfa_evaluation,
                            symbol_candles=sym_candles,
                            ts_index_map=ts_index_map,
                            regime_map=regime_map,
                            funding_sorted_map=funding_sorted_map,
                            folds=folds,
                            params=nb_p,
                            cfg=eff_cfg,
                            initial_usdt=initial_usdt,
                            timeframe=split_spec.timeframe,
                            enable_short=enable_short,
                            trial_id=f"{cand_doc['trialId']}_n{n_idx}",
                            compute_stress=False,
                            cancel_check=cancel_ev.is_set,
                        )
                        nb_u = compute_single_utility(
                            nb_res["isMetrics"],
                            nb_res["oosMetrics"],
                            nb_res["stress"],
                            min_oos_trades=min_oos_trades,
                            include_2x_stress=False,
                        )
                        nb_evals.append(
                            {
                                "params": nb["params"],
                                "axis": nb["axis"],
                                "tag": nb["tag"],
                                "singleScore": nb_u,
                                "oosReturnPct": nb_res["oosMetrics"]["totalReturnPct"],
                                "oosMaxDdPct": nb_res["oosMetrics"]["maxDrawdownPct"],
                                "closedTrades": nb_res["oosMetrics"]["closedTrades"],
                            }
                        )
                    # 中心点与邻域统一使用不含 2x 项的 1x 效用口径，防止不对称高估尖峰
                    nb_report = compute_plateau_score(float(cand_doc["_singleScoreNo2x"]), nb_evals)
                    cand_doc["neighborhood"] = nb_report
                    cand_doc["plateauScore"] = nb_report["neighborMeanScore"]
                    cand_doc["compositeScore"] = nb_report["compositeScore"]

                # 写入账本
                for doc in round_trials:
                    await self.ledger.save_trial(doc)
                    if doc in top_k:
                        await self.ledger.save_wfa_folds(session_id, doc["trialId"], doc["_folds"])
                        await self.ledger.save_trades(session_id, doc["trialId"], "oos", doc["_oosTrades"])
                    all_evaluated.append(
                        {k: v for k, v in doc.items() if not k.startswith("_")}
                    )

                top_k.sort(key=lambda x: float(x["compositeScore"] or -999), reverse=True)
                round_best = top_k[0]
                if global_best is None or float(round_best["compositeScore"] or -999) > float(
                    global_best["compositeScore"] or -999
                ):
                    global_best = {k: v for k, v in round_best.items() if not k.startswith("_")}

                await self.ledger.save_round(
                    session_id=session_id,
                    round_index=r_idx,
                    search_space=current_space,
                    best_trial_id=round_best["trialId"],
                    best_score=round_best.get("compositeScore"),
                    oos_return_pct=round_best["oosMetrics"].get("totalReturnPct"),
                    oos_max_dd_pct=round_best["oosMetrics"].get("maxDrawdownPct"),
                    plateau_score=round_best.get("plateauScore"),
                    summary=f"评估 {len(round_trials)} 组参数并完成 Top-{len(top_k)} 高原检验",
                )
                await self.ledger.update_session(
                    session_id,
                    best_trial_id=global_best["trialId"],
                    best_score=global_best.get("compositeScore"),
                )

                cur_score = float(global_best.get("compositeScore") or -999)
                if prev_best_score is not None:
                    delta_ratio = (cur_score - prev_best_score) / max(abs(prev_best_score), 0.05)
                    stagnant_rounds = (stagnant_rounds + 1) if delta_ratio < 0.02 else 0
                prev_best_score = cur_score

                # 硬终止条件判定
                if r_idx >= max_rounds - 1:
                    break
                if stagnant_rounds >= 2:
                    break
                if space_is_converged(current_space):
                    break

                # AI 诊断与搜索空间收缩
                if use_ai and advisor.is_configured:
                    await self._publish(
                        session_id,
                        status="RUNNING",
                        round_index=r_idx,
                        max_rounds=max_rounds,
                        progress=base_pct + int(65 / max_rounds),
                        stage=f"第 {r_idx + 1}/{max_rounds} 轮 AI 证据诊断与防幻觉校验中",
                        best_score=global_best.get("compositeScore"),
                        best_trial_id=global_best["trialId"],
                    )
                    worst = await self.ledger.get_worst_trades(
                        session_id, round_best["trialId"], split="oos", limit=10
                    )
                    r_hist = await self.ledger.get_round_history(session_id)
                    ctx = self._build_ai_context(
                        session_id=session_id,
                        symbols=ready_symbols,
                        split_spec=split_spec,
                        round_index=r_idx,
                        max_rounds=max_rounds,
                        current_space=current_space,
                        best_trial=round_best,
                        worst_trades=worst,
                        round_history=r_hist,
                    )
                    decision, next_space, msg = await advisor.advise_next_round(
                        session_id=session_id,
                        round_index=r_idx,
                        context_payload=ctx,
                        current_space=current_space,
                    )
                    if decision is None or next_space is None:
                        self._logger.warning("ai_advisor_stopped_early", session_id=session_id, reason=msg)
                        break
                    if decision.action in ("STOP_AND_PROMOTE", "STOP_NO_EDGE"):
                        break
                    current_space = clone_space(next_space)

            if global_best is None:
                raise RuntimeError("未产出任何有效候选实验")

            gate = PromotionGate.evaluate(global_best, min_oos_trades=min_oos_trades)
            final_status = "GATE_PASSED" if gate["passed"] else "GATE_FAILED"
            await self.ledger.update_session(
                session_id,
                status=final_status,
                best_trial_id=global_best["trialId"],
                best_score=global_best.get("compositeScore"),
                gate_result=gate,
            )
            await self._publish(
                session_id,
                status=final_status,
                round_index=max_rounds,
                max_rounds=max_rounds,
                progress=100,
                stage="准入门禁通过，等待人工触发一次性盲测解封" if gate["passed"] else "未通过准入门禁，已淘汰并保持盲测密封",
                best_score=global_best.get("compositeScore"),
                best_trial_id=global_best["trialId"],
            )
        except asyncio.CancelledError:
            await self.ledger.update_session(session_id, status="CANCELED", error_message="任务被取消")
            raise
        except Exception as exc:
            if str(exc) == "OPTIMIZER_CANCELED":
                await self.ledger.update_session(session_id, status="CANCELED", error_message="用户取消")
            else:
                self._logger.exception("optimizer_session_failed", session_id=session_id, error=str(exc))
                await self.ledger.update_session(session_id, status="FAILED", error_message=str(exc))
                await self._publish(
                    session_id,
                    status="FAILED",
                    round_index=0,
                    max_rounds=max_rounds,
                    progress=0,
                    stage=f"优化失败: {exc}",
                )
        finally:
            self._live_progress.pop(session_id, None)
            self._tasks.pop(session_id, None)
            self._cancel_events.pop(session_id, None)

    async def unseal_holdout(self, session_id: str, base_cfg: BotConfig | None = None) -> dict[str, Any]:
        """仅在准入门禁通过后允许唯一一次解封 Holdout 盲测锁箱并签发候选参数包。"""
        detail = await self.ledger.get_session_detail(session_id)
        if detail is None:
            raise ValueError(f"未找到优化会话: {session_id}")
        if detail["status"] != "GATE_PASSED":
            raise HoldoutVaultError(f"会话状态为 {detail['status']}，仅 GATE_PASSED 允许解封盲测锁箱")
        audit = detail.get("holdoutAudit")
        if not audit or audit["status"] != "SEALED":
            raise HoldoutVaultError("该数据集盲测锁箱已被消费或不可用，严禁二次解封")

        best_trial = detail.get("bestTrial")
        if not best_trial:
            raise ValueError("缺少最优候选实验")

        cfg = base_cfg or await self.repo.ensure_bot_config_seeded(await asyncio.to_thread(load_config))
        eff_cfg = RiskInvariantGuard.enforce(cfg, slippage_rate=0.0010)
        eff_cfg_2x = RiskInvariantGuard.enforce(cfg, slippage_rate=0.0020)

        dev_end_ms = int(detail["devEndMs"])
        holdout_end_ms = int(detail["holdoutEndMs"])
        timeframe = str(detail["timeframe"])
        step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
        warmup_start = dev_end_ms - 210 * step_ms
        symbols = list(detail["symbols"])
        initial_usdt = float((detail.get("config") or {}).get("initialUsdt") or 500.0)
        enable_short = bool((detail.get("config") or {}).get("enableShort", True))
        fp = str(detail["datasetFingerprint"])

        # 先原子占锁 UNSEALING，消除并发双解封竞态且异常时绝不回滚为 SEALED
        await self.ledger.begin_unseal_holdout_audit(fp)

        try:
            holdout_reader = VaultSealedMarketReader(self.store, dev_end_ms, mode="HOLDOUT")

            def _load_holdout_data() -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
                candles_map: dict[str, list[dict[str, Any]]] = {}
                funding_map: dict[str, list[dict[str, Any]]] = {}
                for sym in symbols:
                    bars = holdout_reader.load_klines(sym, timeframe, warmup_start, holdout_end_ms, market="futures")
                    if len(bars) >= 220:
                        candles_map[sym] = bars
                        _, _, f_hist = holdout_reader.load_derivatives(sym, warmup_start, holdout_end_ms)
                        funding_map[sym] = f_hist
                return candles_map, funding_map

            sym_candles, sym_funding = await asyncio.to_thread(_load_holdout_data)
            ts_index_map, regime_map, funding_sorted_map = await asyncio.to_thread(
                precompute_symbol_cache, sym_candles, sym_funding
            )
            s1_p = build_s1_params(best_trial["params"])

            ho_res = await asyncio.to_thread(
                simulate_s1_portfolio,
                symbol_candles=sym_candles,
                ts_index_map=ts_index_map,
                regime_map=regime_map,
                funding_sorted_map=funding_sorted_map,
                params=s1_p,
                cfg=eff_cfg,
                initial_usdt=initial_usdt,
                eval_start_ms=dev_end_ms,
                eval_end_ms=holdout_end_ms,
                timeframe=timeframe,
                enable_short=enable_short,
                trade_prefix=f"{session_id}_ho",
            )
            ho_2x = await asyncio.to_thread(
                simulate_s1_portfolio,
                symbol_candles=sym_candles,
                ts_index_map=ts_index_map,
                regime_map=regime_map,
                funding_sorted_map=funding_sorted_map,
                params=s1_p,
                cfg=eff_cfg_2x,
                initial_usdt=initial_usdt,
                eval_start_ms=dev_end_ms,
                eval_end_ms=holdout_end_ms,
                timeframe=timeframe,
                enable_short=enable_short,
                trade_prefix=f"{session_id}_ho2x",
            )
            ex5 = compute_ex_top5_stress(ho_res["trades"], initial_usdt)
            ho_m = ho_res["metrics"]
            ho_stress = {
                "doubleSlippageReturnPct": ho_2x["metrics"]["totalReturnPct"],
                "doubleSlippageProfitFactor": ho_2x["metrics"]["profitFactor"],
                **ex5,
            }

            reasons: list[str] = []
            if float(ho_m["totalReturnPct"]) <= 0:
                reasons.append(f"盲测净收益率 {ho_m['totalReturnPct']:+.2f}% <= 0%")
            if float(ho_m["maxDrawdownPct"]) > 18.0:
                reasons.append(f"盲测最大回撤 {ho_m['maxDrawdownPct']:.2f}% > 18.0%")
            if float(ho_m["profitFactor"]) < 1.05:
                reasons.append(f"盲测 Profit Factor {ho_m['profitFactor']:.2f} < 1.05")
            if float(ho_stress["doubleSlippageReturnPct"]) <= 0:
                reasons.append(f"盲测 2x 滑点压测收益 {ho_stress['doubleSlippageReturnPct']:+.2f}% <= 0%")

            passed = len(reasons) == 0
            await self.ledger.consume_holdout_audit(
                dataset_fingerprint=fp,
                candidate_trial_id=best_trial["trialId"],
                candidate_params=best_trial["params"],
                holdout_metrics=ho_m,
                holdout_stress=ho_stress,
                holdout_equity=ho_res["equityCurve"],
                passed=passed,
                reject_reasons=reasons,
            )
        except Exception as exc:
            await self.ledger.fail_unseal_holdout_audit(fp, str(exc))
            await self.ledger.update_session(
                session_id,
                status="HOLDOUT_FAILED",
                error_message=f"盲测解封异常: {exc}",
            )
            raise

        promoted_profile_id = ""
        profile_doc: dict[str, Any] | None = None
        if passed:
            profile_doc = await self.profile_store.issue_candidate_profile(
                strategy=detail["strategy"],
                session_id=session_id,
                trial_id=best_trial["trialId"],
                s1_params=s1_p,
                oos_metrics=best_trial["oosMetrics"],
                holdout_metrics=ho_m,
                holdout_stress=ho_stress,
                dataset_fingerprint=detail["datasetFingerprint"],
                assumed_slippage_rate=0.0010,
            )
            promoted_profile_id = profile_doc["profileId"]

        new_status = "PROMOTED" if passed else "HOLDOUT_FAILED"
        await self.ledger.update_session(
            session_id,
            status=new_status,
            promoted_profile_id=promoted_profile_id,
        )
        await self._publish(
            session_id,
            status=new_status,
            round_index=int(detail["maxRounds"]),
            max_rounds=int(detail["maxRounds"]),
            progress=100,
            stage="盲测通过，已签发只读候选参数包" if passed else "盲测未达标，已永久淘汰该候选方案",
            best_score=detail.get("bestScore"),
            best_trial_id=best_trial["trialId"],
        )
        return {
            "sessionId": session_id,
            "passed": passed,
            "rejectReasons": reasons,
            "holdoutMetrics": ho_m,
            "holdoutStress": ho_stress,
            "holdoutEquity": ho_res["equityCurve"],
            "profile": profile_doc,
        }
