import type { KLineBar, KLineInterval, MarketType, SignalMarker } from "./market";

export interface BacktestStrategyParam {
  key: string;
  label: string;
  type: "select" | "number" | "boolean";
  options?: Array<string | number>;
  min?: number;
  max?: number;
  default: string | number | boolean;
}

export interface BacktestStrategyTerm {
  term: string;
  desc: string;
}

export interface BacktestStrategyMeta {
  id: string;
  name: string;
  timeframe: string;
  markets: string[];
  summary: string;
  paramsSchema: BacktestStrategyParam[];
  terms: BacktestStrategyTerm[];
}

export interface BacktestConfig {
  strategy: string;
  symbol: string;
  market: MarketType;
  timeframe: KLineInterval;
  limit: number;
  days: number;
  initialUsdt: number;
  feeRate?: number;
  slippageRate?: number;
  enableShort: boolean;
  enable2a: boolean;
  enable2b: boolean;
  startTs?: number;
  endTs?: number;
}

export interface BacktestMetrics {
  initialUsdt: number;
  finalEquity: number;
  totalReturnPct: number;
  annualizedReturnPct: number;
  buyAndHoldPct: number;
  maxDrawdownPct: number;
  sharpeRatio: number;
  sortinoRatio: number;
  winRatePct: number;
  profitFactor: number;
  maxConsecutiveLosses: number;
  tradeCount: number;
  closedTrades: number;
  winTrades: number;
  lossTrades: number;
  totalFees: number;
  slippageLoss: number;
  fundingPnl: number;
  barCount: number;
  startTime: string;
  endTime: string;
  oiPoints?: number | null;
  ratioPoints?: number | null;
}

export interface EquityPoint {
  ts: number;
  time: string;
  equity: number;
  benchmark?: number | null;
}

export interface DrawdownPoint {
  ts: number;
  time: string;
  drawdownPct: number;
}

export interface MonthlyReturn {
  month: string;
  returnPct: number;
}

export interface PnlBucket {
  range: string;
  count: number;
}

export interface HoldingPoint {
  hours: number;
  pnl: number;
  side: string;
}

export interface BacktestTradeRecord {
  ts: number;
  time: string;
  side: string;
  price: number;
  amount: number;
  cost: number;
  fee: number;
  pnl: number | null;
  reason: string;
}

export interface BacktestResult {
  runId: string;
  jobId: string;
  status: "RUNNING" | "DONE" | "CANCELED" | "FAILED";
  config: Partial<BacktestConfig>;
  metrics: BacktestMetrics;
  klines: KLineBar[];
  markers: SignalMarker[];
  equityCurve: EquityPoint[];
  drawdownCurve: DrawdownPoint[];
  monthlyReturns: MonthlyReturn[];
  pnlDistribution: PnlBucket[];
  holdingScatter: HoldingPoint[];
  trades: BacktestTradeRecord[];
  note: string;
  createdAtTs: number;
}

export interface BacktestHistoryItem {
  runId: string;
  strategy: string;
  symbol: string;
  market: MarketType;
  timeframe: KLineInterval;
  config: Partial<BacktestConfig>;
  metrics: BacktestMetrics;
  createdAtTs: number;
}

export interface BacktestProgress {
  jobId: string;
  progress: number;
  stage: string;
  status: "RUNNING" | "DONE" | "CANCELED" | "FAILED";
}
