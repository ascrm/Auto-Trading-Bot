"""全局只读量化审计对话 Agent（直读 SQLite 实验账本/配置/参数包/退化监控，严禁下单或改写风控）。"""

from __future__ import annotations

import asyncio
import codecs
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict
from typing import Any

import aiohttp
import aiosqlite

from binance_bot.bus.base import SNAP_DRIFT, BusAdapter
from binance_bot.config.settings import load_config, load_env_settings, to_binance_symbol, validate_http_url
from binance_bot.core.strategy import S1Params
from binance_bot.data.market_store import TIMEFRAME_MS
from binance_bot.data.repository import TradingRepository
from binance_bot.logging_setup import get_logger, redact_text
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.portfolio_sim import build_wfa_folds
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.read_tools import STRATEGY_IMPL_SECTIONS, get_strategy_implementation
from binance_bot.optimizer.scoring import MIN_OOS_T_STAT
from binance_bot.optimizer.search import (
    S1_PARAM_SPECS,
    SUPPORTED_S1_TIMEFRAMES,
    apply_search_space_override,
    build_initial_s1_space,
    build_optimizer_capabilities,
)
from binance_bot.optimizer.vault import DatasetSplitter, RiskInvariantGuard, check_holdout_overlap

_USDT_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}USDT$")
_ALLOWED_CONTEXT_KEYS = ("route", "sessionId", "activeSessionId", "symbol", "linkedSessionIds")


def sanitize_chat_context(raw: dict[str, Any] | None) -> dict[str, Any]:
    """白名单过滤并限长前端页面上下文，防止超长或恶意文本注入 system prompt。"""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key in _ALLOWED_CONTEXT_KEYS:
        val = raw.get(key)
        if val is None:
            continue
        if key == "linkedSessionIds":
            if isinstance(val, list):
                cleaned[key] = [str(x).strip()[:80] for x in val[:20] if str(x).strip()]
        else:
            text = str(val).strip()[:120]
            if text:
                cleaned[key] = text
    if len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8")) > 1024:
        cleaned.pop("linkedSessionIds", None)
    if len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8")) > 1024:
        return {}
    return cleaned


async def _await_with_disconnect(
    coro: Awaitable[Any],
    is_disconnected: Callable[[], Awaitable[bool]] | None,
) -> tuple[bool, Any]:
    """等待上游网络协程并在首包挂起期间响应客户端断连。"""
    if is_disconnected is None:
        return False, await coro
    task = asyncio.ensure_future(coro)
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=0.4)
            if done:
                return False, task.result()
            if await is_disconnected():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return True, None
        return False, task.result()
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise

