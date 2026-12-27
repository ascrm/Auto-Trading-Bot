"""防幻觉强校验器：6 重确定性代码核验（无真实数据证据即拒单）。"""

from __future__ import annotations

import math
from typing import Any

from binance_bot.optimizer.ai_schemas import AIOptimizationDecision, EvidenceRef
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.search import clone_space

_FORBIDDEN_RISK_KEYS = {
    "leverage",
    "risk_per_trade_pct",
    "riskPerTradePct",
    "max_notional_equity_ratio",
    "maxNotionalEquityRatio",
    "max_concurrent_positions",
    "maxConcurrentPositions",
    "daily_max_loss_pct",
    "dailyMaxLossPct",
    "max_drawdown_pct",
    "maxDrawdownPct",
    "fee_rate",
    "feeRate",
    "slippage_rate",
    "slippageRate",
    "short_funding_block_rate",
}


def _extract_actual_value(
    ref: EvidenceRef,
    trial: dict[str, Any],
    trade: dict[str, Any] | None,
) -> float | str | None:
    field = ref.metric_or_field.strip()
    field_lower = field.lower()

    if ref.ref_type == "TRADE_ID":
        if trade is None:
            return None
        key_map = {
            "net_pnl": "net_pnl",
            "netpnl": "net_pnl",
            "netpnlusdt": "net_pnl",
            "gross_pnl": "gross_pnl",
            "hold_hours": "hold_hours",
            "holdhours": "hold_hours",
            "fee_usdt": "fee_usdt",
            "slippage_usdt": "slippage_usdt",
            "funding_usdt": "funding_usdt",
            "entry_atr_pct": "entry_atr_pct",
            "entry_adx": "entry_adx",
            "r_multiple": "r_multiple",
            "exit_reason": "exit_reason",
            "regime": "regime",
            "symbol": "symbol",
        }
        col = key_map.get(field_lower, field)
        return trade.get(col)

    if ref.ref_type == "OOS_METRIC":
        oos = trial.get("oosMetrics") or {}
        if field in oos:
            return oos[field]
        for k, v in oos.items():
            if k.lower() == field_lower:
                return v
        return None

    if ref.ref_type == "STRESS_TEST":
        st = trial.get("stress") or {}
        cost = trial.get("costBreakdown") or {}
        for src in (st, cost):
            if field in src:
                return src[field]
            for k, v in src.items():
                if k.lower() == field_lower:
                    return v
        return None

    if ref.ref_type == "NEIGHBORHOOD":
        nb = trial.get("neighborhood") or {}
        if field in nb:
            return nb[field]
        for k, v in nb.items():
            if k.lower() == field_lower:
                return v
        # 支持形如 paramSensitivity.adx_threshold.minus15Pct
        if "." in field:
            cur: Any = nb
            for part in field.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    return None
            if isinstance(cur, (int, float, str)):
                return cur
        return None

    if ref.ref_type == "REGIME_STAT":
        # 支持 "SIDEWAYS.lossSharePct" 或直接匹配 regime 统计字段
        regs = trial.get("regimeAttribution") or []
        parts = field.split(".")
        if len(parts) == 2:
            target_reg, sub_k = parts[0].upper(), parts[1].lower()
            for r in regs:
                if str(r.get("regime") or "").upper() == target_reg:
                    for k, v in r.items():
                        if k.lower() == sub_k:
                            return v
        return None

    if ref.ref_type == "SYMBOL_STAT":
        syms = trial.get("symbolBreakdown") or []
        parts = field.split(".")
        if len(parts) == 2:
            target_sym, sub_k = parts[0].upper(), parts[1].lower()
            for s in syms:
                if str(s.get("symbol") or "").upper() == target_sym:
                    for k, v in s.items():
                        if k.lower() == sub_k:
                            return v
        return None

    return None


def _values_consistent(observed: float | int | str, actual: float | str) -> bool:
    try:
        obs_f = float(observed)
        act_f = float(actual)
        if not (math.isfinite(obs_f) and math.isfinite(act_f)):
            return False
        abs_err = abs(obs_f - act_f)
        rel_err = abs_err / max(abs(act_f), 1e-6)
        return rel_err <= 0.05 or abs_err <= 0.5
    except (TypeError, ValueError):
        return str(observed).strip().lower() == str(actual).strip().lower()


def _is_aligned(val: float, hard_min: float, step: float) -> bool:
    if step <= 0:
        return True
    ratio = (val - hard_min) / step
    return abs(ratio - round(ratio)) <= 1e-4


