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


class S1BacktestParams(CamelModel):
    emaPeriod: int = Field(default=200, ge=20, le=500)
    dcEntryPeriod: int = Field(default=20, ge=5, le=200)
    dcExitPeriod: int = Field(default=10, ge=2, le=100)
    atrPeriod: int = Field(default=14, ge=5, le=100)
    adxPeriod: int = Field(default=14, ge=5, le=100)
    adxThreshold: float = Field(default=20.0, ge=0.0, le=60.0)
    volMaPeriod: int = Field(default=20, ge=5, le=200)
    volMultiplier: float = Field(default=1.2, ge=0.0, le=10.0)
    maxStretchAtr: float = Field(default=8.0, ge=0.0, le=30.0)
    initSlAtrMult: float = Field(default=2.0, ge=0.5, le=10.0)
    minSlPct: float = Field(default=1.5, ge=0.1, le=10.0)
    maxSlPct: float = Field(default=5.0, ge=0.5, le=20.0)
    breakevenR: float = Field(default=1.5, ge=0.0, le=10.0)
    trailingAtrMult: float = Field(default=2.5, ge=0.5, le=10.0)
    cooldownHours: float = Field(default=4.0, ge=0.0, le=72.0)

    @model_validator(mode="after")
    def _validate_sl_bounds(self) -> S1BacktestParams:
        if self.minSlPct >= self.maxSlPct:
            raise ValueError("最小止损(%) 必须小于 最大止损(%)")
        return self


class S2BacktestParams(CamelModel):
    atrPeriod: int = Field(default=14, ge=5, le=100)
    minQuoteVolume24h: float = Field(default=30_000_000.0, ge=0.0, le=10_000_000_000.0)
    s2aOi15mMinPct: float = Field(default=5.0, ge=0.0, le=100.0)
    s2aOi1hMinPct: float = Field(default=10.0, ge=0.0, le=200.0)
    s2aGainMinPct: float = Field(default=1.5, ge=0.0, le=50.0)
    s2aGainMaxPct: float = Field(default=5.0, ge=0.5, le=100.0)
    s2aBreakoutLookback: int = Field(default=12, ge=2, le=96)
    s2aTakerRatioMin: float = Field(default=1.30, ge=0.1, le=10.0)
    s2aFundingMaxPct: float = Field(default=0.01, ge=-1.0, le=2.0)
    s2aSlAtrMult: float = Field(default=1.5, ge=0.5, le=10.0)
    s2aMinSlPct: float = Field(default=1.2, ge=0.1, le=10.0)
    s2aMaxSlPct: float = Field(default=3.5, ge=0.5, le=20.0)
    s2aTrailingActPct: float = Field(default=3.0, ge=0.0, le=50.0)
    s2aTrailingCallbackPct: float = Field(default=1.8, ge=0.1, le=20.0)
    s2aOiExitDropPct: float = Field(default=4.0, ge=0.0, le=50.0)
    s2aOiExitMinProfitPct: float = Field(default=1.0, ge=0.0, le=50.0)
    s2aMaxHoldHours: float = Field(default=4.0, ge=0.0, le=168.0)
    s2aTimeStopMinProfitPct: float = Field(default=0.5, ge=-10.0, le=20.0)
    s2bChange24hMinPct: float = Field(default=25.0, ge=0.0, le=300.0)
    s2bStallBars: int = Field(default=2, ge=1, le=24)
    s2bBreakLowLookback: int = Field(default=4, ge=1, le=48)
    s2bDropMinPct: float = Field(default=3.0, ge=0.0, le=50.0)
    s2bDropMaxPct: float = Field(default=8.0, ge=0.5, le=80.0)
    s2bOiDropMinPct: float = Field(default=3.0, ge=0.0, le=50.0)
    s2bTakerRatioMax: float = Field(default=0.80, ge=0.05, le=5.0)
    s2bFundingMinPct: float = Field(default=-0.10, ge=-5.0, le=1.0)
    s2bSlAtrMult: float = Field(default=2.0, ge=0.5, le=10.0)
    s2bMaxSlPct: float = Field(default=4.0, ge=0.5, le=20.0)
    s2bPartialR: float = Field(default=2.0, ge=0.5, le=10.0)
    s2bPartialRatioPct: float = Field(default=50.0, ge=10.0, le=90.0)
    s2bTrailingActPct: float = Field(default=6.0, ge=0.0, le=50.0)
    s2bTrailingCallbackPct: float = Field(default=2.5, ge=0.1, le=20.0)
    s2bMaxHoldHours: float = Field(default=12.0, ge=0.0, le=168.0)
    s2bTimeStopMinProfitPct: float = Field(default=1.0, ge=-10.0, le=20.0)
    s2bCooldownHours: float = Field(default=12.0, ge=0.0, le=168.0)

    @model_validator(mode="after")
    def _validate_ranges(self) -> S2BacktestParams:
        if self.s2aGainMinPct >= self.s2aGainMaxPct:
            raise ValueError("2A 15m 最小涨幅(%) 必须小于 最大涨幅(%)")
        if self.s2aMinSlPct >= self.s2aMaxSlPct:
            raise ValueError("2A 最小止损(%) 必须小于 最大止损(%)")
        if self.s2bDropMinPct >= self.s2bDropMaxPct:
            raise ValueError("2B 最小回落(%) 必须小于 最大回落(%)")
        return self


