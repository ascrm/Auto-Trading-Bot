"""前后端共享 Pydantic v2 DTO 契约，字段与 FRONTEND_SPEC / BACKEND_SPEC 严格对齐。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CLIENT_ORDER_ID_RE = re.compile(r"^[\.A-Z\:/a-z0-9_-]{4,36}$")


class CamelModel(BaseModel):
    """支持 camelCase 字段输出的统一模型基类。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")


class ErrorResponse(CamelModel):
    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(CamelModel):
    status: Literal["OK", "STALE", "DISCONNECTED"]
    mode: Literal["PAPER", "TESTNET", "LIVE"]
    serverTs: int
    binanceRttMs: float | None = None
    clockDriftMs: float | None = None
    wsSpot: str = "idle"
    wsFutures: str = "idle"
    wsPrivate: str = "idle"
    engineAlive: bool = False
    lastEngineHeartbeatTs: int = 0


class KLineBar(CamelModel):
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class TickerData(CamelModel):
    symbol: str
    market: str = "futures"
    last: float
    bid: float = 0.0
    ask: float = 0.0
    changePct: float = 0.0
    high: float = 0.0
    low: float = 0.0
    volume: float = 0.0
    markPrice: float | None = None
    fundingRate: float | None = None
    nextFundingTs: int | None = None
    ts: int


TagColorLiteral = Literal["blue", "green", "yellow", "red", "purple", "cyan", "slate"]


class WatchlistTagDTO(CamelModel):
    id: str = ""
    name: str
    color: TagColorLiteral = "blue"
    order: int = 0


class WatchlistItemDTO(CamelModel):
    symbol: str
    market: Literal["spot", "futures"] = "futures"
    label: str = ""
    tagIds: list[str] = Field(default_factory=list)
    addedAtTs: int = 0


class WatchlistSymbolRefDTO(CamelModel):
    symbol: str
    market: Literal["spot", "futures"] = "futures"


class WatchlistGroupDTO(CamelModel):
    id: str = ""
    name: str
    isDefault: bool = False
    items: list[WatchlistSymbolRefDTO] = Field(default_factory=list)


class WatchlistStateResponse(CamelModel):
    items: list[WatchlistItemDTO] = Field(default_factory=list)
    tags: list[WatchlistTagDTO] = Field(default_factory=list)
    groups: list[WatchlistGroupDTO] = Field(default_factory=list)
    engineSynced: bool = True
    syncWarning: str = ""


class WatchlistStateUpdateRequest(CamelModel):
    items: list[WatchlistItemDTO] = Field(default_factory=list)
    tags: list[WatchlistTagDTO] = Field(default_factory=list)
    groups: list[WatchlistGroupDTO] | None = None


class MarketSymbolDTO(CamelModel):
    symbol: str
    baseAsset: str
    quoteAsset: str = "USDT"
    market: Literal["spot", "futures"]
    lastPrice: float | None = None
    changePct24h: float | None = None
    quoteVolume24h: float | None = None


class AccountBalance(CamelModel):
    walletBalance: float
    availableBalance: float
    usedMargin: float
    unrealizedPnl: float
    totalEquity: float
    todayPnl: float = 0.0


class PositionDTO(CamelModel):
    symbol: str
    side: Literal["LONG", "SHORT"]
    leverage: int = 3
    quantity: float
    entryPrice: float
    markPrice: float
    liquidationPrice: float = 0.0
    margin: float
    notional: float
    unrealizedPnl: float
    roePct: float
    stopLoss: float | None = None
    takeProfit: float | None = None
    strategy: str = ""
    openedAtTs: int = 0


class OrderDTO(CamelModel):
    orderId: str
    clientOrderId: str
    symbol: str
    side: str
    type: str
    price: float
    quantity: float
    filledQty: float = 0.0
    status: str
    reduceOnly: bool = False
    strategy: str = ""
    createdAtTs: int = 0
    updatedAtTs: int = 0


