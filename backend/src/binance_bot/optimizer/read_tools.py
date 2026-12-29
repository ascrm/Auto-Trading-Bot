"""供优化 AI 按需下钻的 6 个受限只读查询工具（硬隔离 Holdout 盲测集与原始 K 线）。"""

from __future__ import annotations

import inspect
import json
from typing import Any

import aiosqlite

from binance_bot.core.risk import (
    calc_position_sizing,
    check_entry_risk,
    check_funding_rate_filter,
    evaluate_drawdown_guards,
)
from binance_bot.core.strategy import (
    S1Params,
    _check_derivatives_freshness,
    evaluate_position_exit,
    evaluate_s1_entry,
    evaluate_s1_trailing_sl,
    evaluate_s2a_entry,
    evaluate_s2b_entry,
)
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.portfolio_sim import (
    _apply_slippage,
    _isolated_liq_price,
    simulate_s1_portfolio,
)
from binance_bot.optimizer.search import S1_PARAM_SPECS

STRATEGY_IMPL_SECTIONS: tuple[str, ...] = (
    "s1_spec",
    "s1_entry",
    "s1_exit",
    "s2a_entry",
    "s2b_entry",
    "position_exit",
    "risk_sizing",
    "portfolio_execution",
)


def build_s1_strategy_spec(params: S1Params | None = None) -> dict[str, Any]:
    """基于真实 S1Params 与白名单生成紧凑的 S1 算法规格（供自动优化 AI 与对话助手共用）。"""
    p = params or S1Params()
    tunable_keys = tuple(S1_PARAM_SPECS.keys())
    return {
        "strategy": "s1_donchian",
        "tunableParams": list(tunable_keys),
        "lockedParams": {
            "ema_period": p.ema_period,
            "dc_exit_period": p.dc_exit_period,
            "atr_period": p.atr_period,
            "adx_period": p.adx_period,
            "vol_ma_period": p.vol_ma_period,
            "vol_multiplier": p.vol_multiplier,
            "max_stretch_atr": p.max_stretch_atr,
            "min_sl_pct": p.min_sl_pct,
            "max_sl_pct": p.max_sl_pct,
            "breakeven_r": p.breakeven_r,
            "cooldown_hours": p.cooldown_hours,
        },
        "entryRules": {
            "signalBar": "仅使用已闭合 K 线，次根开盘价成交（NEXT_BAR_OPEN）",
            "preFilters": [
                f"volume > {p.vol_multiplier:g} * vol_ma{p.vol_ma_period}（不含当前根）",
                f"adx{p.adx_period} > adx_threshold",
            ],
            "longCondition": (
                f"close > ema{p.ema_period} 且 close > dc_entry_high（不含当前根）"
                f" 且 (close - ema{p.ema_period})/atr{p.atr_period} < {p.max_stretch_atr:g}"
            ),
            "shortCondition": (
                f"仅 enable_short=True 时生效；close < ema{p.ema_period} 且 close < dc_entry_low"
                f" 且 (ema{p.ema_period} - close)/atr{p.atr_period} < {p.max_stretch_atr:g}"
            ),
            "initialStopLoss": (
                f"sl_dist = init_sl_atr_mult * atr{p.atr_period}；"
                f"若 sl_pct < {p.min_sl_pct:g}% 则硬钳位到 {p.min_sl_pct:g}%；"
                f"若 sl_pct > {p.max_sl_pct:g}% 则直接放弃入场（返回 HOLD，不做钳位）"
            ),
        },
        "exitAndTrailingRules": {
            "longTrailing": (
                f"candidate = max(dc{p.dc_exit_period}_low, peak_high - trailing_atr_mult * atr{p.atr_period})"
            ),
            "shortTrailing": (
                f"candidate = min(dc{p.dc_exit_period}_high, trough_low + trailing_atr_mult * atr{p.atr_period})"
            ),
            "breakeven": (
                f"浮盈达 {p.breakeven_r:g}R 后将止损推至 entry*1.0015(多)/entry*0.9985(空)"
            ),
            "ratchetDeadband": "非保本触发时需优于当前止损 0.2% 以上才移损；开仓当根不移损；多单止损<=close*0.999，空单>=close*1.001",
            "cooldown": f"仅止损平仓触发 {p.cooldown_hours:g}h 同币同向冷却",
        },
        "parameterCouplingAndBlindSpots": [
            f"init_sl_atr_mult 受锁死 [{p.min_sl_pct:g}%, {p.max_sl_pct:g}%] 双边截断：低波币撞 {p.min_sl_pct:g}% 下限成无效调节，高波/4h 撞 {p.max_sl_pct:g}% 上限直接弃单致样本骤降。",
            f"trailing_atr_mult 与锁死 dc_exit_period={p.dc_exit_period} 存在竞争：放宽 trailing_atr_mult 超过 dc{p.dc_exit_period} 边界后落入死区，可能制造“假平坦高原”。",
            f"锁死 breakeven_r={p.breakeven_r:g} 仅保本 0.15%，扣除双边手续费+滑点（>=0.30%）后实际呈微亏平仓，切勿误判为 trailing_atr_mult 过紧。",
            "vol_multiplier、ema_period、max_stretch_atr、dc_exit_period 均锁死不可调；若诊断确认瓶颈来自锁死结构规则而非 4 个可调参数，应果断输出 STOP_NO_EDGE。",
        ],
    }