class BacktestRunRequest(CamelModel):
    strategy: str = "s1_donchian"
    symbol: str = "ETHUSDT"
    market: Literal["spot", "futures"] = "futures"
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    limit: int = Field(default=720, ge=220, le=5000)
    days: int = Field(default=7, ge=2, le=180)
    startTs: int | None = None
    endTs: int | None = None
    initialUsdt: float = Field(default=500.0, ge=10.0)
    feeRate: float | None = Field(default=None, ge=0.0, le=0.02)
    slippageRate: float | None = Field(default=None, ge=0.0, le=0.02)
    leverage: int | None = Field(default=None, ge=1, le=10)
    riskPerTradePct: float | None = Field(default=None, ge=0.2, le=10.0)
    maxNotionalEquityRatio: float | None = Field(default=None, ge=0.1, le=3.0)
    enableDrawdownGuard: bool = True
    dailyMaxLossPct: float | None = Field(default=None, ge=1.0, le=30.0)
    maxDrawdownPct: float | None = Field(default=None, ge=5.0, le=60.0)
    shortFundingBlockPct: float = Field(default=-0.20, ge=-5.0, le=0.0)
    enableShort: bool = True
    enable2a: bool = True
    enable2b: bool = True
    s1Params: S1BacktestParams | None = None
    s2Params: S2BacktestParams | None = None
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
    calmarRatio: float | None = None
    payoffRatio: float | None = None
    expectancyR: float | None = None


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
    optLlmBaseUrl: str = ""
    optLlmApiKeyMasked: str = ""
    optLlmModel: str = "deepseek-chat"
    optLlmTimeoutSec: int = 90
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
    optLlmBaseUrl: str | None = None
    optLlmApiKey: str | None = None
    optLlmModel: str | None = None
    optLlmTimeoutSec: int | None = Field(default=None, ge=10, le=300)


class TestConnectionResponse(CamelModel):
    ok: bool
    proxy: str = ""
    binanceRttMs: float | None = None
    clockDriftMs: float | None = None
    apiAuthOk: bool | None = None
    webhookOk: bool | None = None
    messages: list[str] = Field(default_factory=list)


class SyncS2ArchiveRequest(CamelModel):
    symbol: str = Field(..., min_length=2, max_length=24)
    days: int = Field(default=90, ge=7, le=180)


class SyncS2ArchiveResponse(CamelModel):
    symbol: str
    days: int
    oiRowsAdded: int
    ratioRowsAdded: int


