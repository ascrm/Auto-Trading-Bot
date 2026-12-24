export type MarketType = "spot" | "futures";

export type KLineInterval = "1m" | "5m" | "15m" | "1h" | "4h" | "1d";

export interface KLineBar {
  ts: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface TickerData {
  symbol: string;
  market: string;
  last: number;
  bid: number;
  ask: number;
  changePct: number;
  high: number;
  low: number;
  volume: number;
  markPrice?: number | null;
  fundingRate?: number | null;
  nextFundingTs?: number | null;
  ts: number;
}

export interface SignalMarker {
  ts: number;
  side: string;
  price: number;
  quantity: number;
  pnl?: number | null;
  reason: string;
}

export interface WatchlistItem {
  symbol: string;
  market: MarketType;
  label: string;
}

export type WsConnectionStatus = "CONNECTED" | "CONNECTING" | "STALE" | "DISCONNECTED";

export interface HealthResponse {
  status: "OK" | "STALE" | "DISCONNECTED";
  mode: "PAPER" | "TESTNET" | "LIVE";
  serverTs: number;
  binanceRttMs: number | null;
  clockDriftMs: number | null;
  wsSpot: string;
  wsFutures: string;
  wsPrivate: string;
  engineAlive: boolean;
  lastEngineHeartbeatTs: number;
}
