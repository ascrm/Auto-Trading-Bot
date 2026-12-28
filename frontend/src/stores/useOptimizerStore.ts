import { create } from "zustand";
import type { CreateOptimizerSessionRequest, OptimizerProgress } from "@/types/optimizer";

export type ReportDrawerTab = "wfa" | "plateau" | "attribution" | "ai" | "trades" | "vault";
export type RightPanelMode = "report" | "sessions";
export type SystemStatusModalTab = "drift" | "profiles" | "risk";

export interface OptimizerModalDraft extends Partial<CreateOptimizerSessionRequest> {
  title?: string;
  rationale?: string;
}

interface OptimizerState {
  activeSessionId: string | null;
  liveProgressBySession: Record<string, OptimizerProgress>;
  rightPanelOpen: boolean;
  rightPanelMode: RightPanelMode;
  reportDrawerOpen: boolean;
  reportDrawerTab: ReportDrawerTab;
  sessionsDrawerOpen: boolean;
  driftModalOpen: boolean;
  driftModalTab: SystemStatusModalTab;
  createModalOpen: boolean;
  createModalDraft: OptimizerModalDraft | null;
  submittedProposals: Record<string, string>;
  chatFocusNonce: number;
  setActiveSessionId: (sessionId: string | null) => void;
  setLiveProgress: (progress: OptimizerProgress) => void;
  clearLiveProgress: (sessionId: string) => void;
  openReportDrawer: (tab?: ReportDrawerTab, sessionId?: string | null) => void;
  closeReportDrawer: () => void;
  setReportDrawerTab: (tab: ReportDrawerTab) => void;
  setSessionsDrawerOpen: (open: boolean) => void;
  setRightPanelMode: (mode: RightPanelMode) => void;
  setRightPanelOpen: (open: boolean) => void;
  toggleRightPanel: (defaultMode?: RightPanelMode) => void;
  setDriftModalOpen: (open: boolean) => void;
  openDriftModal: (tab?: SystemStatusModalTab) => void;
  setDriftModalTab: (tab: SystemStatusModalTab) => void;
  openCreateModal: (draft?: OptimizerModalDraft | null) => void;
  closeCreateModal: () => void;
  markProposalSubmitted: (proposalId: string, sessionId: string) => void;
  requestChatFocus: () => void;
}

export const useOptimizerStore = create<OptimizerState>((set) => ({
  activeSessionId: null,
  liveProgressBySession: {},
  rightPanelOpen: false,
  rightPanelMode: "report",
  reportDrawerOpen: false,
  reportDrawerTab: "wfa",
  sessionsDrawerOpen: false,
  driftModalOpen: false,
  driftModalTab: "drift",
  createModalOpen: false,
  createModalDraft: null,
  submittedProposals: {},
  chatFocusNonce: 0,
  setActiveSessionId: (activeSessionId) => set({ activeSessionId }),
  setLiveProgress: (progress) =>
    set((s) => {
      if (progress.status === "RUNNING") {
        return {
          liveProgressBySession: {
            ...s.liveProgressBySession,
            [progress.sessionId]: progress,
          },
        };
      }
      const next = { ...s.liveProgressBySession };
      delete next[progress.sessionId];
      return { liveProgressBySession: next };
    }),
  clearLiveProgress: (sessionId) =>
    set((s) => {
      if (!(sessionId in s.liveProgressBySession)) return s;
      const next = { ...s.liveProgressBySession };
      delete next[sessionId];
      return { liveProgressBySession: next };
    }),
  openReportDrawer: (tab, sessionId) =>
    set((s) => ({
      rightPanelOpen: true,
      rightPanelMode: "report",
      reportDrawerOpen: true,
      sessionsDrawerOpen: false,
      reportDrawerTab: tab ?? s.reportDrawerTab,
      activeSessionId: sessionId !== undefined ? sessionId : s.activeSessionId,
    })),
  closeReportDrawer: () =>
    set({
      rightPanelOpen: false,
      reportDrawerOpen: false,
      sessionsDrawerOpen: false,
    }),
  setReportDrawerTab: (reportDrawerTab) => set({ reportDrawerTab }),
  setSessionsDrawerOpen: (open) =>
    set(
      open
        ? {
            rightPanelOpen: true,
            rightPanelMode: "sessions",
            sessionsDrawerOpen: true,
            reportDrawerOpen: false,
          }
        : {
            rightPanelOpen: false,
            sessionsDrawerOpen: false,
            reportDrawerOpen: false,
          }
    ),
  setRightPanelMode: (mode) =>
    set((s) => ({
      rightPanelMode: mode,
      reportDrawerOpen: s.rightPanelOpen && mode === "report",
      sessionsDrawerOpen: s.rightPanelOpen && mode === "sessions",
    })),
  setRightPanelOpen: (open) =>
    set((s) => ({
      rightPanelOpen: open,
      reportDrawerOpen: open && s.rightPanelMode === "report",
      sessionsDrawerOpen: open && s.rightPanelMode === "sessions",
    })),
  toggleRightPanel: (defaultMode) =>
    set((s) => {
      if (s.rightPanelOpen) {
        return {
          rightPanelOpen: false,
          reportDrawerOpen: false,
          sessionsDrawerOpen: false,
        };
      }
      const mode: RightPanelMode =
        defaultMode ?? (s.activeSessionId ? "report" : "sessions");
      return {
        rightPanelOpen: true,
        rightPanelMode: mode,
        reportDrawerOpen: mode === "report",
        sessionsDrawerOpen: mode === "sessions",
      };
    }),
  setDriftModalOpen: (driftModalOpen) => set({ driftModalOpen }),
  openDriftModal: (tab = "drift") => set({ driftModalOpen: true, driftModalTab: tab }),
  setDriftModalTab: (driftModalTab) => set({ driftModalTab }),
  openCreateModal: (draft = null) => set({ createModalOpen: true, createModalDraft: draft }),
  closeCreateModal: () => set({ createModalOpen: false, createModalDraft: null }),
  markProposalSubmitted: (proposalId, sessionId) =>
    set((s) => ({
      submittedProposals: { ...s.submittedProposals, [proposalId]: sessionId },
    })),
  requestChatFocus: () => set((s) => ({ chatFocusNonce: s.chatFocusNonce + 1 })),
}));
