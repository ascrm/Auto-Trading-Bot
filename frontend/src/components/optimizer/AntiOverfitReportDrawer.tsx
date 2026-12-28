import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent,
} from "react";
import {
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileBarChart2,
  History,
  Plus,
  X,
  XCircle,
} from "lucide-react";
import { AiAuditTimeline } from "@/components/optimizer/AiAuditTimeline";
import {
  HoldoutVaultSection,
  StrategyProfilesSection,
} from "@/components/optimizer/DriftStatusPanel";
import {
  AttributionCharts,
  PlateauHeatmapCharts,
  WfaEvolutionCharts,
} from "@/components/optimizer/OptimizerCharts";
import { OptimizerSessionsList } from "@/components/optimizer/OptimizerSessionsDrawer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  useOptimizerStore,
  type ReportDrawerTab,
  type RightPanelMode,
} from "@/stores/useOptimizerStore";
import type {
  OptimizerSessionDetail,
  OptimizerSessionSummary,
  StrategyProfile,
} from "@/types/optimizer";
import { cn } from "@/utils/cn";
import {
  formatDuration,
  formatFullTime,
  formatPct,
  formatPrice,
  formatSignedUsdt,
  pnlColorClass,
} from "@/utils/format";

const SESSION_STATUS_META: Record<
  string,
  { label: string; variant: "default" | "up" | "down" | "warn" }
> = {
  RUNNING: { label: "运行中", variant: "default" },
  GATE_PASSED: { label: "门禁通过", variant: "up" },
  GATE_FAILED: { label: "门禁未通过", variant: "down" },
  PROMOTED: { label: "盲测通过 · 已签发", variant: "up" },
  HOLDOUT_FAILED: { label: "盲测淘汰", variant: "down" },
  CANCELED: { label: "已取消", variant: "warn" },
  FAILED: { label: "运行失败", variant: "down" },
};

const SIDE_LABEL: Record<string, string> = {
  LONG: "做多",
  SHORT: "做空",
};

const REGIME_LABEL: Record<string, string> = {
  UPTREND: "单边上涨",
  DOWNTREND: "单边下跌",
  SIDEWAYS: "横盘震荡",
};

const PARAM_META: Array<{ key: string; label: string }> = [
  { key: "dc_entry_period", label: "DC入场周期" },
  { key: "adx_threshold", label: "ADX阈值" },
  { key: "init_sl_atr_mult", label: "初始止损(ATR)" },
  { key: "trailing_atr_mult", label: "追踪止盈(ATR)" },
];

