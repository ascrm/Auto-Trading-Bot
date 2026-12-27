import { create } from "zustand";
import type { S1RangeMode, S2RangeMode } from "@/components/backtest/strategyMeta";
import type { BacktestConfig, BacktestResult } from "@/types/backtest";

interface BacktestViewState {
  result: BacktestResult | null;
  selectedTradeKey: string | null;
  selectedTradeTs: number | null;
  lastConfig: Partial<BacktestConfig> | null;
  advancedOpen: boolean;
  strategyParamsOpen: boolean;
  panelCollapsed: boolean;
  s1RangeMode: S1RangeMode;
  s2RangeMode: S2RangeMode;
  startDate: string;
  endDate: string;
  setResult: (result: BacktestResult | null) => void;
  setSelectedTrade: (key: string | null, ts: number | null) => void;
  setLastConfig: (config: Partial<BacktestConfig> | null) => void;
  setAdvancedOpen: (open: boolean) => void;
  setStrategyParamsOpen: (open: boolean) => void;
  setPanelCollapsed: (collapsed: boolean) => void;
  setRangeDraft: (patch: {
    s1RangeMode?: S1RangeMode;
    s2RangeMode?: S2RangeMode;
    startDate?: string;
    endDate?: string;
  }) => void;
  clearResult: () => void;
}

export const useBacktestStore = create<BacktestViewState>()((set) => ({
  result: null,
  selectedTradeKey: null,
  selectedTradeTs: null,
  lastConfig: null,
  advancedOpen: false,
  strategyParamsOpen: false,
  panelCollapsed: false,
  s1RangeMode: "30d",
  s2RangeMode: "7",
  startDate: "",
  endDate: "",
  setResult: (result) => set({ result }),
  setSelectedTrade: (selectedTradeKey, selectedTradeTs) =>
    set({ selectedTradeKey, selectedTradeTs }),
  setLastConfig: (lastConfig) => set({ lastConfig }),
  setAdvancedOpen: (advancedOpen) => set({ advancedOpen }),
  setStrategyParamsOpen: (strategyParamsOpen) => set({ strategyParamsOpen }),
  setPanelCollapsed: (panelCollapsed) => set({ panelCollapsed }),
  setRangeDraft: (patch) => set((state) => ({ ...state, ...patch })),
  clearResult: () =>
    set({ result: null, selectedTradeKey: null, selectedTradeTs: null }),
}));