class StrategyStatusDTO(CamelModel):
    id: str
    name: str
    enabled: bool
    running: bool
    detail: str = ""
    lastScanTs: int = 0


class KillSwitchStateDTO(CamelModel):
    peakEquity: float
    dailyStartEquity: float
    dailyLossPct: float
    drawdownPct: float
    dailyBreakerActive: bool
    systemHalted: bool
    haltReason: str = ""


class TradingSnapshotDTO(CamelModel):
    mode: Literal["PAPER", "TESTNET", "LIVE"]
    balance: AccountBalance
    positions: list[PositionDTO]
    openOrders: list[OrderDTO]
    strategies: list[StrategyStatusDTO]
    killSwitchState: KillSwitchStateDTO
    watchlist: list[WatchlistItemDTO] = Field(default_factory=list)
    watchlistTags: list[WatchlistTagDTO] = Field(default_factory=list)
    watchlistGroups: list[WatchlistGroupDTO] = Field(default_factory=list)
    activeSymbol: str = "BTC/USDT"
    activeMarket: str = "spot"
    serverTs: int = 0


class PlaceOrderRequest(CamelModel):
    clientOrderId: str = Field(..., min_length=4, max_length=36)
    symbol: str
    market: Literal["spot", "futures"] = "futures"
    side: Literal["BUY", "SELL", "LONG", "SHORT"]
    type: Literal["MARKET", "LIMIT"] = "MARKET"
    quantity: float = Field(..., gt=0)
    price: float | None = Field(default=None, gt=0)
    tpPrice: float | None = Field(default=None, gt=0)
    slPrice: float | None = Field(default=None, gt=0)
    reduceOnly: bool = False

    @field_validator("clientOrderId")
    @classmethod
    def _validate_client_order_id(cls, val: str) -> str:
        text = str(val or "").strip()
        if not CLIENT_ORDER_ID_RE.match(text):
            raise ValueError("clientOrderId 仅支持字母、数字及 .:/_- 且长度须为 4–36")
        return text

    @model_validator(mode="after")
    def _validate_limit_price(self) -> PlaceOrderRequest:
        if self.type == "LIMIT" and (self.price is None or self.price <= 0):
            raise ValueError("限价单必须填写大于 0 的委托价格 price")
        return self


class PlaceOrderResponseDTO(CamelModel):
    orderId: str
    status: str
    price: float


class CancelOrderResponseDTO(CamelModel):
    ok: bool
    orderId: str


class CancelAllOrdersResponseDTO(CamelModel):
    canceled: int


class ClosePositionResponseDTO(CamelModel):
    closed: int | None = None
    orderId: str | None = None
    price: float | None = None


class UpdateProtectionRequest(CamelModel):
    symbol: str
    side: Literal["LONG", "SHORT"]
    stopLoss: float | None = Field(default=None, ge=0)
    takeProfit: float | None = Field(default=None, ge=0)


class ClosePositionRequest(CamelModel):
    symbol: str | None = None
    side: Literal["LONG", "SHORT"] | None = None
    closeAll: bool = False


class StrategyControlRequest(CamelModel):
    action: Literal["START", "PAUSE", "KILL_ALL", "RESUME_HALT", "SCAN_ONCE"]
    strategyId: str | None = None


class BacktestStrategyMeta(CamelModel):
    id: str
    name: str
    timeframe: str
    markets: list[str]
    summary: str
    paramsSchema: list[dict[str, Any]]
    terms: list[dict[str, str]]


class BacktestRunRequest(CamelModel):
    strategy: str = "s1_donchian"
    symbol: str = "ETHUSDT"
    market: Literal["spot", "futures"] = "futures"
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    limit: int = Field(default=720, ge=220, le=5000)
    days: int = Field(default=7, ge=2, le=28)
    startTs: int | None = None
    endTs: int | None = None
    initialUsdt: float = Field(default=500.0, ge=10.0)
    feeRate: float | None = Field(default=None, ge=0.0, le=0.02)
    slippageRate: float | None = Field(default=None, ge=0.0, le=0.02)
    enableShort: bool = True
    enable2a: bool = True
    enable2b: bool = True
    asyncMode: bool = False