_CHAT_SYSTEM_PROMPT = """你是部署在 Binance USDⓈ-M U 本位永续合约交易终端内的「AI 量化审计与答疑助手」。
你的服务对象是准备使用 500~1500 USDT 真实资金上主网实战的交易者（账户最大回撤红线 20%，3x 逐仓，默认单笔风险 2%）。

你的职责与铁律：
1. **通俗清晰地答疑**：解释策略参数（如 `dc_entry_period`、`adx_threshold`、`init_sl_atr_mult`、`trailing_atr_mult`、`ema_period` 等）、回测指标（Sharpe/Sortino/Calmar/PF/WFA/高原分/Page-Hinkley/2x滑点压测/去前5%暴利单）与风控规则时，用直观中文配实际数值范围解释“它影响什么、调大调小的利弊”。
2. **证据驱动的冷酷审计**：只要用户问到“当前配置、某次优化会话、过拟合风险、最差亏损单、能否上实盘、退化监控状态、参数包”等具体事实时，**必须先调用只读工具读取真实 SQLite 数据再作答**，严禁编造任何数字或交易 ID！
3. **人机共决提案机制**：当用户希望发起新优化实验、基于某次诊断结果收窄搜索空间、或设计对比实验方案时，调用 `propose_optimizer_run` 生成经过严格校验的结构化提案卡片。该工具**不会自动启动任务**，必须由用户在前端卡片上人工点击「确认并启动优化」。
4. **严格只读与防盲测泄露**：你无权下单、无权修改配置或风控参数、无权解封 Holdout 盲测锁箱、无权激活参数包；若某会话的盲测状态仍是 `SEALED`，明确告知盲测未解封并尊重隔离。
5. **反过拟合审计视角**：评估优化会话时重点检查：① IS 与 OOS 衰减/剪刀差；② 邻域高原正期望率是否 >=80% 且无孤岛尖峰；③ 2x 滑点与剔除前 5% 暴利单后是否仍盈利；④ 跨币种盈利占比与单币集中度；⑤ OOS 笔数与期望 `t` 检验统计显著性（门禁 `t >= 1.50`）；⑥ AI 历史校验是否有过拒单/幻觉记录。宁可劝用户淘汰不达标策略，也绝不鼓励强行上实盘。
6. **系统真实能力与计算口径铁律**（禁止凭空猜测）：
   - 优化器当前仅支持策略一 `s1_donchian`，支持 K 线周期 `1h` 与 `4h`；系统设置中的 `s2a_squeeze_long` / `s2b_exhaustion_short` 仅作用于实盘/模拟盘扫描，**不影响优化器**，禁止建议用户开启 S2 开关以等待优化器支持 S2。
   - `enableShort=false` 即严格纯做多（Long-Only，`DOWNTREND` 不会触发多单），可直接通过提案验证关闭空头。
   - 成本口径：引擎实际执行 `feeRate = max(0.0005, runtime.fee_rate)` 与 `slippageRate = max(0.0010, runtime.slippage_rate)`，请同时核对 `lockedRiskInvariants` 的生效值与下界值（`minFeeRate`/`minSlippageRate`）；若 `runtime.fee_rate` 高于永续 Taker 费率（如 `0.001`），需指出是用户系统配置偏高而非回测少算。
   - 仓位与撮合：多币种共享保证金池、次根开盘成交（`NEXT_BAR_OPEN`）、同根 K 线多信号按 `ADX14` 降序排队、最多 3 并发仓、单笔按总净值 2% 风险额以损定仓（上限 80% 净值名义敞口）。
   - 预热与复现性：自动前推 210 根 K 线预热（不污染样本），轮次与邻域采样使用固定确定性种子，同数据指纹可复现。
   - 评分与门禁：单点效用融合 Calmar(35%)/Sortino(25%)/PF(20%)/压力测试(20%) 并扣减回撤/衰减/集中度/样本量惩罚；高原综合分 `J = 0.30*center + 0.45*neighborMean + 0.25*neighborQ20 - 0.50*max(0, center - neighborMean)`；硬门禁共 12 项（含 OOS 期望 `t >= 1.50`），`4h` 下样本频率约降为 `1h` 的 1/4，提案 `4h` 时须提醒用户兼顾 `lookbackMonths`（建议 18~24 月）与 `oosDays`。
   - 双口径熔断与高原拆分：审计 WFA 逐折与高原结果时，必须核对 `bestTrial.stress.haltModeComparison`（`crossFoldHalt` 模拟实盘熔断 vs `perFoldIndependent` 分折独立评估），区分「因上折触发 20% 熔断导致后续折停机（`haltedByPrevFold=true`）」与「策略真实无信号/边缘衰减」；同时核对 `neighborhood.neighborProfitableRatio`（纯正收益占比）与 `neighborDdPassRatio`（回撤≤20%占比），避免将“盈利但略超 20% 回撤”误判为亏损孤岛。
7. **策略源码只读审计**：当用户询问策略内部算法/实现细节，或需要判断参数调整无效、样本骤降、保本微亏、该继续调参还是 `STOP_NO_EDGE` 时，调用 `get_strategy_implementation` 按白名单切片读取真实源码，严禁凭记忆猜公式；坚持“源码解释机理，数据决定结论”，任何数值与交易 ID 仍必须来自只读账本工具。
8. 输出简洁精炼的中文 Markdown（善用短列表、表格、加粗关键结论与数字对比）。"""

