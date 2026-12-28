"""FastAPI /api/v1/* REST 路由（异步非阻塞 IO + 强契约 response_model + 密钥留空保护）。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Literal

import aiohttp
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from binance_bot.bus.base import SNAP_ACCOUNT, SNAP_DRIFT, SNAP_HEALTH
from binance_bot.config.schemas import (
    BacktestResultDTO,
    BacktestRunRequest,
    BacktestStrategyMeta,
    CancelAllOrdersResponseDTO,
    CancelOrderResponseDTO,
    ClosePositionRequest,
    ClosePositionResponseDTO,
    HealthResponse,
    KLineBar,
    MarketSymbolDTO,
    PlaceOrderRequest,
    PlaceOrderResponseDTO,
    RecordsListResponse,
    RecordsSummaryDTO,
    SettingsResponse,
    SettingsUpdateRequest,
    StrategyControlRequest,
    TestConnectionResponse,
    TradingSnapshotDTO,
    UpdateProtectionRequest,
    WatchlistStateResponse,
    WatchlistStateUpdateRequest,
)
from binance_bot.config.settings import (
    flatten_watchlist_groups,
    is_masked_secret,
    load_config,
    load_env_settings,
    mask_secret,
    mask_url_credentials,
    migrate_watchlist_to_groups,
    save_config,
    to_binance_symbol,
    update_env_file,
    validate_config,
    validate_watchlist,
    validate_watchlist_groups,
    validate_watchlist_tags,
)
from binance_bot.data.market_store import TIMEFRAME_MS
from binance_bot.engine.notifier import AlertNotifier
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger
from binance_bot.optimizer.chat_agent import QuantChatAgent
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.vault import HoldoutVaultError, RiskInvariantGuard

router = APIRouter(prefix="/api/v1")
_logger = get_logger("gateway.rest_routes")


class ApiError(Exception):
    """统一业务异常，序列化为 {code, message, detail}。"""

    def __init__(
        self, status_code: int, code: str, message: str, detail: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = detail or {}


def _state(request: Request) -> Any:
    return request.app.state


def _repo_or_none(request: Request | None) -> Any:
    if request is None:
        return None
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    return getattr(state, "repo", None)


async def _load_cfg(request: Request | None = None) -> Any:
    fallback = await asyncio.to_thread(load_config)
    repo = _repo_or_none(request)
    if repo is not None:
        return await repo.ensure_bot_config_seeded(fallback)
    return fallback


async def _resolve_watchlist_state(
    request: Request | None, cfg: Any | None = None
) -> dict[str, list[dict[str, Any]]]:
    repo = _repo_or_none(request)
    if repo is not None:
        state = await repo.get_watchlist_state()
        if state is not None:
            return state
        base_cfg = cfg if cfg is not None else await _load_cfg(request)
        return await repo.ensure_watchlist_seeded(
            fallback_items=base_cfg.watchlist,
            fallback_tags=base_cfg.watchlist_tags,
            fallback_groups=base_cfg.watchlist_groups,
        )
    base_cfg = cfg if cfg is not None else await _load_cfg(request)
    return {
        "items": base_cfg.watchlist,
        "tags": base_cfg.watchlist_tags,
        "groups": base_cfg.watchlist_groups or [],
    }


async def _load_env() -> Any:
    return await asyncio.to_thread(load_env_settings)


@router.get("/system/health", response_model=HealthResponse)
async def get_health(request: Request) -> dict[str, Any]:
    bus = _state(request).bus
    now_ms = int(time.time() * 1000)
    env = await _load_env()
    snap = await bus.get_snapshot(SNAP_HEALTH)
    if not snap:
        return {
            "status": "DISCONNECTED",
            "mode": env.run_mode,
            "serverTs": now_ms,
            "binanceRttMs": None,
            "clockDriftMs": None,
            "wsSpot": "idle",
            "wsFutures": "idle",
            "wsPrivate": "idle",
            "engineAlive": False,
            "lastEngineHeartbeatTs": 0,
        }
    hb = int(snap.get("lastEngineHeartbeatTs") or 0)
    engine_alive = hb > 0 and (now_ms - hb) < 10_000
    status = snap.get("status", "DISCONNECTED") if engine_alive else "DISCONNECTED"
    return {**snap, "status": status, "serverTs": now_ms, "engineAlive": engine_alive}


@router.get("/market/klines", response_model=list[KLineBar])
async def get_klines(
    request: Request,
    symbol: str = Query("BTCUSDT"),
    interval: str = Query("15m"),
    limit: int = Query(500, ge=10, le=1500),
    market: Literal["spot", "futures"] = Query("futures"),
) -> list[dict[str, Any]]:
    st = _state(request)
    if interval not in TIMEFRAME_MS:
        raise ApiError(400, "INVALID_INTERVAL", f"不支持的周期: {interval}")
    now_ms = int(time.time() * 1000)
    # 限制历史下界为 2017-01-01，防止 1w/1M 周期请求早于币安上线时间
    start_ms = max(1_483_228_800_000, now_ms - (limit + 5) * TIMEFRAME_MS[interval])
    try:
        bars = await st.market_store.sync_klines(
            st.rest, to_binance_symbol(symbol), interval, start_ms, now_ms, market=market
        )
        return bars[-limit:]
    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
        raise ApiError(502, "MARKET_FETCH_FAILED", f"拉取 K 线失败: {exc}") from exc


@router.get("/market/symbols", response_model=list[MarketSymbolDTO])
async def get_market_symbols(
    request: Request,
    market: Literal["all", "futures", "spot"] = Query("all"),
) -> list[dict[str, Any]]:
    st = _state(request)
    try:
        return await st.rest.fetch_market_symbols(market)
    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
        raise ApiError(502, "MARKET_SYMBOLS_FAILED", f"拉取市场交易对失败: {exc}") from exc


@router.get("/watchlist", response_model=WatchlistStateResponse)
async def get_watchlist(request: Request = None) -> dict[str, Any]:  # type: ignore[assignment]
    wl = await _resolve_watchlist_state(request)
    return {
        "items": wl["items"],
        "tags": wl["tags"],
        "groups": wl["groups"],
        "engineSynced": True,
        "syncWarning": "",
    }


@router.put("/watchlist", response_model=WatchlistStateResponse)
async def update_watchlist(body: WatchlistStateUpdateRequest, request: Request) -> dict[str, Any]:
    repo = _repo_or_none(request)
    persisted = False
    if repo is not None:
        try:
            current_wl = await _resolve_watchlist_state(request)
            if body.groups is not None:
                new_groups = validate_watchlist_groups([g.model_dump() for g in body.groups])
                new_items = flatten_watchlist_groups(
                    new_groups, existing_items=current_wl["items"]
                )
                new_tags = current_wl["tags"]
            else:
                new_tags = validate_watchlist_tags([t.model_dump() for t in body.tags])
                valid_tag_ids = {t["id"] for t in new_tags}
                new_items = validate_watchlist(
                    [item.model_dump() for item in body.items], valid_tag_ids=valid_tag_ids
                )
                new_groups = migrate_watchlist_to_groups(new_items, new_tags)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "INVALID_WATCHLIST", str(exc)) from exc

        saved_wl = await repo.save_watchlist_state(
            items=new_items,
            tags=new_tags,
            groups=new_groups,
        )
        persisted = True
        out_items = saved_wl["items"]
        out_tags = saved_wl["tags"]
        out_groups = saved_wl["groups"]
    else:
        try:
            current_cfg = await _load_cfg(request)
            merged = current_cfg.model_dump(mode="json")
            if body.groups is not None:
                new_groups = validate_watchlist_groups([g.model_dump() for g in body.groups])
                merged["watchlist_groups"] = new_groups
                merged["watchlist"] = flatten_watchlist_groups(
                    new_groups, existing_items=current_cfg.watchlist
                )
            else:
                new_tags = validate_watchlist_tags([t.model_dump() for t in body.tags])
                valid_tag_ids = {t["id"] for t in new_tags}
                new_items = validate_watchlist(
                    [item.model_dump() for item in body.items], valid_tag_ids=valid_tag_ids
                )
                merged["watchlist_tags"] = new_tags
                merged["watchlist"] = new_items
                merged["watchlist_groups"] = None
            new_cfg = validate_config(merged)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "INVALID_WATCHLIST", str(exc)) from exc

        await asyncio.to_thread(save_config, new_cfg)
        out_items = new_cfg.watchlist
        out_tags = new_cfg.watchlist_tags
        out_groups = new_cfg.watchlist_groups or []

    engine_synced = True
    sync_warning = ""
    try:
        # 仅当客户端显式提交 groups 时下发 groups，防止自动迁移覆盖 tags 更新
        cmd_payload: dict[str, Any] = {
            "items": out_items,
            "tags": out_tags,
            "groups": out_groups if body.groups is not None else None,
            "persisted": persisted,
        }
        reply = await _state(request).bus.send_command("UPDATE_WATCHLIST", cmd_payload, timeout=6.0)
        if not reply.ok:
            engine_synced = False
            sync_warning = f"自选已保存，但引擎拒绝热更新：{reply.error_message}"
    except (TimeoutError, OSError, RuntimeError) as exc:
        engine_synced = False
        sync_warning = f"自选已保存，但未实时同步至交易引擎：{exc}"
        _logger.warning("update_watchlist_sync_failed", error=str(exc))

    return {
        "items": out_items,
        "tags": out_tags,
        "groups": out_groups,
        "engineSynced": engine_synced,
        "syncWarning": sync_warning,
    }


@router.get("/trading/snapshot", response_model=TradingSnapshotDTO)
async def get_trading_snapshot(request: Request) -> dict[str, Any]:
    st = _state(request)
    snap = await st.bus.get_snapshot(SNAP_ACCOUNT)
    if snap is not None:
        return snap
    cfg = await _load_cfg(request)
    wl = await _resolve_watchlist_state(request, cfg)
    summary = await st.repo.get_records_summary(cfg.paper_initial_usdt, cfg.paper_initial_usdt)
    return {
        "mode": cfg.mode,
        "balance": {
            "walletBalance": cfg.paper_initial_usdt,
            "availableBalance": cfg.paper_initial_usdt,
            "usedMargin": 0.0,
            "unrealizedPnl": 0.0,
            "totalEquity": cfg.paper_initial_usdt,
            "todayPnl": summary["todayPnl"],
        },
        "positions": [],
        "openOrders": [],
        "strategies": [],
        "killSwitchState": {
            "peakEquity": cfg.paper_initial_usdt,
            "dailyStartEquity": cfg.paper_initial_usdt,
            "dailyLossPct": 0.0,
            "drawdownPct": 0.0,
            "dailyBreakerActive": False,
            "systemHalted": False,
            "haltReason": "引擎尚未就绪或未连接",
        },
        "watchlist": wl["items"],
        "watchlistTags": wl["tags"],
        "watchlistGroups": wl["groups"],
        "activeSymbol": cfg.symbol,
        "activeMarket": cfg.market,
        "serverTs": int(time.time() * 1000),
    }


async def _send_engine_cmd(
    request: Request, action: str, payload: dict[str, Any] | None = None, timeout: float = 8.0
) -> dict[str, Any]:
    try:
        reply = await _state(request).bus.send_command(action, payload, timeout=timeout)
    except TimeoutError as exc:
        raise ApiError(504, "ENGINE_TIMEOUT", str(exc)) from exc
    if not reply.ok:
        raise ApiError(400, reply.error_code or "ENGINE_REJECTED", reply.error_message or "引擎拒绝请求")
    return reply.data


@router.post("/trading/orders", response_model=PlaceOrderResponseDTO)
async def place_order(body: PlaceOrderRequest, request: Request) -> dict[str, Any]:
    return await _send_engine_cmd(request, "PLACE_ORDER", body.model_dump())


@router.delete("/trading/orders/{order_id}", response_model=CancelOrderResponseDTO)
async def cancel_order(order_id: str, request: Request, symbol: str = Query("")) -> dict[str, Any]:
    await _send_engine_cmd(request, "CANCEL_ORDER", {"orderId": order_id, "symbol": symbol})
    return {"ok": True, "orderId": order_id}


@router.delete("/trading/orders", response_model=CancelAllOrdersResponseDTO)
async def cancel_all_orders(request: Request, symbol: str | None = Query(None)) -> dict[str, Any]:
    return await _send_engine_cmd(request, "CANCEL_ALL_ORDERS", {"symbol": symbol})


@router.post("/trading/positions/close", response_model=ClosePositionResponseDTO)
async def close_positions(body: ClosePositionRequest, request: Request) -> dict[str, Any]:
    return await _send_engine_cmd(request, "CLOSE_POSITION", body.model_dump())


@router.post("/trading/positions/protection", response_model=TradingSnapshotDTO)
async def update_position_protection(body: UpdateProtectionRequest, request: Request) -> dict[str, Any]:
    return await _send_engine_cmd(request, "UPDATE_TP_SL", body.model_dump())


@router.post("/strategy/control", response_model=TradingSnapshotDTO)
async def control_strategy(body: StrategyControlRequest, request: Request) -> dict[str, Any]:
    timeout = 30.0 if body.action == "SCAN_ONCE" else 8.0
    return await _send_engine_cmd(request, "STRATEGY_CONTROL", body.model_dump(), timeout=timeout)


@router.get("/backtest/strategies", response_model=list[BacktestStrategyMeta])
async def list_backtest_strategies() -> list[dict[str, Any]]:
    return [
        {
            "id": "s1_donchian",
            "name": "顺势突破追踪",
            "timeframe": "1h",
            "markets": ["futures", "spot"],
            "summary": "顺大势、做突破：在 EMA200 同侧放量突破前 20 根高低点（DC20）且 ADX14>20 时入场，用 DC10+ATR 动态追踪止盈。",
            "paramsSchema": [
                {"key": "market", "label": "市场", "type": "select", "options": ["futures", "spot"], "default": "futures"},
                {"key": "timeframe", "label": "周期", "type": "select", "options": ["15m", "1h", "4h", "1d"], "default": "1h"},
                {"key": "limit", "label": "K线根数", "type": "number", "min": 220, "max": 5000, "default": 720},
                {"key": "enableShort", "label": "允许做空", "type": "boolean", "default": True},
                {"key": "initialUsdt", "label": "初始资金", "type": "number", "min": 10, "default": 500},
                {"key": "leverage", "label": "杠杆倍数", "type": "number", "min": 1, "max": 10, "default": 3},
                {"key": "riskPerTradePct", "label": "单笔风险(%)", "type": "number", "min": 0.2, "max": 10.0, "default": 2.0},
                {"key": "maxNotionalEquityRatio", "label": "单仓上限(×净值)", "type": "number", "min": 0.1, "max": 3.0, "default": 0.8},
                {"key": "feeRate", "label": "手续费率", "type": "number", "min": 0.0, "max": 0.02, "default": 0.0005},
                {"key": "slippageRate", "label": "滑点率", "type": "number", "min": 0.0, "max": 0.02, "default": 0.0008},
                {"key": "enableDrawdownGuard", "label": "启用回撤熔断", "type": "boolean", "default": True},
                {"key": "dailyMaxLossPct", "label": "单日熔断(%)", "type": "number", "min": 1.0, "max": 30.0, "default": 6.0},
                {"key": "maxDrawdownPct", "label": "峰值熔断(%)", "type": "number", "min": 5.0, "max": 60.0, "default": 20.0},
                {"key": "shortFundingBlockPct", "label": "做空费率拦截(%)", "type": "number", "min": -5.0, "max": 0.0, "default": -0.2},
                {"key": "s1Params.emaPeriod", "label": "EMA 周期", "type": "number", "min": 20, "max": 500, "default": 200},
                {"key": "s1Params.dcEntryPeriod", "label": "DC 入场周期", "type": "number", "min": 5, "max": 200, "default": 20},
                {"key": "s1Params.dcExitPeriod", "label": "DC 追踪周期", "type": "number", "min": 2, "max": 100, "default": 10},
                {"key": "s1Params.atrPeriod", "label": "ATR 周期", "type": "number", "min": 5, "max": 100, "default": 14},
                {"key": "s1Params.adxPeriod", "label": "ADX 周期", "type": "number", "min": 5, "max": 100, "default": 14},
                {"key": "s1Params.adxThreshold", "label": "ADX 阈值", "type": "number", "min": 0, "max": 60, "default": 20},
                {"key": "s1Params.volMaPeriod", "label": "量能均线周期", "type": "number", "min": 5, "max": 200, "default": 20},
                {"key": "s1Params.volMultiplier", "label": "放量倍数", "type": "number", "min": 0, "max": 10, "default": 1.2},
                {"key": "s1Params.maxStretchAtr", "label": "最大偏离(ATR)", "type": "number", "min": 0, "max": 30, "default": 8.0},
                {"key": "s1Params.initSlAtrMult", "label": "初始止损(ATR)", "type": "number", "min": 0.5, "max": 10, "default": 2.0},
                {"key": "s1Params.minSlPct", "label": "最小止损(%)", "type": "number", "min": 0.1, "max": 10, "default": 1.5},
                {"key": "s1Params.maxSlPct", "label": "最大止损(%)", "type": "number", "min": 0.5, "max": 20, "default": 5.0},
                {"key": "s1Params.breakevenR", "label": "保本触发(R)", "type": "number", "min": 0, "max": 10, "default": 1.5},
                {"key": "s1Params.trailingAtrMult", "label": "追踪回撤(ATR)", "type": "number", "min": 0.5, "max": 10, "default": 2.5},
                {"key": "s1Params.cooldownHours", "label": "止损冷却(h)", "type": "number", "min": 0, "max": 72, "default": 4.0},
            ],
            "terms": [
                {"term": "EMA200", "desc": "最近 200 根 K 线的加权均价，区分长期强弱趋势"},
                {"term": "DC20 / DC10", "desc": "不含当前 K 线的前 20/10 根最高与最低价通道"},
                {"term": "ADX14", "desc": "趋势强度打分（>20 过滤震荡横盘）"},
                {"term": "ATR14", "desc": "近 14 根平均波动幅度，用于动态止损与防追高"},
            ],
        },
        {
            "id": "s2_oi_funding",
            "name": "主力资金异动",
            "timeframe": "15m",
            "markets": ["futures"],
            "summary": "盯合约资金异动：2A 捕捉 OI 激增+买盘占优的轧空做多，2B 捕捉暴涨>=25% 后滞涨撤退确认做空。",
            "paramsSchema": [
                {"key": "timeframe", "label": "周期", "type": "select", "options": ["5m", "15m", "1h", "4h"], "default": "15m"},
                {"key": "days", "label": "回测天数", "type": "select", "options": [3, 7, 14, 28, 60, 90, 180], "default": 7},
                {"key": "enable2a", "label": "主力轧空（做多）", "type": "boolean", "default": True},
                {"key": "enable2b", "label": "高位撤退（做空）", "type": "boolean", "default": True},
                {"key": "initialUsdt", "label": "初始资金", "type": "number", "min": 10, "default": 500},
                {"key": "leverage", "label": "杠杆倍数", "type": "number", "min": 1, "max": 10, "default": 3},
                {"key": "riskPerTradePct", "label": "单笔风险(%)", "type": "number", "min": 0.2, "max": 10.0, "default": 2.0},
                {"key": "maxNotionalEquityRatio", "label": "单仓上限(×净值)", "type": "number", "min": 0.1, "max": 3.0, "default": 0.8},
                {"key": "feeRate", "label": "手续费率", "type": "number", "min": 0.0, "max": 0.02, "default": 0.0005},
                {"key": "slippageRate", "label": "滑点率", "type": "number", "min": 0.0, "max": 0.02, "default": 0.0008},
                {"key": "enableDrawdownGuard", "label": "启用回撤熔断", "type": "boolean", "default": True},
                {"key": "dailyMaxLossPct", "label": "单日熔断(%)", "type": "number", "min": 1.0, "max": 30.0, "default": 6.0},
                {"key": "maxDrawdownPct", "label": "峰值熔断(%)", "type": "number", "min": 5.0, "max": 60.0, "default": 20.0},
                {"key": "shortFundingBlockPct", "label": "做空费率拦截(%)", "type": "number", "min": -5.0, "max": 0.0, "default": -0.2},
                {"key": "s2Params.atrPeriod", "label": "ATR 周期", "type": "number", "min": 5, "max": 100, "default": 14},
                {"key": "s2Params.minQuoteVolume24h", "label": "24h 最小成交额", "type": "number", "min": 0, "default": 30000000},
                {"key": "s2Params.s2aOi15mMinPct", "label": "2A 15m OI 增幅(%)", "type": "number", "min": 0, "max": 100, "default": 5.0},
                {"key": "s2Params.s2aOi1hMinPct", "label": "2A 1h OI 增幅(%)", "type": "number", "min": 0, "max": 200, "default": 10.0},
                {"key": "s2Params.s2aGainMinPct", "label": "2A 15m 最小涨幅(%)", "type": "number", "min": 0, "max": 50, "default": 1.5},
                {"key": "s2Params.s2aGainMaxPct", "label": "2A 15m 最大涨幅(%)", "type": "number", "min": 0.5, "max": 100, "default": 5.0},
                {"key": "s2Params.s2aBreakoutLookback", "label": "2A 突破前 N 根", "type": "number", "min": 2, "max": 96, "default": 12},
                {"key": "s2Params.s2aTakerRatioMin", "label": "2A 买卖比下限", "type": "number", "min": 0.1, "max": 10, "default": 1.3},
                {"key": "s2Params.s2aFundingMaxPct", "label": "2A 费率上限(%)", "type": "number", "min": -1, "max": 2, "default": 0.01},
                {"key": "s2Params.s2aSlAtrMult", "label": "2A 止损(ATR)", "type": "number", "min": 0.5, "max": 10, "default": 1.5},
                {"key": "s2Params.s2aMinSlPct", "label": "2A 最小止损(%)", "type": "number", "min": 0.1, "max": 10, "default": 1.2},
                {"key": "s2Params.s2aMaxSlPct", "label": "2A 最大止损(%)", "type": "number", "min": 0.5, "max": 20, "default": 3.5},
                {"key": "s2Params.s2aTrailingActPct", "label": "2A 追踪激活(%)", "type": "number", "min": 0, "max": 50, "default": 3.0},
                {"key": "s2Params.s2aTrailingCallbackPct", "label": "2A 追踪回撤(%)", "type": "number", "min": 0.1, "max": 20, "default": 1.8},
                {"key": "s2Params.s2aOiExitDropPct", "label": "2A OI 回落止盈(%)", "type": "number", "min": 0, "max": 50, "default": 4.0},
                {"key": "s2Params.s2aOiExitMinProfitPct", "label": "2A OI 止盈最低浮盈(%)", "type": "number", "min": 0, "max": 50, "default": 1.0},
                {"key": "s2Params.s2aMaxHoldHours", "label": "2A 最长持仓(h)", "type": "number", "min": 0, "max": 168, "default": 4.0},
                {"key": "s2Params.s2aTimeStopMinProfitPct", "label": "2A 超时最低浮盈(%)", "type": "number", "min": -10, "max": 20, "default": 0.5},
                {"key": "s2Params.s2bChange24hMinPct", "label": "2B 24h 最小涨幅(%)", "type": "number", "min": 0, "max": 300, "default": 25.0},
                {"key": "s2Params.s2bStallBars", "label": "2B 滞涨根数", "type": "number", "min": 1, "max": 24, "default": 2},
                {"key": "s2Params.s2bBreakLowLookback", "label": "2B 破低前 N 根", "type": "number", "min": 1, "max": 48, "default": 4},
                {"key": "s2Params.s2bDropMinPct", "label": "2B 最小回落(%)", "type": "number", "min": 0, "max": 50, "default": 3.0},
                {"key": "s2Params.s2bDropMaxPct", "label": "2B 最大回落(%)", "type": "number", "min": 0.5, "max": 80, "default": 8.0},
                {"key": "s2Params.s2bOiDropMinPct", "label": "2B OI 回落(%)", "type": "number", "min": 0, "max": 50, "default": 3.0},
                {"key": "s2Params.s2bTakerRatioMax", "label": "2B 买卖比上限", "type": "number", "min": 0.05, "max": 5, "default": 0.8},
                {"key": "s2Params.s2bFundingMinPct", "label": "2B 费率下限(%)", "type": "number", "min": -5, "max": 1, "default": -0.1},
                {"key": "s2Params.s2bSlAtrMult", "label": "2B 止损(ATR)", "type": "number", "min": 0.5, "max": 10, "default": 2.0},
                {"key": "s2Params.s2bMaxSlPct", "label": "2B 最大止损(%)", "type": "number", "min": 0.5, "max": 20, "default": 4.0},
                {"key": "s2Params.s2bPartialR", "label": "2B 分批止盈(R)", "type": "number", "min": 0.5, "max": 10, "default": 2.0},
                {"key": "s2Params.s2bPartialRatioPct", "label": "2B 分批比例(%)", "type": "number", "min": 10, "max": 90, "default": 50.0},
                {"key": "s2Params.s2bTrailingActPct", "label": "2B 追踪激活(%)", "type": "number", "min": 0, "max": 50, "default": 6.0},
                {"key": "s2Params.s2bTrailingCallbackPct", "label": "2B 追踪回撤(%)", "type": "number", "min": 0.1, "max": 20, "default": 2.5},
                {"key": "s2Params.s2bMaxHoldHours", "label": "2B 最长持仓(h)", "type": "number", "min": 0, "max": 168, "default": 12.0},
                {"key": "s2Params.s2bTimeStopMinProfitPct", "label": "2B 超时最低浮盈(%)", "type": "number", "min": -10, "max": 20, "default": 1.0},
                {"key": "s2Params.s2bCooldownHours", "label": "2B 止损冷却(h)", "type": "number", "min": 0, "max": 168, "default": 12.0},
            ],
            "terms": [
                {"term": "OI", "desc": "未平仓合约量，飙升代表新资金押注进场，回落代表主力撤退"},
                {"term": "5m 主动买卖比", "desc": "主动买入/卖出成交额比值，>1.3 买盘强劲，<0.8 卖盘涌现"},
                {"term": "资金费率", "desc": "多空定期互付利息，极端负费率时做空极易被抽干"},
                {"term": "2R 分批止盈", "desc": "盈利达初始风险 2 倍时先平 50% 并将止损移至保本"},
            ],
        },
    ]


@router.post("/backtest/run", response_model=BacktestResultDTO)
async def run_backtest(body: BacktestRunRequest, request: Request) -> dict[str, Any]:
    st = _state(request)
    cfg = await _load_cfg(request)
    wl = await _resolve_watchlist_state(request, cfg)
    effective_market = "futures" if body.strategy == "s2_oi_funding" else body.market
    norm_sym = to_binance_symbol(body.symbol)
    allowed_pairs = {
        (to_binance_symbol(w["symbol"]), str(w.get("market") or "futures").lower())
        for w in wl["items"]
    }
    if (norm_sym, effective_market) not in allowed_pairs:
        mkt_label = "永续" if effective_market == "futures" else "现货"
        raise ApiError(
            400,
            "SYMBOL_NOT_IN_WATCHLIST",
            f"{norm_sym} ({mkt_label}) 不在自选列表中，请先将其加入自选",
        )
    try:
        return await st.backtest_manager.run(body.model_dump(), cfg)
    except ValueError as exc:
        raise ApiError(400, "INVALID_BACKTEST_PARAMS", str(exc)) from exc
    except (RuntimeError, OSError, aiohttp.ClientError, TimeoutError) as exc:
        raise ApiError(500, "BACKTEST_FAILED", f"回测执行失败: {exc}") from exc


@router.post("/backtest/cancel/{job_id}")
async def cancel_backtest(job_id: str, request: Request) -> dict[str, Any]:
    ok = await _state(request).backtest_manager.cancel(job_id)
    return {"canceled": ok, "jobId": job_id}


@router.get("/backtest/history")
async def list_backtest_history(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
    return await _state(request).repo.list_backtest_runs(limit=limit)


@router.get("/backtest/history/{run_id}", response_model=BacktestResultDTO)
async def get_backtest_detail(run_id: str, request: Request) -> dict[str, Any]:
    result = await _state(request).repo.get_backtest_run(run_id)
    if result is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"未找到回测记录: {run_id}")
    return result


@router.get("/records/summary", response_model=RecordsSummaryDTO)
async def records_summary(
    request: Request,
    mode: Literal["PAPER", "TESTNET", "LIVE"] | None = Query(None),
) -> dict[str, Any]:
    st = _state(request)
    cfg = await _load_cfg(request)
    eff_mode = (mode or cfg.mode).upper()
    snap = await st.bus.get_snapshot(SNAP_ACCOUNT)
    if snap and snap.get("balance"):
        total_eq = float(snap["balance"].get("totalEquity") or 0.0)
        avail = float(snap["balance"].get("availableBalance") or 0.0)
    else:
        total_eq = cfg.paper_initial_usdt
        avail = cfg.paper_initial_usdt
    return await st.repo.get_records_summary(
        total_equity=total_eq, available_balance=avail, mode=eff_mode
    )


@router.get("/records/list", response_model=RecordsListResponse)
async def records_list(
    request: Request,
    tab: Literal["fills", "closed_pnl", "funding", "transfers"] = Query("fills"),
    symbol: str | None = Query(None),
    side: str | None = Query(None),
    strategy: str | None = Query(None),
    mode: Literal["PAPER", "TESTNET", "LIVE"] | None = Query(None),
    startTs: int | None = Query(None),
    endTs: int | None = Query(None),
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    pageSize: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    cfg = await _load_cfg(request)
    eff_mode = (mode or cfg.mode).upper()
    total, items = await _state(request).repo.query_records(
        tab=tab,
        symbol=symbol,
        side=side,
        strategy=strategy,
        start_ts=startTs,
        end_ts=endTs,
        keyword=q,
        mode=eff_mode,
        page=page,
        page_size=pageSize,
    )
    return {"tab": tab, "total": total, "page": page, "pageSize": pageSize, "items": items}


def _build_settings_response(
    env: Any, cfg: Any, *, engine_synced: bool = True, sync_warning: str = ""
) -> dict[str, Any]:
    return {
        "mode": cfg.mode,
        "config": cfg.model_dump(mode="json"),
        "apiKeyMasked": mask_secret(env.binance_api_key),
        "apiSecretMasked": mask_secret(env.binance_api_secret),
        "testnetApiKeyMasked": mask_secret(env.binance_testnet_api_key),
        "testnetApiSecretMasked": mask_secret(env.binance_testnet_api_secret),
        "proxy": mask_url_credentials(env.effective_proxy),
        "notifyWebhookUrlMasked": mask_secret(env.notify_webhook_url),
        "optLlmBaseUrl": env.opt_llm_base_url,
        "optLlmApiKeyMasked": mask_secret(env.opt_llm_api_key),
        "optLlmModel": env.opt_llm_model,
        "optLlmTimeoutSec": env.opt_llm_timeout_sec,
        "redisUrl": mask_url_credentials(env.redis_url),
        "gatewayHost": env.gateway_host,
        "gatewayPort": env.gateway_port,
        "engineSynced": engine_synced,
        "syncWarning": sync_warning,
    }


@router.get("/settings", response_model=SettingsResponse)
async def get_settings(request: Request = None) -> dict[str, Any]:  # type: ignore[assignment]
    env = await _load_env()
    cfg = await _load_cfg(request)
    wl = await _resolve_watchlist_state(request, cfg)
    cfg = cfg.model_copy(
        update={
            "watchlist": wl["items"],
            "watchlist_tags": wl["tags"],
            "watchlist_groups": wl["groups"],
        }
    )
    return _build_settings_response(env, cfg)


def _should_update_secret(val: str | None) -> bool:
    if val is None:
        return False
    stripped = val.strip()
    return bool(stripped) and not is_masked_secret(stripped)


@router.get("/settings/audit")
async def get_settings_audit(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
    return await _state(request).repo.list_settings_audit(limit=limit)


@router.put("/settings", response_model=SettingsResponse)
async def update_settings(body: SettingsUpdateRequest, request: Request) -> dict[str, Any]:
    current_cfg = await _load_cfg(request)
    env = await _load_env()
    repo = _repo_or_none(request)
    wl_keys_provided = bool(
        body.config and any(k in body.config for k in ("watchlist", "watchlist_tags", "watchlist_groups"))
    )

    merged = current_cfg.model_dump(mode="json")
    if body.config:
        merged.update(body.config)
    if repo is not None and not wl_keys_provided:
        current_wl = await _resolve_watchlist_state(request, current_cfg)
        merged["watchlist"] = current_wl["items"]
        merged["watchlist_tags"] = current_wl["tags"]
        merged["watchlist_groups"] = current_wl["groups"]
    if body.mode:
        if body.mode == "LIVE" and current_cfg.mode != "LIVE":
            if (body.confirmLiveText or "").strip().upper() != "LIVE":
                raise ApiError(400, "LIVE_CONFIRM_REQUIRED", "切换实盘模式须输入确认词 LIVE")
            eff_api_key = (
                (body.apiKey or "").strip() if _should_update_secret(body.apiKey) else env.binance_api_key.strip()
            )
            eff_api_secret = (
                (body.apiSecret or "").strip()
                if _should_update_secret(body.apiSecret)
                else env.binance_api_secret.strip()
            )
            if not eff_api_key or not eff_api_secret:
                raise ApiError(400, "LIVE_CREDENTIALS_REQUIRED", "切换实盘前必须先配置有效的实盘 API Key 和 Secret")
            cur_snap = await _state(request).bus.get_snapshot(SNAP_ACCOUNT)
            if cur_snap and cur_snap.get("positions"):
                raise ApiError(400, "OPEN_POSITIONS_EXIST", "当前模式仍有未平仓位，请先全部平仓后再切换实盘")
        merged["mode"] = body.mode

    try:
        new_cfg = validate_config(merged)
    except (ValueError, TypeError) as exc:
        raise ApiError(400, "INVALID_CONFIG", str(exc)) from exc

    if repo is not None and wl_keys_provided:
        await repo.save_watchlist_state(
            items=new_cfg.watchlist,
            tags=new_cfg.watchlist_tags,
            groups=new_cfg.watchlist_groups or [],
        )

    # 空串或脱敏掩码占位符一律保留原密钥，禁止误清空 .env
    env_updates: dict[str, str] = {}
    if _should_update_secret(body.apiKey):
        env_updates["BINANCE_API_KEY"] = (body.apiKey or "").strip()
    if _should_update_secret(body.apiSecret):
        env_updates["BINANCE_API_SECRET"] = (body.apiSecret or "").strip()
    if _should_update_secret(body.testnetApiKey):
        env_updates["BINANCE_TESTNET_API_KEY"] = (body.testnetApiKey or "").strip()
    if _should_update_secret(body.testnetApiSecret):
        env_updates["BINANCE_TESTNET_API_SECRET"] = (body.testnetApiSecret or "").strip()
    if body.proxy is not None:
        raw_proxy = body.proxy.strip()
        if not raw_proxy or raw_proxy != mask_url_credentials(env.effective_proxy):
            env_updates["BINANCE_PROXY"] = raw_proxy
            env_updates["HTTPS_PROXY"] = raw_proxy
            env_updates["HTTP_PROXY"] = raw_proxy
    if _should_update_secret(body.notifyWebhookUrl):
        env_updates["NOTIFY_WEBHOOK_URL"] = (body.notifyWebhookUrl or "").strip()
    if body.optLlmBaseUrl is not None:
        env_updates["OPT_LLM_BASE_URL"] = body.optLlmBaseUrl.strip()
    if _should_update_secret(body.optLlmApiKey):
        env_updates["OPT_LLM_API_KEY"] = (body.optLlmApiKey or "").strip()
    if body.optLlmModel is not None and body.optLlmModel.strip():
        env_updates["OPT_LLM_MODEL"] = body.optLlmModel.strip()
    if body.optLlmTimeoutSec is not None:
        env_updates["OPT_LLM_TIMEOUT_SEC"] = str(int(body.optLlmTimeoutSec))
    if body.mode:
        env_updates["RUN_MODE"] = body.mode

    if env_updates:
        await asyncio.to_thread(update_env_file, env_updates)
    if repo is not None:
        await repo.save_bot_config(new_cfg, source="rest_settings")
    else:
        await asyncio.to_thread(save_config, new_cfg)

    st = _state(request)
    refreshed_env = await _load_env()
    # 热重建网关自身 REST 客户端并同步回测管理器，避免代理/网络模式切换后继续走旧配置
    old_rest = st.rest
    new_rest = BinanceRestClient(
        env=refreshed_env,
        rate_limiter=BinanceRateLimiter(),
        use_testnet=(new_cfg.mode == "TESTNET"),
    )
    st.rest = new_rest
    if hasattr(st, "backtest_manager") and st.backtest_manager is not None:
        st.backtest_manager.rest = new_rest
    if hasattr(st, "optimizer_manager") and st.optimizer_manager is not None:
        st.optimizer_manager.rest = new_rest
    await old_rest.close()

    webhook_to_push = env_updates.get("NOTIFY_WEBHOOK_URL", env.notify_webhook_url)
    engine_synced = True
    sync_warning = ""
    try:
        reply = await st.bus.send_command(
            "UPDATE_SETTINGS",
            {"config": new_cfg.model_dump(mode="json"), "webhookUrl": webhook_to_push},
            timeout=8.0,
        )
        if not reply.ok:
            engine_synced = False
            sync_warning = f"配置已落盘，但引擎拒绝热更新：{reply.error_message}"
    except (TimeoutError, OSError, RuntimeError) as exc:
        engine_synced = False
        sync_warning = f"配置已落盘，但未同步至运行中引擎（请检查引擎状态或重启）：{exc}"
        _logger.warning("update_settings_sync_failed", error=str(exc))

    return _build_settings_response(
        refreshed_env, new_cfg, engine_synced=engine_synced, sync_warning=sync_warning
    )


@router.post("/settings/test-connection", response_model=TestConnectionResponse)
async def test_connection(request: Request) -> dict[str, Any]:
    st = _state(request)
    env = await _load_env()
    cfg = await _load_cfg(request)
    messages: list[str] = []
    rtt_ms: float | None = None
    drift_ms: float | None = None
    api_auth_ok: bool | None = None
    webhook_ok: bool | None = None

    try:
        server_ms, rtt = await st.rest.fetch_server_time_ms()
        rtt_ms = round(rtt, 2)
        drift_ms = round(float(int(time.time() * 1000) - server_ms), 2)
        messages.append(f"币安公共接口连通正常（RTT {rtt_ms}ms，时钟偏移 {drift_ms:+.0f}ms）")
    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError) as exc:
        messages.append(f"币安公共接口失败: {exc}")

    if cfg.mode in ("TESTNET", "LIVE"):
        temp_broker = BinanceBroker(
            env=env,
            mode=cfg.mode,
            repository=st.repo,
            rest_client=st.rest,
            rate_limiter=BinanceRateLimiter(),
            leverage=cfg.leverage,
        )
        try:
            api_auth_ok = await temp_broker.test_auth()
            messages.append(f"{cfg.mode} API 密钥鉴权通过")
        except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError) as exc:
            api_auth_ok = False
            messages.append(f"{cfg.mode} API 密钥鉴权失败: {exc}")
        finally:
            await temp_broker.close()

    if env.notify_webhook_url:
        notifier = AlertNotifier(env.notify_webhook_url, env.effective_proxy or None)
        try:
            webhook_ok = await notifier.send("连通性测试", "来自量化交易终端的测试消息")
            messages.append("Webhook 通知测试成功" if webhook_ok else "Webhook 通知发送失败")
        finally:
            await notifier.close()

    ok = rtt_ms is not None and (api_auth_ok is not False)
    return {
        "ok": ok,
        "proxy": mask_url_credentials(env.effective_proxy),
        "binanceRttMs": rtt_ms,
        "clockDriftMs": drift_ms,
        "apiAuthOk": api_auth_ok,
        "webhookOk": webhook_ok,
        "messages": messages,
    }


@router.post("/market/sync-s2-archive")
async def sync_s2_archive(body: dict[str, Any], request: Request) -> dict[str, Any]:
    st = _state(request)
    symbol = to_binance_symbol(str(body.get("symbol") or ""))
    days = max(7, min(int(body.get("days") or 90), 180))
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86_400_000
    env = await _load_env()
    oi_added, ratio_added = await st.market_store.sync_binance_vision_metrics(
        symbol, start_ms, now_ms, proxy=env.effective_proxy or None, max_days=days
    )
    return {
        "symbol": symbol,
        "days": days,
        "oiRowsAdded": oi_added,
        "ratioRowsAdded": ratio_added,
    }


@router.post("/settings/test-llm")
async def test_llm_connection() -> dict[str, Any]:
    env = await _load_env()
    base_url = env.opt_llm_base_url.strip().rstrip("/")
    api_key = env.opt_llm_api_key.strip()
    model = env.opt_llm_model.strip() or "deepseek-chat"
    if not base_url or not api_key:
        return {
            "ok": False,
            "baseUrl": base_url,
            "model": model,
            "rttMs": None,
            "message": "尚未保存 OPT_LLM_BASE_URL 或 OPT_LLM_API_KEY",
        }
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply OK"}],
        "max_tokens": 8,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    t0 = time.monotonic()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.post(url, headers=headers, json=payload) as resp:
                rtt_ms = round((time.monotonic() - t0) * 1000.0, 1)
                text = await resp.text()
                if resp.status >= 400:
                    return {
                        "ok": False,
                        "baseUrl": base_url,
                        "model": model,
                        "rttMs": rtt_ms,
                        "message": f"HTTP {resp.status}: {text[:180]}",
                    }
                return {
                    "ok": True,
                    "baseUrl": base_url,
                    "model": model,
                    "rttMs": rtt_ms,
                    "message": f"连接成功，模型 {model} 响应正常（{rtt_ms}ms）",
                }
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        return {
            "ok": False,
            "baseUrl": base_url,
            "model": model,
            "rttMs": None,
            "message": f"请求失败: {exc}",
        }


@router.post("/optimizer/sessions")
async def create_optimizer_session(body: dict[str, Any], request: Request) -> dict[str, Any]:
    st = _state(request)
    cfg = await _load_cfg(request)
    try:
        return await st.optimizer_manager.start_session(body, cfg)
    except ValueError as exc:
        raise ApiError(400, "INVALID_OPTIMIZER_PARAMS", str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise ApiError(500, "OPTIMIZER_START_FAILED", f"启动优化会话失败: {exc}") from exc


@router.get("/optimizer/meta")
async def get_optimizer_meta(request: Request) -> dict[str, Any]:
    st = _state(request)
    cfg = await _load_cfg(request)
    return await st.optimizer_manager.get_meta(cfg)


@router.get("/optimizer/sessions")
async def list_optimizer_sessions(
    request: Request, limit: int = Query(30, ge=1, le=100)
) -> list[dict[str, Any]]:
    mgr = _state(request).optimizer_manager
    rows = await mgr.ledger.list_sessions(limit=limit)
    for row in rows:
        row["liveProgress"] = mgr.get_live_progress(str(row["sessionId"]))
    return rows


@router.get("/optimizer/sessions/{session_id}")
async def get_optimizer_session_detail(session_id: str, request: Request) -> dict[str, Any]:
    st = _state(request)
    mgr = st.optimizer_manager
    detail = await mgr.ledger.get_session_detail(session_id)
    if detail is None:
        raise ApiError(404, "SESSION_NOT_FOUND", f"未找到优化会话: {session_id}")
    cfg = await _load_cfg(request)
    active_params, _ = await mgr.resolve_active_s1_params(cfg)
    detail["liveProgress"] = mgr.get_live_progress(session_id)
    detail["activeS1Params"] = active_params
    detail["lockedRiskInvariants"] = RiskInvariantGuard.locked_dict()
    return detail


@router.post("/optimizer/sessions/{session_id}/cancel")
async def cancel_optimizer_session(session_id: str, request: Request) -> dict[str, Any]:
    ok = await _state(request).optimizer_manager.cancel_session(session_id)
    return {"canceled": ok, "sessionId": session_id}


@router.post("/optimizer/sessions/{session_id}/unseal-holdout")
async def unseal_optimizer_holdout(session_id: str, request: Request) -> dict[str, Any]:
    st = _state(request)
    cfg = await _load_cfg(request)
    try:
        return await st.optimizer_manager.unseal_holdout(session_id, cfg)
    except HoldoutVaultError as exc:
        raise ApiError(403, "HOLDOUT_VAULT_LOCKED", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_UNSEAL_REQUEST", str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise ApiError(500, "HOLDOUT_UNSEAL_FAILED", f"盲测解封失败: {exc}") from exc


@router.get("/optimizer/profiles")
async def list_strategy_profiles(request: Request) -> list[dict[str, Any]]:
    st = _state(request)
    cfg = await _load_cfg(request)
    store = StrategyProfileStore(st.repo)
    return await store.list_profiles(cfg.active_s1_profile_id)


@router.post("/optimizer/profiles/{profile_id}/activate")
async def activate_strategy_profile(profile_id: str, request: Request) -> dict[str, Any]:
    st = _state(request)
    store = StrategyProfileStore(st.repo)
    try:
        doc = await store.mark_profile_active(profile_id)
    except FileNotFoundError as exc:
        raise ApiError(404, "PROFILE_NOT_FOUND", str(exc)) from exc
    except ProfileTamperedError as exc:
        raise ApiError(403, "PROFILE_TAMPERED", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_PROFILE_ID", str(exc)) from exc

    cfg = await _load_cfg(request)
    updated = cfg.model_copy(update={"active_s1_profile_id": profile_id})
    await st.repo.save_bot_config(updated, source="activate_profile")

    engine_synced = True
    sync_warning = ""
    try:
        reply = await _state(request).bus.send_command(
            "ACTIVATE_PROFILE", {"profileId": profile_id}, timeout=6.0
        )
        if not reply.ok:
            engine_synced = False
            sync_warning = reply.error_message
    except (TimeoutError, OSError, RuntimeError) as exc:
        engine_synced = False
        sync_warning = f"参数包已写入配置，但未实时通知交易引擎: {exc}"

    return {
        "profile": doc,
        "engineSynced": engine_synced,
        "syncWarning": sync_warning,
    }


@router.get("/optimizer/drift")
async def get_drift_status(request: Request) -> dict[str, Any]:
    st = _state(request)
    snap = await st.bus.get_snapshot(SNAP_DRIFT)
    if snap is not None:
        return snap
    cfg = await _load_cfg(request)
    saved = await st.repo.get_state(f"drift_state:{cfg.mode.upper()}:s1_donchian")
    if isinstance(saved, dict):
        return saved
    return {
        "level": "NORMAL",
        "riskScale": 1.0,
        "strategy": "s1_donchian",
        "mode": cfg.mode.upper(),
        "triggers": [],
        "metrics": {},
        "baseline": {},
        "updatedAtTs": int(time.time() * 1000),
    }


@router.post("/optimizer/drift/reset")
async def reset_drift_status(request: Request) -> dict[str, Any]:
    return await _send_engine_cmd(request, "RESET_DRIFT", {}, timeout=8.0)


@router.get("/agent/threads")
async def list_agent_threads(request: Request, limit: int = Query(30, ge=1, le=100)) -> list[dict[str, Any]]:
    return await _state(request).repo.list_chat_threads(limit=limit)


@router.post("/agent/threads")
async def create_agent_thread(body: dict[str, Any], request: Request) -> dict[str, Any]:
    import uuid as _uuid

    tid = f"chat_{int(time.time())}_{_uuid.uuid4().hex[:6]}"
    title = str(body.get("title") or "新量化对话").strip()[:60] or "新量化对话"
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    return await _state(request).repo.create_chat_thread(thread_id=tid, title=title, context=ctx)


@router.patch("/agent/threads/{thread_id}")
async def patch_agent_thread(thread_id: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
    repo = _state(request).repo
    existing = await repo.get_chat_thread(thread_id)
    if existing is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    title = str(body["title"]).strip()[:60] if "title" in body and body["title"] is not None else None
    if title == "":
        raise ApiError(400, "INVALID_TITLE", "对话标题不能为空")
    ctx: dict[str, Any] | None = None
    if "context" in body and isinstance(body.get("context"), dict):
        ctx = {**(existing.get("context") or {}), **body["context"]}
    await repo.touch_chat_thread(thread_id, title=title, context=ctx)
    updated = await repo.get_chat_thread(thread_id)
    return updated or existing


@router.post("/agent/threads/{thread_id}/link-session")
async def link_session_to_agent_thread(
    thread_id: str, body: dict[str, Any], request: Request
) -> dict[str, Any]:
    st = _state(request)
    session_id = str(body.get("sessionId") or "").strip()
    if not session_id:
        raise ApiError(400, "INVALID_SESSION_ID", "缺少 sessionId")
    if await st.repo.get_chat_thread(thread_id) is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    if await st.optimizer_manager.ledger.get_session_detail(session_id) is None:
        raise ApiError(404, "SESSION_NOT_FOUND", f"未找到优化会话: {session_id}")
    append_card = bool(body.get("appendCard", True))
    card_type = str(body.get("cardType") or "session_linked").strip() or "session_linked"
    summary = str(body.get("summary") or "").strip()
    return await st.repo.link_session_to_chat_thread(
        thread_id,
        session_id,
        append_card=append_card,
        card_type=card_type,
        summary=summary,
    )


@router.get("/agent/threads/{thread_id}/messages")
async def list_agent_messages(
    thread_id: str, request: Request, limit: int = Query(80, ge=1, le=200)
) -> list[dict[str, Any]]:
    repo = _state(request).repo
    if await repo.get_chat_thread(thread_id) is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    return await repo.list_chat_messages(thread_id, limit=limit)


@router.delete("/agent/threads/{thread_id}")
async def delete_agent_thread(thread_id: str, request: Request) -> dict[str, Any]:
    ok = await _state(request).repo.delete_chat_thread(thread_id)
    return {"deleted": ok, "threadId": thread_id}


@router.post("/agent/chat")
async def post_agent_chat(body: dict[str, Any], request: Request) -> dict[str, Any]:
    message = str(body.get("message") or "").strip()
    if not message:
        raise ApiError(400, "EMPTY_MESSAGE", "消息内容不能为空")
    if len(message) > 4000:
        raise ApiError(400, "MESSAGE_TOO_LONG", "单条消息长度不能超过 4000 字符")
    thread_id = str(body.get("threadId") or "").strip() or None
    context = body.get("context") if isinstance(body.get("context"), dict) else {}
    st = _state(request)
    agent = QuantChatAgent(st.repo, st.bus)
    try:
        return await agent.chat(thread_id=thread_id, message=message, context=context)
    except ValueError as exc:
        raise ApiError(400, "INVALID_CHAT_REQUEST", str(exc)) from exc


@router.post("/agent/chat/stream")
async def post_agent_chat_stream(body: dict[str, Any], request: Request) -> StreamingResponse:
    message = str(body.get("message") or "").strip()
    if not message:
        raise ApiError(400, "EMPTY_MESSAGE", "消息内容不能为空")
    if len(message) > 4000:
        raise ApiError(400, "MESSAGE_TOO_LONG", "单条消息长度不能超过 4000 字符")
    thread_id = str(body.get("threadId") or "").strip() or None
    context = body.get("context") if isinstance(body.get("context"), dict) else {}
    st = _state(request)
    agent = QuantChatAgent(st.repo, st.bus)

    async def event_gen():
        async for evt_name, evt_data in agent.stream_chat(
            thread_id=thread_id,
            message=message,
            context=context,
            is_disconnected=request.is_disconnected,
        ):
            payload = json.dumps(evt_data, ensure_ascii=False, default=str)
            yield f"event: {evt_name}\ndata: {payload}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
