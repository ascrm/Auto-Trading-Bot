export type BacktestStrategyId = "s1_donchian" | "s2_oi_funding";

export type S1RangeMode = "7d" | "30d" | "90d" | "custom" | "limit";

export interface BacktestStrategyDisplayMeta {
  name: string;
  shortName: string;
  subtitle: string;
}

export const BACKTEST_STRATEGY_META: Record<BacktestStrategyId, BacktestStrategyDisplayMeta> = {
  s1_donchian: {
    name: "顺势突破追踪",
    shortName: "顺势突破",
    subtitle: "放量突破前高/低，移动止盈吃单边趋势",
  },
  s2_oi_funding: {
    name: "主力资金异动",
    shortName: "资金异动",
    subtitle: "15m 持仓量与资金费率共振，抓轧空与撤退",
  },
};

export function normalizeBacktestStrategyId(
  raw: string | null | undefined
): BacktestStrategyId {
  switch (raw) {
    case "s2_oi_funding":
    case "s2_both":
    case "s2a_squeeze_long":
    case "s2b_exhaustion_short":
      return "s2_oi_funding";
    default:
      return "s1_donchian";
  }
}

export function resolveS2SubFlags(
  raw: string | null | undefined,
  cfg?: { enable2a?: boolean; enable2b?: boolean }
): { enable2a: boolean; enable2b: boolean } {
  switch (raw) {
    case "s2a_squeeze_long":
      return { enable2a: true, enable2b: false };
    case "s2b_exhaustion_short":
      return { enable2a: false, enable2b: true };
    case "s2_both":
      return { enable2a: true, enable2b: true };
    default:
      return {
        enable2a: cfg?.enable2a ?? true,
        enable2b: cfg?.enable2b ?? true,
      };
  }
}

export function getBacktestStrategyName(id: string, fallback?: string): string {
  switch (id) {
    case "s1_donchian":
      return BACKTEST_STRATEGY_META.s1_donchian.name;
    case "s2_oi_funding":
    case "s2_both":
      return BACKTEST_STRATEGY_META.s2_oi_funding.name;
    case "s2a_squeeze_long":
      return "主力资金异动 · 轧空做多";
    case "s2b_exhaustion_short":
      return "主力资金异动 · 撤退做空";
    default:
      return fallback || id || "未知策略";
  }
}
