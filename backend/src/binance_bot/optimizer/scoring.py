"""三层综合评分目标函数、参数高原邻域生成与准入门禁（Promotion Gate）。"""

from __future__ import annotations

import math
import random
from typing import Any


MIN_OOS_T_STAT = 1.50


def compute_oos_t_stat(oos_metrics: dict[str, Any]) -> float:
    """优先读取已落库的 tStat，兼容历史记录时基于 expectancyR/stdR/closedTrades 回推。"""
    raw = oos_metrics.get("tStat")
    if raw is not None:
        try:
            val = float(raw)
            if math.isfinite(val):
                return val
        except (TypeError, ValueError):
            pass
    n = int(oos_metrics.get("closedTrades") or 0)
    exp_r = float(oos_metrics.get("expectancyR") or 0.0)
    std_r = float(oos_metrics.get("stdR") or 0.0)
    if n < 2 or std_r <= 1e-12:
        return 0.0
    return round(exp_r / (std_r / math.sqrt(n)), 3)


def _snap_value(val: float, step: float, hard_min: float, hard_max: float, is_int: bool) -> int | float:
    clamped = max(hard_min, min(hard_max, val))
    steps = round((clamped - hard_min) / step)
    snapped = hard_min + steps * step
    snapped = max(hard_min, min(hard_max, snapped))
    return round(snapped) if is_int else round(snapped, 6)


def evaluate_hard_gate(
    is_metrics: dict[str, Any],
    oos_metrics: dict[str, Any],
    stress: dict[str, Any],
    *,
    min_oos_trades: int = 80,
    min_oos_t_stat: float = MIN_OOS_T_STAT,
) -> tuple[bool, list[str]]:
    """第一层：硬性淘汰过滤（任一未过线即淘汰，绝不放行）。"""
    reasons: list[str] = []
    oos_trades = int(oos_metrics.get("closedTrades") or 0)
    oos_t_stat = compute_oos_t_stat(oos_metrics)
    oos_dd = float(oos_metrics.get("maxDrawdownPct") or 0.0)
    is_ann = float(is_metrics.get("annualizedReturnPct") or 0.0)
    oos_ann = float(oos_metrics.get("annualizedReturnPct") or 0.0)
    wfa_eff = oos_ann / max(is_ann, 1.0)

    pos_fold = float(stress.get("positiveFoldRatio") or 0.0)
    pos_sym = float(stress.get("positiveSymbolRatio") or 0.0)
    max_sym_share = float(stress.get("maxSymbolProfitShare") or 1.0)
    ret_2x = float(stress.get("doubleSlippageReturnPct") or 0.0)
    pf_2x = float(stress.get("doubleSlippageProfitFactor") or 0.0)
    ret_ex5 = float(stress.get("withoutTop5PctTradesReturnPct") or 0.0)
    pf_ex5 = float(stress.get("withoutTop5PctProfitFactor") or 0.0)

    if oos_trades < min_oos_trades:
        reasons.append(f"OOS 成交笔数 {oos_trades} < 最低门槛 {min_oos_trades}")
    if oos_t_stat < min_oos_t_stat:
        reasons.append(f"OOS 期望 t 检验 {oos_t_stat:.2f} < {min_oos_t_stat:.2f}（统计显著性不足）")
    if pos_fold < 0.60:
        reasons.append(f"盈利 Fold 占比 {pos_fold*100:.1f}% < 60%")
    if oos_dd > 18.0:
        reasons.append(f"OOS 最大回撤 {oos_dd:.2f}% > 18.0% 安全上限")
    if pos_sym < 0.60:
        reasons.append(f"正收益币种占比 {pos_sym*100:.1f}% < 60%")
    if max_sym_share > 0.40:
        reasons.append(f"单币最大盈利贡献 {max_sym_share*100:.1f}% > 40%")
    if ret_2x <= 0 or pf_2x < 1.05:
        reasons.append(f"2x 滑点压测未通过 (收益 {ret_2x:+.2f}%, PF {pf_2x:.2f})")
    if ret_ex5 <= 0 or pf_ex5 < 1.05:
        reasons.append(f"剔除前5%暴利单后未通过 (收益 {ret_ex5:+.2f}%, PF {pf_ex5:.2f})")
    if wfa_eff < 0.45:
        reasons.append(f"WFA 样本外效率比 {wfa_eff:.2f} < 0.45")

    return len(reasons) == 0, reasons