def _extract_portfolio_loop_source() -> str:
    full_src = inspect.getsource(simulate_s1_portfolio)
    start_marker = "# 1. 在新 K 线开盘价执行"
    end_marker = "# 窗口末尾按最新收盘价盯市"
    start_idx = full_src.find(start_marker)
    end_idx = full_src.find(end_marker)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        line_start = full_src.rfind("\n", 0, start_idx)
        return full_src[line_start + 1 : end_idx].rstrip()
    return full_src[:9000]


def get_strategy_implementation(section: str) -> dict[str, Any]:
    """按固定枚举白名单读取策略与风控的真实 Python 源码切片（严禁访问任意文件路径）。"""
    clean = str(section or "").strip()
    if clean == "s1_spec":
        return {"section": clean, "source": "dynamic:S1Params+S1_PARAM_SPECS", "spec": build_s1_strategy_spec()}

    if clean == "s1_entry":
        code = inspect.getsource(S1Params) + "\n\n" + inspect.getsource(evaluate_s1_entry)
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/strategy.py",
            "symbols": ["S1Params", "evaluate_s1_entry"],
            "tunableS1Params": list(S1_PARAM_SPECS.keys()),
            "code": code,
        }

    if clean == "s1_exit":
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/strategy.py",
            "symbols": ["evaluate_s1_trailing_sl"],
            "code": inspect.getsource(evaluate_s1_trailing_sl),
        }

    if clean == "s2a_entry":
        code = inspect.getsource(_check_derivatives_freshness) + "\n\n" + inspect.getsource(evaluate_s2a_entry)
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/strategy.py",
            "symbols": ["_check_derivatives_freshness", "evaluate_s2a_entry"],
            "code": code,
        }

    if clean == "s2b_entry":
        code = inspect.getsource(_check_derivatives_freshness) + "\n\n" + inspect.getsource(evaluate_s2b_entry)
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/strategy.py",
            "symbols": ["_check_derivatives_freshness", "evaluate_s2b_entry"],
            "code": code,
        }

    if clean == "position_exit":
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/strategy.py",
            "symbols": ["evaluate_position_exit"],
            "code": inspect.getsource(evaluate_position_exit),
        }

    if clean == "risk_sizing":
        code = "\n\n".join(
            [
                inspect.getsource(calc_position_sizing),
                inspect.getsource(check_funding_rate_filter),
                inspect.getsource(evaluate_drawdown_guards),
                inspect.getsource(check_entry_risk),
            ]
        )
        return {
            "section": clean,
            "file": "backend/src/binance_bot/core/risk.py",
            "symbols": [
                "calc_position_sizing",
                "check_funding_rate_filter",
                "evaluate_drawdown_guards",
                "check_entry_risk",
            ],
            "code": code,
        }

    if clean == "portfolio_execution":
        code = "\n\n".join(
            [
                inspect.getsource(_apply_slippage),
                inspect.getsource(_isolated_liq_price),
                "# simulate_s1_portfolio 核心撮合与风控主循环\n" + _extract_portfolio_loop_source(),
            ]
        )
        return {
            "section": clean,
            "file": "backend/src/binance_bot/optimizer/portfolio_sim.py",
            "symbols": ["_apply_slippage", "_isolated_liq_price", "simulate_s1_portfolio(core_loop)"],
            "code": code,
        }

    return {"error": f"不支持的 section={clean}，可选值：{', '.join(STRATEGY_IMPL_SECTIONS)}"}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_regime_breakdown",
            "description": "按行情状态（UPTREND/DOWNTREND/SIDEWAYS）查询指定实验的样本外归因统计（严禁访问盲测集）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trial_id": {"type": "string", "description": "实验 Trial ID"},
                    "split": {"type": "string", "enum": ["oos"], "default": "oos"},
                },
                "required": ["trial_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_symbol_breakdown",
            "description": "按单币种查询指定实验的样本外绩效与成本拆解。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trial_id": {"type": "string"},
                    "split": {"type": "string", "enum": ["oos"], "default": "oos"},
                    "sort_by": {"type": "string", "enum": ["net_pnl", "trades", "profit_factor"], "default": "net_pnl"},
                },
                "required": ["trial_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_worst_trades",
            "description": "拉取指定实验 Top N 最差 OOS 亏损单的结构化详情（最多 20 笔）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trial_id": {"type": "string"},
                    "split": {"type": "string", "enum": ["oos"], "default": "oos"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 12},
                    "symbol": {"type": "string"},
                    "regime": {"type": "string", "enum": ["UPTREND", "DOWNTREND", "SIDEWAYS"]},
                    "exit_reason": {"type": "string"},
                },
                "required": ["trial_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_param_neighborhood",
            "description": "查询指定候选实验的参数高原邻域分布与敏感度得分。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trial_id": {"type": "string"},
                    "param_x": {"type": "string"},
                    "param_y": {"type": "string"},
                },
                "required": ["trial_id", "param_x"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_cost_and_stress_report",
            "description": "查询手续费/滑点/资金费率拆解、2x滑点压测、去前5%暴利单检验及 WFA 各折表现。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trial_id": {"type": "string"},
                },
                "required": ["trial_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_round_history",
            "description": "查询本会话历史每一轮搜索空间变更与最优 OOS 指标变化。",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
]