class TestLlmResponse(CamelModel):
    ok: bool
    baseUrl: str = ""
    model: str = ""
    rttMs: float | None = None
    message: str = ""


class SearchSpaceRangeDTO(CamelModel):
    min: float
    max: float


class CreateOptimizerSessionRequest(CamelModel):
    strategy: str = "s1_donchian"
    symbols: list[str] | None = None
    timeframe: str = "1h"
    lookbackMonths: int = Field(default=12, ge=6, le=24)
    maxRounds: int = Field(default=4, ge=1, le=5)
    trialsPerRound: int = Field(default=24, ge=8, le=60)
    isDays: int = Field(default=90, ge=30, le=180)
    oosDays: int = Field(default=30, ge=14, le=60)
    embargoDays: int = Field(default=0, ge=0, le=14)
    minOosTrades: int = Field(default=80, ge=20, le=200)
    useAi: bool = True
    enableShort: bool = True
    initialUsdt: float = Field(default=500.0, ge=100.0, le=100_000.0)
    searchSpaceOverride: dict[str, SearchSpaceRangeDTO] | None = None
    threadId: str | None = None


class CreateOptimizerSessionResponse(CamelModel):
    sessionId: str
    status: str
    datasetFingerprint: str = ""
    symbols: list[str] = Field(default_factory=list)
    maxRounds: int = 0
    searchSpace: dict[str, Any] = Field(default_factory=dict)


class OptimizerMetaResponseDTO(CamelModel):
    mode: str = "PAPER"
    strategy: str
    supportedTimeframes: list[str] = Field(default_factory=lambda: ["1h", "4h"])
    tunableParamSpecs: dict[str, Any] = Field(default_factory=dict)
    lockedRiskInvariants: dict[str, Any] = Field(default_factory=dict)
    optimizerCapabilities: dict[str, Any] = Field(default_factory=dict)
    strategiesEnabled: dict[str, bool] = Field(default_factory=dict)
    runtimeRiskConfig: dict[str, Any] = Field(default_factory=dict)
    activeS1ProfileId: str = ""
    activeS1ProfileStatus: str = "DEFAULT"
    activeS1Params: dict[str, Any] = Field(default_factory=dict)
    defaultPool: list[str] = Field(default_factory=list)


class OptimizerSessionSummaryDTO(CamelModel):
    sessionId: str
    strategy: str
    timeframe: str
    symbols: list[str] = Field(default_factory=list)
    status: str
    datasetFingerprint: str = ""
    devStartMs: int = 0
    devEndMs: int = 0
    holdoutEndMs: int = 0
    currentRound: int = 0
    maxRounds: int = 0
    bestTrialId: str = ""
    bestScore: float | None = None
    gateResult: dict[str, Any] = Field(default_factory=dict)
    promotedProfileId: str = ""
    errorMessage: str = ""
    liveProgress: dict[str, Any] | None = None
    createdAtTs: int = 0
    updatedAtTs: int = 0


class OptimizerSessionDetailDTO(OptimizerSessionSummaryDTO):
    config: dict[str, Any] = Field(default_factory=dict)
    rounds: list[dict[str, Any]] = Field(default_factory=list)
    trials: list[dict[str, Any]] = Field(default_factory=list)
    bestTrial: dict[str, Any] | None = None
    wfaFolds: list[dict[str, Any]] = Field(default_factory=list)
    worstTrades: list[dict[str, Any]] = Field(default_factory=list)
    bestTrades: list[dict[str, Any]] = Field(default_factory=list)
    aiDecisions: list[dict[str, Any]] = Field(default_factory=list)
    holdoutAudit: dict[str, Any] | None = None
    activeS1Params: dict[str, Any] = Field(default_factory=dict)
    lockedRiskInvariants: dict[str, Any] = Field(default_factory=dict)


