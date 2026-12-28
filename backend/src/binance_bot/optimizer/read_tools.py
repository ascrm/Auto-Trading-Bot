"""供优化 AI 按需下钻的 6 个受限只读查询工具（硬隔离 Holdout 盲测集与原始 K 线）。"""

from __future__ import annotations

import json
from typing import Any

import aiosqlite

from binance_bot.optimizer.ledger import OptimizationLedger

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
