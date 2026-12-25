import { apiFetch } from "./http";
import {
  createMockBacktestHistory,
  createMockSettings,
  createMockSnapshot,
  generateMockBacktestResult,
  generateMockKLines,
  getMockRecordsList,
  getMockRecordsSummary,
  MOCK_MARKET_SYMBOLS,
  MOCK_STRATEGIES,
} from "./mock/mockData";
import { useSystemStore } from "@/stores/useSystemStore";
import { useTradingStore } from "@/stores/useTradingStore";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type {
  BacktestConfig,
  BacktestHistoryItem,
  BacktestResult,
  BacktestStrategyMeta,
} from "@/types/backtest";
import type {
  RecordTab,
  RecordsListResponse,
  RecordsSummary,
  SettingsResponse,
  SettingsUpdateRequest,
  TestConnectionResponse,
} from "@/types/ledger";
import type {
  HealthResponse,
  KLineBar,
  KLineInterval,
  MarketSymbolItem,
  MarketType,
  WatchlistGroup,
  WatchlistStateResponse,
} from "@/types/market";
import type {
  ClosePositionRequest,
  OrderRequest,
  StrategyControlRequest,
  TradingSnapshot,
  UpdateProtectionRequest,
} from "@/types/trading";

function isMock(): boolean {
  return useSystemStore.getState().mockMode;
}

export async function fetchHealth(): Promise<HealthResponse> {
  if (isMock()) {
    return {
      status: "OK",
      mode: "PAPER",
      serverTs: Date.now(),
      binanceRttMs: 21,
      clockDriftMs: 8,
      wsSpot: "connected",
      wsFutures: "connected",
      wsPrivate: "idle",
      engineAlive: true,
      lastEngineHeartbeatTs: Date.now(),
    };
  }
  return apiFetch<HealthResponse>("/api/v1/system/health");
}

export async function fetchKlines(
  symbol: string,
  interval: KLineInterval,
  limit: number = 300,
  market: MarketType = "futures"
): Promise<KLineBar[]> {
  if (isMock()) {
    return generateMockKLines(symbol, interval, limit);
  }
  const qs = new URLSearchParams({
    symbol: symbol.replace("/", "").toUpperCase(),
    interval,
    limit: String(limit),
    market,
  });
  return apiFetch<KLineBar[]>(`/api/v1/market/klines?${qs.toString()}`);
}

export async function fetchMarketSymbols(
  market: "all" | MarketType = "all"
): Promise<MarketSymbolItem[]> {
  if (isMock()) {
    return market === "all"
      ? MOCK_MARKET_SYMBOLS
      : MOCK_MARKET_SYMBOLS.filter((item) => item.market === market);
  }
  const qs = new URLSearchParams({ market });
  return apiFetch<MarketSymbolItem[]>(`/api/v1/market/symbols?${qs.toString()}`);
}

export async function fetchWatchlist(): Promise<WatchlistStateResponse> {
  if (isMock()) {
    const wl = useWatchlistStore.getState();
    return {
      items: wl.items,
      tags: [],
      groups: wl.groups,
      engineSynced: true,
      syncWarning: "",
    };
  }
  return apiFetch<WatchlistStateResponse>("/api/v1/watchlist");
}

export async function saveWatchlistGroups(
  groups: WatchlistGroup[]
): Promise<WatchlistStateResponse> {
  if (isMock()) {
    const wl = useWatchlistStore.getState();
    return {
      items: wl.items,
      tags: [],
      groups,
      engineSynced: true,
      syncWarning: "",
    };
  }
  return apiFetch<WatchlistStateResponse>("/api/v1/watchlist", {
    method: "PUT",
    body: JSON.stringify({ groups }),
  });
}

export async function fetchTradingSnapshot(): Promise<TradingSnapshot> {
  if (isMock()) {
    return createMockSnapshot();
  }
  return apiFetch<TradingSnapshot>("/api/v1/trading/snapshot");
}