class CancelOptimizerSessionResponse(CamelModel):
    canceled: bool
    sessionId: str


class DeleteOptimizerSessionResponse(CamelModel):
    deleted: bool
    sessionId: str


class StrategyProfileDTO(CamelModel):
    profileId: str
    strategy: str
    version: int = 1
    status: str
    integrityOk: bool | None = None
    sessionId: str = ""
    trialId: str = ""
    datasetFingerprint: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    oosBaseline: dict[str, Any] = Field(default_factory=dict)
    holdoutSummary: dict[str, Any] = Field(default_factory=dict)
    sha256: str = ""
    createdAtTs: int = 0
    activatedAtTs: int | None = None


class UnsealHoldoutResponseDTO(CamelModel):
    sessionId: str
    passed: bool
    rejectReasons: list[str] = Field(default_factory=list)
    holdoutMetrics: dict[str, Any] = Field(default_factory=dict)
    holdoutStress: dict[str, Any] = Field(default_factory=dict)
    holdoutEquity: list[dict[str, Any]] = Field(default_factory=list)
    profile: StrategyProfileDTO | None = None


class ActivateProfileResponseDTO(CamelModel):
    profile: StrategyProfileDTO
    engineSynced: bool = True
    syncWarning: str = ""


class DriftStatusDTO(CamelModel):
    level: str = "NORMAL"
    riskScale: float = 1.0
    strategy: str = "s1_donchian"
    mode: str = "PAPER"
    triggers: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    baseline: dict[str, Any] = Field(default_factory=dict)
    updatedAtTs: int = 0
    l2StreakLosses: int | None = None
    resetAtTs: int | None = None


class AgentChatContextDTO(CamelModel):
    route: str | None = Field(default=None, max_length=120)
    sessionId: str | None = Field(default=None, max_length=80)
    activeSessionId: str | None = Field(default=None, max_length=80)
    symbol: str | None = Field(default=None, max_length=32)
    linkedSessionIds: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _validate_size(self) -> AgentChatContextDTO:
        import json as _json

        dumped = self.model_dump(exclude_none=True)
        if len(_json.dumps(dumped, ensure_ascii=False).encode("utf-8")) > 1024:
            raise ValueError("context 序列化体积不能超过 1024 字节")
        return self


class CreateAgentThreadRequest(CamelModel):
    title: str = Field(default="新量化对话", max_length=60)
    context: AgentChatContextDTO = Field(default_factory=AgentChatContextDTO)


class PatchAgentThreadRequest(CamelModel):
    title: str | None = Field(default=None, max_length=60)
    context: AgentChatContextDTO | None = None


class LinkSessionRequest(CamelModel):
    sessionId: str = Field(..., min_length=1, max_length=80)
    appendCard: bool = True
    cardType: str = Field(default="session_linked", max_length=40)
    summary: str = Field(default="", max_length=200)


class AgentChatRequest(CamelModel):
    threadId: str | None = Field(default=None, max_length=80)
    message: str = Field(..., min_length=1, max_length=4000)
    context: AgentChatContextDTO = Field(default_factory=AgentChatContextDTO)


class AgentChatThreadDTO(CamelModel):
    threadId: str
    title: str
    context: dict[str, Any] = Field(default_factory=dict)
    createdAtTs: int = 0
    updatedAtTs: int = 0


class AgentChatMessageDTO(CamelModel):
    id: int
    threadId: str
    role: str
    content: str
    toolCalls: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    model: str = ""
    createdAtTs: int = 0


class LinkSessionResponseDTO(CamelModel):
    thread: AgentChatThreadDTO | None = None
    cardMessage: AgentChatMessageDTO | None = None


class DeleteThreadResponseDTO(CamelModel):
    deleted: bool
    threadId: str


class AgentChatReplyDTO(CamelModel):
    threadId: str
    userMessage: AgentChatMessageDTO
    assistantMessage: AgentChatMessageDTO
