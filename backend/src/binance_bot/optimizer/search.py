"""参数空间定义与 Optuna TPE / 确定性拉丁超立方粗粒度搜索采样器。"""

from __future__ import annotations

import copy
import math
import random
from typing import Any

from binance_bot.core.strategy import S1Params

# 首期 s1_donchian 开放的周期白名单
SUPPORTED_S1_TIMEFRAMES: tuple[str, ...] = ("1h", "4h")


def build_optimizer_capabilities(min_oos_t_stat: float = 1.50) -> dict[str, Any]:
    """返回优化器能力与计算口径（供前端元信息接口与对话 Agent 共享同一事实源）。"""
    return {
        "supportedStrategies": ["s1_donchian"],
        "supportedTimeframes": list(SUPPORTED_S1_TIMEFRAMES),
        "s2SwitchesAffectOptimizer": False,
        "enableShortFalseMeansLongOnly": True,
        "defaultEmbargoDays": 0,
        "embargoDaysRange": [0, 14],
        "minOosTStat": float(min_oos_t_stat),
        "warmupBars": 210,
        "capitalAllocationModel": "多币种共享保证金池 + 以损定仓(2%风险/笔, 上限80%净值名义, 最多3并发仓, 同K线按ADX14降序排队)",
        "samplingDeterminism": "优先 Optuna TPE，无则确定性网格/LHS；每轮与邻域种子固定可复现",
        "plateauFormula": "J = 0.30*center + 0.45*neighborMean + 0.25*neighborQ20 - 0.50*max(0, center - neighborMean)",
    }


# 首期 s1_donchian 严格限定 4 个可调核心参数，其余参数与风控红线全部锁死
S1_PARAM_SPECS: dict[str, dict[str, Any]] = {
    "dc_entry_period": {
        "label": "突破入场周期",
        "isInt": True,
        "default": 20,
        "hardMin": 12,
        "hardMax": 48,
        "step": 2,
    },
    "adx_threshold": {
        "label": "ADX 过滤阈值",
        "isInt": False,
        "default": 20.0,
        "hardMin": 14.0,
        "hardMax": 32.0,
        "step": 2.0,
    },
    "init_sl_atr_mult": {
        "label": "初始止损 ATR 倍数",
        "isInt": False,
        "default": 2.0,
        "hardMin": 1.5,
        "hardMax": 3.5,
        "step": 0.25,
    },
    "trailing_atr_mult": {
        "label": "追踪止盈 ATR 倍数",
        "isInt": False,
        "default": 2.5,
        "hardMin": 1.8,
        "hardMax": 4.5,
        "step": 0.25,
    },
}


def build_initial_s1_space() -> dict[str, dict[str, Any]]:
    space: dict[str, dict[str, Any]] = {}
    for pname, spec in S1_PARAM_SPECS.items():
        space[pname] = {
            "label": spec["label"],
            "isInt": spec["isInt"],
            "min": spec["hardMin"],
            "max": spec["hardMax"],
            "step": spec["step"],
            "hardMin": spec["hardMin"],
            "hardMax": spec["hardMax"],
            "default": spec["default"],
        }
    return space


def build_s1_params(overrides: dict[str, int | float] | None = None) -> S1Params:
    """将 4 维优化参数合并到锁死的默认 S1Params 底座。"""
    if not overrides:
        return S1Params()
    allowed: dict[str, Any] = {}
    for k, spec in S1_PARAM_SPECS.items():
        if k not in overrides:
            continue
        raw = float(overrides[k])
        clamped = max(float(spec["hardMin"]), min(float(spec["hardMax"]), raw))
        allowed[k] = round(clamped) if spec["isInt"] else round(clamped, 6)
    return S1Params(**allowed)


def space_is_converged(space: dict[str, dict[str, Any]]) -> bool:
    """当全部可调参数区间宽度均已收缩到 <= 3 个离散步长时判定为已收敛。"""
    for spec in space.values():
        step = max(1e-6, float(spec["step"]))
        n_steps = (float(spec["max"]) - float(spec["min"])) / step
        if n_steps > 3.0 + 1e-6:
            return False
    return True


def _param_key(params: dict[str, int | float], names: list[str]) -> tuple[float, ...]:
    return tuple(round(float(params[n]), 6) for n in names)


def _discrete_values(spec: dict[str, Any]) -> list[int | float]:
    lo = float(spec["min"])
    hi = float(spec["max"])
    step = float(spec["step"])
    is_int = bool(spec.get("isInt", False))
    vals: list[int | float] = []
    idx = 0
    while True:
        v = lo + idx * step
        if v > hi + 1e-9:
            break
        vals.append(round(v) if is_int else round(v, 6))
        idx += 1
    if not vals:
        vals.append(round(lo) if is_int else round(lo, 6))
    return vals


