"""币安 U 本位永续合约实盘/测试网执行器（幂等下单 + 2026 Algo 条件保护单 + 无空窗移损 + 策略元数据持久化）。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import aiohttp

from binance_bot.config.settings import EnvSettings, to_binance_symbol
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.base import (
    ONE,
    ZERO,
    D,
    ExecutionResult,
    OrderRequest,
    OrderState,
    ProtectionResult,
    dec_to_float,
    floor_step,
    gen_client_order_id,
    quantize_usdt,
    round_tick,
)
from binance_bot.execution.binance_rest import (
    FUTURES_REST_BASE,
    TESTNET_FUTURES_REST_BASE,
    BinanceRestClient,
)
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger

LIVE_POS_META_KEY = "live_pos_meta"
TAKER_EST_FEE_RATE = Decimal("0.0005")


class BinanceBroker:
    """实盘与测试网 U 本位永续合约执行器，严格区分 /fapi/v1/order 与 /fapi/v1/algoOrder。"""

    def __init__(
        self,
        *,
        env: EnvSettings,
        mode: str,
        repository: TradingRepository,
        rest_client: BinanceRestClient,
        rate_limiter: BinanceRateLimiter,
        leverage: int = 3,
    ) -> None:
        self.env = env
        self.mode = mode.upper()
        self.use_testnet = self.mode == "TESTNET"
        self.base_url = TESTNET_FUTURES_REST_BASE if self.use_testnet else FUTURES_REST_BASE
        self.api_key, self.api_secret = env.active_credentials(self.mode)
        self.proxy = env.effective_proxy or None
        self.repo = repository
        self.rest = rest_client
        self.rate_limiter = rate_limiter
        self.leverage = max(1, int(leverage))
        self._session: aiohttp.ClientSession | None = None
        self._margin_ready: set[str] = set()
        self._cached_snap: dict[str, Any] | None = None
        self._cached_snap_mono: float = 0.0
        self._snapshot_ttl_sec: float = 5.0
        self._time_offset_ms: int = 0
        self._pruned_meta: dict[str, tuple[float, dict[str, Any]]] = {}
        self._logger = get_logger("execution.binance_broker")

    def invalidate_cache(self) -> None:
        self._cached_snap_mono = 0.0

    def update_leverage(self, leverage: int) -> None:
        """热更新默认杠杆并清空保证金初始化缓存，确保下次下单重新下发杠杆。"""
        self.leverage = max(1, int(leverage))
        self._margin_ready.clear()

    def get_recent_meta(self, symbol: str) -> dict[str, Any] | None:
        """获取近期被快照清理的持仓元数据（10 分钟内有效），供私有流异步落账使用。"""
        raw_sym = to_binance_symbol(symbol)
        cached = self._pruned_meta.get(raw_sym)
        if not cached:
            return None
        ts_mono, entry = cached
        if time.monotonic() - ts_mono > 600.0:
            self._pruned_meta.pop(raw_sym, None)
            return None
        return dict(entry)

    async def sync_time_offset(self) -> int:
        """同步本地与币安服务器时钟偏移（ms），防止 -1021 拒单。"""
        server_ms, rtt_ms = await self.rest.fetch_server_time_ms()
        local_ms = int(time.time() * 1000)
        self._time_offset_ms = int(server_ms - (local_ms - rtt_ms / 2.0))
        self._logger.info("binance_time_offset_synced", offset_ms=self._time_offset_ms)
        return self._time_offset_ms

    async def _load_pos_meta(self) -> dict[str, dict[str, Any]]:
        positions = await self.repo.get_positions(self.mode)
        if positions:
            return positions
        # 一次性平滑迁移遗留 kv_state["live_pos_meta"] 到独立 positions 表
        raw = await self.repo.get_state(LIVE_POS_META_KEY)
        if isinstance(raw, dict) and raw:
            legacy = {str(k).upper(): dict(v) for k, v in raw.items() if isinstance(v, dict)}
            if legacy:
                await self.repo.replace_positions(self.mode, legacy)
                await self.repo.set_state(LIVE_POS_META_KEY, {})
                return await self.repo.get_positions(self.mode)
        return {}

    async def _save_pos_meta(self, meta: dict[str, dict[str, Any]]) -> None:
        await self.repo.replace_positions(self.mode, meta)

    async def update_position_fields(self, symbol: str, updates: dict[str, Any]) -> None:
        """持久化实盘持仓的策略元数据、移动止损、极值与分批止盈状态。"""
        raw_sym = to_binance_symbol(symbol)
        meta_map = await self._load_pos_meta()
        entry = dict(meta_map.get(raw_sym, {"symbol": raw_sym}))
        for k, v in updates.items():
            entry[k] = str(v) if isinstance(v, Decimal) else v
        await self.repo.upsert_position(self.mode, raw_sym, entry)
        self.invalidate_cache()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15, sock_connect=10, sock_read=12)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def _sign(self, params: dict[str, Any]) -> str:
        query = urlencode(params)
        sig = hmac.new(self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{query}&signature={sig}"

    async def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        weight: int = 1,
        priority: str = "normal",
    ) -> Any:
        if not self.api_key or not self.api_secret:
            raise RuntimeError(f"{self.mode} 模式未配置币安 API Key / Secret")

        base_params = {k: v for k, v in (params or {}).items() if v is not None}
        verb = method.upper()
        is_idempotent = verb in ("GET", "DELETE") or (
            "newClientOrderId" in base_params or "clientAlgoId" in base_params
        )
        time_synced = False
        backoff = 0.6

        for attempt in range(3):
            req_params = dict(base_params)
            req_params["timestamp"] = int(time.time() * 1000) + self._time_offset_ms
            req_params["recvWindow"] = 5000
            signed_query = self._sign(req_params)
            url = f"{self.base_url}{path}?{signed_query}"
            headers = {"X-MBX-APIKEY": self.api_key}

            await self.rate_limiter.acquire(weight=weight, priority=priority)
            session = await self._get_session()
            async with session.request(verb, url, headers=headers, proxy=self.proxy) as resp:
                self.rate_limiter.update_from_headers(resp.headers)
                text = await resp.text()
                if resp.status == 429:
                    if is_idempotent and attempt < 2:
                        try:
                            retry_after = float(resp.headers.get("Retry-After") or backoff)
                        except (TypeError, ValueError):
                            retry_after = backoff
                        await asyncio.sleep(min(max(retry_after, 0.2), 10.0))
                        backoff *= 2.0
                        continue
                    raise RuntimeError(f"币安限频 429 ({path}): {text[:200]}")
                if resp.status == 418:
                    try:
                        ban_sec = float(resp.headers.get("Retry-After") or 120.0)
                    except (TypeError, ValueError):
                        ban_sec = 120.0
                    self.rate_limiter.record_ban(ban_sec)
                    raise RuntimeError(f"币安 IP 封禁 418 ({path}): {text[:200]}")
                if resp.status >= 400:
                    if "-1021" in text and not time_synced:
                        time_synced = True
                        try:
                            await self.sync_time_offset()
                            continue
                        except (aiohttp.ClientError, TimeoutError, RuntimeError) as sync_exc:
                            self._logger.warning("time_sync_retry_failed", error=str(sync_exc))
                    raise RuntimeError(f"币安私有接口报错 HTTP {resp.status} ({path}): {text[:300]}")
                return await resp.json()
        raise RuntimeError(f"币安私有接口超过重试次数 ({path})")

    async def initialize_account(self) -> None:
        """强制切换单向持仓模式（dualSidePosition=false）并预热交易规则。"""
        await self.rest.fetch_exchange_info_rules(force=False)
        try:
            await self._signed_request(
                "POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}, priority="high"
            )
        except RuntimeError as exc:
            if "-4059" not in str(exc):
                self._logger.warning("init_position_mode_warning", error=str(exc))

    async def _ensure_isolated_and_leverage(self, symbol: str, leverage: int) -> None:
        raw_sym = to_binance_symbol(symbol)
        if raw_sym in self._margin_ready:
            return
        try:
            await self._signed_request(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": raw_sym, "marginType": "ISOLATED"},
                priority="high",
            )
        except RuntimeError as exc:
            if "-4046" not in str(exc):
                self._logger.warning("set_margin_type_warning", symbol=raw_sym, error=str(exc))
        await self._signed_request(
            "POST",
            "/fapi/v1/leverage",
            {"symbol": raw_sym, "leverage": max(1, int(leverage))},
            priority="high",
        )
        self._margin_ready.add(raw_sym)

    async def fetch_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> dict[str, Any] | None:
        raw_sym = to_binance_symbol(symbol)
        try:
            data = await self._signed_request(
                "GET",
                "/fapi/v1/order",
                {"symbol": raw_sym, "origClientOrderId": client_order_id},
                priority="high",
            )
            return data if isinstance(data, dict) else None
        except RuntimeError as exc:
            if "-2013" in str(exc):
                return None
            raise

    @staticmethod
    def _map_status(raw_status: str) -> OrderState:
        s = str(raw_status or "").upper()
        if s == "FILLED":
            return OrderState.FILLED
        if s == "PARTIALLY_FILLED":
            return OrderState.PARTIAL
        if s in ("CANCELED", "EXPIRED", "REJECTED"):
            return OrderState.CANCELED
        if s == "NEW":
            return OrderState.OPEN
        return OrderState.PENDING

    @staticmethod
    def _api_side(side: str) -> str:
        s = str(side or "").upper()
        if s in ("BUY", "LONG", "OPEN_LONG"):
            return "BUY"
        return "SELL"

    async def place_order(self, req: OrderRequest, mark_price: Decimal) -> ExecutionResult:
        """幂等下单：先查库防重、落库 PENDING，超时必须反查确认状态，成交后落账 fills/closed_pnl。"""
        existing = await self.repo.get_order_by_client_id(req.client_order_id)
        if existing is not None:
            st = OrderState(str(existing["status"]))
            return ExecutionResult(
                ok=st not in (OrderState.FAILED, OrderState.CANCELED),
                order_id=str(existing["exchange_order_id"] or existing["id"]),
                client_order_id=req.client_order_id,
                status=st,
                symbol=str(existing["symbol"]),
                side=str(existing["side"]),
                price=D(existing["price"]),
                quantity=D(existing["quantity"]),
                filled_qty=D(existing["filled_qty"]),
                message="幂等命中已存在订单",
            )

        raw_sym = to_binance_symbol(req.symbol)
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(req.quantity, rules.step_size)
        if qty < rules.min_qty:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=req.client_order_id,
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=req.side,
                message=f"向下对齐 stepSize 后数量 {qty} 小于最小下单量 {rules.min_qty}",
            )

        check_px = round_tick(req.price, rules.tick_size) if req.price else mark_price
        if not req.reduce_only and check_px * qty < max(rules.min_notional, Decimal(10)):
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=req.client_order_id,
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=req.side,
                message=f"名义下单额低于最小限制 {max(rules.min_notional, Decimal(10))} USDT",
            )

        await self._ensure_isolated_and_leverage(raw_sym, req.leverage or self.leverage)
        api_side = self._api_side(req.side)
        order_type = str(req.order_type or "MARKET").upper()
        params: dict[str, Any] = {
            "symbol": raw_sym,
            "side": api_side,
            "type": order_type,
            "quantity": str(qty),
            "newClientOrderId": req.client_order_id[:36],
        }
        if req.reduce_only:
            params["reduceOnly"] = "true"
        if order_type == "MARKET":
            params["newOrderRespType"] = "RESULT"
        if order_type == "LIMIT" and req.price:
            params["price"] = str(round_tick(req.price, rules.tick_size))
            params["timeInForce"] = "GTC"

        order_db_id = await self.repo.create_order(
            client_order_id=req.client_order_id,
            symbol=raw_sym,
            side=req.side,
            order_type=order_type,
            price=check_px,
            signal_price=check_px,
            quantity=qty,
            sl_price=req.sl_price or ZERO,
            tp_price=req.tp_price or ZERO,
            meta=req.meta,
            status=OrderState.PENDING.value,
            reduce_only=req.reduce_only,
            strategy=req.strategy,
            reason=req.reason,
            mode=self.mode,
        )

        try:
            raw = await self._signed_request(
                "POST",
                "/fapi/v1/order",
                params,
                weight=1,
                priority="high" if req.reduce_only else "normal",
            )
        except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
            self._logger.warning(
                "order_submit_uncertain_rechecking",
                symbol=raw_sym,
                client_order_id=req.client_order_id,
                error=str(exc),
            )
            try:
                checked = await self.fetch_order_by_client_id(raw_sym, req.client_order_id)
            except (aiohttp.ClientError, TimeoutError, RuntimeError) as chk_exc:
                self._logger.error(
                    "order_recheck_failed",
                    symbol=raw_sym,
                    client_order_id=req.client_order_id,
                    error=str(chk_exc),
                )
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.PENDING,
                    symbol=raw_sym,
                    side=req.side,
                    message=f"下单结果未知，反查失败: {chk_exc}",
                )
            if checked is None:
                await self.repo.update_order_status(
                    req.client_order_id, status=OrderState.FAILED.value, reason=str(exc)
                )
                return ExecutionResult(
                    ok=False,
                    order_id="",
                    client_order_id=req.client_order_id,
                    status=OrderState.FAILED,
                    symbol=raw_sym,
                    side=req.side,
                    message=str(exc),
                )
            raw = checked

        # 若市价单返回 ACK（NEW/0 成交），短轮询确认最终成交回报以防漏挂硬止损
        state = self._map_status(str(raw.get("status") or ""))
        filled_qty = D(raw.get("executedQty") or "0")
        if order_type == "MARKET" and (
            state == OrderState.OPEN
            or (filled_qty <= ZERO and state not in (OrderState.CANCELED, OrderState.FAILED))
        ):
            for _ in range(3):
                await asyncio.sleep(0.3)
                try:
                    polled = await self.fetch_order_by_client_id(raw_sym, req.client_order_id)
                except (aiohttp.ClientError, TimeoutError, RuntimeError):
                    break
                if polled:
                    raw = polled
                    state = self._map_status(str(raw.get("status") or ""))
                    filled_qty = D(raw.get("executedQty") or "0")
                    if filled_qty > ZERO and state in (OrderState.FILLED, OrderState.PARTIAL):
                        break

        avg_price = D(raw.get("avgPrice") or raw.get("price") or check_px)
        ex_id = str(raw.get("orderId") or "")
        # 按订单数据库 filled_qty 水位差计算同步新增成交量，避免与并发 WS 私有流重复落账
        cur_order = await self.repo.get_order_by_client_id(req.client_order_id)
        prev_filled = D(cur_order["filled_qty"]) if cur_order else ZERO
        sync_delta = max(ZERO, filled_qty - prev_filled)
        await self.repo.update_order_status(
            req.client_order_id,
            status=state.value,
            exchange_order_id=ex_id,
            price=avg_price,
            filled_qty=max(prev_filled, filled_qty),
        )
        self.invalidate_cache()

        est_fee = ZERO
        if sync_delta > ZERO and state in (OrderState.FILLED, OrderState.PARTIAL):
            now_ms = int(time.time() * 1000)
            notional = quantize_usdt(avg_price * sync_delta)
            est_fee = quantize_usdt(notional * TAKER_EST_FEE_RATE)
            pos_side = "LONG" if api_side == "BUY" else "SHORT"

            if not req.reduce_only:
                prot = ProtectionResult(ok=True)
                if req.sl_price or req.tp_price:
                    prot = await self.set_protection_orders(
                        raw_sym,
                        pos_side,
                        filled_qty,
                        D(req.sl_price) if req.sl_price else None,
                        D(req.tp_price) if req.tp_price else None,
                    )
                    if req.sl_price and not prot.ok:
                        self._logger.error(
                            "protection_failed_emergency_close",
                            symbol=raw_sym,
                            client_order_id=req.client_order_id,
                            error=prot.message,
                        )
                        await self.repo.add_fill(
                            order_id=order_db_id,
                            client_order_id=req.client_order_id,
                            symbol=raw_sym,
                            side=f"OPEN_{pos_side}",
                            price=avg_price,
                            quantity=sync_delta,
                            quote_amount=notional,
                            fee=est_fee,
                            role="TAKER",
                            strategy=req.strategy,
                            mode=self.mode,
                            ts_ms=now_ms,
                        )
                        await self.close_position(
                            raw_sym, avg_price, "挂止损单连续失败，紧急市价平仓", ONE, pos_side
                        )
                        return ExecutionResult(
                            ok=False,
                            order_id=ex_id,
                            client_order_id=req.client_order_id,
                            status=OrderState.FAILED,
                            symbol=raw_sym,
                            side=req.side,
                            price=avg_price,
                            quantity=qty,
                            filled_qty=filled_qty,
                            fee=est_fee,
                            message=f"止损保护单失败已紧急平仓: {prot.message}",
                            raw=raw,
                        )
                    if req.tp_price and not prot.take_profit_order_id:
                        self._logger.warning(
                            "tp_protection_not_attached",
                            symbol=raw_sym,
                            client_order_id=req.client_order_id,
                            error=prot.message,
                        )

                extra = req.meta or {}
                sl_val = D(req.sl_price) if req.sl_price and prot.stop_order_id else ZERO
                tp_val = D(req.tp_price) if req.tp_price and prot.take_profit_order_id else ZERO
                async with self.repo.transaction():
                    meta_map = await self._load_pos_meta()
                    prev_meta = meta_map.get(raw_sym)
                    if prev_meta and str(prev_meta.get("side") or "").upper() == pos_side:
                        prev_qty = D(prev_meta.get("qty"))
                        prev_entry = D(prev_meta.get("entry_price") or avg_price)
                        total_qty = prev_qty + sync_delta
                        merged_entry = (
                            quantize_usdt((prev_entry * prev_qty + avg_price * sync_delta) / total_qty)
                            if total_qty > ZERO
                            else avg_price
                        )
                        merged_fee = quantize_usdt(D(prev_meta.get("entry_fee_share")) + est_fee)
                        merged_entry_data = {
                            **prev_meta,
                            "entry_price": str(merged_entry),
                            "qty": str(total_qty),
                            "entry_fee_share": str(merged_fee),
                            "stop_loss": str(sl_val) if sl_val > ZERO else str(prev_meta.get("stop_loss") or "0"),
                            "take_profit": str(tp_val) if tp_val > ZERO else str(prev_meta.get("take_profit") or "0"),
                            "stop_order_id": prot.stop_order_id or str(prev_meta.get("stop_order_id") or ""),
                            "take_profit_order_id": prot.take_profit_order_id
                            or str(prev_meta.get("take_profit_order_id") or ""),
                        }
                        meta_map[raw_sym] = merged_entry_data
                    else:
                        meta_map[raw_sym] = {
                            "symbol": raw_sym,
                            "side": pos_side,
                            "strategy": req.strategy,
                            "entry_price": str(avg_price),
                            "qty": str(sync_delta),
                            "stop_loss": str(sl_val),
                            "init_stop_loss": str(sl_val),
                            "take_profit": str(tp_val),
                            "stop_order_id": prot.stop_order_id,
                            "take_profit_order_id": prot.take_profit_order_id,
                            "peak_price": str(avg_price),
                            "trough_price": str(avg_price),
                            "entry_fee_share": str(est_fee),
                            "opened_at_ms": now_ms,
                            "partial_closed": False,
                            "trailing_activated": False,
                            "trailing_activation": str(D(extra.get("trailing_activation"))),
                            "trailing_callback_pct": str(D(extra.get("trailing_callback_pct"))),
                            "peak_oi": str(D(extra.get("peak_oi"))),
                        }
                    await self._save_pos_meta(meta_map)
                    await self.repo.add_fill(
                        order_id=order_db_id,
                        client_order_id=req.client_order_id,
                        symbol=raw_sym,
                        side=f"OPEN_{pos_side}",
                        price=avg_price,
                        quantity=sync_delta,
                        quote_amount=notional,
                        fee=est_fee,
                        role="TAKER",
                        strategy=req.strategy,
                        mode=self.mode,
                        ts_ms=now_ms,
                    )
            else:
                close_pos_side = "LONG" if api_side == "SELL" else "SHORT"
                actual_ratio = ONE
                async with self.repo.transaction():
                    meta_map = await self._load_pos_meta()
                    pos_meta = meta_map.get(raw_sym) or self.get_recent_meta(raw_sym) or {}
                    prev_qty = D(pos_meta.get("qty") or sync_delta)
                    actual_ratio = min(ONE, sync_delta / prev_qty) if prev_qty > ZERO else ONE
                    fill_side = (
                        f"CLOSE_{close_pos_side}"
                        if actual_ratio >= Decimal("0.999")
                        else f"PARTIAL_{close_pos_side}"
                    )
                    await self.repo.add_fill(
                        order_id=order_db_id,
                        client_order_id=req.client_order_id,
                        symbol=raw_sym,
                        side=fill_side,
                        price=avg_price,
                        quantity=sync_delta,
                        quote_amount=notional,
                        fee=est_fee,
                        role="TAKER",
                        strategy=str(pos_meta.get("strategy") or req.strategy),
                        mode=self.mode,
                        ts_ms=now_ms,
                    )
                    entry_px = D(pos_meta.get("entry_price") or avg_price)
                    gross_pnl = quantize_usdt(
                        (avg_price - entry_px) * sync_delta
                        if close_pos_side == "LONG"
                        else (entry_px - avg_price) * sync_delta
                    )
                    entry_fee_part = quantize_usdt(D(pos_meta.get("entry_fee_share")) * actual_ratio)
                    fee_total = quantize_usdt(est_fee + entry_fee_part)
                    net_pnl = quantize_usdt(gross_pnl - fee_total)
                    lev = max(1, int(req.leverage or self.leverage))
                    margin_est = quantize_usdt((entry_px * sync_delta) / Decimal(lev))
                    ret_pct = (net_pnl / margin_est * Decimal(100)) if margin_est > ZERO else ZERO
                    await self.repo.add_closed_pnl(
                        symbol=raw_sym,
                        side=close_pos_side,
                        strategy=str(pos_meta.get("strategy") or req.strategy),
                        open_ts_ms=int(pos_meta.get("opened_at_ms") or now_ms),
                        close_ts_ms=now_ms,
                        entry_price=entry_px,
                        exit_price=avg_price,
                        quantity=sync_delta,
                        gross_pnl=gross_pnl,
                        fee_total=fee_total,
                        net_pnl=net_pnl,
                        return_pct=ret_pct,
                        close_reason=req.reason or "平仓",
                        mode=self.mode,
                    )
                    if raw_sym in meta_map:
                        if actual_ratio >= Decimal("0.999"):
                            popped = meta_map.pop(raw_sym, None)
                            if popped:
                                self._pruned_meta[raw_sym] = (time.monotonic(), popped)
                        else:
                            meta_map[raw_sym] = {
                                **meta_map[raw_sym],
                                "qty": str(max(ZERO, prev_qty - sync_delta)),
                                "entry_fee_share": str(
                                    max(ZERO, quantize_usdt(D(meta_map[raw_sym].get("entry_fee_share")) - entry_fee_part))
                                ),
                            }
                        await self._save_pos_meta(meta_map)
                if actual_ratio >= Decimal("0.999"):
                    try:
                        await self.cancel_all_algo_orders(raw_sym)
                    except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                        self._logger.warning("cleanup_algo_after_reduce_only_failed", symbol=raw_sym, error=str(exc))

        return ExecutionResult(
            ok=True,
            order_id=ex_id,
            client_order_id=req.client_order_id,
            status=state,
            symbol=raw_sym,
            side=req.side,
            price=avg_price,
            quantity=qty,
            filled_qty=filled_qty,
            fee=est_fee,
            message="下单成功",
            raw=raw,
        )

    async def set_protection_orders(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None = None,
        old_stop_order_id: str | None = None,
        old_tp_order_id: str | None = None,
    ) -> ProtectionResult:
        """通过 2026 Algo 接口独立管理 STOP_MARKET / TAKE_PROFIT_MARKET（先挂新单再撤旧单，支持清零撤单）。"""
        raw_sym = to_binance_symbol(symbol)
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(quantity, rules.step_size)
        close_side = "SELL" if str(side).upper() == "LONG" else "BUY"

        meta_map = await self._load_pos_meta()
        cur_meta = meta_map.get(raw_sym, {})
        if not old_stop_order_id:
            old_stop_order_id = str(cur_meta.get("stop_order_id") or "") or None
        if not old_tp_order_id:
            old_tp_order_id = str(cur_meta.get("take_profit_order_id") or "") or None

        updates: dict[str, Any] = {}
        new_algo_id = ""
        trigger_px: Decimal | None = None

        async def _submit_algo_with_recheck(
            algo_order_type: str,
            trigger_price: Decimal,
            cid_prefix: str,
        ) -> tuple[str, str]:
            fixed_cid = gen_client_order_id("prot", cid_prefix)
            last_err = ""
            for attempt in range(3):
                try:
                    resp = await self._signed_request(
                        "POST",
                        "/fapi/v1/algoOrder",
                        {
                            "algoType": "CONDITIONAL",
                            "symbol": raw_sym,
                            "side": close_side,
                            "type": algo_order_type,
                            "triggerPrice": str(trigger_price),
                            "quantity": str(qty),
                            "workingType": "MARK_PRICE",
                            "reduceOnly": "true",
                            "clientAlgoId": fixed_cid,
                        },
                        priority="high",
                    )
                    return str(resp.get("algoId") or resp.get("clientAlgoId") or ""), ""
                except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                    last_err = str(exc)
                    # 超时或重复 clientAlgoId (-4116) 前先反查挂单，防止误触发紧急平仓
                    try:
                        open_algos = await self.get_open_algo_orders(raw_sym)
                        for existing_algo in open_algos:
                            if str(existing_algo.get("clientAlgoId") or "") == fixed_cid:
                                found_id = str(existing_algo.get("algoId") or fixed_cid)
                                self._logger.info(
                                    "algo_recheck_confirmed_open",
                                    symbol=raw_sym,
                                    type=algo_order_type,
                                    client_algo_id=fixed_cid,
                                    algo_id=found_id,
                                )
                                return found_id, ""
                    except (aiohttp.ClientError, TimeoutError, RuntimeError) as chk_exc:
                        self._logger.debug("algo_recheck_failed", symbol=raw_sym, error=str(chk_exc))
                    self._logger.warning(
                        "algo_order_retry",
                        symbol=raw_sym,
                        type=algo_order_type,
                        attempt=attempt + 1,
                        error=last_err,
                    )
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
            return "", last_err

        if stop_loss is not None:
            sl_dec = D(stop_loss)
            if sl_dec <= ZERO:
                if old_stop_order_id:
                    try:
                        await self.cancel_algo_order(raw_sym, old_stop_order_id)
                    except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                        self._logger.warning("cancel_algo_sl_failed", symbol=raw_sym, algo_id=old_stop_order_id, error=str(exc))
                updates["stop_loss"] = "0"
                updates["stop_order_id"] = ""
            else:
                trigger_px = round_tick(sl_dec, rules.tick_size)
                new_algo_id, last_err = await _submit_algo_with_recheck("STOP_MARKET", trigger_px, "sl")
                if not new_algo_id:
                    return ProtectionResult(ok=False, message=last_err or "挂止损 Algo 单失败")

                if old_stop_order_id and old_stop_order_id != new_algo_id:
                    try:
                        await self.cancel_algo_order(raw_sym, old_stop_order_id)
                    except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                        self._logger.warning(
                            "cancel_old_algo_sl_failed",
                            symbol=raw_sym,
                            algo_id=old_stop_order_id,
                            error=str(exc),
                        )
                updates["stop_loss"] = str(trigger_px)
                updates["stop_order_id"] = new_algo_id

        tp_id = ""
        if take_profit is not None:
            tp_dec = D(take_profit)
            if tp_dec <= ZERO:
                if old_tp_order_id:
                    try:
                        await self.cancel_algo_order(raw_sym, old_tp_order_id)
                    except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                        self._logger.warning("cancel_algo_tp_failed", symbol=raw_sym, algo_id=old_tp_order_id, error=str(exc))
                updates["take_profit"] = "0"
                updates["take_profit_order_id"] = ""
            else:
                tp_px = round_tick(tp_dec, rules.tick_size)
                tp_id, tp_err = await _submit_algo_with_recheck("TAKE_PROFIT_MARKET", tp_px, "tp")
                if not tp_id:
                    self._logger.warning("algo_tp_failed", symbol=raw_sym, error=tp_err)
                    if stop_loss is None:
                        return ProtectionResult(ok=False, message=f"挂止盈 Algo 单失败: {tp_err}")
                else:
                    if old_tp_order_id and old_tp_order_id != tp_id:
                        try:
                            await self.cancel_algo_order(raw_sym, old_tp_order_id)
                        except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                            self._logger.warning("cancel_old_algo_tp_failed", symbol=raw_sym, algo_id=old_tp_order_id, error=str(exc))
                    updates["take_profit"] = str(tp_px)
                    updates["take_profit_order_id"] = tp_id

        if updates:
            await self.update_position_fields(raw_sym, updates)

        return ProtectionResult(
            ok=True,
            stop_order_id=new_algo_id or (old_stop_order_id or ""),
            take_profit_order_id=tp_id or (old_tp_order_id or ""),
            stop_price=trigger_px,
        )

    async def get_open_algo_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = {"symbol": to_binance_symbol(symbol)} if symbol else None
        rows = await self._signed_request("GET", "/fapi/v1/openAlgoOrders", params=params, priority="high")
        if isinstance(rows, list):
            return rows
        if isinstance(rows, dict) and isinstance(rows.get("orders"), list):
            return rows["orders"]
        return []

    async def cancel_algo_order(self, symbol: str, algo_id: str) -> bool:
        await self._signed_request(
            "DELETE",
            "/fapi/v1/algoOrder",
            {"symbol": to_binance_symbol(symbol), "algoId": algo_id},
            priority="high",
        )
        return True

    async def cancel_all_algo_orders(self, symbol: str) -> None:
        await self._signed_request(
            "DELETE",
            "/fapi/v1/algoOpenOrders",
            {"symbol": to_binance_symbol(symbol)},
            priority="high",
        )

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        raw_sym = to_binance_symbol(symbol)
        oid = str(order_id)
        if oid.startswith("ALGO-"):
            await self.cancel_algo_order(raw_sym, oid[5:])
            self.invalidate_cache()
            return True
        try:
            await self._signed_request(
                "DELETE", "/fapi/v1/order", {"symbol": raw_sym, "orderId": oid}, priority="high"
            )
        except RuntimeError as exc:
            if "-2011" not in str(exc):
                raise
            await self.cancel_algo_order(raw_sym, oid)
        self.invalidate_cache()
        return True

    async def cancel_all_orders(self, symbol: str | None = None) -> int:
        count = 0
        if symbol:
            targets = [to_binance_symbol(symbol)]
        else:
            open_rows = await self._signed_request("GET", "/fapi/v1/openOrders", priority="high")
            algo_rows = await self.get_open_algo_orders()
            sym_set = {str(r["symbol"]).upper() for r in (open_rows or []) if r.get("symbol")}
            sym_set.update(str(r["symbol"]).upper() for r in algo_rows if r.get("symbol"))
            targets = sorted(sym_set)
        for sym in targets:
            await self._signed_request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": sym}, priority="high")
            try:
                await self.cancel_all_algo_orders(sym)
            except RuntimeError as exc:
                self._logger.debug("cancel_algo_all_skip", symbol=sym, error=str(exc))
            count += 1
        self.invalidate_cache()
        return count

    async def close_position(
        self,
        symbol: str,
        mark_price: Decimal,
        reason: str = "平仓",
        close_ratio: Decimal = ONE,
        side: str | None = None,
        client_order_id: str | None = None,
    ) -> ExecutionResult:
        raw_sym = to_binance_symbol(symbol)
        snap = await self.fetch_account_snapshot({}, force=True)
        pos = snap["raw_positions"].get(raw_sym)
        if not pos:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=client_order_id or "",
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=side or "",
                message=f"{raw_sym} 交易所无持仓可平",
            )
        pos_side = str(pos["side"]).upper()
        if side and str(side).upper() in ("LONG", "SHORT") and str(side).upper() != pos_side:
            return ExecutionResult(
                ok=False,
                order_id="",
                client_order_id=client_order_id or "",
                status=OrderState.FAILED,
                symbol=raw_sym,
                side=pos_side,
                message=f"持仓方向不匹配: 当前为 {pos_side}，请求平 {side}",
            )
        full_qty = D(pos["qty"])
        rules = await self.rest.get_symbol_rules(raw_sym)
        qty = floor_step(full_qty * D(close_ratio, "1"), rules.step_size)
        if qty <= ZERO:
            qty = floor_step(full_qty, rules.step_size)
        close_order_side = "SELL" if pos_side == "LONG" else "BUY"
        req = OrderRequest(
            client_order_id=client_order_id or gen_client_order_id("cls", "mkt"),
            symbol=raw_sym,
            side=close_order_side,
            order_type="MARKET",
            quantity=qty,
            reduce_only=True,
            strategy=str(pos.get("strategy") or "manual"),
            reason=reason,
        )
        res = await self.place_order(req, mark_price)
        if res.ok:
            if D(close_ratio, "1") >= Decimal("0.999"):
                meta_map = await self._load_pos_meta()
                popped = meta_map.pop(raw_sym, None)
                if popped:
                    self._pruned_meta[raw_sym] = (time.monotonic(), popped)
                await self._save_pos_meta(meta_map)
                try:
                    await self.cancel_all_algo_orders(raw_sym)
                except RuntimeError as exc:
                    self._logger.warning("cleanup_algo_after_close_failed", symbol=raw_sym, error=str(exc))
            else:
                remain_qty = max(ZERO, full_qty - qty)
                await self.update_position_fields(raw_sym, {"partial_closed": True, "qty": str(remain_qty)})
        return res

    async def close_all_positions(
        self, price_map: dict[str, Decimal], reason: str = "一键全平"
    ) -> list[ExecutionResult]:
        snap = await self.fetch_account_snapshot(price_map, force=True)
        results: list[ExecutionResult] = []
        for sym, pos in snap["raw_positions"].items():
            mark = price_map.get(sym) or D(pos["mark_price"])
            results.append(await self.close_position(sym, mark, reason, ONE, str(pos["side"])))
        return results

    def _reprice_cached_snapshot(self, price_map: dict[str, Decimal]) -> dict[str, Any]:
        assert self._cached_snap is not None
        base = self._cached_snap
        total_upnl = ZERO
        positions_out: list[dict[str, Any]] = []
        raw_positions: dict[str, Any] = {}
        for pos in base["positions"]:
            sym = str(pos["symbol"])
            qty = D(pos["quantity"])
            entry = D(pos["entryPrice"])
            margin = D(pos["margin"])
            mark = price_map.get(sym) or D(pos["markPrice"])
            side = str(pos["side"])
            upnl = quantize_usdt((mark - entry) * qty if side == "LONG" else (entry - mark) * qty)
            roe = (upnl / margin * Decimal(100)) if margin > ZERO else ZERO
            total_upnl += upnl
            positions_out.append(
                {
                    **pos,
                    "markPrice": dec_to_float(mark, 6),
                    "notional": dec_to_float(qty * mark, 4),
                    "unrealizedPnl": dec_to_float(upnl, 4),
                    "roePct": dec_to_float(roe, 2),
                }
            )
            raw_copy = dict(base["raw_positions"][sym])
            raw_copy["mark_price"] = float(mark)
            raw_positions[sym] = raw_copy

        wallet_bal = D(base["wallet_balance"])
        return {
            **base,
            "unrealized_pnl": total_upnl,
            "total_equity": quantize_usdt(wallet_bal + total_upnl),
            "positions": positions_out,
            "raw_positions": raw_positions,
        }

    async def fetch_account_snapshot(
        self, price_map: dict[str, Decimal], *, force: bool = False
    ) -> dict[str, Any]:
        now_mono = time.monotonic()
        if (
            not force
            and self._cached_snap is not None
            and (now_mono - self._cached_snap_mono) < self._snapshot_ttl_sec
        ):
            return self._reprice_cached_snapshot(price_map)

        # 使用 normal 权重通道并配合 5s 缓存，避免每秒 11 权重吃爆配额
        acc, pos_risk, open_orders, algo_orders = await asyncio.gather(
            self._signed_request("GET", "/fapi/v2/account", weight=5, priority="normal"),
            self._signed_request("GET", "/fapi/v2/positionRisk", weight=5, priority="normal"),
            self._signed_request("GET", "/fapi/v1/openOrders", weight=1, priority="normal"),
            self.get_open_algo_orders(),
            return_exceptions=True,
        )
        for core_res in (acc, pos_risk, open_orders):
            if isinstance(core_res, BaseException):
                raise core_res
        if isinstance(algo_orders, BaseException):
            self._logger.debug("fetch_open_algo_orders_skipped", error=str(algo_orders))
            algo_orders_list: list[dict[str, Any]] = []
        else:
            algo_orders_list = algo_orders
        meta_map = await self._load_pos_meta()
        meta_changed = False
        active_syms: set[str] = set()

        wallet_bal = quantize_usdt(D(acc.get("totalWalletBalance")))
        avail_bal = quantize_usdt(D(acc.get("availableBalance")))
        used_margin = quantize_usdt(D(acc.get("totalPositionInitialMargin")))
        total_upnl = quantize_usdt(D(acc.get("totalUnrealizedProfit")))
        total_equity = quantize_usdt(D(acc.get("totalMarginBalance") or (wallet_bal + total_upnl)))

        positions_out: list[dict[str, Any]] = []
        raw_positions: dict[str, Any] = {}
        for p in pos_risk or []:
            amt = D(p.get("positionAmt"))
            if amt == ZERO:
                continue
            sym = str(p.get("symbol") or "").upper()
            active_syms.add(sym)
            side = "LONG" if amt > ZERO else "SHORT"
            qty = abs(amt)
            entry = D(p.get("entryPrice"))
            mark = price_map.get(sym) or D(p.get("markPrice") or entry)
            liq = D(p.get("liquidationPrice"))
            lev = int(D(p.get("leverage"), str(self.leverage)))
            margin = D(p.get("isolatedMargin") or (qty * mark / Decimal(max(1, lev))))
            upnl = D(p.get("unRealizedProfit"))
            roe = (upnl / margin * Decimal(100)) if margin > ZERO else ZERO
            m = meta_map.get(sym) or {}
            sl_val = D(m.get("stop_loss"))
            tp_val = D(m.get("take_profit"))
            init_sl_val = D(m.get("init_stop_loss") or sl_val)
            strat = str(m.get("strategy") or "manual")
            opened_ms = int(m.get("opened_at_ms") or p.get("updateTime") or 0)

            positions_out.append(
                {
                    "symbol": sym,
                    "side": side,
                    "leverage": lev,
                    "quantity": dec_to_float(qty, 6),
                    "entryPrice": dec_to_float(entry, 6),
                    "markPrice": dec_to_float(mark, 6),
                    "liquidationPrice": dec_to_float(liq, 6),
                    "margin": dec_to_float(margin, 4),
                    "notional": dec_to_float(qty * mark, 4),
                    "unrealizedPnl": dec_to_float(upnl, 4),
                    "roePct": dec_to_float(roe, 2),
                    "stopLoss": dec_to_float(sl_val, 6) if sl_val > ZERO else None,
                    "takeProfit": dec_to_float(tp_val, 6) if tp_val > ZERO else None,
                    "strategy": strat,
                    "openedAtTs": opened_ms,
                }
            )
            raw_positions[sym] = {
                "symbol": sym,
                "side": side,
                "qty": float(qty),
                "entry_price": float(entry),
                "mark_price": float(mark),
                "margin": float(margin),
                "stop_loss": float(sl_val),
                "init_stop_loss": float(init_sl_val),
                "take_profit": float(tp_val),
                "stop_order_id": str(m.get("stop_order_id") or ""),
                "take_profit_order_id": str(m.get("take_profit_order_id") or ""),
                "peak_price": float(D(m.get("peak_price") or entry)),
                "trough_price": float(D(m.get("trough_price") or entry)),
                "trailing_activation": float(D(m.get("trailing_activation"))),
                "trailing_callback_pct": float(D(m.get("trailing_callback_pct"))),
                "trailing_activated": bool(m.get("trailing_activated", False)),
                "partial_closed": bool(m.get("partial_closed", False)),
                "peak_oi": float(D(m.get("peak_oi"))),
                "strategy": strat,
                "opened_at_ms": opened_ms,
            }

        for old_sym in list(meta_map.keys()):
            if old_sym not in active_syms:
                popped = meta_map.pop(old_sym, None)
                if popped:
                    self._pruned_meta[old_sym] = (time.monotonic(), popped)
                meta_changed = True
        if meta_changed:
            await self._save_pos_meta(meta_map)

        open_orders_out: list[dict[str, Any]] = []
        for od in open_orders or []:
            open_orders_out.append(
                {
                    "orderId": str(od.get("orderId") or ""),
                    "clientOrderId": str(od.get("clientOrderId") or ""),
                    "symbol": str(od.get("symbol") or ""),
                    "side": str(od.get("side") or ""),
                    "type": str(od.get("type") or ""),
                    "price": dec_to_float(D(od.get("price")), 6),
                    "quantity": dec_to_float(D(od.get("origQty")), 6),
                    "filledQty": dec_to_float(D(od.get("executedQty")), 6),
                    "status": str(od.get("status") or "OPEN"),
                    "reduceOnly": bool(od.get("reduceOnly")),
                    "strategy": "",
                    "createdAtTs": int(od.get("time") or 0),
                    "updatedAtTs": int(od.get("updateTime") or 0),
                }
            )
        for ao in algo_orders_list:
            algo_id = str(ao.get("algoId") or "")
            if not algo_id:
                continue
            open_orders_out.append(
                {
                    "orderId": f"ALGO-{algo_id}",
                    "clientOrderId": str(ao.get("clientAlgoId") or ""),
                    "symbol": str(ao.get("symbol") or ""),
                    "side": str(ao.get("side") or ""),
                    "type": str(ao.get("orderType") or ao.get("type") or "STOP_MARKET"),
                    "price": dec_to_float(D(ao.get("triggerPrice") or ao.get("price")), 6),
                    "quantity": dec_to_float(D(ao.get("quantity")), 6),
                    "filledQty": 0.0,
                    "status": str(ao.get("algoStatus") or "NEW"),
                    "reduceOnly": bool(ao.get("reduceOnly", True)),
                    "strategy": "protection",
                    "createdAtTs": int(ao.get("createTime") or 0),
                    "updatedAtTs": int(ao.get("updateTime") or 0),
                }
            )

        snap = {
            "wallet_balance": wallet_bal,
            "available_balance": avail_bal,
            "used_margin": used_margin,
            "unrealized_pnl": total_upnl,
            "total_equity": total_equity,
            "positions": positions_out,
            "raw_positions": raw_positions,
            "open_orders": open_orders_out,
        }
        self._cached_snap = snap
        self._cached_snap_mono = now_mono
        return snap

    async def test_auth(self) -> bool:
        await self._signed_request("GET", "/fapi/v2/balance", weight=5, priority="high")
        return True

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