def compute_single_utility(
    is_metrics: dict[str, Any],
    oos_metrics: dict[str, Any],
    stress: dict[str, Any],
    *,
    min_oos_trades: int = 80,
    include_2x_stress: bool = True,
) -> float:
    """第二层：单点 OOS 稳健效用函数 U(theta)；邻域对比可关闭 2x 项以保证同口径。"""
    oos_ann = float(oos_metrics.get("annualizedReturnPct") or 0.0)
    oos_dd = float(oos_metrics.get("maxDrawdownPct") or 0.0)
    oos_sortino = float(oos_metrics.get("sortinoRatio") or 0.0)
    oos_sharpe = float(oos_metrics.get("sharpeRatio") or 0.0)
    is_sharpe = float(is_metrics.get("sharpeRatio") or 0.1)
    oos_pf = float(oos_metrics.get("profitFactor") or 0.0)
    oos_trades = int(oos_metrics.get("closedTrades") or 0)

    ret_2x = float(stress.get("doubleSlippageReturnPct") or 0.0)
    ret_ex5 = float(stress.get("withoutTop5PctTradesReturnPct") or 0.0)
    pos_sym = float(stress.get("positiveSymbolRatio") or 0.0)
    max_sym_share = float(stress.get("maxSymbolProfitShare") or 1.0)

    c_tilde = math.tanh((oos_ann / max(oos_dd, 5.0)) * 0.5)
    s_tilde = math.tanh(oos_sortino / 2.5)
    pf_tilde = math.tanh(max(0.0, oos_pf - 1.0)) if oos_pf >= 1.0 else -math.tanh(1.0 - oos_pf)
    r_stress = (
        0.5 * math.tanh(ret_2x / 20.0) + 0.5 * math.tanh(ret_ex5 / 20.0)
        if include_2x_stress
        else math.tanh(ret_ex5 / 20.0)
    )

    p_dd = 0.8 * ((max(0.0, oos_dd - 12.0) / 8.0) ** 2)
    p_gap = 0.35 * max(0.0, 1.0 - (oos_sharpe / max(is_sharpe, 0.1)))
    p_conc = 0.25 * max(0.0, max_sym_share - 0.25) + 0.20 * max(0.0, 0.75 - pos_sym)
    soft_cap = max(min_oos_trades + 70, 150)
    p_freq = 0.15 * max(0.0, 1.0 - (oos_trades / float(soft_cap)))

    utility = (0.35 * c_tilde) + (0.25 * s_tilde) + (0.20 * pf_tilde) + (0.20 * r_stress) - p_dd - p_gap - p_conc - p_freq
    return round(utility, 5)


