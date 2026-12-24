import { create } from "zustand";
import type { BacktestConfig, BacktestResult } from "@/types/backtest";

interface BacktestViewState {
  result: BacktestResult | null;
  selectedTradeKey: string | null;
  selectedTradeTs: number | null;
  lastConfig: Partial<BacktestConfig> | null;
  setResult: (result: BacktestResult | null) => void;
  setSelectedTrade: (key: string | null, ts: number | null) => void;
  setLastConfig: (config: Partial<BacktestConfig> | null) => void;
  clearResult: () => void;
}

export const useBacktestStore = create<BacktestViewState>()((set) => ({
  result: null,
  selectedTradeKey: null,
  selectedTradeTs: null,
  lastConfig: null,
  setResult: (result) => set({ result }),
  setSelectedTrade: (selectedTradeKey, selectedTradeTs) =>
    set({ selectedTradeKey, selectedTradeTs }),
  setLastConfig: (lastConfig) => set({ lastConfig }),
  clearResult: () =>
    set({ result: null, selectedTradeKey: null, selectedTradeTs: null }),
}));
