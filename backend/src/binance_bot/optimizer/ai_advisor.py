"""基于 aiohttp 的 OpenAI-compatible 诊断 AI 客户端（受限只读工具调用 + 强 Schema 校验重试）。"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import aiohttp
from pydantic import ValidationError

from binance_bot.config.settings import EnvSettings, validate_http_url
from binance_bot.logging_setup import get_logger
from binance_bot.optimizer.ai_schemas import AIOptimizationDecision
from binance_bot.optimizer.ledger import OptimizationLedger
from binance_bot.optimizer.read_tools import TOOL_SCHEMAS, OptimizationReadTools
from binance_bot.optimizer.validator import HypothesisValidator

_SYSTEM_PROMPT = """你是一名极度谨慎、反对过拟合的币安 U 本位永续合约量化研究审计员。
你的职责不是猜参数，而是基于系统提供的真实 WFA 样本外回测账本（以及只读查询工具）诊断亏损原因、识别过拟合风险，并在允许的 4 维参数白名单内提出**有数据证据支撑的搜索区间收缩建议**。

必须严格遵守以下铁律：
1. 你绝无权限修改 leverage、risk_per_trade_pct、max_drawdown_pct、fee_rate、slippage_rate 等风控参数或未在 currentSearchSpace 中列出的锁死参数。
2. 禁止编造任何数值或 trade_id；你的 evidence_refs 中的每一条数值与 ID 都将被代码直接查 SQLite 核验，误差 >5% 或 ID 不存在将直接拒单！
   - ref_type="OOS_METRIC"：metric_or_field 使用 bestCandidate.oosMetrics 中的精确字段名（如 totalReturnPct、maxDrawdownPct、profitFactor、closedTrades、sharpeRatio）
   - ref_type="REGIME_STAT"：metric_or_field 使用 "<REGIME>.<field>"（如 SIDEWAYS.lossSharePct、SIDEWAYS.netPnlUsdt、UPTREND.winRatePct）
   - ref_type="SYMBOL_STAT"：metric_or_field 使用 "<SYMBOL>.<field>"（如 DOGEUSDT.netPnlUsdt、SOLUSDT.profitFactor）
   - ref_type="TRADE_ID"：必须填写真实存在的 trade_id，metric_or_field 使用 net_pnl / hold_hours / entry_atr_pct / entry_adx / exit_reason
   - ref_type="NEIGHBORHOOD"：metric_or_field 使用 neighborPositiveRatio / neighborMeanScore / spikePenalty / paramSensitivity.<param>.minus15Pct
   - ref_type="STRESS_TEST"：metric_or_field 使用 doubleSlippageReturnPct / withoutTop5PctTradesReturnPct / feeShareOfGrossPct
3. 禁止输出单点参数（必须保证 new_max - new_min >= 2*step，且对齐步长、落在 [hardMin, hardMax] 内，每侧边界变化不超过原区间宽度 60%）。
4. 结合上下文中的 `strategySpec`（真实策略规则与锁死参数耦合盲区）提出假设：重点排查 `init_sl_atr_mult` 是否撞上 `min_sl_pct` 钳位或 `max_sl_pct` 弃单线、`trailing_atr_mult` 是否落入锁死 `dc_exit_period` 竞争死区、`breakeven_r` 保本微亏等结构机理；**若瓶颈来自锁死结构规则而非 4 个可调参数，应果断返回 `STOP_NO_EDGE`**，严禁脱离真实 SQLite `evidence_refs` 空谈理论。
5. 最终回复必须且只能是一个严格符合要求的 JSON 对象（不要用 markdown 或额外解释文字包裹，禁止输出以下清单之外的多余字段）：
   - `round_id`: 整数轮次索引（当前轮次 `roundIndex`，例如 `0`、`1`、`2`），严禁填 `session_id` 或 `trial_id` 字符串。
   - `action`: `"REFINE_SEARCH_SPACE"` | `"STOP_AND_PROMOTE"` | `"STOP_NO_EDGE"`。
   - `diagnosis_summary`: 精炼中文诊断摘要（20~1500 字符）。
   - `overfitting_risk_score`: `0.0`~`1.0` 浮点数。
   - `overfitting_signals`: 字符串数组（最多 12 条）。
   - `loss_attribution`: 1~6 个对象，每项含 `root_cause`（10~500 字符）、`affected_regime_or_symbol`（1~80 字符）、`loss_share_pct`（0~100）、`supporting_evidence_ids`（非空数组）。
   - `evidence_refs`: 2~40 个对象，每项含 `ref_id`（`"E1"`、`"E2"`...）、`ref_type`、`trial_id`、`trade_id`（仅 `TRADE_ID` 时填字符串，其余为 `null`）、`metric_or_field`、`observed_value`。
   - `search_space_adjustment`: 0~4 个对象，每项含 `param_name`、`new_min`、`new_max`、`hypothesis`（15~800 字符）、`supporting_evidence_ids`（非空数组）。
   - `stop_reason`: `action="REFINE_SEARCH_SPACE"` 时必须填 `null`，否则填写简短停止原因（不超过 600 字符）。