def generate_neighbors(
    center_params: dict[str, int | float],
    param_specs: dict[str, dict[str, Any]],
    *,
    seed: int = 42,
    max_neighbors: int = 12,
) -> list[dict[str, Any]]:
    """生成 ±15% / ±20% 单轴邻域扰动与随机对角邻居，用于参数高原检验。"""
    seen: set[tuple[tuple[str, float], ...]] = {
        tuple((k, float(center_params[k])) for k in sorted(param_specs))
    }
    neighbors: list[dict[str, Any]] = []

    for pname, spec in param_specs.items():
        base_val = float(center_params[pname])
        step = float(spec["step"])
        h_min = float(spec["hardMin"])
        h_max = float(spec["hardMax"])
        is_int = bool(spec.get("isInt", False))
        for factor in (0.85, 1.15):
            raw = base_val * factor
            cand_val = _snap_value(raw, step, h_min, h_max, is_int)
            if float(cand_val) == base_val:
                delta = step if factor > 1.0 else -step
                cand_val = _snap_value(base_val + delta, step, h_min, h_max, is_int)
            cand = dict(center_params)
            cand[pname] = cand_val
            key = tuple((k, float(cand[k])) for k in sorted(param_specs))
            if key not in seen:
                seen.add(key)
                neighbors.append({"params": cand, "axis": pname, "tag": "minus15Pct" if factor < 1 else "plus15Pct"})

    rng = random.Random(seed)
    pnames = list(param_specs.keys())
    for _ in range(30):
        if len(neighbors) >= max_neighbors:
            break
        cand = dict(center_params)
        for pname in pnames:
            spec = param_specs[pname]
            base_val = float(center_params[pname])
            factor = rng.choice((0.80, 0.85, 1.15, 1.20))
            cand[pname] = _snap_value(
                base_val * factor,
                float(spec["step"]),
                float(spec["hardMin"]),
                float(spec["hardMax"]),
                bool(spec.get("isInt", False)),
            )
        key = tuple((k, float(cand[k])) for k in sorted(param_specs))
        if key not in seen:
            seen.add(key)
            neighbors.append({"params": cand, "axis": "diagonal", "tag": "diag"})

    return neighbors[:max_neighbors]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * max(0.0, min(1.0, pct))
    lo = math.floor(idx)
    hi = min(len(ordered) - 1, lo + 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def compute_plateau_score(
    center_u: float,
    neighbor_evals: list[dict[str, Any]],
) -> dict[str, Any]:
    """第三层：融合邻域均值、20 分位下界与孤岛尖峰惩罚，得到最终目标分 J(theta)。"""
    if not neighbor_evals:
        return {
            "centerScore": round(center_u, 4),
            "neighborMeanScore": 0.0,
            "neighborQ20Score": 0.0,
            "neighborMinScore": 0.0,
            "neighborPositiveRatio": 0.0,
            "neighborProfitableRatio": 0.0,
            "neighborDdPassRatio": 0.0,
            "spikePenalty": round(max(0.0, center_u) * 0.5, 4),
            "compositeScore": round(center_u * 0.3, 4),
            "paramSensitivity": {},
            "points": [],
        }

    u_vals = [float(n["singleScore"]) for n in neighbor_evals]
    mean_u = sum(u_vals) / len(u_vals)
    q20_u = _percentile(u_vals, 0.20)
    min_u = min(u_vals)
    pos_cnt = sum(
        1
        for n in neighbor_evals
        if float(n["oosReturnPct"]) > 0.0 and float(n["oosMaxDdPct"]) <= 20.0
    )
    prof_cnt = sum(1 for n in neighbor_evals if float(n["oosReturnPct"]) > 0.0)
    dd_pass_cnt = sum(1 for n in neighbor_evals if float(n["oosMaxDdPct"]) <= 20.0)
    rho_pos = pos_cnt / len(neighbor_evals)
    rho_prof = prof_cnt / len(neighbor_evals)
    rho_dd = dd_pass_cnt / len(neighbor_evals)
    spike_penalty = 0.50 * max(0.0, center_u - mean_u)
    composite = (0.30 * center_u) + (0.45 * mean_u) + (0.25 * q20_u) - spike_penalty

    sensitivity: dict[str, dict[str, float]] = {}
    for n in neighbor_evals:
        axis = str(n.get("axis") or "")
        tag = str(n.get("tag") or "")
        if axis and axis != "diagonal" and tag in ("minus15Pct", "plus15Pct"):
            sensitivity.setdefault(axis, {"center": round(center_u, 4)})
            sensitivity[axis][tag] = round(float(n["singleScore"]), 4)

    return {
        "centerScore": round(center_u, 4),
        "neighborMeanScore": round(mean_u, 4),
        "neighborQ20Score": round(q20_u, 4),
        "neighborMinScore": round(min_u, 4),
        "neighborPositiveRatio": round(rho_pos, 4),
        "neighborProfitableRatio": round(rho_prof, 4),
        "neighborDdPassRatio": round(rho_dd, 4),
        "spikePenalty": round(spike_penalty, 4),
        "compositeScore": round(composite, 4),
        "paramSensitivity": sensitivity,
        "points": [
            {
                "params": n["params"],
                "axis": n.get("axis", ""),
                "tag": n.get("tag", ""),
                "singleScore": round(float(n["singleScore"]), 4),
                "oosReturnPct": round(float(n["oosReturnPct"]), 2),
                "oosMaxDdPct": round(float(n["oosMaxDdPct"]), 2),
                "closedTrades": int(n.get("closedTrades") or 0),
            }
            for n in neighbor_evals
        ],
    }


class PromotionGate:
    """代码硬执行准入门禁：唯一决定候选参数是否有资格申请解封盲测锁箱。"""

    @staticmethod
    def evaluate(
        trial: dict[str, Any],
        *,
        min_oos_trades: int = 80,
        min_oos_t_stat: float = MIN_OOS_T_STAT,
    ) -> dict[str, Any]:
        is_m = trial.get("isMetrics") or {}
        oos_m = trial.get("oosMetrics") or {}
        stress = trial.get("stress") or {}
        nb = trial.get("neighborhood") or {}

        hard_ok, hard_reasons = evaluate_hard_gate(
            is_m, oos_m, stress, min_oos_trades=min_oos_trades, min_oos_t_stat=min_oos_t_stat
        )
        oos_t_stat = compute_oos_t_stat(oos_m)
        rho_pos = float(nb.get("neighborPositiveRatio") or 0.0)
        mean_nb = float(nb.get("neighborMeanScore") or 0.0)
        comp_score = float(trial.get("compositeScore") or 0.0)
        is_ann = float(is_m.get("annualizedReturnPct") or 0.0)
        oos_ann = float(oos_m.get("annualizedReturnPct") or 0.0)
        wfa_eff = oos_ann / max(is_ann, 1.0)

        checks = [
            {
                "name": "OOS 最小成交笔数",
                "passed": int(oos_m.get("closedTrades") or 0) >= min_oos_trades,
                "actual": int(oos_m.get("closedTrades") or 0),
                "threshold": f">= {min_oos_trades}",
            },
            {
                "name": "OOS 期望 t 检验",
                "passed": oos_t_stat >= min_oos_t_stat,
                "actual": f"t={oos_t_stat:.2f}",
                "threshold": f">= {min_oos_t_stat:.2f}",
            },
            {
                "name": "OOS 最大回撤红线",
                "passed": float(oos_m.get("maxDrawdownPct") or 100.0) <= 18.0,
                "actual": f"{float(oos_m.get('maxDrawdownPct') or 0.0):.2f}%",
                "threshold": "<= 18.0%",
            },
            {
                "name": "盈利 Fold 占比",
                "passed": float(stress.get("positiveFoldRatio") or 0.0) >= 0.60,
                "actual": f"{float(stress.get('positiveFoldRatio') or 0.0)*100:.1f}%",
                "threshold": ">= 60%",
            },
            {
                "name": "正收益币种占比",
                "passed": float(stress.get("positiveSymbolRatio") or 0.0) >= 0.60,
                "actual": f"{float(stress.get('positiveSymbolRatio') or 0.0)*100:.1f}%",
                "threshold": ">= 60%",
            },
            {
                "name": "单币最大盈利占比",
                "passed": float(stress.get("maxSymbolProfitShare") or 1.0) <= 0.40,
                "actual": f"{float(stress.get('maxSymbolProfitShare') or 1.0)*100:.1f}%",
                "threshold": "<= 40%",
            },
            {
                "name": "2x 滑点压力测试",
                "passed": float(stress.get("doubleSlippageReturnPct") or 0.0) > 0
                and float(stress.get("doubleSlippageProfitFactor") or 0.0) >= 1.05,
                "actual": f"{float(stress.get('doubleSlippageReturnPct') or 0.0):+.2f}% / PF {float(stress.get('doubleSlippageProfitFactor') or 0.0):.2f}",
                "threshold": "> 0% 且 PF >= 1.05",
            },
            {
                "name": "剔除前5%暴利单",
                "passed": float(stress.get("withoutTop5PctTradesReturnPct") or 0.0) > 0
                and float(stress.get("withoutTop5PctProfitFactor") or 0.0) >= 1.05,
                "actual": f"{float(stress.get('withoutTop5PctTradesReturnPct') or 0.0):+.2f}% / PF {float(stress.get('withoutTop5PctProfitFactor') or 0.0):.2f}",
                "threshold": "> 0% 且 PF >= 1.05",
            },
            {
                "name": "WFA 样本外效率比",
                "passed": wfa_eff >= 0.45,
                "actual": f"{wfa_eff:.2f}",
                "threshold": ">= 0.45",
            },
            {
                "name": "参数高原正期望占比",
                "passed": rho_pos >= 0.80,
                "actual": f"{rho_pos*100:.1f}%",
                "threshold": ">= 80%",
            },
            {
                "name": "邻域高原均值效用",
                "passed": mean_nb > 0.0,
                "actual": f"{mean_nb:.3f}",
                "threshold": "> 0.000",
            },
            {
                "name": "最终高原综合分",
                "passed": comp_score > 0.15,
                "actual": f"{comp_score:.3f}",
                "threshold": "> 0.150",
            },
        ]

        reject_reasons = list(hard_reasons)
        if rho_pos < 0.80:
            reject_reasons.append(f"邻域正期望达标率 {rho_pos*100:.1f}% < 80%（疑似孤岛尖峰）")
        if mean_nb <= 0.0:
            reject_reasons.append(f"邻域平均效用 {mean_nb:.3f} <= 0")
        if comp_score <= 0.15:
            reject_reasons.append(f"高原综合分 {comp_score:.3f} <= 0.15")

        passed = hard_ok and rho_pos >= 0.80 and mean_nb > 0.0 and comp_score > 0.15
        return {
            "passed": passed,
            "checks": checks,
            "rejectReasons": reject_reasons,
            "evaluatedTrialId": str(trial.get("trialId") or ""),
            "compositeScore": round(comp_score, 4),
        }
