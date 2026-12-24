import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { RiskAlertItem } from "@/types/trading";

export type MockDisconnectMode = "ONLINE" | "DISCONNECTED" | "STALE";

interface SystemState {
  mockMode: boolean;
  mockDisconnectMode: MockDisconnectMode;
  restBaseUrl: string;
  wsUrl: string;
  soundEnabled: boolean;
  fatFingerUsd: number;
  commandMenuOpen: boolean;
  killSwitchModalOpen: boolean;
  lastRiskAlert: RiskAlertItem | null;
  setMockMode: (enabled: boolean) => void;
  setMockDisconnectMode: (mode: MockDisconnectMode) => void;
  setEndpoints: (restBaseUrl: string, wsUrl: string) => void;
  setSoundEnabled: (enabled: boolean) => void;
  setFatFingerUsd: (value: number) => void;
  setCommandMenuOpen: (open: boolean) => void;
  setKillSwitchModalOpen: (open: boolean) => void;
  setLastRiskAlert: (alert: RiskAlertItem | null) => void;
}

const defaultWsUrl =
  typeof window !== "undefined"
    ? `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/ws`
    : "ws://127.0.0.1:8000/ws";

export const useSystemStore = create<SystemState>()(
  persist(
    (set) => ({
      mockMode: false,
      mockDisconnectMode: "ONLINE",
      restBaseUrl: "",
      wsUrl: defaultWsUrl,
      soundEnabled: false,
      fatFingerUsd: 200,
      commandMenuOpen: false,
      killSwitchModalOpen: false,
      lastRiskAlert: null,
      setMockMode: (mockMode) => set({ mockMode }),
      setMockDisconnectMode: (mockDisconnectMode) => set({ mockDisconnectMode }),
      setEndpoints: (restBaseUrl, wsUrl) => set({ restBaseUrl, wsUrl }),
      setSoundEnabled: (soundEnabled) => set({ soundEnabled }),
      setFatFingerUsd: (fatFingerUsd) => set({ fatFingerUsd }),
      setCommandMenuOpen: (commandMenuOpen) => set({ commandMenuOpen }),
      setKillSwitchModalOpen: (killSwitchModalOpen) => set({ killSwitchModalOpen }),
      setLastRiskAlert: (lastRiskAlert) => set({ lastRiskAlert }),
    }),
    {
      name: "quant-terminal-system",
      partialize: (state) => ({
        mockMode: state.mockMode,
        restBaseUrl: state.restBaseUrl,
        wsUrl: state.wsUrl,
        soundEnabled: state.soundEnabled,
        fatFingerUsd: state.fatFingerUsd,
      }),
    }
  )
);