"""


def _extract_json_object(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    if text.startswith("{") and text.endswith("}"):
        return text
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    return match.group(0) if match else text


class AIOptimizerAdvisor:
    """调用 OpenAI-compatible Chat Completions 完成工具下钻诊断与 6 重校验重试。"""

    def __init__(self, env: EnvSettings, ledger: OptimizationLedger) -> None:
        self.base_url = env.opt_llm_base_url.strip().rstrip("/")
        self.api_key = env.opt_llm_api_key.strip()
        self.model = env.opt_llm_model.strip() or "gpt-4o-mini"
        self.timeout_sec = max(15, int(env.opt_llm_timeout_sec or 60))
        self.proxy = env.effective_proxy or None
        self.ledger = ledger
        self._logger = get_logger("optimizer.ai_advisor")

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    async def _post_chat(
        self,
        session: aiohttp.ClientSession,
        messages: list[dict[str, Any]],
        *,
        use_tools: bool,
    ) -> dict[str, Any]:
        base_url = validate_http_url(self.base_url, "OPT_LLM_BASE_URL").rstrip("/")
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if "reasoner" not in self.model.lower():
            payload["temperature"] = 0.15
        if use_tools:
            payload["tools"] = TOOL_SCHEMAS
            payload["tool_choice"] = "auto"
        else:
            payload["response_format"] = {"type": "json_object"}

        retry_delays = (1.5, 3.0)
        last_exc: Exception | None = None
        for attempt in range(len(retry_delays) + 1):
            try:
                async with session.post(url, headers=headers, json=payload, proxy=self.proxy) as resp:
                    body_text = await resp.text()
                    if resp.status in (429, 500, 502, 503, 504):
                        err = RuntimeError(f"AI 接口 HTTP {resp.status}: {body_text[:280]}")
                        if attempt < len(retry_delays):
                            last_exc = err
                            self._logger.warning(
                                "ai_advisor_http_retry",
                                status=resp.status,
                                attempt=attempt + 1,
                                delay_sec=retry_delays[attempt],
                            )
                            await asyncio.sleep(retry_delays[attempt])
                            continue
                        raise err
                    if resp.status >= 400:
                        raise RuntimeError(f"AI 接口 HTTP {resp.status}: {body_text[:280]}")
                    return json.loads(body_text)
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < len(retry_delays):
                    self._logger.warning(
                        "ai_advisor_network_retry",
                        attempt=attempt + 1,
                        delay_sec=retry_delays[attempt],
                        error=str(exc),
                    )
                    await asyncio.sleep(retry_delays[attempt])
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("AI 接口请求失败")

    async def advise_next_round(
        self,
        *,
        session_id: str,
        round_index: int,
        context_payload: dict[str, Any],
        current_space: dict[str, dict[str, Any]],
        max_attempts: int = 3,
    ) -> tuple[AIOptimizationDecision | None, dict[str, dict[str, Any]] | None, str]:
        """执行带只读工具与防幻觉校验的诊断闭环，最多重试 2 次。"""
        if not self.is_configured:
            return None, None, "未配置 OPT_LLM_BASE_URL / OPT_LLM_API_KEY，跳过 AI 诊断"

        tools = OptimizationReadTools(self.ledger, session_id, max_calls=6)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"请先根据以下真实 WFA 摘要进行分析（当前 round_id={round_index}）；如有需要可调用只读工具下钻最差亏损单、币种或邻域数据，"
                    "然后严格按 JSON 格式返回你的诊断结论与下一轮搜索空间建议：\n"
                    + json.dumps(context_payload, ensure_ascii=False)
                ),
            },
        ]

        timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            # 最多允许 4 轮工具交互
            for _ in range(4):
                try:
                    resp = await self._post_chat(http, messages, use_tools=True)
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                    msg = f"AI 接口调用异常: {exc}"
                    await self.ledger.save_ai_decision(
                        session_id=session_id,
                        round_index=round_index,
                        attempt=0,
                        status="LLM_ERROR",
                        prompt_summary={"roundIndex": round_index, "bestTrialId": context_payload.get("bestCandidate", {}).get("trialId")},
                        tool_calls=tools.trace,
                        raw_response=msg,
                        validation_errors=[msg],
                    )
                    return None, None, msg

                choice = (resp.get("choices") or [{}])[0]
                assistant_msg = choice.get("message") or {}
                tool_calls = assistant_msg.get("tool_calls") or []
                if not tool_calls:
                    content = str(assistant_msg.get("content") or "")
                    messages.append({"role": "assistant", "content": content})
                    break

                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": assistant_msg.get("content") or "",
                    "tool_calls": tool_calls,
                }
                if "reasoning_content" in assistant_msg:
                    assistant_entry["reasoning_content"] = assistant_msg.get("reasoning_content")
                messages.append(assistant_entry)
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    tname = str(fn.get("name") or "")
                    try:
                        targs = json.loads(str(fn.get("arguments") or "{}"))
                    except ValueError:
                        targs = {}
                    result_str = await tools.execute(tname, targs)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or ""),
                            "content": result_str,
                        }
                    )

            # 对最终 JSON 执行强 Schema + 6 重防幻觉校验（失败回传错误重试 <=2 次）
            for attempt in range(1, max_attempts + 1):
                if attempt == 1 and messages and messages[-1].get("role") == "assistant" and messages[-1].get("content"):
                    raw_text = str(messages[-1]["content"])
                else:
                    try:
                        resp = await self._post_chat(http, messages, use_tools=False)
                        raw_text = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                        err = f"AI 重试调用失败: {exc}"
                        await self.ledger.save_ai_decision(
                            session_id=session_id,
                            round_index=round_index,
                            attempt=attempt,
                            status="LLM_ERROR",
                            prompt_summary={"roundIndex": round_index},
                            tool_calls=tools.trace,
                            raw_response=err,
                            validation_errors=[err],
                        )
                        continue

                try:
                    parsed = AIOptimizationDecision.model_validate_json(_extract_json_object(raw_text))
                except (ValidationError, ValueError, TypeError) as exc:
                    val_errs = [f"JSON Schema 解析失败: {exc}"]
                    await self.ledger.save_ai_decision(
                        session_id=session_id,
                        round_index=round_index,
                        attempt=attempt,
                        status="REJECTED",
                        prompt_summary={"roundIndex": round_index},
                        tool_calls=tools.trace,
                        raw_response=raw_text,
                        validation_errors=val_errs,
                    )
                    messages.append({"role": "assistant", "content": raw_text})
                    messages.append(
                        {
                            "role": "user",
                            "content": f"你的输出未通过 JSON Schema 校验：{val_errs[0]}。请仅修正并输出合法 JSON 对象。",
                        }
                    )
                    continue

                ok, val_errs, next_space = await HypothesisValidator.validate(
                    parsed,
                    session_id=session_id,
                    current_space=current_space,
                    ledger=self.ledger,
                )
                await self.ledger.save_ai_decision(
                    session_id=session_id,
                    round_index=round_index,
                    attempt=attempt,
                    status="PASSED" if ok else "REJECTED",
                    prompt_summary={
                        "roundIndex": round_index,
                        "bestTrialId": context_payload.get("bestCandidate", {}).get("trialId"),
                        "searchSpace": current_space,
                    },
                    tool_calls=tools.trace,
                    raw_response=raw_text,
                    parsed_decision=parsed.model_dump(mode="json"),
                    validation_errors=val_errs,
                )
                if ok:
                    return parsed, next_space, "OK"

                self._logger.warning(
                    "ai_hypothesis_rejected",
                    session_id=session_id,
                    round_index=round_index,
                    attempt=attempt,
                    errors=val_errs,
                )
                messages.append({"role": "assistant", "content": raw_text})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "你的诊断未通过防幻觉代码校验，已被拒单。具体错误：\n"
                            + "\n".join(f"- {e}" for e in val_errs)
                            + "\n请修正并重新输出严格合规的 JSON 对象。"
                        ),
                    }
                )

        return None, None, "AI 诊断连续未通过防幻觉校验，已安全中止 AI 迭代"