def sample_candidates(
    space: dict[str, dict[str, Any]],
    n_trials: int,
    *,
    seed: int = 42,
    past_trials: list[dict[str, Any]] | None = None,
) -> list[dict[str, int | float]]:
    """优先使用 Optuna TPE 采样（若已安装），否则回退为确定性分层拉丁超立方采样。"""
    names = sorted(space.keys())
    seen: set[tuple[float, ...]] = set()
    for t in past_trials or []:
        p = t.get("params") or {}
        if all(n in p for n in names):
            seen.add(_param_key(p, names))

    domain = {n: _discrete_values(space[n]) for n in names}
    max_combos = 1
    for vals in domain.values():
        max_combos *= max(1, len(vals))
    target = min(max(1, int(n_trials)), max_combos)

    try:
        import optuna

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        sampler = optuna.samplers.TPESampler(seed=seed, multivariate=True)
        study = optuna.create_study(direction="maximize", sampler=sampler)
        for t in past_trials or []:
            p = t.get("params") or {}
            score = t.get("compositeScore")
            if score is None:
                score = t.get("singleScore")
            if score is None or not all(n in p for n in names):
                continue
            if not all(float(space[n]["min"]) <= float(p[n]) <= float(space[n]["max"]) for n in names):
                continue
            distributions = {n: optuna.distributions.CategoricalDistribution(domain[n]) for n in names}
            frozen_params = {
                n: min(domain[n], key=lambda v: abs(float(v) - float(p[n])))
                for n in names
            }
            try:
                study.add_trial(
                    optuna.trial.create_trial(
                        params=frozen_params,
                        distributions=distributions,
                        value=float(score),
                    )
                )
            except ValueError:
                continue

        out: list[dict[str, int | float]] = []
        for _ in range(target * 4):
            if len(out) >= target:
                break
            trial = study.ask({n: optuna.distributions.CategoricalDistribution(domain[n]) for n in names})
            cand = {n: trial.params[n] for n in names}
            key = _param_key(cand, names)
            if key not in seen:
                seen.add(key)
                out.append(cand)
        if out:
            return out
    except ImportError:
        pass

    # 确定性分层拉丁超立方 + 网格补齐回退
    rng = random.Random(seed)
    out = []
    if target > 0 and max_combos <= target * 2:
        all_items: list[dict[str, int | float]] = [{}]
        for n in names:
            nxt: list[dict[str, int | float]] = []
            for base in all_items:
                for val in domain[n]:
                    row = dict(base)
                    row[n] = val
                    nxt.append(row)
            all_items = nxt
        rng.shuffle(all_items)
        for cand in all_items:
            key = _param_key(cand, names)
            if key not in seen:
                seen.add(key)
                out.append(cand)
                if len(out) >= target:
                    return out
        return out

    # Latin Hypercube 采样
    buckets: dict[str, list[int]] = {}
    for n in names:
        order = list(range(target))
        rng.shuffle(order)
        buckets[n] = order
    for i in range(target):
        lhs_cand: dict[str, int | float] = {}
        for n in names:
            vals = domain[n]
            frac = (buckets[n][i] + rng.random()) / float(target)
            idx = min(len(vals) - 1, math.floor(frac * len(vals)))
            lhs_cand[n] = vals[idx]
        key = _param_key(lhs_cand, names)
        if key not in seen:
            seen.add(key)
            out.append(lhs_cand)

    # 若发生去重缩减则随机补齐
    for _ in range(target * 6):
        if len(out) >= target:
            break
        rand_cand = {n: rng.choice(domain[n]) for n in names}
        key = _param_key(rand_cand, names)
        if key not in seen:
            seen.add(key)
            out.append(rand_cand)
    return out


def clone_space(space: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return copy.deepcopy(space)


def _snap_to_step(val: float, *, hard_min: float, hard_max: float, step: float, is_int: bool) -> int | float:
    clamped = max(hard_min, min(hard_max, val))
    snapped = hard_min + round((clamped - hard_min) / step) * step
    snapped = max(hard_min, min(hard_max, snapped))
    return round(snapped) if is_int else round(snapped, 4)


def apply_search_space_override(
    base_space: dict[str, dict[str, Any]],
    override: dict[str, dict[str, Any]] | None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """校验并将 4 维白名单搜索区间覆写合并至基础搜索空间。"""
    space = copy.deepcopy(base_space)
    if not override:
        return space, []
    if not isinstance(override, dict):
        raise TypeError("searchSpaceOverride 必须为对象映射")

    diffs: list[dict[str, Any]] = []
    for key, raw_range in override.items():
        if key not in S1_PARAM_SPECS or key not in space:
            raise ValueError(f"不允许覆写白名单外参数: {key}")
        if not isinstance(raw_range, dict) or "min" not in raw_range or "max" not in raw_range:
            raise ValueError(f"参数 {key} 必须同时包含 min 和 max 数值")
        try:
            raw_min = float(raw_range["min"])
            raw_max = float(raw_range["max"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"参数 {key} 的上下界必须为合法数值") from exc
        if not (math.isfinite(raw_min) and math.isfinite(raw_max)):
            raise ValueError(f"参数 {key} 的上下界不能为 NaN 或无穷大")

        spec = space[key]
        hard_min = float(spec["hardMin"])
        hard_max = float(spec["hardMax"])
        step = max(1e-6, float(spec["step"]))
        is_int = bool(spec.get("isInt", False))
        default_min = spec["min"]
        default_max = spec["max"]

        lo = _snap_to_step(raw_min, hard_min=hard_min, hard_max=hard_max, step=step, is_int=is_int)
        hi = _snap_to_step(raw_max, hard_min=hard_min, hard_max=hard_max, step=step, is_int=is_int)
        if float(hi) - float(lo) < 2.0 * step - 1e-9:
            raise ValueError(f"参数 {key} 区间 [{lo}, {hi}] 过窄，至少需包含 2 个步长 ({step})")

        spec["min"] = lo
        spec["max"] = hi
        if float(lo) != float(default_min) or float(hi) != float(default_max):
            diffs.append(
                {
                    "param": key,
                    "label": str(spec.get("label") or key),
                    "defaultMin": default_min,
                    "defaultMax": default_max,
                    "min": lo,
                    "max": hi,
                    "step": spec["step"],
                    "hardMin": spec["hardMin"],
                    "hardMax": spec["hardMax"],
                }
            )
    return space, diffs
