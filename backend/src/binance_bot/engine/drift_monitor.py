"""实盘退化监控器（对比实盘表现 vs 样本外预期，三级渐进响应 L1 预警 / L2 降仓 / L3 停策略）。"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiosqlite

from binance_bot.bus.base import PUB_LOG, PUB_RISK, SNAP_DRIFT, BusAdapter
from binance_bot.data.repository import TradingRepository
from binance_bot.logging_setup import get_logger

DriftCallback = Callable[[str, str, str], Awaitable[Any]]


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


class PerformanceDriftMonitor:
    """持续监测实盘绩效与滑点相对 OOS 基线的统计漂移，并持久化 L2/L3 状态。"""

    def __init__(
        self,
        *,
        mode: str,
        strategy: str = "s1_donchian",
        repo: TradingRepository,
        bus: BusAdapter,
        baseline: dict[str, Any] | None = None,
        on_alert: DriftCallback | None = None,
        on_pause_strategy: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self.mode = mode.upper()
        self.strategy = strategy
        self.repo = repo
        self.bus = bus
        self.baseline = dict(baseline or {})
        self._on_alert = on_alert
        self._on_pause_strategy = on_pause_strategy
        self._logger = get_logger("engine.drift")
        self.state: dict[str, Any] = {
            "level": "NORMAL",
            "riskScale": 1.0,
            "strategy": strategy,
            "mode": self.mode,
            "triggers": [],
            "metrics": {},
            "baseline": self.baseline,
            "updatedAtTs": int(time.time() * 1000),
            "l2StreakLosses": 0,
            "resetAtTs": 0,
        }

    def _state_key(self) -> str:
        return f"drift_state:{self.mode}:{self.strategy}"

    @property
    def risk_scale(self) -> float:
        level = str(self.state.get("level") or "NORMAL")
        if level == "REDUCED_RISK":
            return 0.5
        if level == "PAUSED":
            return 0.0
        return 1.0

    def update_baseline(self, baseline: dict[str, Any] | None) -> None:
        self.baseline = dict(baseline or {})
        self.state["baseline"] = self.baseline

    async def load_state(self) -> None:
        saved = await self.repo.get_state(self._state_key())
        if isinstance(saved, dict):
            self.state.update(saved)
            self.state["mode"] = self.mode
            self.state["strategy"] = self.strategy
            if self.baseline:
                self.state["baseline"] = self.baseline
        await self.bus.set_snapshot(SNAP_DRIFT, self.state)

    async def _persist(self) -> None:
        self.state["updatedAtTs"] = int(time.time() * 1000)
        await self.repo.set_state(self._state_key(), self.state)
        await self.bus.set_snapshot(SNAP_DRIFT, self.state)

    async def reset(self) -> dict[str, Any]:
        """人工复盘确认后重置 L2/L3 降仓与停策略状态，并记录统计水位防止立即回弹。"""
        now_ms = int(time.time() * 1000)
        self.state = {
            "level": "NORMAL",
            "riskScale": 1.0,
            "strategy": self.strategy,
            "mode": self.mode,
            "triggers": [],
            "metrics": self.state.get("metrics") or {},
            "baseline": self.baseline,
            "updatedAtTs": now_ms,
            "l2StreakLosses": 0,
            "resetAtTs": now_ms,
        }
        await self._persist()
        return dict(self.state)

    async def _emit_alert(self, code: str, level: str, message: str) -> None:
        payload = {
            "code": code,
            "level": level,
            "message": message,
            "ts": int(time.time() * 1000),
        }
        await self.bus.publish(PUB_RISK, payload)
        if self._on_alert is not None:
            await self._on_alert(code, level, message)

    async def evaluate_once(self) -> dict[str, Any]:
        """查询真实 closed_pnl / fills，执行三级退化判定。"""
        conn = self.repo._require_conn()
        reset_at_ts = int(self.state.get("resetAtTs") or 0)
        cur = await conn.execute(
            """
            SELECT net_pnl, gross_pnl, fee_total, entry_price, exit_price, quantity, close_ts_ms
            FROM closed_pnl
            WHERE mode = ? AND strategy = ? AND close_ts_ms > ?
            ORDER BY close_ts_ms DESC, id DESC
            LIMIT 40
            """,
            (self.mode, self.strategy, reset_at_ts),
        )
        rows = [dict(r) for r in await cur.fetchall()]
        # 转为正序便于计算连亏与单侧 Page-Hinkley 统计量
        chrono = list(reversed(rows))

        b_exp_r = float(self.baseline.get("expectancyR") or 0.15)
        b_std_r = max(0.3, float(self.baseline.get("stdR") or 1.2))
        b_mcl = max(3, int(self.baseline.get("maxConsecutiveLosses") or 7))
        b_slip = max(0.0005, float(self.baseline.get("assumedSlippageRate") or 0.0010))
        b_pf = float(self.baseline.get("profitFactor") or 1.2)

        recent_20 = chrono[-20:]
        recent_15 = chrono[-15:]
        recent_30 = chrono[-30:]

        def _calc_pf(items: list[dict[str, Any]]) -> float:
            gw = sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) > 0)
            gl = abs(sum(float(x["net_pnl"]) for x in items if float(x["net_pnl"]) < 0))
            if gl > 0:
                return round(min(9.99, gw / gl), 3)
            return 9.99 if gw > 0 else 0.0

        pf_15 = _calc_pf(recent_15) if len(recent_15) >= 8 else None
        pf_20 = _calc_pf(recent_20) if len(recent_20) >= 8 else None

        # 计算末尾连续亏损次数
        consec_losses = 0
        for x in rows:
            if float(x["net_pnl"]) < 0:
                consec_losses += 1
            else:
                break

        # 基于单笔名义额估算近似 R 倍数（单笔风险按基准 2% 止损距离近似，若有 fee/pnl 可靠归一）
        r_approx: list[float] = []
        for x in chrono:
            notional = max(1.0, abs(float(x["entry_price"]) * float(x["quantity"])))
            est_r_usdt = max(1.0, notional * 0.025)
            r_approx.append(float(x["net_pnl"]) / est_r_usdt)

        # 单侧 Page-Hinkley 漂移检测（捕捉缓慢 Alpha 衰减）
        delta = max(0.0, b_exp_r - 0.15)
        ph_sum = 0.0
        ph_max = 0.0
        for rv in r_approx:
            ph_sum = max(0.0, ph_sum + (delta - rv))
            ph_max = max(ph_max, ph_sum)

        # 使用当前模式真实账户净值作为回撤分母，避免 500U 硬编码误停大资金账户
        latest_eq_snap = await self.repo.get_latest_equity_snapshot(self.mode)
        saved_risk = await self.repo.get_state(f"risk_state:{self.mode}")
        peak_eq_state = float(saved_risk.get("peak_equity") or 0.0) if isinstance(saved_risk, dict) else 0.0
        latest_eq = float(latest_eq_snap["totalEquity"]) if latest_eq_snap else 0.0
        total_win_pnl = sum(float(x["net_pnl"]) for x in chrono)
        eq_candidates = [v for v in (latest_eq - total_win_pnl, peak_eq_state, latest_eq) if v > 0]
        eq_base = max(100.0, *eq_candidates) if eq_candidates else 500.0
        cum_pnl = 0.0
        peak_pnl = 0.0
        strat_dd_pct = 0.0
        for x in chrono:
            cum_pnl += float(x["net_pnl"])
            peak_pnl = max(peak_pnl, cum_pnl)
            denom = max(eq_base, eq_base + peak_pnl)
            strat_dd_pct = max(strat_dd_pct, (peak_pnl - cum_pnl) / denom * 100.0)

        # 真实滑点估算（对比 fills 成交均价与 orders.signal_price 参考价）
        slip_cur = await conn.execute(
            """
            SELECT f.price AS fill_price, o.signal_price AS ref_price
            FROM fills f
            LEFT JOIN orders o ON o.client_order_id = f.client_order_id
            WHERE f.mode = ? AND f.strategy = ? AND o.order_type = 'MARKET' AND o.signal_price > 0 AND f.ts_ms > ?
            ORDER BY f.ts_ms DESC, f.id DESC
            LIMIT 10
            """,
            (self.mode, self.strategy, reset_at_ts),
        )
        slip_samples: list[float] = []
        for srow in await slip_cur.fetchall():
            fp = float(srow["fill_price"] or 0.0)
            rp = float(srow["ref_price"] or 0.0)
            if fp > 0 and rp > 0:
                slip_samples.append(abs(fp - rp) / rp)
        avg_slip = (sum(slip_samples) / len(slip_samples)) if slip_samples else 0.0

        # 近 30 笔单侧 t 检验是否显著为负
        t_p_value: float | None = None
        if len(recent_30) >= 20:
            r30 = r_approx[-30:]
            m30 = sum(r30) / len(r30)
            var30 = sum((v - m30) ** 2 for v in r30) / max(1, len(r30) - 1)
            se30 = math.sqrt(var30 / len(r30))
            if se30 > 1e-6:
                z_stat = m30 / se30
                t_p_value = round(_normal_cdf(z_stat), 4)

        win_20 = (
            round(sum(1 for x in recent_20 if float(x["net_pnl"]) > 0) / len(recent_20) * 100.0, 2)
            if recent_20
            else 0.0
        )
        avg_r_20 = round(sum(r_approx[-20:]) / min(20, len(r_approx)), 4) if r_approx else 0.0

        metrics = {
            "sampleTrades": len(chrono),
            "rolling20WinRatePct": win_20,
            "rolling15Pf": pf_15,
            "rolling20Pf": pf_20,
            "rolling20AvgR": avg_r_20,
            "consecutiveLosses": consec_losses,
            "avgSlippageRate": round(avg_slip, 6),
            "pageHinkleyScore": round(ph_max, 3),
            "strategyDrawdownPct": round(strat_dd_pct, 2),
            "negativeExpPValue": t_p_value,
            "baselinePf": b_pf,
            "baselineMaxConsecLosses": b_mcl,
            "baselineSlippageRate": b_slip,
        }
        self.state["metrics"] = metrics

        prev_level = str(self.state.get("level") or "NORMAL")
        # 人工解除前不自动解除 L2/L3
        l1_triggers: list[str] = []
        l2_triggers: list[str] = []
        l3_triggers: list[str] = []

        if avg_slip > 1.8 * b_slip and len(slip_samples) >= 3:
            l1_triggers.append(f"近 {len(slip_samples)} 笔平均滑点 {avg_slip*100:.3f}% > 基准 1.8x ({b_slip*180:.3f}%)")
        if consec_losses >= math.ceil(1.1 * b_mcl):
            l1_triggers.append(f"当前连亏 {consec_losses} 笔 >= 预警线 {math.ceil(1.1 * b_mcl)} 笔")
        if pf_15 is not None and pf_15 < 0.85:
            l1_triggers.append(f"近 15 笔 PF={pf_15:.2f} < 0.85")

        if pf_20 is not None and pf_20 < 0.70:
            l2_triggers.append(f"近 20 笔 PF={pf_20:.2f} < 0.70")
        if consec_losses >= math.ceil(1.4 * b_mcl):
            l2_triggers.append(f"当前连亏 {consec_losses} 笔 >= 降仓线 {math.ceil(1.4 * b_mcl)} 笔")
        if len(r_approx) >= 10 and ph_max >= 4.5:
            l2_triggers.append(f"Page-Hinkley 负向漂移累计 {ph_max:.2f} >= 4.5")
        if strat_dd_pct > 12.0:
            l2_triggers.append(f"策略累计回撤 {strat_dd_pct:.2f}% > 12.0%")

        if strat_dd_pct > 15.0:
            l3_triggers.append(f"策略累计回撤 {strat_dd_pct:.2f}% > 15.0%")
        if t_p_value is not None and t_p_value < 0.05 and avg_r_20 < 0:
            l3_triggers.append(f"近 30 笔实盘期望显著为负 (p={t_p_value:.4f})")
        if prev_level == "REDUCED_RISK" and consec_losses >= int(self.state.get("l2StreakLosses") or 0) + 3:
            l3_triggers.append("L2 降仓后仍新增连续 3 笔亏损")

        new_level = prev_level
        triggers: list[str] = []
        if prev_level == "PAUSED" or l3_triggers:
            new_level = "PAUSED"
            triggers = l3_triggers or list(self.state.get("triggers") or [])
        elif prev_level == "REDUCED_RISK" or l2_triggers:
            new_level = "REDUCED_RISK"
            triggers = l2_triggers or list(self.state.get("triggers") or [])
            if prev_level != "REDUCED_RISK":
                self.state["l2StreakLosses"] = consec_losses
        elif l1_triggers:
            new_level = "WARN"
            triggers = l1_triggers
        else:
            new_level = "NORMAL"
            triggers = []

        self.state["level"] = new_level
        self.state["riskScale"] = 0.0 if new_level == "PAUSED" else (0.5 if new_level == "REDUCED_RISK" else 1.0)
        self.state["triggers"] = triggers
        await self._persist()

        if new_level != prev_level:
            summary = "；".join(triggers) if triggers else "指标已恢复正常"
            if new_level == "PAUSED":
                await self._emit_alert("DRIFT_L3_PAUSED", "CRITICAL", f"[{self.strategy}] L3 严重退化自动停策略：{summary}")
                if self._on_pause_strategy is not None:
                    await self._on_pause_strategy(self.strategy)
            elif new_level == "REDUCED_RISK":
                await self._emit_alert("DRIFT_L2_REDUCED", "CRITICAL", f"[{self.strategy}] L2 绩效退化自动降仓至 0.5x：{summary}")
            elif new_level == "WARN":
                await self._emit_alert("DRIFT_L1_WARN", "WARN", f"[{self.strategy}] L1 退化预警：{summary}")
            else:
                await self.bus.publish(
                    PUB_LOG,
                    {
                        "id": f"drift-rec-{int(time.time() * 1000)}",
                        "ts": int(time.time() * 1000),
                        "level": "INFO",
                        "category": "drift",
                        "symbol": "",
                        "message": f"[{self.strategy}] 退化预警已自动解除",
                    },
                )

        return dict(self.state)

    async def run_loop(self) -> None:
        while True:
            try:
                await self.evaluate_once()
            except asyncio.CancelledError:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, aiosqlite.Error) as exc:
                self._logger.warning("drift_monitor_error", error=str(exc))
            await asyncio.sleep(300.0)
