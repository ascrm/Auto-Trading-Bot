"""全局只读量化审计对话 Agent（直读 SQLite 实验账本/配置/参数包/退化监控，严禁下单或改写风控）。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict
from typing import Any

import aiohttp

from binance_bot.bus.base import SNAP_DRIFT, BusAdapter
from binance_bot.config.settings import load_config, load_env_settings
from binance_bot.core.strategy import S1Params
from binance_bot.data.repository import TradingRepository
from binance_bot.logging_setup import get_logger
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.search import S1_PARAM_SPECS
from binance_bot.optimizer.vault import RiskInvariantGuard

_CHAT_SYSTEM_PROMPT = """你是部署在 Binance USDⓈ-M U 本位永续合约交易终端内的「AI 量化审计与答疑助手」。
你的服务对象是准备使用 500~1500 USDT 真实资金上主网实战的交易者（账户最大回撤红线 20%，3x 逐仓，默认单笔风险 2%）。

你的职责与铁律：
1. **通俗清晰地答疑**：解释策略参数（如 `dc_entry_period`、`adx_threshold`、`init_sl_atr_mult`、`trailing_atr_mult`、`ema_period` 等）、回测指标（Sharpe/Sortino/Calmar/PF/WFA/高原分/Page-Hinkley/2x滑点压测/去前5%暴利单）与风控规则时，用直观中文配实际数值范围解释“它影响什么、调大调小的利弊”。
2. **证据驱动的冷酷审计**：只要用户问到“当前配置、某次优化会话、过拟合风险、最差亏损单、能否上实盘、退化监控状态、参数包”等具体事实时，**必须先调用只读工具读取真实 SQLite 数据再作答**，严禁编造任何数字或交易 ID！
3. **严格只读与防盲测泄露**：你无权下单、无权修改配置或风控参数、无权解封 Holdout 盲测锁箱；若某会话的盲测状态仍是 `SEALED`，明确告知盲测未解封并尊重隔离。
4. **反过拟合审计视角**：评估优化会话时重点检查：① IS 与 OOS 衰减/剪刀差；② 邻域高原正期望率是否 >=80% 且无孤岛尖峰；③ 2x 滑点与剔除前 5% 暴利单后是否仍盈利；④ 跨币种盈利占比与单币集中度；⑤ OOS 笔数统计显著性；⑥ AI 历史校验是否有过拒单/幻觉记录。宁可劝用户淘汰不达标策略，也绝不鼓励强行上实盘。
5. 输出简洁精炼的中文 Markdown（善用短列表、加粗关键结论与数字对比）。"""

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

    async def execute(self, tool_name: str, raw_args: dict[str, Any]) -> str:
        if self.calls_made >= self.max_calls:
            return json.dumps({"error": f"已达本轮只读工具调用上限 ({self.max_calls} 次)，请直接汇总回答。"}, ensure_ascii=False)
        self.calls_made += 1
        try:
            result = await self._dispatch(tool_name, raw_args)
        except Exception as exc:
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
                "lockedRiskInvariants": RiskInvariantGuard.locked_dict(),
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
            detail = await self.ledger.get_session_detail(sid)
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
            return {
                "sessionId": detail["sessionId"],
                "strategy": detail["strategy"],
                "timeframe": detail["timeframe"],
                "symbols": detail["symbols"],
                "status": detail["status"],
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
                    "stress": best.get("stress"),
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
            detail = await self.ledger.get_session_detail(sid)
            if detail is None:
                return {"error": f"未找到优化会话 {sid}"}
            tid = str(args.get("trial_id") or detail.get("bestTrialId") or "").strip()
            if not tid:
                return {"error": "该会话尚无最优 Trial"}
            limit = max(1, min(int(args.get("limit") or 10), 20))
            rows = await self.ledger.get_worst_trades(
                sid,
                tid,
                split="oos",
                limit=limit,
                regime=args.get("regime"),
                symbol=args.get("symbol"),
            )
            return {"sessionId": sid, "trialId": tid, "split": "oos", "worstTrades": rows}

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
    ) -> dict[str, Any]:
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "tools": CHAT_TOOL_SCHEMAS,
            "tool_choice": "auto",
        }
        if "reasoner" not in model.lower():
            payload["temperature"] = 0.25
        async with session.post(url, headers=headers, json=payload) as resp:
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

        ctx = dict(context or {})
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
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_sec)) as http:
                for _ in range(5):
                    resp = await self._post_chat(
                        http,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        messages=messages,
                    )
                    choice = (resp.get("choices") or [{}])[0]
                    amsg = choice.get("message") or {}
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
        except Exception as exc:
            self._logger.warning("quant_chat_agent_error", error=str(exc))
            reply_text = f"调用 AI 模型时出错：{exc}"

        asst_rec = await self.repo.add_chat_message(
            thread_id=eff_tid,
            role="assistant",
            content=reply_text,
            tool_calls=tools.trace,
            model=model,
        )
        await self.repo.touch_chat_thread(eff_tid)
        return {"threadId": eff_tid, "userMessage": user_rec, "assistantMessage": asst_rec}
