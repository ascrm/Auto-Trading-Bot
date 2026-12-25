import { create } from "zustand";
import { persist } from "zustand/middleware";

export type MockDisconnectMode = "ONLINE" | "DISCONNECTED" | "STALE";

interface SystemState {
  mockMode: boolean;
  mockDisconnectMode: MockDisconnectMode;
  restBaseUrl: string;
  wsUrl: string;
  soundEnabled: boolean;
  fatFingerUsd: number;
  watchlistSidebarCollapsed: boolean;
  commandMenuOpen: boolean;
  killSwitchModalOpen: boolean;
  setMockMode: (enabled: boolean) => void;
  setMockDisconnectMode: (mode: MockDisconnectMode) => void;
  setEndpoints: (restBaseUrl: string, wsUrl: string) => void;
  setSoundEnabled: (enabled: boolean) => void;
  setFatFingerUsd: (value: number) => void;
  setWatchlistSidebarCollapsed: (collapsed: boolean) => void;
  setCommandMenuOpen: (open: boolean) => void;
  setKillSwitchModalOpen: (open: boolean) => void;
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
      watchlistSidebarCollapsed: false,
      commandMenuOpen: false,
      killSwitchModalOpen: false,
      setMockMode: (mockMode) => set({ mockMode }),
      setMockDisconnectMode: (mockDisconnectMode) => set({ mockDisconnectMode }),
      setEndpoints: (restBaseUrl, wsUrl) => set({ restBaseUrl, wsUrl }),
      setSoundEnabled: (soundEnabled) => set({ soundEnabled }),
      setFatFingerUsd: (fatFingerUsd) => set({ fatFingerUsd }),
      setWatchlistSidebarCollapsed: (watchlistSidebarCollapsed) => set({ watchlistSidebarCollapsed }),
      setCommandMenuOpen: (commandMenuOpen) => set({ commandMenuOpen }),
      setKillSwitchModalOpen: (killSwitchModalOpen) => set({ killSwitchModalOpen }),
    }),
    {
      name: "quant-terminal-system",
      partialize: (state) => ({
        mockMode: state.mockMode,
        restBaseUrl: state.restBaseUrl,
        wsUrl: state.wsUrl,
        soundEnabled: state.soundEnabled,
        fatFingerUsd: state.fatFingerUsd,
        watchlistSidebarCollapsed: state.watchlistSidebarCollapsed,
      }),
    }
  )
);
