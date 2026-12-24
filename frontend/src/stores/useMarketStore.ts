import { create } from "zustand";
import type {
  HealthResponse,
  KLineInterval,
  MarketType,
  TickerData,
  WatchlistItem,
  WsConnectionStatus,
} from "@/types/market";

interface MarketState {
  activeSymbol: string;
  activeMarket: MarketType;
  interval: KLineInterval;
  watchlist: WatchlistItem[];
  tickers: Record<string, TickerData>;
  wsStatus: WsConnectionStatus;
  latencyMs: number | null;
  lastMessageTs: number;
  health: HealthResponse | null;
  setActiveInstrument: (symbol: string, market?: MarketType) => void;
  setInterval: (interval: KLineInterval) => void;
  setWatchlist: (items: WatchlistItem[]) => void;
  upsertTickers: (batch: Record<string, TickerData>) => void;
  clearTickers: () => void;
  setWsStatus: (status: WsConnectionStatus, latencyMs?: number | null) => void;
  markMessageReceived: (ts?: number) => void;
  setHealth: (health: HealthResponse | null) => void;
}

export const DEFAULT_WATCHLIST: WatchlistItem[] = [
  { symbol: "BTCUSDT", market: "futures", label: "BTC 永续" },
  { symbol: "ETHUSDT", market: "futures", label: "ETH 永续" },
  { symbol: "SOLUSDT", market: "futures", label: "SOL 永续" },
  { symbol: "ANTUSDT", market: "futures", label: "Anthropic" },
];

export const useMarketStore = create<MarketState>()((set) => ({
  activeSymbol: "ETHUSDT",
  activeMarket: "futures",
  interval: "1h",
  watchlist: DEFAULT_WATCHLIST,
  tickers: {},
  wsStatus: "CONNECTING",
  latencyMs: null,
  lastMessageTs: 0,
  health: null,
  setActiveInstrument: (symbol, market) =>
    set((state) => ({
      activeSymbol: symbol.replace("/", "").toUpperCase(),
      activeMarket: market ?? state.activeMarket,
    })),
  setInterval: (interval) => set({ interval }),
  setWatchlist: (watchlist) => set({ watchlist }),
  upsertTickers: (batch) =>
    set((state) => ({
      tickers: { ...state.tickers, ...batch },
    })),
  clearTickers: () => set({ tickers: {} }),
  setWsStatus: (wsStatus, latencyMs) =>
    set((state) => ({
      wsStatus,
      latencyMs: latencyMs !== undefined ? latencyMs : state.latencyMs,
    })),
  markMessageReceived: (ts) => set({ lastMessageTs: ts ?? Date.now() }),
  setHealth: (health) => set({ health }),
}));
