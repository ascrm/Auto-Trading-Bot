"""优化闭环编排器（数据切分 -> WFA 搜索 -> 高原检验 -> AI 诊断 -> 门禁 -> 一次性盲测解封）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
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
    build_s1_indicator_cache,
    build_wfa_folds,
    compute_ex_top5_stress,
    precompute_symbol_cache,
    run_wfa_evaluation,
    simulate_s1_portfolio,
)
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.read_tools import build_s1_strategy_spec
from binance_bot.optimizer.scoring import (
    MIN_OOS_T_STAT,
    PromotionGate,
    compute_plateau_score,
    compute_single_utility,
    evaluate_hard_gate,
    generate_neighbors,
)
from binance_bot.optimizer.search import (
    S1_PARAM_SPECS,
    SUPPORTED_S1_TIMEFRAMES,
    apply_search_space_override,
    build_initial_s1_space,
    build_optimizer_capabilities,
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


_WORKER_CTX: dict[str, Any] = {}


def _params_cache_key(params: dict[str, int | float]) -> tuple[tuple[str, float], ...]:
    return tuple((k, round(float(params[k]), 6)) for k in sorted(S1_PARAM_SPECS))


def _init_opt_worker(ctx: dict[str, Any]) -> None:
    """在工作进程内一次性装载共享行情、指标缓存与配置（兼容 Windows spawn）。"""
    _WORKER_CTX.clear()
    _WORKER_CTX.update(ctx)
    _WORKER_CTX["cfg"] = BotConfig.model_validate(ctx["cfg_dump"])
    _WORKER_CTX["cancel_path"] = Path(ctx["cancel_file"])


def _run_opt_worker_task(
    cand_params: dict[str, int | float],
    trial_id: str,
    compute_stress: bool,
    lightweight: bool,
) -> dict[str, Any]:
    s1_p = build_s1_params(cand_params)
    res = run_wfa_evaluation(
        symbol_candles=_WORKER_CTX["symbol_candles"],
        ts_index_map=_WORKER_CTX["ts_index_map"],
        regime_map=_WORKER_CTX["regime_map"],
        funding_sorted_map=_WORKER_CTX["funding_sorted_map"],
        folds=_WORKER_CTX["folds"],
        params=s1_p,
        cfg=_WORKER_CTX["cfg"],
        initial_usdt=float(_WORKER_CTX["initial_usdt"]),
        timeframe=str(_WORKER_CTX["timeframe"]),
        enable_short=bool(_WORKER_CTX["enable_short"]),
        trial_id=trial_id,
        compute_stress=compute_stress,
        cancel_check=_WORKER_CTX["cancel_path"].exists,
        indicator_cache=_WORKER_CTX["indicator_cache"],
    )
    if lightweight:
        return {
            "isMetrics": res["isMetrics"],
            "oosMetrics": res["oosMetrics"],
            "stress": res["stress"],
        }
    return res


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
        self._cancel_files: dict[str, Path] = {}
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
            "mode": cfg.mode,
            "strategy": "s1_donchian",
            "supportedTimeframes": list(SUPPORTED_S1_TIMEFRAMES),
            "tunableParamSpecs": build_initial_s1_space(),
            "lockedRiskInvariants": RiskInvariantGuard.locked_dict(cfg),
            "optimizerCapabilities": build_optimizer_capabilities(MIN_OOS_T_STAT),
            "strategiesEnabled": {
                "s1_donchian": cfg.enable_s1_donchian,
                "s1_enable_short": cfg.s1_enable_short,
                "s2a_squeeze_long": cfg.enable_s2a_squeeze_long,
                "s2b_exhaustion_short": cfg.enable_s2b_exhaustion_short,
            },
            "runtimeRiskConfig": {
                "paper_initial_usdt": cfg.paper_initial_usdt,
                "leverage": cfg.leverage,
                "risk_per_trade_pct": cfg.risk_per_trade_pct,
                "max_notional_equity_ratio": cfg.max_notional_equity_ratio,
                "max_concurrent_positions": cfg.max_concurrent_positions,
                "daily_max_loss_pct": cfg.daily_max_loss_pct,
                "max_drawdown_pct": cfg.max_drawdown_pct,
                "fee_rate": cfg.fee_rate,
                "slippage_rate": cfg.slippage_rate,
            },
            "activeS1ProfileId": (cfg.active_s1_profile_id or "").strip(),
            "activeS1ProfileStatus": status,
            "activeS1Params": active_params,
            "defaultPool": list(cfg.s1_pool or []),
        }

    async def shutdown(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        for marker in list(self._cancel_files.values()):
            try:
                marker.touch(exist_ok=True)
            except OSError:
                pass
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._cancel_events.clear()
        self._cancel_files.clear()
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
        marker = self._cancel_files.get(session_id)
        if marker is not None:
            try:
                marker.touch(exist_ok=True)
            except OSError:
                pass
        task = self._tasks.get(session_id)
        if task is not None:
            task.cancel()
        self._live_progress.pop(session_id, None)
        await self.ledger.update_session(session_id, status="CANCELED", error_message="用户手动取消")
        await self._publish(session_id, status="CANCELED", round_index=0, max_rounds=0, progress=0, stage="已取消")
        return True

    async def delete_session(self, session_id: str) -> bool:
        sid = str(session_id or "").strip()
        if not sid:
            return False
        task = self._tasks.get(sid)
        if task is not None and not task.done():
            raise ValueError("优化任务正在运行中，请先取消任务后再删除")
        deleted = await self.ledger.delete_session(sid)
        if deleted:
            self._live_progress.pop(sid, None)
            self._cancel_events.pop(sid, None)
            self._tasks.pop(sid, None)
        return deleted

    async def start_session(self, req: dict[str, Any], base_cfg: BotConfig | None = None) -> dict[str, Any]:
        cfg = base_cfg or await self.repo.ensure_bot_config_seeded(await asyncio.to_thread(load_config))
        strategy = str(req.get("strategy") or "s1_donchian")
        if strategy != "s1_donchian":
            raise ValueError("首期仅支持 s1_donchian 策略优化（S2 待接入 6~12 个月历史归档 metrics 后开放）")

        timeframe = str(req.get("timeframe") or "1h").strip()
        if timeframe not in SUPPORTED_S1_TIMEFRAMES:
            raise ValueError(f"首期 s1_donchian 优化仅支持 {', '.join(SUPPORTED_S1_TIMEFRAMES)} 周期")

        raw_symbols = req.get("symbols") or list(cfg.s1_pool[:8])
        symbols = sorted({to_binance_symbol(str(s)) for s in raw_symbols if str(s).strip()})
        if len(symbols) < 3:
            raise ValueError("防过拟合要求跨币池验证，请至少选择 3 个永续合约标的")

        lookback_months = max(6, min(int(req.get("lookbackMonths") or 12), 24))
        max_rounds = max(1, min(int(req.get("maxRounds") or 4), 5))
        trials_per_round = max(8, min(int(req.get("trialsPerRound") or 24), 60))
        is_days = max(30, min(int(req.get("isDays") or 90), 180))
        oos_days = max(14, min(int(req.get("oosDays") or 30), 60))
        embargo_days = max(0, min(int(req.get("embargoDays") or 0), 14))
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
            "embargoDays": embargo_days,
            "minOosTrades": min_oos_trades,
            "useAi": use_ai,
            "enableShort": enable_short,
            "initialUsdt": initial_usdt,
            "searchSpaceOverride": clean_override,
            "threadId": thread_id,
            "lockedRisk": RiskInvariantGuard.locked_dict(cfg),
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
        sem = asyncio.Semaphore(4)
        total = max(1, len(symbols))
        done_cnt = 0
        ready: list[str] = []

        async def _sync_one(sym: str) -> None:
            nonlocal done_cnt
            async with sem:
                try:
                    bars = await self.store.sync_klines(
                        self.rest, sym, timeframe, start_ms, end_ms, market="futures"
                    )
                    if len(bars) >= 300:
                        try:
                            await self.store.sync_funding_rates(self.rest, sym, start_ms, end_ms)
                        except (aiohttp.ClientError, TimeoutError, RuntimeError, OSError):
                            pass
                        ready.append(sym)
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                    self._logger.warning("optimizer_sync_symbol_failed", symbol=sym, error=str(exc))
                finally:
                    done_cnt += 1
                    pct = 4 + int((done_cnt / total) * 12)
                    await self._publish(
                        session_id,
                        status="RUNNING",
                        round_index=0,
                        max_rounds=max_rounds,
                        progress=pct,
                        stage=f"增量同步历史数据 ({done_cnt}/{total}): {sym}",
                    )

        await asyncio.gather(*[_sync_one(sym) for sym in symbols])
        return sorted(ready)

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
        locked_risk: dict[str, Any],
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
            "lockedRiskInvariants": locked_risk,
            "strategySpec": build_s1_strategy_spec(),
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
        embargo_days = int(session_cfg.get("embargoDays") or 0)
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
                    f_hist = dev_reader.load_funding_rates(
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
                embargo_days=embargo_days,
                warmup_ms=split_spec.warmup_ms,
            )
            if not folds:
                raise ValueError("无法切分有效的 WFA 滚动窗口，请拉长历史回溯月数")

            eff_cfg = RiskInvariantGuard.enforce(base_cfg)
            current_space, _ = apply_search_space_override(
                build_initial_s1_space(), session_cfg.get("searchSpaceOverride")
            )
            all_evaluated: list[dict[str, Any]] = []
            global_best: dict[str, Any] | None = None
            prev_best_score: float | None = None
            stagnant_rounds = 0

            env = await asyncio.to_thread(load_env_settings)
            advisor = AIOptimizerAdvisor(env, self.ledger)

            dc_spec = S1_PARAM_SPECS["dc_entry_period"]
            dc_periods = range(int(dc_spec["hardMin"]), int(dc_spec["hardMax"]) + 1, int(dc_spec["step"]))
            indicator_cache = await asyncio.to_thread(build_s1_indicator_cache, sym_candles, dc_periods)

            cancel_file = Path(tempfile.gettempdir()) / f"opt_cancel_{session_id}.flag"
            try:
                cancel_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._cancel_files[session_id] = cancel_file

            max_workers = max(1, min(os.cpu_count() or 2, 6))
            pool: ProcessPoolExecutor | None = None
            if max_workers > 1:
                worker_ctx: dict[str, Any] = {
                    "symbol_candles": sym_candles,
                    "ts_index_map": ts_index_map,
                    "regime_map": regime_map,
                    "funding_sorted_map": funding_sorted_map,
                    "indicator_cache": indicator_cache,
                    "folds": folds,
                    "cfg_dump": eff_cfg.model_dump(mode="python"),
                    "initial_usdt": initial_usdt,
                    "timeframe": split_spec.timeframe,
                    "enable_short": enable_short,
                    "cancel_file": str(cancel_file),
                }
                pool = ProcessPoolExecutor(
                    max_workers=max_workers,
                    initializer=_init_opt_worker,
                    initargs=(worker_ctx,),
                )

            loop = asyncio.get_running_loop()
            eval_1x_cache: dict[tuple[tuple[str, float], ...], dict[str, Any]] = {}
            eval_full_cache: dict[tuple[tuple[str, float], ...], tuple[str, dict[str, Any]]] = {}

            async def _run_batch(
                specs: list[tuple[tuple[tuple[str, float], ...], dict[str, int | float], str, bool, bool]],
                on_progress: Any | None = None,
            ) -> dict[tuple[tuple[str, float], ...], dict[str, Any]]:
                results: dict[tuple[tuple[str, float], ...], dict[str, Any]] = {}
                if not specs:
                    return results
                total_items = len(specs)
                completed = 0
                if pool is None:
                    for key, c_params, tid, comp_stress, lightweight in specs:
                        if cancel_ev.is_set():
                            raise RuntimeError("OPTIMIZER_CANCELED")
                        s1_p = build_s1_params(c_params)
                        res = await asyncio.to_thread(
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
                            trial_id=tid,
                            compute_stress=comp_stress,
                            cancel_check=cancel_ev.is_set,
                            indicator_cache=indicator_cache,
                        )
                        results[key] = (
                            {
                                "isMetrics": res["isMetrics"],
                                "oosMetrics": res["oosMetrics"],
                                "stress": res["stress"],
                            }
                            if lightweight
                            else res
                        )
                        completed += 1
                        if on_progress is not None:
                            await on_progress(completed, total_items)
                    return results

                raw_futs: list[Any] = []
                fut_to_key: dict[asyncio.Future[dict[str, Any]], tuple[tuple[str, float], ...]] = {}
                pending: set[asyncio.Future[dict[str, Any]]] = set()
                for key, c_params, tid, comp_stress, lightweight in specs:
                    std_fut = pool.submit(_run_opt_worker_task, c_params, tid, comp_stress, lightweight)
                    raw_futs.append(std_fut)
                    af = asyncio.wrap_future(std_fut, loop=loop)
                    fut_to_key[af] = key
                    pending.add(af)

                try:
                    while pending:
                        if cancel_ev.is_set():
                            try:
                                cancel_file.touch(exist_ok=True)
                            except OSError:
                                pass
                            for rf in raw_futs:
                                rf.cancel()
                            for pf in pending:
                                pf.cancel()
                            raise RuntimeError("OPTIMIZER_CANCELED")
                        done, pending = await asyncio.wait(
                            pending, timeout=0.4, return_when=asyncio.FIRST_COMPLETED
                        )
                        for df in done:
                            results[fut_to_key[df]] = df.result()
                            completed += 1
                        if done and on_progress is not None:
                            await on_progress(completed, total_items)
                except BaseException:
                    try:
                        cancel_file.touch(exist_ok=True)
                    except OSError:
                        pass
                    for rf in raw_futs:
                        rf.cancel()
                    for pf in pending:
                        pf.cancel()
                    raise
                return results

            try:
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

                    await self._publish(
                        session_id,
                        status="RUNNING",
                        round_index=r_idx,
                        max_rounds=max_rounds,
                        progress=base_pct,
                        stage=f"第 {r_idx + 1}/{max_rounds} 轮 WFA 搜索 (0/{len(candidates)})",
                        best_score=global_best.get("compositeScore") if global_best else None,
                        best_trial_id=global_best["trialId"] if global_best else "",
                    )

                    search_specs: list[
                        tuple[tuple[tuple[str, float], ...], dict[str, int | float], str, bool, bool]
                    ] = []
                    queued_search_keys: set[tuple[tuple[str, float], ...]] = set()
                    for c_idx, cand_params in enumerate(candidates):
                        p_key = _params_cache_key(cand_params)
                        if p_key not in eval_full_cache and p_key not in queued_search_keys:
                            queued_search_keys.add(p_key)
                            search_specs.append(
                                (p_key, cand_params, f"{session_id}_r{r_idx}_t{c_idx:03d}", True, False)
                            )

                    last_search_pub = 0

                    async def _on_search_progress(
                        done_n: int,
                        tot_n: int,
                        *,
                        _r_idx: int = r_idx,
                        _base_pct: int = base_pct,
                        _cand_len: int = len(candidates),
                    ) -> None:
                        nonlocal last_search_pub
                        if done_n == tot_n or done_n - last_search_pub >= 4:
                            last_search_pub = done_n
                            sub_pct = _base_pct + int((done_n / max(1, tot_n)) * (50 / max_rounds))
                            await self._publish(
                                session_id,
                                status="RUNNING",
                                round_index=_r_idx,
                                max_rounds=max_rounds,
                                progress=sub_pct,
                                stage=f"第 {_r_idx + 1}/{max_rounds} 轮 WFA 搜索 ({done_n}/{tot_n} / 共 {_cand_len} 组)",
                                best_score=global_best.get("compositeScore") if global_best else None,
                                best_trial_id=global_best["trialId"] if global_best else "",
                            )

                    search_results = await _run_batch(search_specs, _on_search_progress)
                    spec_tid_by_key = {spec[0]: spec[2] for spec in search_specs}
                    for p_key, res in search_results.items():
                        eval_full_cache[p_key] = (spec_tid_by_key[p_key], res)
                        eval_1x_cache[p_key] = {
                            "isMetrics": res["isMetrics"],
                            "oosMetrics": res["oosMetrics"],
                            "stress": res["stress"],
                        }

                    round_trials: list[dict[str, Any]] = []
                    for c_idx, cand_params in enumerate(candidates):
                        t_id = f"{session_id}_r{r_idx}_t{c_idx:03d}"
                        trial_kind = "BASELINE" if (r_idx == 0 and c_idx == 0) else "SEARCH"
                        src_tid, eval_res = eval_full_cache[_params_cache_key(cand_params)]
                        oos_trades = (
                            eval_res["oosTrades"]
                            if src_tid == t_id
                            else [
                                (
                                    {**tr, "trade_id": f"{t_id}{str(tr['trade_id'])[len(src_tid):]}"}
                                    if str(tr.get("trade_id") or "").startswith(src_tid)
                                    else {**tr, "trade_id": f"{t_id}_{idx:04d}"}
                                )
                                for idx, tr in enumerate(eval_res["oosTrades"], start=1)
                            ]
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
                        raw_indep = eval_res.get("independentOosTrades") or []
                        indep_trades = (
                            raw_indep
                            if src_tid == t_id
                            else [
                                (
                                    {**tr, "trade_id": f"{t_id}{str(tr['trade_id'])[len(src_tid):]}"}
                                    if str(tr.get("trade_id") or "").startswith(src_tid)
                                    else {**tr, "trade_id": f"{t_id}_ind_{idx:04d}"}
                                )
                                for idx, tr in enumerate(raw_indep, start=1)
                            ]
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
                            "_oosTrades": oos_trades,
                            "_indepOosTrades": indep_trades,
                        }
                        round_trials.append(trial_doc)

                    # 对本轮 Top-5 候选执行 ±15%/±20% 邻域高原检验（去重后批量并行评估）
                    round_trials.sort(
                        key=lambda x: (1 if x["passedHardGate"] else 0, float(x["singleScore"] or -999)),
                        reverse=True,
                    )
                    top_k = round_trials[:5]
                    top_neighbors: list[list[dict[str, Any]]] = [
                        generate_neighbors(
                            cand_doc["params"],
                            S1_PARAM_SPECS,
                            seed=500 + r_idx * 17 + k_idx,
                            max_neighbors=12,
                        )
                        for k_idx, cand_doc in enumerate(top_k)
                    ]
                    nb_specs: list[
                        tuple[tuple[tuple[str, float], ...], dict[str, int | float], str, bool, bool]
                    ] = []
                    queued_nb_keys: set[tuple[tuple[str, float], ...]] = set()
                    for cand_doc, neighbors in zip(top_k, top_neighbors, strict=True):
                        for n_idx, nb in enumerate(neighbors):
                            nb_key = _params_cache_key(nb["params"])
                            if nb_key not in eval_1x_cache and nb_key not in queued_nb_keys:
                                queued_nb_keys.add(nb_key)
                                nb_specs.append(
                                    (nb_key, nb["params"], f"{cand_doc['trialId']}_n{n_idx}", False, True)
                                )

                    await self._publish(
                        session_id,
                        status="RUNNING",
                        round_index=r_idx,
                        max_rounds=max_rounds,
                        progress=base_pct + int(52 / max_rounds),
                        stage=f"第 {r_idx + 1}/{max_rounds} 轮 参数高原检验 (去重 {len(nb_specs)} 组)",
                        best_score=global_best.get("compositeScore") if global_best else None,
                        best_trial_id=global_best["trialId"] if global_best else "",
                    )

                    last_nb_pub = 0

                    async def _on_nb_progress(
                        done_n: int,
                        tot_n: int,
                        *,
                        _r_idx: int = r_idx,
                        _base_pct: int = base_pct,
                    ) -> None:
                        nonlocal last_nb_pub
                        if done_n == tot_n or done_n - last_nb_pub >= 6:
                            last_nb_pub = done_n
                            sub_pct = _base_pct + int(52 / max_rounds) + int((done_n / max(1, tot_n)) * (12 / max_rounds))
                            await self._publish(
                                session_id,
                                status="RUNNING",
                                round_index=_r_idx,
                                max_rounds=max_rounds,
                                progress=sub_pct,
                                stage=f"第 {_r_idx + 1}/{max_rounds} 轮 参数高原检验 ({done_n}/{tot_n})",
                                best_score=global_best.get("compositeScore") if global_best else None,
                                best_trial_id=global_best["trialId"] if global_best else "",
                            )

                    nb_results = await _run_batch(nb_specs, _on_nb_progress)
                    eval_1x_cache.update(nb_results)

                    for cand_doc, neighbors in zip(top_k, top_neighbors, strict=True):
                        nb_evals: list[dict[str, Any]] = []
                        for nb in neighbors:
                            nb_res = eval_1x_cache[_params_cache_key(nb["params"])]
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
                            if doc.get("_indepOosTrades"):
                                await self.ledger.save_trades(
                                    session_id, doc["trialId"], "oos_independent", doc["_indepOosTrades"]
                                )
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
                            locked_risk=RiskInvariantGuard.locked_dict(eff_cfg),
                        )
                        decision, next_space, msg = await advisor.advise_next_round(
                            session_id=session_id,
                            round_index=r_idx,
                            context_payload=ctx,
                            current_space=current_space,
                        )
                        if decision is None or next_space is None:
                            self._logger.warning(
                                "ai_advisor_fallback_continue_space",
                                session_id=session_id,
                                round_index=r_idx,
                                reason=msg,
                            )
                            await self._publish(
                                session_id,
                                status="RUNNING",
                                round_index=r_idx,
                                max_rounds=max_rounds,
                                progress=base_pct + int(68 / max_rounds),
                                stage=f"第 {r_idx + 1}/{max_rounds} 轮 AI 诊断异常，沿用当前搜索空间继续下一轮",
                                best_score=global_best.get("compositeScore"),
                                best_trial_id=global_best["trialId"],
                            )
                            continue
                        if decision.action in ("STOP_AND_PROMOTE", "STOP_NO_EDGE"):
                            break
                        current_space = clone_space(next_space)
            finally:
                if pool is not None:
                    await asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True)
                self._cancel_files.pop(session_id, None)
                try:
                    cancel_file.unlink(missing_ok=True)
                except OSError:
                    pass

            if global_best is None:
                raise RuntimeError("未产出任何有效候选实验")

            gate = PromotionGate.evaluate(global_best, min_oos_trades=min_oos_trades)
            indep_comp = ((global_best.get("stress") or {}).get("haltModeComparison") or {}).get(
                "perFoldIndependent"
            )
            if isinstance(indep_comp, dict) and indep_comp.get("oosMetrics"):
                indep_trial_view = {
                    "trialId": global_best["trialId"],
                    "isMetrics": global_best.get("isMetrics") or {},
                    "oosMetrics": indep_comp["oosMetrics"],
                    "stress": indep_comp.get("stress") or {},
                    "neighborhood": global_best.get("neighborhood") or {},
                    "compositeScore": global_best.get("compositeScore") or 0.0,
                }
                gate["independentComparison"] = PromotionGate.evaluate(
                    indep_trial_view, min_oos_trades=min_oos_trades
                )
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
        eff_cfg = RiskInvariantGuard.enforce(cfg)
        eff_cfg_2x = RiskInvariantGuard.enforce(
            cfg, slippage_rate=max(0.0020, float(eff_cfg.slippage_rate) * 2.0)
        )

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
        await self.ledger.begin_unseal_holdout_audit(fp, session_id=session_id)

        try:
            holdout_reader = VaultSealedMarketReader(self.store, dev_end_ms, mode="HOLDOUT")

            def _load_holdout_data() -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
                candles_map: dict[str, list[dict[str, Any]]] = {}
                funding_map: dict[str, list[dict[str, Any]]] = {}
                for sym in symbols:
                    bars = holdout_reader.load_klines(sym, timeframe, warmup_start, holdout_end_ms, market="futures")
                    if len(bars) >= 220:
                        candles_map[sym] = bars
                        f_hist = holdout_reader.load_funding_rates(sym, warmup_start, holdout_end_ms)
                        funding_map[sym] = f_hist
                return candles_map, funding_map

            sym_candles, sym_funding = await asyncio.to_thread(_load_holdout_data)
            ts_index_map, regime_map, funding_sorted_map = await asyncio.to_thread(
                precompute_symbol_cache, sym_candles, sym_funding
            )
            s1_p = build_s1_params(best_trial["params"])
            ho_ind_cache = await asyncio.to_thread(
                build_s1_indicator_cache, sym_candles, (s1_p.dc_entry_period,), s1_p
            )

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
                indicator_cache=ho_ind_cache,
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
                indicator_cache=ho_ind_cache,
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
                timeframe=timeframe,
                assumed_slippage_rate=float(eff_cfg.slippage_rate),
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