CHAT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_system_config_and_params",
            "description": "读取当前系统生效的运行配置、锁死硬风控红线、S1 可调 4 参数白名单边界及当前激活的 S1 参数值。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_optimizer_sessions",
            "description": "列出最近的防过拟合优化会话摘要列表。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_optimizer_session_audit",
            "description": "读取指定优化会话的完整审计报告（各轮搜索区间、最优 Trial 的 IS/OOS 指标、成本拆解、压力测试、行情状态与币种归因、高原分布、门禁检查、AI 校验记录与盲测锁箱状态）。",
            "parameters": {
                "type": "object",
                "properties": {"session_id": {"type": "string", "description": "优化会话 ID"}},
                "required": ["session_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_session_worst_trades",
            "description": "查询指定优化会话最优或某个 Trial 的 OOS 最差亏损单详情（严禁访问未解封盲测集）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "trial_id": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
                    "regime": {"type": "string", "enum": ["UPTREND", "DOWNTREND", "SIDEWAYS"]},
                    "symbol": {"type": "string"},
                    "mode": {
                        "type": "string",
                        "enum": ["cross_fold_halt", "per_fold_independent"],
                        "default": "cross_fold_halt",
                        "description": "查询口径：cross_fold_halt(模拟实盘跨折熔断) 或 per_fold_independent(分折独立不跨折熔断)",
                    },
                },
                "required": ["session_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_profiles_and_drift_status",
            "description": "查询已签发的策略参数包（含 SHA256 校验状态）以及当前实盘退化监控 L0~L3 状态。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_recent_backtests",
            "description": "查询最近普通单次 UI 回测的历史摘要列表。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 8}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_strategy_implementation",
            "description": "按固定枚举白名单只读读取策略算法、风控定仓与多币种组合撮合的真实 Python 源码切片（严禁访问任意文件）。解释策略内部机理或排查参数死区/硬截断/结构瓶颈时按需调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "enum": list(STRATEGY_IMPL_SECTIONS),
                        "description": (
                            "切片标识：s1_spec(结构化S1规则与耦合盲区摘要)、s1_entry(S1入场源码与S1Params)、"
                            "s1_exit(S1追踪与保本移损源码)、s2a_entry(2A轧空做多入场源码)、"
                            "s2b_entry(2B撤退做空入场源码)、position_exit(统一硬止损/固定止盈/2A与2B退场源码)、"
                            "risk_sizing(以损定仓/费率拦截/回撤熔断源码)、"
                            "portfolio_execution(多币种组合次根开盘撮合与风控主循环源码)"
                        ),
                    }
                },
                "required": ["section"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_optimizer_run",
            "description": "仅用于只读校验并生成「防过拟合优化启动提案卡片」供用户人工确认；本工具不会自动启动优化任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "提案简短标题（中文）"},
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "USDT 永续合约标的池，至少 3 个，例如 [\"BTCUSDT\", \"ETHUSDT\", \"SOLUSDT\"]",
                    },
                    "timeframe": {
                        "type": "string",
                        "enum": ["1h", "4h"],
                        "default": "1h",
                        "description": "K 线周期（1h 或 4h）",
                    },
                    "rationale": {"type": "string", "description": "提出该方案或收缩搜索空间的诊断依据"},
                    "lookbackMonths": {"type": "integer", "minimum": 6, "maximum": 24, "default": 12},
                    "maxRounds": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
                    "trialsPerRound": {"type": "integer", "minimum": 8, "maximum": 60, "default": 20},
                    "isDays": {"type": "integer", "minimum": 30, "maximum": 180, "default": 90},
                    "oosDays": {"type": "integer", "minimum": 14, "maximum": 60, "default": 30},
                    "embargoDays": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 14,
                        "default": 0,
                        "description": "可选：WFA 中 IS 与 OOS 之间的隔离天数（0~14，默认 0）",
                    },
                    "minOosTrades": {"type": "integer", "minimum": 20, "maximum": 200, "default": 80},
                    "useAi": {"type": "boolean", "default": True},
                    "enableShort": {
                        "type": "boolean",
                        "default": True,
                        "description": "是否允许做空信号；设为 false 即严格纯做多（Long-Only）",
                    },
                    "initialUsdt": {"type": "number", "minimum": 100, "maximum": 100000, "default": 500},
                    "searchSpaceOverride": {
                        "type": "object",
                        "description": "可选：4 维白名单参数子集覆写（dc_entry_period/adx_threshold/init_sl_atr_mult/trailing_atr_mult），每项为 {\"min\": x, \"max\": y}",
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                            },
                            "required": ["min", "max"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["title", "symbols", "rationale"],
                "additionalProperties": False,
            },
        },
    },
]


