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

export function getBacktestStrategyName(id: string): string {
  if (id === "s1_donchian") return BACKTEST_STRATEGY_META.s1_donchian.name;
  if (id === "s2_oi_funding") return BACKTEST_STRATEGY_META.s2_oi_funding.name;
  return id || "未知策略";
}