export async function placeOrder(req: OrderRequest): Promise<Record<string, unknown>> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    tr.appendLog({
      id: `mock-ord-${Date.now()}`,
      ts: Date.now(),
      level: "ORDER",
      symbol: req.symbol,
      message: `[Mock] 下单已提交: ${req.symbol} ${req.side} ${req.type} 数量 ${req.quantity}`,
    });
    return { orderId: `MOCK-${Date.now()}`, status: "FILLED" };
  }
  return apiFetch<Record<string, unknown>>("/api/v1/trading/orders", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export async function cancelOrder(orderId: string, symbol: string): Promise<Record<string, unknown>> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    tr.applySnapshot({
      ...tr,
      watchlist: [],
      activeSymbol: symbol,
      activeMarket: "futures",
      serverTs: Date.now(),
      openOrders: tr.openOrders.filter((o) => o.orderId !== orderId),
    });
    return { ok: true };
  }
  const qs = new URLSearchParams({ symbol });
  return apiFetch<Record<string, unknown>>(
    `/api/v1/trading/orders/${encodeURIComponent(orderId)}?${qs.toString()}`,
    { method: "DELETE" }
  );
}

export async function cancelAllOrders(symbol?: string): Promise<Record<string, unknown>> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    tr.applySnapshot({
      ...tr,
      watchlist: [],
      activeSymbol: symbol ?? "ETHUSDT",
      activeMarket: "futures",
      serverTs: Date.now(),
      openOrders: symbol ? tr.openOrders.filter((o) => o.symbol !== symbol) : [],
    });
    return { canceled: 1 };
  }
  const qs = symbol ? `?symbol=${encodeURIComponent(symbol)}` : "";
  return apiFetch<Record<string, unknown>>(`/api/v1/trading/orders${qs}`, { method: "DELETE" });
}