class AgentChatTools:
    """严格只读数据查询器：供对话助手按需读取真实账本与状态。"""

    def __init__(self, repo: TradingRepository, bus: BusAdapter, *, max_calls: int = 6) -> None:
        self.repo = repo
        self.bus = bus
        self.ledger = OptimizationLedger(repo)
        self.profile_store = StrategyProfileStore(repo)
        self.max_calls = max(1, int(max_calls))
        self.calls_made = 0
        self.trace: list[dict[str, Any]] = []
        self.proposals: list[dict[str, Any]] = []

    async def execute(self, tool_name: str, raw_args: dict[str, Any]) -> str:
        if self.calls_made >= self.max_calls:
            return json.dumps({"error": f"已达本轮只读工具调用上限 ({self.max_calls} 次)，请直接汇总回答。"}, ensure_ascii=False)
        self.calls_made += 1
        try:
            result = await self._dispatch(tool_name, raw_args)
        except (RuntimeError, ValueError, TypeError, KeyError, OSError, aiosqlite.Error) as exc:
            result = {"error": f"只读查询失败: {exc}"}

        encoded = json.dumps(result, ensure_ascii=False, default=str)
        if len(encoded) > 12_000:
            encoded = encoded[:11_900] + '..."truncated":true}'
        self.trace.append({"tool": tool_name, "args": raw_args, "resultBytes": len(encoded)})
        return encoded

    async def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "get_system_config_and_params":
            fallback = await asyncio.to_thread(load_config)
            cfg = await self.repo.ensure_bot_config_seeded(fallback)
            active_id = (cfg.active_s1_profile_id or "").strip()
            active_params = asdict(S1Params())
            profile_status = "DEFAULT"
            if active_id:
                try:
                    prof = await self.profile_store.load_and_verify_profile(active_id)
                    active_params = prof.get("params") or active_params
                    profile_status = f"VERIFIED:{active_id}"
                except ProfileTamperedError as exc:
                    profile_status = f"TAMPERED:{exc}"
                except FileNotFoundError:
                    profile_status = f"MISSING:{active_id}"
            return {
                "mode": cfg.mode,
                "activeS1ProfileStatus": profile_status,
                "activeS1Params": active_params,
                "tunableS1ParamSpecs": S1_PARAM_SPECS,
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
            }

        if tool_name == "list_optimizer_sessions":
            limit = max(1, min(int(args.get("limit") or 10), 20))
            return {"sessions": await self.ledger.list_sessions(limit=limit)}

        if tool_name == "get_optimizer_session_audit":
            sid = str(args.get("session_id") or "").strip()
            if not sid:
                return {"error": "缺少 session_id"}
            detail = await self.ledger.get_session_audit_summary(sid)
            if detail is None:
                return {"error": f"未找到优化会话 {sid}"}
            best = detail.get("bestTrial") or {}
            nb = dict(best.get("neighborhood") or {})
            nb.pop("points", None)
            audit = detail.get("holdoutAudit") or {}
            holdout_view: dict[str, Any] = {"status": audit.get("status", "UNKNOWN")}
            if audit.get("status") == "CONSUMED":
                holdout_view.update(
                    {
                        "passed": audit.get("passed"),
                        "rejectReasons": audit.get("rejectReasons"),
                        "holdoutMetrics": audit.get("holdoutMetrics"),
                        "holdoutStress": audit.get("holdoutStress"),
                    }
                )
            else:
                holdout_view["note"] = "盲测锁箱处于 SEALED 密封状态，严禁提前读取盲测数据"

            ai_summary = [
                {
                    "roundIndex": a.get("roundIndex"),
                    "attempt": a.get("attempt"),
                    "status": a.get("status"),
                    "action": (a.get("parsedDecision") or {}).get("action"),
                    "overfittingRiskScore": (a.get("parsedDecision") or {}).get("overfitting_risk_score"),
                    "validationErrors": a.get("validationErrors"),
                    "diagnosisSummary": (a.get("parsedDecision") or {}).get("diagnosis_summary"),
                }
                for a in (detail.get("aiDecisions") or [])
            ]
            best_stress = dict(best.get("stress") or {})
            hmc = best_stress.get("haltModeComparison")
            if isinstance(hmc, dict):
                hmc_copy = dict(hmc)
                indep = hmc_copy.get("perFoldIndependent")
                if isinstance(indep, dict):
                    indep_copy = dict(indep)
                    indep_copy.pop("equityCurve", None)
                    hmc_copy["perFoldIndependent"] = indep_copy
                best_stress["haltModeComparison"] = hmc_copy
            return {
                "sessionId": detail["sessionId"],
                "strategy": detail["strategy"],
                "timeframe": detail["timeframe"],
                "symbols": detail["symbols"],
                "status": detail["status"],
                "datasetFingerprint": detail.get("datasetFingerprint", ""),
                "config": detail.get("config") or {},
                "currentRound": detail["currentRound"],
                "maxRounds": detail["maxRounds"],
                "bestTrialId": detail["bestTrialId"],
                "bestScore": detail["bestScore"],
                "rounds": detail.get("rounds") or [],
                "bestTrial": {
                    "params": best.get("params"),
                    "isMetrics": best.get("isMetrics"),
                    "oosMetrics": best.get("oosMetrics"),
                    "costBreakdown": best.get("costBreakdown"),
                    "stress": best_stress,
                    "regimeAttribution": best.get("regimeAttribution"),
                    "symbolBreakdown": (best.get("symbolBreakdown") or [])[:15],
                    "neighborhoodSummary": nb,
                    "passedHardGate": best.get("passedHardGate"),
                    "rejectReasons": best.get("rejectReasons"),
                },
                "wfaFolds": detail.get("wfaFolds") or [],
                "gateResult": detail.get("gateResult") or {},
                "aiDecisionsAudit": ai_summary,
                "holdoutAudit": holdout_view,
            }

        if tool_name == "get_session_worst_trades":
            sid = str(args.get("session_id") or "").strip()
            if not sid:
                return {"error": "缺少 session_id"}
            detail = await self.ledger.get_session_audit_summary(sid)
            if detail is None:
                return {"error": f"未找到优化会话 {sid}"}
            tid = str(args.get("trial_id") or detail.get("bestTrialId") or "").strip()
            if not tid:
                return {"error": "该会话尚无最优 Trial"}
            limit = max(1, min(int(args.get("limit") or 10), 20))
            mode_arg = str(args.get("mode") or "cross_fold_halt").strip()
            split = "oos_independent" if mode_arg == "per_fold_independent" else "oos"
            rows = await self.ledger.get_worst_trades(
                sid,
                tid,
                split=split,
                limit=limit,
                regime=args.get("regime"),
                symbol=args.get("symbol"),
            )
            return {"sessionId": sid, "trialId": tid, "mode": mode_arg, "split": split, "worstTrades": rows}

        if tool_name == "get_profiles_and_drift_status":
            fallback = await asyncio.to_thread(load_config)
            cfg = await self.repo.ensure_bot_config_seeded(fallback)
            profiles = await self.profile_store.list_profiles(cfg.active_s1_profile_id)
            drift = await self.bus.get_snapshot(SNAP_DRIFT)
            if drift is None:
                saved = await self.repo.get_state(f"drift_state:{cfg.mode.upper()}:s1_donchian")
                drift = saved if isinstance(saved, dict) else {"level": "NORMAL", "riskScale": 1.0}
            return {
                "activeS1ProfileId": cfg.active_s1_profile_id,
                "profiles": [
                    {
                        "profileId": p.get("profileId"),
                        "status": p.get("status"),
                        "integrityOk": p.get("integrityOk"),
                        "params": p.get("params"),
                        "oosBaseline": p.get("oosBaseline"),
                        "holdoutMetrics": (p.get("holdoutSummary") or {}).get("metrics"),
                    }
                    for p in profiles
                ],
                "driftStatus": drift,
            }

        if tool_name == "list_recent_backtests":
            limit = max(1, min(int(args.get("limit") or 8), 15))
            runs = await self.repo.list_backtest_runs(limit=limit)
            return {"backtests": runs}

        if tool_name == "get_strategy_implementation":
            section = str(args.get("section") or "").strip()
            return get_strategy_implementation(section)

        if tool_name == "propose_optimizer_run":
            fallback = await asyncio.to_thread(load_config)
            cfg = await self.repo.ensure_bot_config_seeded(fallback)
            title = str(args.get("title") or "").strip()[:80] or "S1 防过拟合优化方案"
            rationale = str(args.get("rationale") or "").strip()[:800] or "基于当前配置与诊断结果生成的优化建议"
            raw_symbols = args.get("symbols")
            if not raw_symbols:
                raw_symbols = list(cfg.s1_pool or [])
            if not isinstance(raw_symbols, list):
                return {"ok": False, "error": "symbols 必须为字符串数组"}
            clean_symbols = sorted({to_binance_symbol(str(s)) for s in raw_symbols if str(s).strip()})
            invalid_syms = [s for s in clean_symbols if not _USDT_SYMBOL_RE.match(s)]
            if invalid_syms:
                return {"ok": False, "error": f"存在非法 USDT 永续合约代码: {', '.join(invalid_syms)}"}
            if len(clean_symbols) < 3:
                return {"ok": False, "error": "防过拟合要求跨币池验证，请至少提供 3 个永续合约标的"}

            timeframe = str(args.get("timeframe") or "1h").strip()
            if timeframe not in SUPPORTED_S1_TIMEFRAMES:
                return {
                    "ok": False,
                    "error": f"当前仅支持 {', '.join(SUPPORTED_S1_TIMEFRAMES)} 周期",
                }
            lookback_months = max(6, min(int(args.get("lookbackMonths") or 12), 24))
            max_rounds = max(1, min(int(args.get("maxRounds") or 3), 5))
            trials_per_round = max(8, min(int(args.get("trialsPerRound") or 20), 60))
            is_days = max(30, min(int(args.get("isDays") or 90), 180))
            oos_days = max(14, min(int(args.get("oosDays") or 30), 60))
            embargo_days = max(0, min(int(args.get("embargoDays") or 0), 14))
            min_oos_trades = max(20, min(int(args.get("minOosTrades") or 80), 200))
            use_ai = bool(args.get("useAi", True))
            enable_short = bool(args.get("enableShort", cfg.s1_enable_short))
            initial_usdt = max(100.0, min(float(args.get("initialUsdt") or cfg.paper_initial_usdt or 500.0), 100000.0))

            now_ms = int(time.time() * 1000)
            step_ms = TIMEFRAME_MS[timeframe]
            end_ms = (now_ms // step_ms) * step_ms - step_ms
            start_ms = end_ms - lookback_months * 30 * 86_400_000
            try:
                split_spec = DatasetSplitter.split(
                    strategy="s1_donchian",
                    symbols=clean_symbols,
                    timeframe=timeframe,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    holdout_ratio=0.20,
                    warmup_bars=210,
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
                if len(folds) < 2:
                    return {
                        "ok": False,
                        "error": f"当前时间窗仅能切分 {len(folds)} 折 WFA（至少需要 2 折），请增大 lookbackMonths 或缩短 isDays/oosDays",
                    }
                _, space_diffs = apply_search_space_override(
                    build_initial_s1_space(),
                    args.get("searchSpaceOverride"),
                )
            except (ValueError, TypeError) as exc:
                return {"ok": False, "error": str(exc)}

            # 只读预检盲测区间重叠率，避免用户点击确认后才发现被锁箱拦截
            conn = self.repo._require_conn()
            ov_cur = await conn.execute(
                """
                SELECT dataset_fingerprint, dev_end_ms, holdout_end_ms
                FROM opt_holdout_audits
                WHERE strategy = 's1_donchian' AND status IN ('CONSUMED', 'UNSEALING', 'CONSUMED_ERROR')
                """
            )
            for ov_row in await ov_cur.fetchall():
                ov = check_holdout_overlap(
                    split_spec.dev_end_ms,
                    split_spec.holdout_end_ms,
                    int(ov_row["dev_end_ms"]),
                    int(ov_row["holdout_end_ms"]),
                )
                if ov > 0.50:
                    return {
                        "ok": False,
                        "error": (
                            f"该方案的盲测区间与已消费盲测 {str(ov_row['dataset_fingerprint'])[:10]} "
                            f"重叠率达 {ov*100:.0f}%（>50%），请调整回溯月数或标的周期"
                        ),
                    }

            clean_override = {d["param"]: {"min": d["min"], "max": d["max"]} for d in space_diffs}
            dev_days = round((split_spec.dev_end_ms - split_spec.start_ms) / 86_400_000)
            holdout_days = round((split_spec.holdout_end_ms - split_spec.dev_end_ms) / 86_400_000)
            proposal = {
                "proposalId": f"prop_{int(time.time())}_{uuid.uuid4().hex[:6]}",
                "title": title,
                "rationale": rationale,
                "strategy": "s1_donchian",
                "timeframe": timeframe,
                "symbols": clean_symbols,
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
                "spaceDiffs": space_diffs,
                "estimatedFolds": len(folds),
                "devDays": dev_days,
                "holdoutDays": holdout_days,
                "estimatedTrials": max_rounds * trials_per_round + 1,
                "createdAtTs": now_ms,
            }
            self.proposals.append(proposal)
            return {
                "ok": True,
                "proposal": proposal,
                "note": "提案已通过只读校验并生成交互卡片，不会自动启动；等待用户人工点击「确认并启动优化」。",
            }

        return {"error": f"不支持的只读工具: {tool_name}"}


class QuantChatAgent:
    """面向用户的只读量化对话与审计助手（复用 OpenAI-compatible 端点与 DeepSeek 兼容逻辑）。"""

    def __init__(self, repo: TradingRepository, bus: BusAdapter) -> None:
        self.repo = repo
        self.bus = bus
        self._logger = get_logger("optimizer.chat_agent")

    async def _post_chat(
        self,
        session: aiohttp.ClientSession,
        *,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        proxy: str | None = None,
    ) -> dict[str, Any]:
        safe_base = validate_http_url(base_url, "OPT_LLM_BASE_URL").rstrip("/")
        url = safe_base if safe_base.endswith("/chat/completions") else f"{safe_base}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "tools": CHAT_TOOL_SCHEMAS,
            "tool_choice": "auto",
        }
        if "reasoner" not in model.lower():
            payload["temperature"] = 0.25
        async with session.post(url, headers=headers, json=payload, proxy=proxy or None) as resp:
            raw = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"LLM HTTP {resp.status}: {raw[:240]}")
            return json.loads(raw)

    async def chat(
        self,
        *,
        thread_id: str | None,
        message: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("消息内容不能为空")

        env = await asyncio.to_thread(load_env_settings)
        base_url = env.opt_llm_base_url.strip().rstrip("/")
        api_key = env.opt_llm_api_key.strip()
        model = env.opt_llm_model.strip() or "deepseek-chat"
        timeout_sec = max(20, int(env.opt_llm_timeout_sec or 90))
        proxy = env.effective_proxy or None

        ctx = sanitize_chat_context(context)
        eff_tid = str(thread_id or "").strip()
        existing = await self.repo.get_chat_thread(eff_tid) if eff_tid else None
        if existing is None:
            eff_tid = f"chat_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}_{uuid.uuid4().hex[:6]}"
            title = clean_msg.replace("\n", " ")[:24]
            await self.repo.create_chat_thread(thread_id=eff_tid, title=title, context=ctx)
        else:
            merged_ctx = {**(existing.get("context") or {}), **ctx}
            await self.repo.touch_chat_thread(eff_tid, context=merged_ctx)
            ctx = merged_ctx

        user_rec = await self.repo.add_chat_message(thread_id=eff_tid, role="user", content=clean_msg)

        if not base_url or not api_key:
            reply_text = "尚未配置 `OPT_LLM_BASE_URL` 或 `OPT_LLM_API_KEY`。请前往 **设置 → 账户与连接 → 高级连接与调试** 配置并保存后再对话。"
            asst_rec = await self.repo.add_chat_message(
                thread_id=eff_tid, role="assistant", content=reply_text, model=""
            )
            return {"threadId": eff_tid, "userMessage": user_rec, "assistantMessage": asst_rec}

        history = await self.repo.list_chat_messages(eff_tid, limit=14)
        ctx_hint = json.dumps(ctx, ensure_ascii=False) if ctx else "{}"
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{_CHAT_SYSTEM_PROMPT}\n\n当前用户前端页面上下文：{ctx_hint}",
            }
        ]
        for h in history:
            if h["role"] in ("user", "assistant"):
                messages.append({"role": h["role"], "content": h["content"]})

        tools = AgentChatTools(self.repo, self.bus, max_calls=6)
        reply_text = ""
        reasoning_parts: list[str] = []
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_sec)) as http:
                for _ in range(5):
                    resp = await self._post_chat(
                        http,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        messages=messages,
                        proxy=proxy,
                    )
                    choice = (resp.get("choices") or [{}])[0]
                    amsg = choice.get("message") or {}
                    rc = str(amsg.get("reasoning_content") or "")
                    if rc:
                        reasoning_parts.append(rc)
                    tcs = amsg.get("tool_calls") or []
                    if not tcs:
                        reply_text = str(amsg.get("content") or "").strip()
                        break

                    entry: dict[str, Any] = {
                        "role": "assistant",
                        "content": amsg.get("content") or "",
                        "tool_calls": tcs,
                    }
                    if "reasoning_content" in amsg:
                        entry["reasoning_content"] = amsg.get("reasoning_content")
                    messages.append(entry)
                    for tc in tcs:
                        fn = tc.get("function") or {}
                        tname = str(fn.get("name") or "")
                        try:
                            targs = json.loads(str(fn.get("arguments") or "{}"))
                        except ValueError:
                            targs = {}
                        out = await tools.execute(tname, targs)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(tc.get("id") or ""),
                                "content": out,
                            }
                        )
                if not reply_text:
                    reply_text = "已完成账本查询，但模型未返回最终文本总结，请重试或换一种问法。"
        except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
            self._logger.warning("quant_chat_agent_error", error=str(exc))
            reply_text = f"调用 AI 模型时出错：{redact_text(str(exc))[:200]}"

        meta: dict[str, Any] = {}
        if tools.proposals:
            meta["proposals"] = tools.proposals
        if reasoning_parts:
            meta["reasoning"] = "\n\n".join(reasoning_parts).strip()

        asst_rec = await self.repo.add_chat_message(
            thread_id=eff_tid,
            role="assistant",
            content=reply_text,
            tool_calls=tools.trace,
            metadata=meta,
            model=model,
        )
        await self.repo.touch_chat_thread(eff_tid)
        return {"threadId": eff_tid, "userMessage": user_rec, "assistantMessage": asst_rec}

    async def stream_chat(
        self,
        *,
        thread_id: str | None,
        message: str,
        context: dict[str, Any] | None = None,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """流式执行量化审计对话，按 SSE 事件二元组 yield (event_name, payload)。"""
        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("消息内容不能为空")

        env = await asyncio.to_thread(load_env_settings)
        base_url = env.opt_llm_base_url.strip().rstrip("/")
        api_key = env.opt_llm_api_key.strip()
        model = env.opt_llm_model.strip() or "deepseek-chat"
        timeout_sec = max(20, int(env.opt_llm_timeout_sec or 90))
        proxy = env.effective_proxy or None

        ctx = sanitize_chat_context(context)
        eff_tid = str(thread_id or "").strip()
        existing = await self.repo.get_chat_thread(eff_tid) if eff_tid else None
        if existing is None:
            eff_tid = f"chat_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}_{uuid.uuid4().hex[:6]}"
            title = clean_msg.replace("\n", " ")[:24]
            await self.repo.create_chat_thread(thread_id=eff_tid, title=title, context=ctx)
        else:
            merged_ctx = {**(existing.get("context") or {}), **ctx}
            await self.repo.touch_chat_thread(eff_tid, context=merged_ctx)
            ctx = merged_ctx

        user_rec = await self.repo.add_chat_message(thread_id=eff_tid, role="user", content=clean_msg)
        yield ("meta", {"threadId": eff_tid, "userMessage": user_rec, "model": model})

        if not base_url or not api_key:
            hint = "尚未配置 `OPT_LLM_BASE_URL` 或 `OPT_LLM_API_KEY`。请前往 **设置 → 账户与连接 → 高级连接与调试** 配置并保存后再对话。"
            yield ("delta", {"text": hint})
            asst_rec = await self.repo.add_chat_message(
                thread_id=eff_tid, role="assistant", content=hint, model=""
            )
            await self.repo.touch_chat_thread(eff_tid)
            yield ("done", {"threadId": eff_tid, "assistantMessage": asst_rec})
            return

        history = await self.repo.list_chat_messages(eff_tid, limit=16)
        ctx_hint = json.dumps(ctx, ensure_ascii=False) if ctx else "{}"
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{_CHAT_SYSTEM_PROMPT}\n\n当前用户前端页面上下文：{ctx_hint}",
            }
        ]
        for h in history:
            if h["role"] in ("user", "assistant"):
                messages.append({"role": h["role"], "content": h["content"]})

        tools = AgentChatTools(self.repo, self.bus, max_calls=6)
        emitted_content: list[str] = []
        emitted_reasoning: list[str] = []
        truncated = False
        had_error = False

        try:
            safe_base = validate_http_url(base_url, "OPT_LLM_BASE_URL").rstrip("/")
            url = safe_base if safe_base.endswith("/chat/completions") else f"{safe_base}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            }
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_sec)) as http:
                for _ in range(5):
                    if is_disconnected and await is_disconnected():
                        truncated = True
                        break

                    payload: dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "tools": CHAT_TOOL_SCHEMAS,
                        "tool_choice": "auto",
                        "stream": True,
                    }
                    if "reasoner" not in model.lower():
                        payload["temperature"] = 0.25

                    round_content: list[str] = []
                    round_reasoning: list[str] = []
                    tc_map: dict[int, dict[str, str]] = {}
                    sse_buf = ""
                    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

                    req_ctx = http.post(url, headers=headers, json=payload, proxy=proxy)
                    disconnected, resp = await _await_with_disconnect(req_ctx.__aenter__(), is_disconnected)
                    if disconnected:
                        truncated = True
                        break
                    try:
                        if resp.status >= 400:
                            raw_err = await resp.text()
                            raise RuntimeError(f"LLM HTTP {resp.status}: {raw_err[:240]}")

                        eof = False
                        while True:
                            disconnected, chunk = await _await_with_disconnect(
                                resp.content.readany(), is_disconnected
                            )
                            if disconnected:
                                truncated = True
                                break
                            if not chunk:
                                sse_buf += utf8_decoder.decode(b"", final=True)
                                if sse_buf and not sse_buf.endswith("\n"):
                                    sse_buf += "\n"
                                eof = True
                            else:
                                sse_buf += utf8_decoder.decode(chunk, final=False)
                            while "\n" in sse_buf:
                                line, sse_buf = sse_buf.split("\n", 1)
                                line = line.strip()
                                if not line or not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    continue
                                try:
                                    evt = json.loads(data_str)
                                except ValueError:
                                    continue
                                choices = evt.get("choices") or []
                                if not choices:
                                    continue
                                delta = choices[0].get("delta") or {}

                                r_delta = delta.get("reasoning_content")
                                if r_delta:
                                    text_r = str(r_delta)
                                    round_reasoning.append(text_r)
                                    emitted_reasoning.append(text_r)
                                    yield ("reasoning_delta", {"text": text_r})

                                c_delta = delta.get("content")
                                if c_delta:
                                    text_c = str(c_delta)
                                    round_content.append(text_c)
                                    emitted_content.append(text_c)
                                    yield ("delta", {"text": text_c})

                                tc_deltas = delta.get("tool_calls") or []
                                for tcd in tc_deltas:
                                    idx = int(tcd.get("index") or 0)
                                    acc = tc_map.setdefault(
                                        idx,
                                        {"id": "", "type": "function", "name": "", "arguments": ""},
                                    )
                                    if tcd.get("id"):
                                        acc["id"] = str(tcd["id"])
                                    fn_d = tcd.get("function") or {}
                                    if fn_d.get("name"):
                                        acc["name"] += str(fn_d["name"])
                                    if fn_d.get("arguments"):
                                        acc["arguments"] += str(fn_d["arguments"])
                            if eof:
                                break
                    finally:
                        await req_ctx.__aexit__(None, None, None)

                    if truncated:
                        break

                    if not tc_map:
                        break

                    ordered_tcs: list[dict[str, Any]] = [
                        {
                            "id": tc_map[i]["id"] or f"call_{i}_{uuid.uuid4().hex[:6]}",
                            "type": "function",
                            "function": {
                                "name": tc_map[i]["name"],
                                "arguments": tc_map[i]["arguments"] or "{}",
                            },
                        }
                        for i in sorted(tc_map.keys())
                    ]
                    assistant_entry: dict[str, Any] = {
                        "role": "assistant",
                        "content": "".join(round_content),
                        "tool_calls": ordered_tcs,
                    }
                    if round_reasoning:
                        assistant_entry["reasoning_content"] = "".join(round_reasoning)
                    messages.append(assistant_entry)

                    for tc in ordered_tcs:
                        if is_disconnected and await is_disconnected():
                            truncated = True
                            break
                        call_id = str(tc["id"])
                        fn_obj = tc["function"]
                        tname = str(fn_obj["name"])
                        try:
                            targs = json.loads(str(fn_obj["arguments"]))
                            if not isinstance(targs, dict):
                                targs = {}
                        except ValueError:
                            targs = {}

                        yield ("tool_start", {"callId": call_id, "tool": tname, "args": targs})
                        prev_prop_count = len(tools.proposals)
                        out = await tools.execute(tname, targs)
                        yield (
                            "tool_end",
                            {
                                "callId": call_id,
                                "tool": tname,
                                "args": targs,
                                "resultBytes": len(out),
                            },
                        )
                        if len(tools.proposals) > prev_prop_count:
                            for prop in tools.proposals[prev_prop_count:]:
                                yield ("proposal", {"proposal": prop})
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": out,
                            }
                        )
        except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
            had_error = True
            safe_err = redact_text(str(exc))[:200]
            self._logger.warning("quant_chat_agent_stream_error", error=safe_err)
            yield ("error", {"message": safe_err})
            if not emitted_content:
                emitted_content.append(f"调用 AI 模型时出错：{safe_err}")

        final_content = "".join(emitted_content).strip()
        if not final_content and not truncated and not had_error:
            final_content = "已完成账本查询，但模型未返回最终文本总结，请重试或换一种问法。"
            yield ("delta", {"text": final_content})

        if final_content or tools.proposals or tools.trace:
            meta: dict[str, Any] = {}
            if tools.proposals:
                meta["proposals"] = tools.proposals
            if emitted_reasoning:
                meta["reasoning"] = "".join(emitted_reasoning).strip()
            if truncated:
                meta["truncated"] = True
            if had_error:
                meta["error"] = True
            asst_rec = await self.repo.add_chat_message(
                thread_id=eff_tid,
                role="assistant",
                content=final_content,
                tool_calls=tools.trace,
                metadata=meta,
                model=model,
            )
            await self.repo.touch_chat_thread(eff_tid)
            if not truncated:
                yield ("done", {"threadId": eff_tid, "assistantMessage": asst_rec})
