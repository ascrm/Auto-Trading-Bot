import { create } from "zustand";
import type { S1RangeMode } from "@/components/backtest/strategyMeta";
import type { BacktestConfig, BacktestResult } from "@/types/backtest";

interface BacktestViewState {
  result: BacktestResult | null;
  selectedTradeKey: string | null;
  selectedTradeTs: number | null;
  lastConfig: Partial<BacktestConfig> | null;
  advancedOpen: boolean;
  panelCollapsed: boolean;
  s1RangeMode: S1RangeMode;
  startDate: string;
  endDate: string;
  setResult: (result: BacktestResult | null) => void;
  setSelectedTrade: (key: string | null, ts: number | null) => void;
  setLastConfig: (config: Partial<BacktestConfig> | null) => void;
  setAdvancedOpen: (open: boolean) => void;
  setPanelCollapsed: (collapsed: boolean) => void;
  setRangeDraft: (patch: { s1RangeMode?: S1RangeMode; startDate?: string; endDate?: string }) => void;
  clearResult: () => void;
}

export const useBacktestStore = create<BacktestViewState>()((set) => ({
  result: null,
  selectedTradeKey: null,
  selectedTradeTs: null,
  lastConfig: null,
  advancedOpen: false,
  panelCollapsed: false,
  s1RangeMode: "30d",
  startDate: "",
  endDate: "",
  setResult: (result) => set({ result }),
  setSelectedTrade: (selectedTradeKey, selectedTradeTs) =>
    set({ selectedTradeKey, selectedTradeTs }),
  setLastConfig: (lastConfig) => set({ lastConfig }),
  setAdvancedOpen: (advancedOpen) => set({ advancedOpen }),
  setPanelCollapsed: (panelCollapsed) => set({ panelCollapsed }),
  setRangeDraft: (patch) => set((state) => ({ ...state, ...patch })),
  clearResult: () =>
    set({ result: null, selectedTradeKey: null, selectedTradeTs: null }),
}));