export async function closePosition(req: ClosePositionRequest): Promise<Record<string, unknown>> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    const nextPositions = req.closeAll
      ? []
      : tr.positions.filter((p) => p.symbol !== req.symbol);
    tr.applySnapshot({
      ...tr,
      watchlist: [],
      activeSymbol: req.symbol ?? "ETHUSDT",
      activeMarket: "futures",
      serverTs: Date.now(),
      positions: nextPositions,
    });
    return { ok: true };
  }
  return apiFetch<Record<string, unknown>>("/api/v1/trading/positions/close", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export async function updatePositionProtection(
  req: UpdateProtectionRequest
): Promise<Record<string, unknown>> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    const normSym = req.symbol.replace("/", "").toUpperCase();
    const nextPositions = tr.positions.map((p) => {
      if (p.symbol !== normSym || p.side !== req.side) return p;
      return {
        ...p,
        stopLoss: req.stopLoss !== undefined ? (req.stopLoss && req.stopLoss > 0 ? req.stopLoss : null) : p.stopLoss,
        takeProfit:
          req.takeProfit !== undefined ? (req.takeProfit && req.takeProfit > 0 ? req.takeProfit : null) : p.takeProfit,
      };
    });
    tr.applySnapshot({
      ...tr,
      watchlist: [],
      activeSymbol: normSym,
      activeMarket: "futures",
      serverTs: Date.now(),
      positions: nextPositions,
    });
    tr.appendLog({
      id: `mock-tpsl-${Date.now()}`,
      ts: Date.now(),
      level: "ORDER",
      symbol: normSym,
      message: `[Mock] 已更新 ${normSym} ${req.side} 止损/止盈: SL=${req.stopLoss ?? "--"} TP=${req.takeProfit ?? "--"}`,
    });
    return { ok: true };
  }
  return apiFetch<Record<string, unknown>>("/api/v1/trading/positions/protection", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export async function controlStrategy(req: StrategyControlRequest): Promise<TradingSnapshot> {
  if (isMock()) {
    const tr = useTradingStore.getState();
    const nextStrats = tr.strategies.map((s) => {
      if (req.strategyId && s.id !== req.strategyId) return s;
      if (req.action === "START") return { ...s, enabled: true, running: true };
      if (req.action === "PAUSE" || req.action === "KILL_ALL") return { ...s, enabled: false, running: false };
      return s;
    });
    const nextSnap: TradingSnapshot = {
      mode: tr.mode,
      balance: tr.balance,
      positions: req.action === "KILL_ALL" ? [] : tr.positions,
      openOrders: req.action === "KILL_ALL" ? [] : tr.openOrders,
      strategies: nextStrats,
      killSwitchState:
        req.action === "KILL_ALL"
          ? { ...tr.killSwitchState, systemHalted: true, haltReason: "人工触发 Mock Kill Switch" }
          : req.action === "RESUME_HALT"
            ? { ...tr.killSwitchState, systemHalted: false, haltReason: "" }
            : tr.killSwitchState,
      watchlist: [],
      activeSymbol: "ETHUSDT",
      activeMarket: "futures",
      serverTs: Date.now(),
    };
    tr.applySnapshot(nextSnap);
    return nextSnap;
  }
  return apiFetch<TradingSnapshot>("/api/v1/strategy/control", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export async function fetchBacktestStrategies(): Promise<BacktestStrategyMeta[]> {
  if (isMock()) return MOCK_STRATEGIES;
  return apiFetch<BacktestStrategyMeta[]>("/api/v1/backtest/strategies");
}

export async function runBacktest(req: Partial<BacktestConfig>): Promise<BacktestResult> {
  if (isMock()) {
    const effectiveMarket: MarketType =
      req.strategy === "s2_oi_funding" ? "futures" : (req.market ?? "futures");
    const normSym = String(req.symbol ?? "").replace("/", "").toUpperCase();
    const wlItems = useWatchlistStore.getState().items;
    const allowed = wlItems.some(
      (item) =>
        item.symbol.replace("/", "").toUpperCase() === normSym &&
        item.market === effectiveMarket
    );
    if (!allowed) {
      const mktLabel = effectiveMarket === "futures" ? "永续" : "现货";
      throw new Error(`${normSym} (${mktLabel}) 不在自选列表中，请先将其加入自选`);
    }
    await new Promise((r) => window.setTimeout(r, 350));
    return generateMockBacktestResult(req);
  }
  return apiFetch<BacktestResult>(
    "/api/v1/backtest/run",
    { method: "POST", body: JSON.stringify(req) },
    120_000
  );
}

export async function cancelBacktest(jobId: string): Promise<{ canceled: boolean }> {
  if (isMock()) return { canceled: true };
  return apiFetch<{ canceled: boolean }>(`/api/v1/backtest/cancel/${encodeURIComponent(jobId)}`, {
    method: "POST",
  });
}

export async function fetchBacktestHistory(): Promise<BacktestHistoryItem[]> {
  if (isMock()) return createMockBacktestHistory();
  return apiFetch<BacktestHistoryItem[]>("/api/v1/backtest/history");
}

export async function fetchBacktestDetail(runId: string): Promise<BacktestResult> {
  if (isMock()) return generateMockBacktestResult({ symbol: runId.includes("2") ? "ANTUSDT" : "ETHUSDT" });
  return apiFetch<BacktestResult>(`/api/v1/backtest/history/${encodeURIComponent(runId)}`);
}

export async function fetchRecordsSummary(): Promise<RecordsSummary> {
  if (isMock()) return getMockRecordsSummary();
  return apiFetch<RecordsSummary>("/api/v1/records/summary");
}

export async function fetchRecordsList(params: {
  tab: RecordTab;
  symbol?: string;
  side?: string;
  strategy?: string;
  startTs?: number;
  endTs?: number;
  q?: string;
  page?: number;
  pageSize?: number;
}): Promise<RecordsListResponse> {
  if (isMock()) return getMockRecordsList(params);
  const qs = new URLSearchParams({ tab: params.tab });
  if (params.symbol) qs.set("symbol", params.symbol);
  if (params.side) qs.set("side", params.side);
  if (params.strategy) qs.set("strategy", params.strategy);
  if (params.startTs) qs.set("startTs", String(params.startTs));
  if (params.endTs) qs.set("endTs", String(params.endTs));
  if (params.q) qs.set("q", params.q);
  qs.set("page", String(params.page ?? 1));
  qs.set("pageSize", String(params.pageSize ?? 200));
  return apiFetch<RecordsListResponse>(`/api/v1/records/list?${qs.toString()}`);
}

export async function fetchSettings(): Promise<SettingsResponse> {
  if (isMock()) return createMockSettings();
  return apiFetch<SettingsResponse>("/api/v1/settings");
}

export async function updateSettings(req: SettingsUpdateRequest): Promise<SettingsResponse> {
  if (isMock()) {
    const base = createMockSettings();
    return {
      ...base,
      mode: req.mode ?? base.mode,
      proxy: req.proxy ?? base.proxy,
      config: { ...base.config, ...(req.config ?? {}) },
    };
  }
  return apiFetch<SettingsResponse>("/api/v1/settings", {
    method: "PUT",
    body: JSON.stringify(req),
  });
}

export async function testConnection(): Promise<TestConnectionResponse> {
  if (isMock()) {
    return {
      ok: true,
      proxy: "http://127.0.0.1:7890",
      binanceRttMs: 24,
      clockDriftMs: 6,
      apiAuthOk: true,
      webhookOk: true,
      messages: ["Mock 模式：所有连通性检查模拟通过"],
    };
  }
  return apiFetch<TestConnectionResponse>("/api/v1/settings/test-connection", { method: "POST" });
}