class BacktestMetricsDTO(CamelModel):
    initialUsdt: float
    finalEquity: float
    totalReturnPct: float
    annualizedReturnPct: float
    buyAndHoldPct: float
    maxDrawdownPct: float
    sharpeRatio: float
    sortinoRatio: float
    winRatePct: float
    profitFactor: float
    maxConsecutiveLosses: int
    tradeCount: int
    closedTrades: int
    winTrades: int
    lossTrades: int
    totalFees: float
    slippageLoss: float
    fundingPnl: float
    barCount: int
    startTime: str
    endTime: str
    oiPoints: int | None = None
    ratioPoints: int | None = None


class BacktestMarkerDTO(CamelModel):
    ts: int
    side: str
    price: float
    quantity: float
    pnl: float | None = None
    reason: str = ""


class EquityPointDTO(CamelModel):
    ts: int
    time: str
    equity: float
    benchmark: float | None = None


class DrawdownPointDTO(CamelModel):
    ts: int
    time: str
    drawdownPct: float


class BacktestTradeDTO(CamelModel):
    ts: int
    time: str
    side: str
    price: float
    amount: float
    cost: float
    fee: float
    pnl: float | None = None
    reason: str = ""


class BacktestResultDTO(CamelModel):
    runId: str
    jobId: str = ""
    status: Literal["RUNNING", "DONE", "CANCELED", "FAILED"] = "DONE"
    config: dict[str, Any]
    metrics: BacktestMetricsDTO
    klines: list[KLineBar] = Field(default_factory=list)
    markers: list[BacktestMarkerDTO] = Field(default_factory=list)
    equityCurve: list[EquityPointDTO] = Field(default_factory=list)
    drawdownCurve: list[DrawdownPointDTO] = Field(default_factory=list)
    monthlyReturns: list[dict[str, Any]] = Field(default_factory=list)
    pnlDistribution: list[dict[str, Any]] = Field(default_factory=list)
    holdingScatter: list[dict[str, Any]] = Field(default_factory=list)
    trades: list[BacktestTradeDTO] = Field(default_factory=list)
    note: str = ""
    createdAtTs: int = 0


class RecordsSummaryDTO(CamelModel):
    totalEquity: float
    availableBalance: float
    todayPnl: float
    pnl7d: float
    pnl30d: float
    totalFees: float
    totalFundingFees: float


class RecordsListResponse(CamelModel):
    tab: Literal["fills", "closed_pnl", "funding", "transfers"]
    total: int
    page: int
    pageSize: int
    items: list[dict[str, Any]]


class SettingsResponse(CamelModel):
    mode: Literal["PAPER", "TESTNET", "LIVE"]
    config: dict[str, Any]
    apiKeyMasked: str = ""
    apiSecretMasked: str = ""
    testnetApiKeyMasked: str = ""
    testnetApiSecretMasked: str = ""
    proxy: str = ""
    notifyWebhookUrlMasked: str = ""
    redisUrl: str = ""
    gatewayHost: str = "127.0.0.1"
    gatewayPort: int = 8000
    engineSynced: bool = True
    syncWarning: str = ""


class SettingsUpdateRequest(CamelModel):
    config: dict[str, Any] | None = None
    mode: Literal["PAPER", "TESTNET", "LIVE"] | None = None
    confirmLiveText: str | None = None
    apiKey: str | None = None
    apiSecret: str | None = None
    testnetApiKey: str | None = None
    testnetApiSecret: str | None = None
    proxy: str | None = None
    notifyWebhookUrl: str | None = None


class TestConnectionResponse(CamelModel):
    ok: bool
    proxy: str = ""
    binanceRttMs: float | None = None
    clockDriftMs: float | None = None
    apiAuthOk: bool | None = None
    webhookOk: bool | None = None
    messages: list[str] = Field(default_factory=list)
