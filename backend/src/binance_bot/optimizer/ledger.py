"""优化实验账本（SQLite opt_* 表 + JSON Artifacts）统一读写封装。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from binance_bot.config.settings import OPT_ARTIFACTS_DIR
from binance_bot.data.repository import TradingRepository
from binance_bot.optimizer.vault import HoldoutVaultError, check_holdout_overlap


def _now_ms() -> int:
    return int(time.time() * 1000)


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


class OptimizationLedger:
    """复用 TradingRepository 的 SQLite WAL 连接持久化全部优化实验审计记录。"""

    def __init__(self, repo: TradingRepository, artifacts_dir: Path | None = None) -> None:
        self.repo = repo
        self.artifacts_dir = artifacts_dir or OPT_ARTIFACTS_DIR

    def _conn(self) -> Any:
        return self.repo._require_conn()

    def export_round_artifact(self, session_id: str, round_index: int, payload: dict[str, Any]) -> Path:
        """按需导出单轮摘要 JSON 报告（日常优化仅写入 SQLite，不再自动双写文件）。"""
        out_dir = self.artifacts_dir / session_id / f"round_{round_index}"
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "summary.json"
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    async def create_session(
        self,
        *,
        session_id: str,
        strategy: str,
        timeframe: str,
        symbols: list[str],
        config: dict[str, Any],
        dataset_fingerprint: str,
        dev_start_ms: int,
        dev_end_ms: int,
        holdout_end_ms: int,
        max_rounds: int,
    ) -> None:
        now = _now_ms()
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO opt_sessions (
                    session_id, strategy, timeframe, symbols_json, status, config_json,
                    dataset_fingerprint, dev_start_ms, dev_end_ms, holdout_end_ms,
                    current_round, max_rounds, created_at_ms, updated_at_ms
                )
                VALUES (?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    session_id,
                    strategy,
                    timeframe,
                    json.dumps(symbols, ensure_ascii=False),
                    json.dumps(config, ensure_ascii=False),
                    dataset_fingerprint,
                    int(dev_start_ms),
                    int(dev_end_ms),
                    int(holdout_end_ms),
                    int(max_rounds),
                    now,
                    now,
                ),
            )

    async def update_session(
        self,
        session_id: str,
        *,
        status: str | None = None,
        current_round: int | None = None,
        best_trial_id: str | None = None,
        best_score: float | None = None,
        gate_result: dict[str, Any] | None = None,
        promoted_profile_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        sets = ["updated_at_ms = ?"]
        params: list[Any] = [_now_ms()]
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if current_round is not None:
            sets.append("current_round = ?")
            params.append(int(current_round))
        if best_trial_id is not None:
            sets.append("best_trial_id = ?")
            params.append(best_trial_id)
        if best_score is not None:
            sets.append("best_score = ?")
            params.append(float(best_score))
        if gate_result is not None:
            sets.append("gate_result_json = ?")
            params.append(json.dumps(gate_result, ensure_ascii=False))
        if promoted_profile_id is not None:
            sets.append("promoted_profile_id = ?")
            params.append(promoted_profile_id)
        if error_message is not None:
            sets.append("error_message = ?")
            params.append(error_message)
        params.append(session_id)
        async with self.repo._write_scope() as conn:
            await conn.execute(f"UPDATE opt_sessions SET {', '.join(sets)} WHERE session_id = ?", params)

    async def save_round(
        self,
        *,
        session_id: str,
        round_index: int,
        search_space: dict[str, Any],
        best_trial_id: str,
        best_score: float | None,
        oos_return_pct: float | None,
        oos_max_dd_pct: float | None,
        plateau_score: float | None,
        summary: str,
    ) -> None:
        now = _now_ms()
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO opt_rounds (
                    session_id, round_index, search_space_json, best_trial_id,
                    best_score, oos_return_pct, oos_max_dd_pct, plateau_score,
                    summary, created_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    int(round_index),
                    json.dumps(search_space, ensure_ascii=False),
                    best_trial_id,
                    best_score,
                    oos_return_pct,
                    oos_max_dd_pct,
                    plateau_score,
                    summary,
                    now,
                ),
            )

    async def save_trial(self, trial: dict[str, Any]) -> None:
        now = _now_ms()
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO opt_trials (
                    trial_id, session_id, round_index, trial_kind, parent_trial_id,
                    params_json, is_metrics_json, oos_metrics_json, cost_json,
                    stress_json, regime_json, symbol_json, neighborhood_json,
                    equity_curve_json, single_score, plateau_score, composite_score,
                    passed_hard_gate, reject_reasons_json, created_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(trial["trialId"]),
                    str(trial["sessionId"]),
                    int(trial["roundIndex"]),
                    str(trial.get("trialKind") or "SEARCH"),
                    str(trial.get("parentTrialId") or ""),
                    json.dumps(trial.get("params") or {}, ensure_ascii=False),
                    json.dumps(trial.get("isMetrics") or {}, ensure_ascii=False),
                    json.dumps(trial.get("oosMetrics") or {}, ensure_ascii=False),
                    json.dumps(trial.get("costBreakdown") or {}, ensure_ascii=False),
                    json.dumps(trial.get("stress") or {}, ensure_ascii=False),
                    json.dumps(trial.get("regimeAttribution") or [], ensure_ascii=False),
                    json.dumps(trial.get("symbolBreakdown") or [], ensure_ascii=False),
                    json.dumps(trial.get("neighborhood") or {}, ensure_ascii=False),
                    json.dumps(trial.get("equityCurve") or [], ensure_ascii=False),
                    trial.get("singleScore"),
                    trial.get("plateauScore"),
                    trial.get("compositeScore"),
                    1 if trial.get("passedHardGate") else 0,
                    json.dumps(trial.get("rejectReasons") or [], ensure_ascii=False),
                    now,
                ),
            )

    async def save_wfa_folds(self, session_id: str, trial_id: str, folds: list[dict[str, Any]]) -> None:
        if not folds:
            return
        async with self.repo._write_scope() as conn:
            await conn.execute("DELETE FROM opt_wfa_folds WHERE trial_id = ?", (trial_id,))
            await conn.executemany(
                """
                INSERT INTO opt_wfa_folds (
                    trial_id, session_id, fold_index, is_start_ms, is_end_ms,
                    oos_start_ms, oos_end_ms, is_return_pct, oos_return_pct,
                    oos_max_dd_pct, oos_trades, oos_profit_factor
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        trial_id,
                        session_id,
                        int(f["fold_index"]),
                        int(f["is_start_ms"]),
                        int(f["is_end_ms"]),
                        int(f["oos_start_ms"]),
                        int(f["oos_end_ms"]),
                        float(f["is_return_pct"]),
                        float(f["oos_return_pct"]),
                        float(f["oos_max_dd_pct"]),
                        int(f["oos_trades"]),
                        float(f["oos_profit_factor"]),
                    )
                    for f in folds
                ],
            )

    async def save_trades(
        self,
        session_id: str,
        trial_id: str,
        split: str,
        trades: list[dict[str, Any]],
    ) -> None:
        if not trades:
            return
        async with self.repo._write_scope() as conn:
            await conn.executemany(
                """
                INSERT OR REPLACE INTO opt_trades (
                    trade_id, session_id, trial_id, split, fold_index,
                    symbol, side, regime, entry_ts, exit_ts, hold_hours,
                    entry_price, exit_price, qty, notional,
                    fee_usdt, slippage_usdt, funding_usdt,
                    gross_pnl, net_pnl, r_multiple,
                    entry_atr_pct, entry_adx, stretch_atr,
                    entry_reason, exit_reason
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(t["trade_id"]),
                        session_id,
                        trial_id,
                        split,
                        int(t.get("fold_index") or 0),
                        str(t["symbol"]),
                        str(t["side"]),
                        str(t["regime"]),
                        int(t["entry_ts"]),
                        int(t["exit_ts"]),
                        float(t["hold_hours"]),
                        float(t["entry_price"]),
                        float(t["exit_price"]),
                        float(t["qty"]),
                        float(t["notional"]),
                        float(t["fee_usdt"]),
                        float(t["slippage_usdt"]),
                        float(t["funding_usdt"]),
                        float(t["gross_pnl"]),
                        float(t["net_pnl"]),
                        float(t["r_multiple"]),
                        float(t["entry_atr_pct"]),
                        float(t["entry_adx"]),
                        float(t["stretch_atr"]),
                        str(t["entry_reason"]),
                        str(t["exit_reason"]),
                    )
                    for t in trades
                ],
            )

    async def save_ai_decision(
        self,
        *,
        session_id: str,
        round_index: int,
        attempt: int,
        status: str,
        prompt_summary: dict[str, Any],
        tool_calls: list[dict[str, Any]],
        raw_response: str,
        parsed_decision: dict[str, Any] | None = None,
        validation_errors: list[str] | None = None,
    ) -> None:
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO opt_ai_decisions (
                    session_id, round_index, attempt, status,
                    prompt_summary_json, tool_calls_json, raw_response,
                    parsed_decision_json, validation_errors_json, created_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    int(round_index),
                    int(attempt),
                    status,
                    json.dumps(prompt_summary, ensure_ascii=False),
                    json.dumps(tool_calls, ensure_ascii=False),
                    raw_response,
                    json.dumps(parsed_decision or {}, ensure_ascii=False),
                    json.dumps(validation_errors or [], ensure_ascii=False),
                    _now_ms(),
                ),
            )

    async def create_holdout_audit(
        self,
        *,
        dataset_fingerprint: str,
        session_id: str,
        strategy: str,
        symbols: list[str],
        dev_end_ms: int,
        holdout_end_ms: int,
    ) -> None:
        conn = self._conn()
        cur = await conn.execute(
            """
            SELECT dataset_fingerprint, status, dev_end_ms, holdout_end_ms
            FROM opt_holdout_audits
            WHERE strategy = ? AND status IN ('CONSUMED', 'UNSEALING', 'CONSUMED_ERROR')
            """,
            (strategy,),
        )
        for row in await cur.fetchall():
            overlap = check_holdout_overlap(dev_end_ms, holdout_end_ms, int(row["dev_end_ms"]), int(row["holdout_end_ms"]))
            if overlap > 0.50:
                raise ValueError(
                    f"该盲测时间区间与已消费的历史盲测 {str(row['dataset_fingerprint'])[:10]} 重叠率达 {overlap*100:.0f}%（>50%），拒绝重复建封以防间接过拟合"
                )
        async with self.repo._write_scope() as conn_w:
            ex_cur = await conn_w.execute(
                "SELECT session_id, status FROM opt_holdout_audits WHERE dataset_fingerprint = ?",
                (dataset_fingerprint,),
            )
            existing = await ex_cur.fetchone()
            if existing is not None:
                if str(existing["status"]) != "SEALED":
                    raise ValueError(f"数据集指纹 {dataset_fingerprint[:10]} 盲测锁箱已消耗，拒绝重复建封")
                await conn_w.execute(
                    """
                    UPDATE opt_holdout_audits
                    SET session_id = ?, symbols_json = ?, dev_end_ms = ?, holdout_end_ms = ?, created_at_ms = ?
                    WHERE dataset_fingerprint = ? AND status = 'SEALED'
                    """,
                    (
                        session_id,
                        json.dumps(symbols, ensure_ascii=False),
                        int(dev_end_ms),
                        int(holdout_end_ms),
                        _now_ms(),
                        dataset_fingerprint,
                    ),
                )
                return

            await conn_w.execute(
                """
                INSERT INTO opt_holdout_audits (
                    dataset_fingerprint, session_id, strategy, symbols_json,
                    dev_end_ms, holdout_end_ms, status, created_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, 'SEALED', ?)
                """,
                (
                    dataset_fingerprint,
                    session_id,
                    strategy,
                    json.dumps(symbols, ensure_ascii=False),
                    int(dev_end_ms),
                    int(holdout_end_ms),
                    _now_ms(),
                ),
            )

    async def begin_unseal_holdout_audit(
        self, dataset_fingerprint: str, session_id: str | None = None
    ) -> None:
        """原子将 SEALED 锁箱占锁为 UNSEALING，消除并发双解封 TOCTOU 竞态。"""
        now = _now_ms()
        async with self.repo._write_scope() as conn:
            cur = await conn.execute(
                """
                UPDATE opt_holdout_audits
                SET status = 'UNSEALING',
                    unsealed_at_ms = ?,
                    session_id = COALESCE(?, session_id)
                WHERE dataset_fingerprint = ? AND status = 'SEALED'
                """,
                (now, session_id, dataset_fingerprint),
            )
            if cur.rowcount == 0:
                raise HoldoutVaultError("盲测锁箱已被消费、正在解封或不可用，严禁二次解封")

    async def fail_unseal_holdout_audit(self, dataset_fingerprint: str, error_message: str) -> None:
        """解封仿真异常/中断时永久封标 CONSUMED_ERROR，严禁回滚为 SEALED。"""
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                UPDATE opt_holdout_audits
                SET status = 'CONSUMED_ERROR',
                    passed = 0,
                    reject_reasons_json = ?
                WHERE dataset_fingerprint = ? AND status = 'UNSEALING'
                """,
                (json.dumps([f"解封执行异常: {error_message[:200]}"], ensure_ascii=False), dataset_fingerprint),
            )

    async def get_holdout_audit(self, dataset_fingerprint: str) -> dict[str, Any] | None:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_holdout_audits WHERE dataset_fingerprint = ?",
            (dataset_fingerprint,),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        return {
            "datasetFingerprint": str(row["dataset_fingerprint"]),
            "sessionId": str(row["session_id"]),
            "strategy": str(row["strategy"]),
            "symbols": _loads(row["symbols_json"], []),
            "devEndMs": int(row["dev_end_ms"]),
            "holdoutEndMs": int(row["holdout_end_ms"]),
            "status": str(row["status"]),
            "candidateTrialId": str(row["candidate_trial_id"]),
            "candidateParams": _loads(row["candidate_params_json"], {}),
            "holdoutMetrics": _loads(row["holdout_metrics_json"], {}),
            "holdoutStress": _loads(row["holdout_stress_json"], {}),
            "holdoutEquity": _loads(row["holdout_equity_json"], []),
            "passed": bool(row["passed"]),
            "rejectReasons": _loads(row["reject_reasons_json"], []),
            "createdAtTs": int(row["created_at_ms"]),
            "unsealedAtTs": int(row["unsealed_at_ms"]) if row["unsealed_at_ms"] else None,
        }

    async def consume_holdout_audit(
        self,
        *,
        dataset_fingerprint: str,
        candidate_trial_id: str,
        candidate_params: dict[str, Any],
        holdout_metrics: dict[str, Any],
        holdout_stress: dict[str, Any],
        holdout_equity: list[dict[str, Any]],
        passed: bool,
        reject_reasons: list[str],
    ) -> None:
        now = _now_ms()
        async with self.repo._write_scope() as conn:
            cur = await conn.execute(
                """
                UPDATE opt_holdout_audits
                SET status = 'CONSUMED',
                    candidate_trial_id = ?,
                    candidate_params_json = ?,
                    holdout_metrics_json = ?,
                    holdout_stress_json = ?,
                    holdout_equity_json = ?,
                    passed = ?,
                    reject_reasons_json = ?,
                    unsealed_at_ms = ?
                WHERE dataset_fingerprint = ? AND status IN ('SEALED', 'UNSEALING')
                """,
                (
                    candidate_trial_id,
                    json.dumps(candidate_params, ensure_ascii=False),
                    json.dumps(holdout_metrics, ensure_ascii=False),
                    json.dumps(holdout_stress, ensure_ascii=False),
                    json.dumps(holdout_equity, ensure_ascii=False),
                    1 if passed else 0,
                    json.dumps(reject_reasons, ensure_ascii=False),
                    now,
                    dataset_fingerprint,
                ),
            )
            if cur.rowcount == 0:
                raise RuntimeError("盲测锁箱已被消费或不存在，禁止二次解封")

    def _row_to_trial(self, row: Any) -> dict[str, Any]:
        return {
            "trialId": str(row["trial_id"]),
            "sessionId": str(row["session_id"]),
            "roundIndex": int(row["round_index"]),
            "trialKind": str(row["trial_kind"]),
            "parentTrialId": str(row["parent_trial_id"]),
            "params": _loads(row["params_json"], {}),
            "isMetrics": _loads(row["is_metrics_json"], {}),
            "oosMetrics": _loads(row["oos_metrics_json"], {}),
            "costBreakdown": _loads(row["cost_json"], {}),
            "stress": _loads(row["stress_json"], {}),
            "regimeAttribution": _loads(row["regime_json"], []),
            "symbolBreakdown": _loads(row["symbol_json"], []),
            "neighborhood": _loads(row["neighborhood_json"], {}),
            "equityCurve": _loads(row["equity_curve_json"], []),
            "singleScore": float(row["single_score"]) if row["single_score"] is not None else None,
            "plateauScore": float(row["plateau_score"]) if row["plateau_score"] is not None else None,
            "compositeScore": float(row["composite_score"]) if row["composite_score"] is not None else None,
            "passedHardGate": bool(row["passed_hard_gate"]),
            "rejectReasons": _loads(row["reject_reasons_json"], []),
            "createdAtTs": int(row["created_at_ms"]),
        }

    async def get_trial(self, session_id: str, trial_id: str) -> dict[str, Any] | None:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_trials WHERE session_id = ? AND trial_id = ?",
            (session_id, trial_id),
        )
        row = await cur.fetchone()
        return self._row_to_trial(row) if row is not None else None

    async def get_trade(self, session_id: str, trade_id: str) -> dict[str, Any] | None:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_trades WHERE session_id = ? AND trade_id = ? AND split != 'holdout'",
            (session_id, trade_id),
        )
        row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def _query_trades(
        self,
        session_id: str,
        trial_id: str,
        *,
        split: str = "oos",
        limit: int = 15,
        symbol: str | None = None,
        regime: str | None = None,
        exit_reason: str | None = None,
        order_desc: bool = False,
        only_profit: bool = False,
    ) -> list[dict[str, Any]]:
        if split == "holdout":
            return []
        eff_limit = max(1, min(int(limit), 50))
        clauses = ["session_id = ?", "trial_id = ?", "split = ?", "split != 'holdout'"]
        params: list[Any] = [session_id, trial_id, split]
        if only_profit:
            clauses.append("net_pnl > 0")
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if regime:
            clauses.append("regime = ?")
            params.append(regime.upper())
        if exit_reason:
            clauses.append("exit_reason LIKE ?")
            params.append(f"%{exit_reason}%")
        params.append(eff_limit)
        order_sql = "DESC" if order_desc else "ASC"
        conn = self._conn()
        cur = await conn.execute(
            f"""
            SELECT trade_id, symbol, side, regime, entry_ts, exit_ts, hold_hours,
                   entry_price, exit_price, qty, notional, fee_usdt, slippage_usdt,
                   funding_usdt, gross_pnl, net_pnl, r_multiple, entry_atr_pct,
                   entry_adx, stretch_atr, entry_reason, exit_reason
            FROM opt_trades
            WHERE {' AND '.join(clauses)}
            ORDER BY net_pnl {order_sql}
            LIMIT ?
            """,
            params,
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_worst_trades(
        self,
        session_id: str,
        trial_id: str,
        *,
        split: str = "oos",
        limit: int = 15,
        symbol: str | None = None,
        regime: str | None = None,
        exit_reason: str | None = None,
    ) -> list[dict[str, Any]]:
        return await self._query_trades(
            session_id,
            trial_id,
            split=split,
            limit=limit,
            symbol=symbol,
            regime=regime,
            exit_reason=exit_reason,
            order_desc=False,
            only_profit=False,
        )

    async def get_best_trades(
        self,
        session_id: str,
        trial_id: str,
        *,
        split: str = "oos",
        limit: int = 15,
        symbol: str | None = None,
        regime: str | None = None,
    ) -> list[dict[str, Any]]:
        return await self._query_trades(
            session_id,
            trial_id,
            split=split,
            limit=limit,
            symbol=symbol,
            regime=regime,
            order_desc=True,
            only_profit=True,
        )

    async def get_round_history(self, session_id: str) -> list[dict[str, Any]]:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_rounds WHERE session_id = ? ORDER BY round_index ASC",
            (session_id,),
        )
        return [
            {
                "roundIndex": int(r["round_index"]),
                "searchSpace": _loads(r["search_space_json"], {}),
                "bestTrialId": str(r["best_trial_id"]),
                "bestScore": float(r["best_score"]) if r["best_score"] is not None else None,
                "oosReturnPct": float(r["oos_return_pct"]) if r["oos_return_pct"] is not None else None,
                "oosMaxDdPct": float(r["oos_max_dd_pct"]) if r["oos_max_dd_pct"] is not None else None,
                "plateauScore": float(r["plateau_score"]) if r["plateau_score"] is not None else None,
                "summary": str(r["summary"]),
                "createdAtTs": int(r["created_at_ms"]),
            }
            for r in await cur.fetchall()
        ]

    async def get_wfa_folds(self, trial_id: str) -> list[dict[str, Any]]:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_wfa_folds WHERE trial_id = ? ORDER BY fold_index ASC",
            (trial_id,),
        )
        return [
            {
                "foldIndex": int(r["fold_index"]),
                "isStartMs": int(r["is_start_ms"]),
                "isEndMs": int(r["is_end_ms"]),
                "oosStartMs": int(r["oos_start_ms"]),
                "oosEndMs": int(r["oos_end_ms"]),
                "isReturnPct": float(r["is_return_pct"]),
                "oosReturnPct": float(r["oos_return_pct"]),
                "oosMaxDdPct": float(r["oos_max_dd_pct"]),
                "oosTrades": int(r["oos_trades"]),
                "oosProfitFactor": float(r["oos_profit_factor"]),
            }
            for r in await cur.fetchall()
        ]

    async def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._conn()
        cur = await conn.execute(
            "SELECT * FROM opt_sessions ORDER BY created_at_ms DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        )
        rows = await cur.fetchall()
        return [
            {
                "sessionId": str(r["session_id"]),
                "strategy": str(r["strategy"]),
                "timeframe": str(r["timeframe"]),
                "symbols": _loads(r["symbols_json"], []),
                "status": str(r["status"]),
                "datasetFingerprint": str(r["dataset_fingerprint"]),
                "devStartMs": int(r["dev_start_ms"]),
                "devEndMs": int(r["dev_end_ms"]),
                "holdoutEndMs": int(r["holdout_end_ms"]),
                "currentRound": int(r["current_round"]),
                "maxRounds": int(r["max_rounds"]),
                "bestTrialId": str(r["best_trial_id"]),
                "bestScore": float(r["best_score"]) if r["best_score"] is not None else None,
                "gateResult": _loads(r["gate_result_json"], {}),
                "promotedProfileId": str(r["promoted_profile_id"]),
                "errorMessage": str(r["error_message"]),
                "createdAtTs": int(r["created_at_ms"]),
                "updatedAtTs": int(r["updated_at_ms"]),
            }
            for r in rows
        ]

    async def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        conn = self._conn()
        cur = await conn.execute("SELECT * FROM opt_sessions WHERE session_id = ?", (session_id,))
        r = await cur.fetchone()
        if r is None:
            return None

        fp = str(r["dataset_fingerprint"])
        best_trial_id = str(r["best_trial_id"])
        rounds = await self.get_round_history(session_id)

        t_cur = await conn.execute(
            """
            SELECT * FROM opt_trials
            WHERE session_id = ?
            ORDER BY COALESCE(composite_score, single_score, -999) DESC
            LIMIT 60
            """,
            (session_id,),
        )
        trials = [self._row_to_trial(row) for row in await t_cur.fetchall()]
        best_trial = next((t for t in trials if t["trialId"] == best_trial_id), None)
        if best_trial is None and best_trial_id:
            best_trial = await self.get_trial(session_id, best_trial_id)

        wfa_folds = await self.get_wfa_folds(best_trial_id) if best_trial_id else []
        worst_trades = (
            await self.get_worst_trades(session_id, best_trial_id, split="oos", limit=25)
            if best_trial_id
            else []
        )
        best_trades = (
            await self.get_best_trades(session_id, best_trial_id, split="oos", limit=25)
            if best_trial_id
            else []
        )
        independent_worst_trades = (
            await self.get_worst_trades(session_id, best_trial_id, split="oos_independent", limit=25)
            if best_trial_id
            else []
        )
        independent_best_trades = (
            await self.get_best_trades(session_id, best_trial_id, split="oos_independent", limit=25)
            if best_trial_id
            else []
        )

        ai_cur = await conn.execute(
            "SELECT * FROM opt_ai_decisions WHERE session_id = ? ORDER BY round_index ASC, attempt ASC",
            (session_id,),
        )
        ai_decisions = [
            {
                "id": int(a["id"]),
                "roundIndex": int(a["round_index"]),
                "attempt": int(a["attempt"]),
                "status": str(a["status"]),
                "promptSummary": _loads(a["prompt_summary_json"], {}),
                "toolCalls": _loads(a["tool_calls_json"], []),
                "rawResponse": str(a["raw_response"]),
                "parsedDecision": _loads(a["parsed_decision_json"], {}),
                "validationErrors": _loads(a["validation_errors_json"], []),
                "createdAtTs": int(a["created_at_ms"]),
            }
            for a in await ai_cur.fetchall()
        ]
        holdout_audit = await self.get_holdout_audit(fp)

        return {
            "sessionId": str(r["session_id"]),
            "strategy": str(r["strategy"]),
            "timeframe": str(r["timeframe"]),
            "symbols": _loads(r["symbols_json"], []),
            "status": str(r["status"]),
            "config": _loads(r["config_json"], {}),
            "datasetFingerprint": fp,
            "devStartMs": int(r["dev_start_ms"]),
            "devEndMs": int(r["dev_end_ms"]),
            "holdoutEndMs": int(r["holdout_end_ms"]),
            "currentRound": int(r["current_round"]),
            "maxRounds": int(r["max_rounds"]),
            "bestTrialId": best_trial_id,
            "bestScore": float(r["best_score"]) if r["best_score"] is not None else None,
            "gateResult": _loads(r["gate_result_json"], {}),
            "promotedProfileId": str(r["promoted_profile_id"]),
            "errorMessage": str(r["error_message"]),
            "createdAtTs": int(r["created_at_ms"]),
            "updatedAtTs": int(r["updated_at_ms"]),
            "rounds": rounds,
            "trials": trials,
            "bestTrial": best_trial,
            "wfaFolds": wfa_folds,
            "worstTrades": worst_trades,
            "bestTrades": best_trades,
            "independentWorstTrades": independent_worst_trades,
            "independentBestTrades": independent_best_trades,
            "aiDecisions": ai_decisions,
            "holdoutAudit": holdout_audit,
        }

    async def get_session_audit_summary(self, session_id: str) -> dict[str, Any] | None:
        """轻量级会话审计摘要查询（不加载 60 个 Trial 大 JSON 列表，供只读 Chat Agent 使用）。"""
        conn = self._conn()
        cur = await conn.execute("SELECT * FROM opt_sessions WHERE session_id = ?", (session_id,))
        r = await cur.fetchone()
        if r is None:
            return None

        fp = str(r["dataset_fingerprint"])
        best_trial_id = str(r["best_trial_id"])
        rounds = await self.get_round_history(session_id)
        best_trial = await self.get_trial(session_id, best_trial_id) if best_trial_id else None
        wfa_folds = await self.get_wfa_folds(best_trial_id) if best_trial_id else []
        ai_cur = await conn.execute(
            """
            SELECT round_index, attempt, status, parsed_decision_json, validation_errors_json
            FROM opt_ai_decisions
            WHERE session_id = ?
            ORDER BY round_index ASC, attempt ASC
            """,
            (session_id,),
        )
        ai_decisions = [
            {
                "roundIndex": int(a["round_index"]),
                "attempt": int(a["attempt"]),
                "status": str(a["status"]),
                "parsedDecision": _loads(a["parsed_decision_json"], {}),
                "validationErrors": _loads(a["validation_errors_json"], []),
            }
            for a in await ai_cur.fetchall()
        ]
        holdout_audit = await self.get_holdout_audit(fp)
        return {
            "sessionId": str(r["session_id"]),
            "strategy": str(r["strategy"]),
            "timeframe": str(r["timeframe"]),
            "symbols": _loads(r["symbols_json"], []),
            "status": str(r["status"]),
            "datasetFingerprint": fp,
            "config": _loads(r["config_json"], {}),
            "currentRound": int(r["current_round"]),
            "maxRounds": int(r["max_rounds"]),
            "bestTrialId": best_trial_id,
            "bestScore": float(r["best_score"]) if r["best_score"] is not None else None,
            "gateResult": _loads(r["gate_result_json"], {}),
            "rounds": rounds,
            "bestTrial": best_trial,
            "wfaFolds": wfa_folds,
            "aiDecisions": ai_decisions,
            "holdoutAudit": holdout_audit,
        }

    async def delete_session(self, session_id: str) -> bool:
        """删除优化会话及其附属实验记录；已消费的盲测防重叠审计记录永久保留，仅清理仍处于 SEALED 的锁箱。"""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        async with self.repo._write_scope() as conn:
            cur = await conn.execute(
                "SELECT status, dataset_fingerprint FROM opt_sessions WHERE session_id = ?",
                (sid,),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            if str(row["status"]) == "RUNNING":
                raise ValueError("优化任务正在运行中，请先取消任务后再删除")

            await conn.execute("DELETE FROM opt_trades WHERE session_id = ?", (sid,))
            await conn.execute("DELETE FROM opt_wfa_folds WHERE session_id = ?", (sid,))
            await conn.execute("DELETE FROM opt_ai_decisions WHERE session_id = ?", (sid,))
            await conn.execute("DELETE FROM opt_trials WHERE session_id = ?", (sid,))
            await conn.execute("DELETE FROM opt_rounds WHERE session_id = ?", (sid,))
            del_cur = await conn.execute("DELETE FROM opt_sessions WHERE session_id = ?", (sid,))
            fp = str(row["dataset_fingerprint"] or "")
            if fp:
                other_cur = await conn.execute(
                    "SELECT session_id FROM opt_sessions WHERE dataset_fingerprint = ? ORDER BY created_at_ms DESC LIMIT 1",
                    (fp,),
                )
                other_row = await other_cur.fetchone()
                if other_row is not None:
                    await conn.execute(
                        "UPDATE opt_holdout_audits SET session_id = ? WHERE dataset_fingerprint = ? AND session_id = ? AND status = 'SEALED'",
                        (str(other_row["session_id"]), fp, sid),
                    )
                else:
                    await conn.execute(
                        "DELETE FROM opt_holdout_audits WHERE dataset_fingerprint = ? AND status = 'SEALED'",
                        (fp,),
                    )
            return int(del_cur.rowcount or 0) > 0