export function AntiOverfitReportDrawer({
  detail,
  isLoading,
  sessions,
  activeSessionId,
  hasActiveThread,
  profiles,
  unsealing,
  activatingId,
  onSelectSession,
  onLinkToThread,
  onReuseConfig,
  onOpenCreateModal,
  onUnseal,
  onActivateProfile,
  onAskAudit,
}: {
  detail: OptimizerSessionDetail | null;
  isLoading: boolean;
  sessions: OptimizerSessionSummary[];
  activeSessionId: string | null;
  hasActiveThread: boolean;
  profiles: StrategyProfile[];
  unsealing: boolean;
  activatingId: string | null;
  onSelectSession: (sessionId: string) => void;
  onLinkToThread: (sessionId: string) => void;
  onReuseConfig: (sessionId: string) => void;
  onOpenCreateModal: () => void;
  onUnseal: () => Promise<boolean> | void;
  onActivateProfile: (profileId: string) => Promise<boolean> | void;
  onAskAudit: (sessionId: string) => void;
}) {
  const mode = useOptimizerStore((s) => s.rightPanelMode);
  const setRightPanelMode = useOptimizerStore((s) => s.setRightPanelMode);
  const tab = useOptimizerStore((s) => s.reportDrawerTab);
  const closeReportDrawer = useOptimizerStore((s) => s.closeReportDrawer);
  const setReportDrawerTab = useOptimizerStore((s) => s.setReportDrawerTab);
  const [showPassedChecks, setShowPassedChecks] = useState(false);
  const [tradeView, setTradeView] = useState<"loss" | "profit">("loss");
  const [scrollViewportHeight, setScrollViewportHeight] = useState(0);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const tabsSectionRef = useRef<HTMLDivElement | null>(null);
  const pendingScrollTopRef = useRef<number | null>(null);

  useEffect(() => {
    if (mode !== "report") return;
    const el = scrollContainerRef.current;
    if (!el) return;
    const update = () => setScrollViewportHeight(el.clientHeight);
    update();
    const obs = new ResizeObserver(update);
    obs.observe(el);
    return () => obs.disconnect();
  }, [mode]);

  useEffect(() => {
    pendingScrollTopRef.current = null;
  }, [activeSessionId]);

  const captureTabScrollTarget = useCallback(() => {
    const scroller = scrollContainerRef.current;
    const tabsEl = tabsSectionRef.current;
    if (!scroller || !tabsEl) {
      pendingScrollTopRef.current = null;
      return;
    }
    const tabsTop =
      tabsEl.getBoundingClientRect().top -
      scroller.getBoundingClientRect().top +
      scroller.scrollTop;
    pendingScrollTopRef.current =
      scroller.scrollTop > tabsTop
        ? Math.max(0, Math.round(tabsTop))
        : scroller.scrollTop;
  }, []);

  const handleTabMouseDown = useCallback(
    (e: MouseEvent<HTMLButtonElement>, nextTab: ReportDrawerTab) => {
      if (e.button === 0 && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        if (nextTab !== tab) {
          captureTabScrollTarget();
        }
        e.currentTarget.focus({ preventScroll: true });
        if (nextTab !== tab) {
          setReportDrawerTab(nextTab);
        }
      }
    },
    [captureTabScrollTarget, setReportDrawerTab, tab]
  );

  const handleTabChange = useCallback(
    (nextValue: string) => {
      const nextTab = nextValue as ReportDrawerTab;
      if (nextTab === tab) return;
      if (pendingScrollTopRef.current === null) {
        captureTabScrollTarget();
      }
      setReportDrawerTab(nextTab);
    },
    [captureTabScrollTarget, setReportDrawerTab, tab]
  );

  useLayoutEffect(() => {
    const target = pendingScrollTopRef.current;
    if (target === null) return;
    const scroller = scrollContainerRef.current;
    pendingScrollTopRef.current = null;
    if (!scroller) return;
    scroller.scrollTop = target;
    const rafId = window.requestAnimationFrame(() => {
      if (scrollContainerRef.current) {
        scrollContainerRef.current.scrollTop = target;
      }
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [tab]);

  const tabPanelMinHeight =
    scrollViewportHeight > 0 ? Math.max(240, scrollViewportHeight - 56) : undefined;

  const checks = detail?.gateResult?.checks ?? [];
  const failedChecks = checks.filter((c) => !c.passed);
  const passedChecks = checks.filter((c) => c.passed);
  const best = detail?.bestTrial ?? null;
  const activeParams = detail?.activeS1Params ?? {};
  const stMeta = SESSION_STATUS_META[detail?.status ?? ""] ?? {
    label: detail?.status ?? "--",
    variant: "default" as const,
  };
  const canUnseal =
    detail?.status === "GATE_PASSED" && detail?.holdoutAudit?.status === "SEALED";
  const aiCount = detail?.aiDecisions?.length ?? 0;
  const lossTrades = (detail?.worstTrades ?? []).filter((t) => t.net_pnl < 0);
  const winTrades = (detail?.bestTrades ?? []).filter((t) => t.net_pnl > 0);
  const activeTrades = tradeView === "loss" ? lossTrades : winTrades;
  const oosClosedTrades = best?.oosMetrics?.closedTrades;
  const isClosedTrades = best?.isMetrics?.closedTrades;
  const winRatePct = best?.oosMetrics?.winRatePct;
  const cost = best?.costBreakdown;
  const feeCost = cost ? -Math.abs(cost.feeUsdt) : null;
  const slippageCost = cost ? -Math.abs(cost.slippageUsdt) : null;
  const fundingNet = cost ? cost.fundingNetUsdt : null;
  const feeAndSlippage =
    feeCost !== null && slippageCost !== null ? feeCost + slippageCost : null;
  const totalFrictionUsdt =
    feeAndSlippage !== null && fundingNet !== null
      ? feeAndSlippage + fundingNet
      : null;
  const avgFrictionUsdt =
    totalFrictionUsdt !== null &&
    oosClosedTrades !== undefined &&
    oosClosedTrades > 0
      ? totalFrictionUsdt / oosClosedTrades
      : null;
  const tradesCount = oosClosedTrades ?? lossTrades.length + winTrades.length;

  return (
    <aside
      aria-label="右侧分析与实验工作栏"
      className="inspector-container flex h-full w-full flex-col overflow-hidden bg-canvas"
    >
      {/* 顶部固定切换栏 */}
      <header className="flex h-12 shrink-0 items-center justify-between gap-1.5 border-b border-line bg-panel px-2.5">
        <SegmentedControl<RightPanelMode>
          size="sm"
          className="inspector-header-seg min-w-0 shrink"
          aria-label="切换右侧工作栏视图"
          value={mode}
          onValueChange={setRightPanelMode}
          options={[
            {
              value: "report",
              label: (
                <span className="inline-flex items-center gap-1">
                  <FileBarChart2 className="h-3.5 w-3.5" />
                  防过拟合报告
                </span>
              ),
            },
            {
              value: "sessions",
              label: (
                <span className="inline-flex items-center gap-1">
                  <History className="h-3.5 w-3.5" />
                  实验记录
                  <span className="num text-[10.5px] opacity-75">({sessions.length})</span>
                </span>
              ),
            },
          ]}
        />

        <div className="flex shrink-0 items-center gap-1.5">
          {mode === "report" && detail ? (
            <Button
              size="xs"
              variant="secondary"
              title="将此会话发给左侧 AI 审计（不关闭当前报告）"
              onClick={() => onAskAudit(detail.sessionId)}
            >
              <Bot className="h-3.5 w-3.5" />
              <span className="inspector-ai-label">问 AI 审计</span>
            </Button>
          ) : null}
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label="关闭右侧工作栏"
            title="关闭右侧工作栏"
            onClick={closeReportDrawer}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      </header>

      {mode === "sessions" ? (
        <OptimizerSessionsList
          sessions={sessions}
          activeSessionId={activeSessionId}
          hasActiveThread={hasActiveThread}
          onSelectSession={(sid) => {
            onSelectSession(sid);
            setRightPanelMode("report");
          }}
          onLinkToThread={onLinkToThread}
          onReuseConfig={onReuseConfig}
        />
      ) : (
        <div
          ref={scrollContainerRef}
          className="min-h-0 flex-1 overflow-y-auto px-4 pb-6 pt-3 [overflow-anchor:none]"
        >
          {isLoading ? (
            <div className="space-y-3 py-6">
              <div className="h-10 animate-pulse rounded-lg bg-panel" />
              <div className="inspector-grid-kpi">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="h-20 animate-pulse rounded-lg bg-panel" />
                ))}
              </div>
              <div className="h-52 animate-pulse rounded-lg bg-panel" />
            </div>
          ) : !detail ? (
            <div className="flex h-full min-h-[300px] flex-col items-center justify-center px-4 text-center">
              <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-xl border border-line bg-panel text-muted">
                <FileBarChart2 className="h-5 w-5" />
              </div>
              <div className="text-sm font-medium text-ink">尚未选择优化实验</div>
              <p className="mt-1 max-w-[280px] text-xs leading-relaxed text-muted">
                选择一条历史实验查看门禁评分与曲线，或立即发起新的防过拟合优化任务。
              </p>
              <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setRightPanelMode("sessions")}
                >
                  <History className="h-3.5 w-3.5" /> 浏览实验记录
                </Button>
                <Button size="sm" onClick={onOpenCreateModal}>
                  <Plus className="h-3.5 w-3.5" /> 新建优化任务
                </Button>
              </div>
            </div>
          ) : (
            <div className="space-y-4">
              {/* 报告头部精炼信息条 */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-panel px-3.5 py-2.5">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <span className="truncate font-mono text-xs font-semibold text-ink">
                    {detail.sessionId}
                  </span>
                  <Badge variant={stMeta.variant} className="text-[10.5px]">
                    {stMeta.label}
                  </Badge>
                </div>
                <span className="num shrink-0 text-[11px] text-muted">
                  {detail.symbols.length} 币种 · {detail.timeframe}
                </span>
              </div>

              {/* 结论摘要 + 核心 4 参数 Diff */}
              <section className="rounded-lg border border-line bg-panel p-3.5">
                <div className="inspector-grid-kpi">
                  <div className="rounded-md border border-line/70 bg-control/75 p-2.5">
                    <div className="text-[11px] text-muted">OOS 净收益 / 年化</div>
                    <div
                      className={cn(
                        "num mt-0.5 text-base font-semibold",
                        pnlColorClass(best?.oosMetrics?.totalReturnPct)
                      )}
                    >
                      {best?.oosMetrics ? formatPct(best.oosMetrics.totalReturnPct) : "--"}
                    </div>
                    <div className="num text-[10.5px] text-muted">
                      年化{" "}
                      {best?.oosMetrics ? formatPct(best.oosMetrics.annualizedReturnPct) : "--"}
                    </div>
                  </div>
                  <div className="rounded-md border border-line/70 bg-control/75 p-2.5">
                    <div className="text-[11px] text-muted">OOS 最大回撤 / PF</div>
                    <div className="num mt-0.5 text-base font-semibold text-ink">
                      {best?.oosMetrics ? `${best.oosMetrics.maxDrawdownPct.toFixed(2)}%` : "--"}
                    </div>
                    <div className="num text-[10.5px] text-muted">
                      PF {best?.oosMetrics?.profitFactor?.toFixed(2) ?? "--"} ·{" "}
                      {best?.oosMetrics?.closedTrades ?? 0} 笔
                    </div>
                  </div>
                  <div className="rounded-md border border-line/70 bg-control/75 p-2.5">
                    <div className="text-[11px] text-muted">高原综合分 / 正期望率</div>
                    <div className="num mt-0.5 text-base font-semibold text-accent-soft">
                      {best?.compositeScore !== null && best?.compositeScore !== undefined
                        ? best.compositeScore.toFixed(3)
                        : "--"}
                    </div>
                    <div className="num text-[10.5px] text-muted">
                      正期望率{" "}
                      {best?.neighborhood?.neighborPositiveRatio !== undefined
                        ? `${(best.neighborhood.neighborPositiveRatio * 100).toFixed(1)}%`
                        : "--"}
                    </div>
                  </div>
                  <div className="rounded-md border border-line/70 bg-control/75 p-2.5">
                    <div className="text-[11px] text-muted">2x 滑点 / 去前 5% 收益</div>
                    <div className="num mt-0.5 text-base font-semibold text-ink">
                      {best?.stress ? formatPct(best.stress.doubleSlippageReturnPct) : "--"}
                    </div>
                    <div className="num text-[10.5px] text-muted">
                      去前5%{" "}
                      {best?.stress
                        ? formatPct(best.stress.withoutTop5PctTradesReturnPct)
                        : "--"}
                    </div>
                  </div>
                </div>

                {best?.params ? (
                  <div className="mt-3 border-t border-line/60 pt-3">
                    <div className="mb-2 text-[11px] font-medium text-muted">
                      核心 4 参数变更对比（当前激活 S1 → 最优候选 {best.trialId}）
                    </div>
                    <div className="inspector-grid-kpi">
                      {PARAM_META.map(({ key, label }) => {
                        const cur = activeParams[key];
                        const cand = best.params[key];
                        const changed =
                          cur !== undefined &&
                          cand !== undefined &&
                          Number(cur) !== Number(cand);
                        return (
                          <div
                            key={key}
                            className={cn(
                              "rounded-md border px-2.5 py-2 text-xs",
                              changed
                                ? "border-accent/45 bg-accent/10"
                                : "border-line/70 bg-control/60"
                            )}
                          >
                            <div className="text-[10.5px] text-muted">{label}</div>
                            <div className="num mt-0.5 flex items-center gap-1.5 font-semibold">
                              <span className="text-muted">{cur ?? "--"}</span>
                              <span className="text-muted/60">→</span>
                              <span className={changed ? "text-accent-soft" : "text-ink"}>
                                {cand ?? "--"}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null}
              </section>

              {/* Promotion Gate 记分卡 */}
              {checks.length > 0 ? (
                <section className="rounded-lg border border-line bg-panel p-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {failedChecks.length === 0 ? (
                        <CheckCircle2 className="h-4 w-4 text-up" />
                      ) : (
                        <XCircle className="h-4 w-4 text-down" />
                      )}
                      <h3 className="text-xs font-semibold text-ink">
                        Promotion Gate 准入门禁记分卡
                      </h3>
                      <Badge
                        variant={failedChecks.length === 0 ? "up" : "down"}
                        className="text-[10.5px]"
                      >
                        通过 {passedChecks.length} / {checks.length}
                      </Badge>
                    </div>
                    {passedChecks.length > 0 ? (
                      <button
                        type="button"
                        onClick={() => setShowPassedChecks((v) => !v)}
                        className="inline-flex items-center gap-1 text-[11.5px] text-muted hover:text-ink"
                      >
                        {showPassedChecks ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {showPassedChecks
                          ? "收起已通过项"
                          : `展开已通过项 (${passedChecks.length})`}
                      </button>
                    ) : null}
                  </div>

                  {failedChecks.length > 0 ? (
                    <div className="inspector-grid-2 mt-3">
                      {failedChecks.map((ck, idx) => (
                        <div
                          key={`${ck.name}-${idx}`}
                          className="flex items-center justify-between gap-2 rounded-md border border-down/50 bg-down/10 px-3 py-2 text-xs"
                        >
                          <div className="flex min-w-0 items-center gap-1.5 text-down">
                            <XCircle className="h-3.5 w-3.5 shrink-0" />
                            <span className="truncate font-medium">{ck.name}</span>
                          </div>
                          <div className="num shrink-0 text-right">
                            <div className="font-semibold text-down">{String(ck.actual)}</div>
                            <div className="text-[10px] text-muted">门槛 {ck.threshold}</div>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}

                  {showPassedChecks && passedChecks.length > 0 ? (
                    <div className="inspector-grid-2 mt-3">
                      {passedChecks.map((ck, idx) => (
                        <div
                          key={`${ck.name}-${idx}`}
                          className="flex items-center justify-between gap-2 rounded-md border border-line/70 bg-control/60 px-2.5 py-1.5 text-xs"
                        >
                          <div className="flex min-w-0 items-center gap-1.5 text-ink">
                            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-up" />
                            <span className="truncate">{ck.name}</span>
                          </div>
                          <div className="num shrink-0 text-right text-[11px]">
                            <span className="text-up">{String(ck.actual)}</span>
                            <span className="ml-1 text-[10px] text-muted">({ck.threshold})</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}

              {/* 吸顶紧凑 6 Tab 分析区 */}
              <div ref={tabsSectionRef}>
                <Tabs
                  value={tab}
                  onValueChange={handleTabChange}
                  className="w-full"
                >
                  <div className="sticky top-0 z-10 -mx-4 overflow-x-auto border-b border-line bg-canvas/95 px-4 backdrop-blur-sm scrollbar-none">
                    <TabsList className="w-full justify-start border-b-0">
                      <TabsTrigger
                        value="wfa"
                        onMouseDown={(e) => handleTabMouseDown(e, "wfa")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        WFA 演进
                      </TabsTrigger>
                      <TabsTrigger
                        value="plateau"
                        onMouseDown={(e) => handleTabMouseDown(e, "plateau")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        参数高原
                      </TabsTrigger>
                      <TabsTrigger
                        value="attribution"
                        onMouseDown={(e) => handleTabMouseDown(e, "attribution")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        归因拆解
                      </TabsTrigger>
                      <TabsTrigger
                        value="ai"
                        onMouseDown={(e) => handleTabMouseDown(e, "ai")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        <span>AI 审计轨迹</span>
                        {aiCount > 0 ? (
                          <span className="num rounded bg-elevated px-1 py-0 text-[10px] text-muted">
                            {aiCount}
                          </span>
                        ) : null}
                      </TabsTrigger>
                      <TabsTrigger
                        value="trades"
                        onMouseDown={(e) => handleTabMouseDown(e, "trades")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        <span>交易明细</span>
                        {tradesCount > 0 ? (
                          <span className="num rounded bg-elevated px-1 py-0 text-[10px] text-muted">
                            {tradesCount}
                          </span>
                        ) : null}
                      </TabsTrigger>
                      <TabsTrigger
                        value="vault"
                        onMouseDown={(e) => handleTabMouseDown(e, "vault")}
                        className="gap-1 whitespace-nowrap px-2 py-2 text-xs"
                      >
                        <span>盲测与参数包</span>
                        {canUnseal ? (
                          <span
                            className="h-1.5 w-1.5 shrink-0 rounded-full bg-warn"
                            title="可解封盲测锁箱"
                          />
                        ) : null}
                      </TabsTrigger>
                    </TabsList>
                  </div>

                  <div
                    style={
                      tabPanelMinHeight ? { minHeight: tabPanelMinHeight } : undefined
                    }
                  >

                <TabsContent value="wfa" className="mt-4 space-y-4">
                  <WfaEvolutionCharts trial={best} rounds={detail.rounds ?? []} />
                  {(detail.wfaFolds ?? []).length > 0 ? (
                    <div className="overflow-x-auto rounded-lg border border-line bg-panel">
                      <table className="w-full text-left text-xs">
                        <thead className="bg-elevated/80 text-[11px] text-muted">
                          <tr>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">折号</th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              IS 样本内收益
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              OOS 样本外收益
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              OOS 最大回撤
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              OOS 笔数
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              OOS PF
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-line-subtle">
                          {detail.wfaFolds.map((f) => (
                            <tr key={f.foldIndex} className="hover:bg-hover/40">
                              <td className="num whitespace-nowrap px-3 py-2 font-medium text-ink">
                                第 {f.foldIndex + 1} 折
                              </td>
                              <td
                                className={cn(
                                  "num whitespace-nowrap px-3 py-2 text-right",
                                  pnlColorClass(f.isReturnPct)
                                )}
                              >
                                {formatPct(f.isReturnPct)}
                              </td>
                              <td
                                className={cn(
                                  "num whitespace-nowrap px-3 py-2 text-right font-semibold",
                                  pnlColorClass(f.oosReturnPct)
                                )}
                              >
                                {formatPct(f.oosReturnPct)}
                              </td>
                              <td className="num whitespace-nowrap px-3 py-2 text-right text-ink">
                                {f.oosMaxDdPct.toFixed(2)}%
                              </td>
                              <td className="num whitespace-nowrap px-3 py-2 text-right text-muted">
                                {f.oosTrades}
                              </td>
                              <td className="num whitespace-nowrap px-3 py-2 text-right text-ink">
                                {f.oosProfitFactor.toFixed(2)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : null}
                </TabsContent>

                <TabsContent value="plateau" className="mt-4">
                  <PlateauHeatmapCharts
                    neighborhood={best?.neighborhood}
                    trials={detail.trials ?? []}
                  />
                </TabsContent>

                <TabsContent value="attribution" className="mt-4">
                  <AttributionCharts
                    regimes={best?.regimeAttribution ?? []}
                    symbols={best?.symbolBreakdown ?? []}
                    cost={best?.costBreakdown}
                  />
                </TabsContent>

                <TabsContent value="ai" className="mt-4">
                  <AiAuditTimeline
                    decisions={detail.aiDecisions ?? []}
                    rounds={detail.rounds ?? []}
                  />
                </TabsContent>

                <TabsContent value="trades" className="mt-4 space-y-3">
                  {best?.oosMetrics || cost ? (
                    <div className="inspector-grid-kpi">
                      <div className="rounded-md border border-line/70 bg-panel px-3 py-2.5">
                        <div className="text-[11px] text-muted">OOS 总交易次数</div>
                        <div className="num mt-0.5 text-sm font-semibold text-ink">
                          {oosClosedTrades !== undefined ? `${oosClosedTrades} 笔` : "--"}
                        </div>
                        <div className="num text-[10.5px] text-muted">
                          胜率{" "}
                          {winRatePct !== undefined ? `${winRatePct.toFixed(1)}%` : "--"}
                          {isClosedTrades !== undefined ? ` · IS ${isClosedTrades} 笔` : ""}
                        </div>
                      </div>
                      <div className="rounded-md border border-line/70 bg-panel px-3 py-2.5">
                        <div className="text-[11px] text-muted">总磨损成本 (USDT)</div>
                        <div
                          className={cn(
                            "num mt-0.5 text-sm font-semibold",
                            pnlColorClass(totalFrictionUsdt)
                          )}
                        >
                          {totalFrictionUsdt !== null
                            ? formatSignedUsdt(totalFrictionUsdt)
                            : "--"}
                        </div>
                        <div className="num text-[10.5px] text-muted">
                          {avgFrictionUsdt !== null
                            ? `单笔均值 ${formatSignedUsdt(avgFrictionUsdt)}`
                            : "手续费 + 滑点 + 资金费"}
                        </div>
                      </div>
                      <div className="rounded-md border border-line/70 bg-panel px-3 py-2.5">
                        <div className="text-[11px] text-muted">手续费 + 滑点 (USDT)</div>
                        <div
                          className={cn(
                            "num mt-0.5 text-sm font-semibold",
                            pnlColorClass(feeAndSlippage)
                          )}
                        >
                          {feeAndSlippage !== null
                            ? formatSignedUsdt(feeAndSlippage)
                            : "--"}
                        </div>
                        <div className="num text-[10.5px] text-muted">
                          {feeCost !== null && slippageCost !== null
                            ? `费 ${formatSignedUsdt(feeCost)} · 滑 ${formatSignedUsdt(slippageCost)}`
                            : "--"}
                        </div>
                      </div>
                      <div className="rounded-md border border-line/70 bg-panel px-3 py-2.5">
                        <div className="text-[11px] text-muted">资金费率净额 (USDT)</div>
                        <div
                          className={cn(
                            "num mt-0.5 text-sm font-semibold",
                            pnlColorClass(fundingNet)
                          )}
                        >
                          {fundingNet !== null ? formatSignedUsdt(fundingNet) : "--"}
                        </div>
                        <div className="num text-[10.5px] text-muted">
                          {cost
                            ? `OOS 净盈亏 ${formatSignedUsdt(cost.netPnlUsdt)}`
                            : "--"}
                        </div>
                      </div>
                    </div>
                  ) : null}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <SegmentedControl<"loss" | "profit">
                      size="xs"
                      aria-label="切换亏损单与盈利单"
                      value={tradeView}
                      onValueChange={setTradeView}
                      options={[
                        { value: "loss", label: `最差亏损单 (${lossTrades.length})` },
                        { value: "profit", label: `最佳盈利单 (${winTrades.length})` },
                      ]}
                    />
                    <span className="text-[11px] text-muted">
                      明细展示 OOS 样本外 Top 25
                    </span>
                  </div>
                  {!activeTrades.length ? (
                    <div className="flex h-[180px] items-center justify-center rounded-lg border border-dashed border-line bg-panel text-xs text-muted">
                      {tradeView === "loss" ? "暂无亏损单记录" : "暂无盈利单记录"}
                    </div>
                  ) : (
                    <div className="overflow-x-auto rounded-lg border border-line bg-panel">
                      <table className="w-full text-left text-xs">
                        <thead className="bg-elevated/80 text-[11px] text-muted">
                          <tr>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">币种</th>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">方向</th>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">行情状态</th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              开仓价 / 平仓价
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              磨损 (USDT)
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              净盈亏 (USDT)
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              R倍数
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                              持仓
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">平仓时间</th>
                            <th className="whitespace-nowrap px-3 py-2 font-medium">原因</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-line-subtle">
                          {activeTrades.map((t) => {
                            const feeDrag = -Math.abs(Number(t.fee_usdt ?? 0));
                            const slipDrag = -Math.abs(Number(t.slippage_usdt ?? 0));
                            const fundImpact = Number(t.funding_usdt ?? 0);
                            const tradeFriction = feeDrag + slipDrag + fundImpact;
                            return (
                              <tr key={t.trade_id} className="hover:bg-hover/40">
                                <td className="whitespace-nowrap px-3 py-2 font-mono font-medium text-ink">
                                  {t.symbol}
                                </td>
                                <td className="whitespace-nowrap px-3 py-2">
                                  <Badge
                                    variant={t.side === "LONG" ? "up" : "down"}
                                    className="text-[10px]"
                                  >
                                    {SIDE_LABEL[t.side] ?? t.side}
                                  </Badge>
                                </td>
                                <td className="whitespace-nowrap px-3 py-2 text-muted">
                                  {REGIME_LABEL[t.regime] ?? t.regime}
                                </td>
                                <td className="num whitespace-nowrap px-3 py-2 text-right text-ink">
                                  {formatPrice(t.entry_price)} → {formatPrice(t.exit_price)}
                                </td>
                                <td
                                  className="num whitespace-nowrap px-3 py-2 text-right"
                                  title={`手续费 ${formatSignedUsdt(feeDrag)} / 滑点 ${formatSignedUsdt(slipDrag)} / 资金费 ${formatSignedUsdt(fundImpact)}`}
                                >
                                  <div
                                    className={cn(
                                      "font-medium",
                                      pnlColorClass(tradeFriction)
                                    )}
                                  >
                                    {formatSignedUsdt(tradeFriction)}
                                  </div>
                                  <div className="text-[10px] text-muted">
                                    费{formatSignedUsdt(feeDrag)} · 滑{formatSignedUsdt(slipDrag)} · 资{formatSignedUsdt(fundImpact)}
                                  </div>
                                </td>
                                <td
                                  className={cn(
                                    "num whitespace-nowrap px-3 py-2 text-right font-semibold",
                                    pnlColorClass(t.net_pnl)
                                  )}
                                >
                                  {formatSignedUsdt(t.net_pnl)}
                                </td>
                                <td
                                  className={cn(
                                    "num whitespace-nowrap px-3 py-2 text-right",
                                    pnlColorClass(t.r_multiple)
                                  )}
                                >
                                  {t.r_multiple.toFixed(2)}R
                                </td>
                                <td className="num whitespace-nowrap px-3 py-2 text-right text-muted">
                                  {formatDuration(Math.round(t.hold_hours * 3600))}
                                </td>
                                <td className="num whitespace-nowrap px-3 py-2 text-[11px] text-muted">
                                  {formatFullTime(t.exit_ts)}
                                </td>
                                <td className="whitespace-nowrap px-3 py-2 text-[11px] text-muted">
                                  {t.exit_reason}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </TabsContent>

                <TabsContent value="vault" className="mt-4 space-y-4">
                  <HoldoutVaultSection
                    detail={detail}
                    unsealing={unsealing}
                    onUnseal={onUnseal}
                  />
                  <StrategyProfilesSection
                    profiles={profiles}
                    activatingId={activatingId}
                    onActivateProfile={onActivateProfile}
                  />
                </TabsContent>
                  </div>
                </Tabs>
              </div>
            </div>
          )}
        </div>
      )}
    </aside>
  );
}