class HypothesisValidator:
    """对 AI 输出执行 6 重防幻觉与权限硬校验，返回是否通过、报错列表与新搜索空间。"""

    @staticmethod
    async def validate(
        decision: AIOptimizationDecision,
        *,
        session_id: str,
        current_space: dict[str, dict[str, Any]],
        ledger: OptimizationLedger,
    ) -> tuple[bool, list[str], dict[str, dict[str, Any]]]:
        errors: list[str] = []
        valid_ref_ids: set[str] = set()
        trial_cache: dict[str, dict[str, Any] | None] = {}

        # 规则 2 & 3：逐条校验 evidence_refs 的 DB 真实存在性与数值一致性
        for ref in decision.evidence_refs:
            tid = ref.trial_id
            if tid not in trial_cache:
                trial_cache[tid] = await ledger.get_trial(session_id, tid)
            trial = trial_cache[tid]
            if trial is None:
                errors.append(f"证据 {ref.ref_id} 引用的 trial_id='{tid}' 不存在于当前会话账本")
                continue

            trade_row: dict[str, Any] | None = None
            if ref.ref_type == "TRADE_ID":
                if not ref.trade_id:
                    errors.append(f"证据 {ref.ref_id} 类型为 TRADE_ID 但缺少 trade_id")
                    continue
                trade_row = await ledger.get_trade(session_id, ref.trade_id)
                if trade_row is None:
                    errors.append(
                        f"证据 {ref.ref_id} 引用的 trade_id='{ref.trade_id}' 不存在于 OOS 账本（疑似幻觉）"
                    )
                    continue

            actual = _extract_actual_value(ref, trial, trade_row)
            if actual is None:
                # 仅要求 ref_id 指向的字段确实存在；字段名不可解析时拒单
                errors.append(
                    f"证据 {ref.ref_id} 无法从账本核验字段 '{ref.metric_or_field}' (type={ref.ref_type})"
                )
                continue

            if not _values_consistent(ref.observed_value, actual):
                errors.append(
                    f"证据 {ref.ref_id} 数值核验失败：{ref.metric_or_field} 声明为 {ref.observed_value}，"
                    f"账本真实值为 {actual}"
                )
                continue

            valid_ref_ids.add(ref.ref_id)

        # 规则 4：因果引用闭环校验（loss_attribution 与 search_space_adjustment 均须绑定有效证据）
        for idx, la in enumerate(decision.loss_attribution):
            if not any(eid in valid_ref_ids for eid in la.supporting_evidence_ids):
                errors.append(f"loss_attribution[{idx}] 未绑定任何通过核验的 evidence_id")

        next_space = clone_space(current_space)

        if decision.action == "REFINE_SEARCH_SPACE" and not decision.search_space_adjustment:
            errors.append("action=REFINE_SEARCH_SPACE 时 search_space_adjustment 不能为空")

        for adj in decision.search_space_adjustment:
            pname = adj.param_name.strip()
            # 规则 1：严格白名单校验 + 风控参数篡改拦截
            if pname in _FORBIDDEN_RISK_KEYS:
                errors.append(f"安全违规：AI 企图修改锁定风控参数 '{pname}'，已硬拦截")
                continue
            if pname not in current_space:
                errors.append(f"参数 '{pname}' 不在允许优化的白名单 {list(current_space.keys())} 内")
                continue
            if not any(eid in valid_ref_ids for eid in adj.supporting_evidence_ids):
                errors.append(f"参数调整 '{pname}' 未绑定任何通过核验的 evidence_id")
                continue

            spec = current_space[pname]
            cur_min = float(spec["min"])
            cur_max = float(spec["max"])
            hard_min = float(spec["hardMin"])
            hard_max = float(spec["hardMax"])
            step = float(spec["step"])
            new_min = float(adj.new_min)
            new_max = float(adj.new_max)

            # 规则 5：禁止点估计直出、必须对齐步长且在物理硬边界内
            if new_min < hard_min - 1e-9 or new_max > hard_max + 1e-9:
                errors.append(
                    f"参数 '{pname}' 新区间 [{new_min}, {new_max}] 超出物理硬边界 [{hard_min}, {hard_max}]"
                )
                continue
            if new_max - new_min < (2.0 * step) - 1e-6:
                errors.append(
                    f"参数 '{pname}' 新区间宽度 {new_max - new_min:.4g} < 2*step ({2*step:.4g})，禁止单点直出"
                )
                continue
            if not (_is_aligned(new_min, hard_min, step) and _is_aligned(new_max, hard_min, step)):
                errors.append(
                    f"参数 '{pname}' 新区间 [{new_min}, {new_max}] 未对齐离散步长 {step}"
                )
                continue

            # 规则 6：单轮变动防跳变（须与原区间有交集，单侧变化 <= 原宽度 60%）
            if new_max < cur_min or new_min > cur_max:
                errors.append(
                    f"参数 '{pname}' 新区间 [{new_min}, {new_max}] 与当前区间 [{cur_min}, {cur_max}] 无交集"
                )
                continue
            cur_width = max(step, cur_max - cur_min)
            max_shift = cur_width * 0.60 + 1e-6
            if abs(new_min - cur_min) > max_shift or abs(new_max - cur_max) > max_shift:
                errors.append(
                    f"参数 '{pname}' 单轮边界变化超过当前区间宽度的 60%（当前 [{cur_min}, {cur_max}] -> 提议 [{new_min}, {new_max}]）"
                )
                continue

            next_space[pname]["min"] = int(round(new_min)) if spec.get("isInt") else round(new_min, 6)
            next_space[pname]["max"] = int(round(new_max)) if spec.get("isInt") else round(new_max, 6)

        return len(errors) == 0, errors, next_space