class OptimizationReadTools:
    """严格只读数据查询桥：强制限定 session_id 且拒绝任何 holdout 访问。"""

    def __init__(
        self,
        ledger: OptimizationLedger,
        session_id: str,
        *,
        max_calls: int = 6,
    ) -> None:
        self.ledger = ledger
        self.session_id = session_id
        self.max_calls = max(1, int(max_calls))
        self.calls_made = 0
        self.trace: list[dict[str, Any]] = []

    async def execute(self, tool_name: str, raw_args: dict[str, Any]) -> str:
        if self.calls_made >= self.max_calls:
            return json.dumps({"error": f"已达本轮只读工具调用上限 ({self.max_calls} 次)，请立即输出最终 JSON 诊断。"}, ensure_ascii=False)
        self.calls_made += 1

        # 防御性拦截任何企图查询盲测集的参数
        split = str(raw_args.get("split") or "oos").lower()
        if split == "holdout":
            return json.dumps({"error": "物理安全拦截：盲测集处于锁箱密封状态，严禁查询。"}, ensure_ascii=False)

        try:
            result = await self._dispatch(tool_name, raw_args)
        except (RuntimeError, ValueError, TypeError, KeyError, OSError, aiosqlite.Error) as exc:
            result = {"error": f"工具执行失败: {exc}"}

        encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded) > 12_000:
            encoded = encoded[:11_900] + '..."truncated":true}'
        self.trace.append(
            {
                "tool": tool_name,
                "args": raw_args,
                "resultBytes": len(encoded),
            }
        )
        return encoded

    async def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "get_round_history":
            return {"rounds": await self.ledger.get_round_history(self.session_id)}

        trial_id = str(args.get("trial_id") or "").strip()
        if not trial_id:
            return {"error": "缺少 trial_id"}
        trial = await self.ledger.get_trial(self.session_id, trial_id)
        if trial is None:
            return {"error": f"当前会话不存在 trial_id={trial_id}"}

        if tool_name == "get_regime_breakdown":
            return {"trialId": trial_id, "split": "oos", "regimes": trial.get("regimeAttribution") or []}

        if tool_name == "get_symbol_breakdown":
            items = list(trial.get("symbolBreakdown") or [])
            sort_by = str(args.get("sort_by") or "net_pnl")
            if sort_by == "trades":
                items.sort(key=lambda x: int(x.get("trades") or 0), reverse=True)
            elif sort_by == "profit_factor":
                items.sort(key=lambda x: float(x.get("profitFactor") or 0.0), reverse=True)
            else:
                items.sort(key=lambda x: float(x.get("netPnlUsdt") or 0.0))
            return {"trialId": trial_id, "split": "oos", "symbols": items}

        if tool_name == "get_worst_trades":
            limit = max(1, min(int(args.get("limit") or 12), 20))
            rows = await self.ledger.get_worst_trades(
                self.session_id,
                trial_id,
                split="oos",
                limit=limit,
                symbol=args.get("symbol"),
                regime=args.get("regime"),
                exit_reason=args.get("exit_reason"),
            )
            return {"trialId": trial_id, "split": "oos", "trades": rows}

        if tool_name == "get_param_neighborhood":
            nb = trial.get("neighborhood") or {}
            px = str(args.get("param_x") or "")
            py = str(args.get("param_y") or "")
            points = [
                p
                for p in (nb.get("points") or [])
                if not px or p.get("axis") in (px, py, "diagonal")
            ]
            return {
                "trialId": trial_id,
                "centerParams": trial.get("params") or {},
                "centerScore": nb.get("centerScore"),
                "neighborMeanScore": nb.get("neighborMeanScore"),
                "neighborQ20Score": nb.get("neighborQ20Score"),
                "neighborPositiveRatio": nb.get("neighborPositiveRatio"),
                "spikePenalty": nb.get("spikePenalty"),
                "paramSensitivity": nb.get("paramSensitivity") or {},
                "samplePoints": points[:16],
            }

        if tool_name == "get_cost_and_stress_report":
            folds = await self.ledger.get_wfa_folds(trial_id)
            return {
                "trialId": trial_id,
                "costBreakdownOos": trial.get("costBreakdown") or {},
                "stressTestsOos": trial.get("stress") or {},
                "isMetrics": trial.get("isMetrics") or {},
                "oosMetrics": trial.get("oosMetrics") or {},
                "wfaFolds": folds,
            }

        return {"error": f"不支持的只读工具: {tool_name}"}
