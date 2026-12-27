import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bot,
  CheckCircle2,
  FlaskConical,
  Lock,
  Play,
  ShieldCheck,
  Square,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import {
  activateStrategyProfile,
  cancelOptimizerSession,
  fetchDriftStatus,
  fetchOptimizerSessionDetail,
  fetchOptimizerSessions,
  fetchStrategyProfiles,
  resetDriftStatus,
  startOptimizerSession,
  unsealOptimizerHoldout,
} from "@/api/endpoints";
import { AiAuditTimeline } from "@/components/optimizer/AiAuditTimeline";
import { DriftAndHoldoutPanel } from "@/components/optimizer/DriftStatusPanel";
import {
  AttributionCharts,
  PlateauHeatmapCharts,
  WfaEvolutionCharts,
} from "@/components/optimizer/OptimizerCharts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NumberInput } from "@/components/ui/number-input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { eventBus } from "@/services/eventBus";
import { useAgentChatStore } from "@/stores/useAgentChatStore";
import type { OptimizerProgress, OptimizerSessionStatus } from "@/types/optimizer";
import { cn } from "@/utils/cn";
import { formatFullTime } from "@/utils/format";

const DEFAULT_POOL =
  "ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT,SUIUSDT,AVAXUSDT,LINKUSDT,AAVEUSDT,ADAUSDT";

const STATUS_BADGE: Record<
  OptimizerSessionStatus,
  { label: string; variant: "default" | "up" | "down" | "warn" }
> = {
  RUNNING: { label: "运行中", variant: "default" },
  GATE_PASSED: { label: "门禁通过·待解封", variant: "warn" },
  GATE_FAILED: { label: "门禁未通过", variant: "down" },
  PROMOTED: { label: "盲测通过·已签发", variant: "up" },
  HOLDOUT_FAILED: { label: "盲测淘汰", variant: "down" },
  CANCELED: { label: "已取消", variant: "default" },
  FAILED: { label: "执行失败", variant: "down" },
};

const PIPELINE_STEPS = ["数据切分", "WFA搜索", "高原检验", "AI诊断", "准入门禁", "盲测锁箱"];

function stepIndexFor(status: OptimizerSessionStatus | undefined, stage: string): number {
  if (!status) return -1;
  if (status === "PROMOTED" || status === "HOLDOUT_FAILED") return 5;
  if (status === "GATE_PASSED" || status === "GATE_FAILED") return 4;
  if (stage.includes("AI")) return 3;
  if (stage.includes("高原")) return 2;
  if (stage.includes("WFA") || stage.includes("搜索")) return 1;
  return 0;
}

export function OptimizerPage() {
  const queryClient = useQueryClient();

  const [poolText, setPoolText] = useState(DEFAULT_POOL);
  const [lookbackMonths, setLookbackMonths] = useState("12");
  const [maxRounds, setMaxRounds] = useState(4);
  const [trialsPerRound, setTrialsPerRound] = useState(24);
  const [isDays, setIsDays] = useState(90);
  const [oosDays, setOosDays] = useState(30);
  const [minOosTrades, setMinOosTrades] = useState(80);
  const [initialUsdt, setInitialUsdt] = useState(500);
  const [enableShort, setEnableShort] = useState(true);
  const [useAi, setUseAi] = useState(true);

  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [liveProgress, setLiveProgress] = useState<OptimizerProgress | null>(null);
  const [starting, setStarting] = useState(false);
  const [unsealing, setUnsealing] = useState(false);
  const [activatingId, setActivatingId] = useState<string | null>(null);
  const [resettingDrift, setResettingDrift] = useState(false);

  const sessionsQuery = useQuery({
    queryKey: ["optimizer-sessions"],
    queryFn: fetchOptimizerSessions,
  });

  const activeSessionId = selectedSessionId ?? sessionsQuery.data?.[0]?.sessionId ?? null;
  const setAgentContextSessionId = useAgentChatStore((s) => s.setContextSessionId);
  const openAgentWithPrompt = useAgentChatStore((s) => s.openWithPrompt);

  useEffect(() => {
    setAgentContextSessionId(activeSessionId);
  }, [activeSessionId, setAgentContextSessionId]);

  const detailQuery = useQuery({
    queryKey: ["optimizer-session-detail", activeSessionId],
    queryFn: () => fetchOptimizerSessionDetail(activeSessionId as string),
    enabled: Boolean(activeSessionId),
  });

  const profilesQuery = useQuery({
    queryKey: ["strategy-profiles"],
    queryFn: fetchStrategyProfiles,
  });

  const driftQuery = useQuery({
    queryKey: ["drift-status"],
    queryFn: fetchDriftStatus,
    refetchInterval: 30_000,
  });

  useEffect(() => {
    return eventBus.on("optimizer:progress", (evt) => {
      setLiveProgress(evt);
      if (evt.status !== "RUNNING") {
        void queryClient.invalidateQueries({ queryKey: ["optimizer-sessions"] });
        void queryClient.invalidateQueries({ queryKey: ["optimizer-session-detail", evt.sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["strategy-profiles"] });
      } else if (evt.stage.includes("轮") || evt.progress >= 100) {
        void queryClient.invalidateQueries({ queryKey: ["optimizer-session-detail", evt.sessionId] });
      }
    });
  }, [queryClient]);

  const detail = detailQuery.data ?? null;
  const best = detail?.bestTrial ?? null;
  const isRunning = detail?.status === "RUNNING" || (liveProgress?.sessionId === activeSessionId && liveProgress?.status === "RUNNING");
  const curStage = liveProgress?.sessionId === activeSessionId ? liveProgress.stage : "";
  const curStep = stepIndexFor(detail?.status, curStage);

  const statusMeta = detail ? STATUS_BADGE[detail.status] ?? { label: detail.status, variant: "default" as const } : null;

  const handleStart = async () => {
    const symbols = poolText
      .split(/[\s,，;；]+/)
      .map((s) => s.trim().replace("/", "").toUpperCase())
      .filter(Boolean);
    if (symbols.length < 3) {
      toast.error("跨币池防过拟合要求至少输入 3 个 USDT 永续合约");
      return;
    }
    setStarting(true);
    try {
      const res = await startOptimizerSession({
        strategy: "s1_donchian",
        timeframe: "1h",
        symbols,
        lookbackMonths: Number(lookbackMonths),
        maxRounds,
        trialsPerRound,
        isDays,
        oosDays,
        minOosTrades,
        initialUsdt,
        enableShort,
        useAi,
      });
      setSelectedSessionId(res.sessionId);
      setLiveProgress({
        sessionId: res.sessionId,
        status: "RUNNING",
        roundIndex: 0,
        maxRounds,
        progress: 2,
        stage: "正在建封盲测锁箱并同步历史数据",
      });
      await queryClient.invalidateQueries({ queryKey: ["optimizer-sessions"] });
      toast.success(`已启动防过拟合优化会话 ${res.sessionId}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "启动优化失败");
    } finally {
      setStarting(false);
    }
  };

  const handleCancel = async () => {
    if (!activeSessionId) return;
    try {
      await cancelOptimizerSession(activeSessionId);
      toast.info("已发送取消指令");
      void queryClient.invalidateQueries({ queryKey: ["optimizer-sessions"] });
      void queryClient.invalidateQueries({ queryKey: ["optimizer-session-detail", activeSessionId] });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消失败");
    }
  };

  const handleUnseal = async () => {
    if (!activeSessionId) return;
    setUnsealing(true);
    try {
      const res = await unsealOptimizerHoldout(activeSessionId);
      if (res.passed) {
        toast.success("盲测通过，已签发只读候选参数包！");
      } else {
        toast.error(`盲测未达标已淘汰：${res.rejectReasons.join("；")}`);
      }
      await queryClient.invalidateQueries({ queryKey: ["optimizer-sessions"] });
      await queryClient.invalidateQueries({ queryKey: ["optimizer-session-detail", activeSessionId] });
      await queryClient.invalidateQueries({ queryKey: ["strategy-profiles"] });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "解封盲测失败");
    } finally {
      setUnsealing(false);
    }
  };

  const handleActivateProfile = async (profileId: string) => {
    setActivatingId(profileId);
    try {
      const res = await activateStrategyProfile(profileId);
      if (res.engineSynced) {
        toast.success(`已激活 S1 参数包：${profileId}`);
      } else {
        toast.warning(res.syncWarning || "参数包已落盘，但未实时通知引擎");
      }
      await queryClient.invalidateQueries({ queryKey: ["strategy-profiles"] });
      await queryClient.invalidateQueries({ queryKey: ["settings"] });
      await queryClient.invalidateQueries({ queryKey: ["drift-status"] });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "激活参数包失败");
    } finally {
      setActivatingId(null);
    }
  };

  const handleResetDrift = async () => {
    setResettingDrift(true);
    try {
      await resetDriftStatus();
      toast.success("已重置退化监控状态为 NORMAL");
      await queryClient.invalidateQueries({ queryKey: ["drift-status"] });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "重置失败");
    } finally {
      setResettingDrift(false);
    }
  };

  const kpiCards = useMemo(() => {
    const oos = best?.oosMetrics;
    const st = best?.stress;
    const nb = best?.neighborhood;
    return [
      {
        label: "高原综合分 J(θ)",
        val: best?.compositeScore !== null && best?.compositeScore !== undefined ? best.compositeScore.toFixed(3) : "--",
        sub: `中心 ${nb?.centerScore?.toFixed(3) ?? "--"} · 均值 ${nb?.neighborMeanScore?.toFixed(3) ?? "--"}`,
        cls: (best?.compositeScore ?? 0) > 0.15 ? "text-up" : "text-warn",
      },
      {
        label: "OOS 净收益 / 年化",
        val: oos ? `${oos.totalReturnPct >= 0 ? "+" : ""}${oos.totalReturnPct.toFixed(2)}%` : "--",
        sub: oos ? `年化 ${oos.annualizedReturnPct.toFixed(1)}% · PF ${oos.profitFactor.toFixed(2)}` : "--",
        cls: (oos?.totalReturnPct ?? 0) >= 0 ? "text-up" : "text-down",
      },
      {
        label: "OOS 最大回撤",
        val: oos ? `${oos.maxDrawdownPct.toFixed(2)}%` : "--",
        sub: "门禁红线 <= 18% (实盘 20%)",
        cls: (oos?.maxDrawdownPct ?? 100) <= 18 ? "text-up" : "text-down",
      },
      {
        label: "邻域高原达标率",
        val: nb?.neighborPositiveRatio !== undefined ? `${(nb.neighborPositiveRatio * 100).toFixed(1)}%` : "--",
        sub: `尖峰惩罚 ${nb?.spikePenalty?.toFixed(3) ?? "--"} (需 >=80%)`,
        cls: (nb?.neighborPositiveRatio ?? 0) >= 0.8 ? "text-up" : "text-down",
      },
      {
        label: "2x 滑点 / 去Top5%",
        val: st ? `${st.doubleSlippageReturnPct >= 0 ? "+" : ""}${st.doubleSlippageReturnPct.toFixed(1)}%` : "--",
        sub: st ? `去前5% ${st.withoutTop5PctTradesReturnPct >= 0 ? "+" : ""}${st.withoutTop5PctTradesReturnPct.toFixed(1)}%` : "--",
        cls: (st?.doubleSlippageReturnPct ?? -1) > 0 && (st?.withoutTop5PctTradesReturnPct ?? -1) > 0 ? "text-up" : "text-down",
      },
    ];
  }, [best]);

  return (
    <div className="flex h-full min-h-0 overflow-hidden bg-canvas">
      {/* 左侧控制与会话栏 */}
      <aside className="flex w-[300px] shrink-0 flex-col border-r border-line bg-panel overflow-y-auto">
        <div className="border-b border-line px-4 py-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-ink">
            <FlaskConical className="h-4 w-4 text-accent-soft" />
            AI 防过拟合优化中心
          </div>
          <p className="mt-0.5 text-[11px] text-muted">
            首期 s1_donchian（1h · 仅 4 维可调参数）
          </p>
        </div>

        <div className="space-y-3 border-b border-line p-4 text-xs">
          <div className="space-y-1">
            <label className="text-muted">标的池（≥3 个永续合约，逗号分隔）</label>
            <Input
              value={poolText}
              onChange={(e) => setPoolText(e.target.value)}
              className="font-mono text-[11px]"
              placeholder="ETHUSDT,SOLUSDT,..."
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div className="space-y-1">
              <label className="text-muted">历史回溯</label>
              <Select value={lookbackMonths} onValueChange={setLookbackMonths}>
                <SelectTrigger className="h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="12">12 个月</SelectItem>
                  <SelectItem value="18">18 个月</SelectItem>
                  <SelectItem value="24">24 个月</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <label className="text-muted">最大轮数</label>
              <NumberInput value={maxRounds} onValueChange={(v) => setMaxRounds(Math.max(1, Math.min(5, Math.round(Number(v) || 1))))} min={1} max={5} integer stepper />
            </div>
            <div className="space-y-1">
              <label className="text-muted">每轮 Trial</label>
              <NumberInput value={trialsPerRound} onValueChange={(v) => setTrialsPerRound(Math.max(8, Math.min(60, Math.round(Number(v) || 8))))} min={8} max={60} step={4} integer />
            </div>
            <div className="space-y-1">
              <label className="text-muted">OOS 笔数门槛</label>
              <NumberInput value={minOosTrades} onValueChange={(v) => setMinOosTrades(Math.max(20, Math.min(200, Math.round(Number(v) || 20))))} min={20} max={200} step={10} integer />
            </div>
            <div className="space-y-1">
              <label className="text-muted">IS 训练(天)</label>
              <NumberInput value={isDays} onValueChange={(v) => setIsDays(Math.max(30, Math.min(180, Math.round(Number(v) || 30))))} min={30} max={180} step={15} integer />
            </div>
            <div className="space-y-1">
              <label className="text-muted">OOS 验证(天)</label>
              <NumberInput value={oosDays} onValueChange={(v) => setOosDays(Math.max(14, Math.min(60, Math.round(Number(v) || 14))))} min={14} max={60} step={7} integer />
            </div>
            <div className="col-span-2 space-y-1">
              <label className="text-muted">回测初始本金 (USDT)</label>
              <NumberInput value={initialUsdt} onValueChange={(v) => setInitialUsdt(Math.max(100, Math.min(50000, Number(v) || 500)))} min={100} max={50000} step={100} />
            </div>
          </div>

          <div className="flex items-center justify-between pt-1">
            <span className="text-muted">启用 AI 证据诊断（收窄空间）</span>
            <Switch checked={useAi} onCheckedChange={setUseAi} />
          </div>
          <div className="flex items-center justify-between">
            <span className="text-muted">允许顺势做空</span>
            <Switch checked={enableShort} onCheckedChange={setEnableShort} />
          </div>

          {isRunning ? (
            <Button variant="destructive" className="w-full" size="sm" onClick={handleCancel}>
              <Square className="h-3.5 w-3.5" /> 取消运行中任务
            </Button>
          ) : (
            <Button className="w-full" size="sm" loading={starting} onClick={handleStart}>
              <Play className="h-3.5 w-3.5" /> 启动防过拟合优化
            </Button>
          )}
        </div>

        {/* 锁死风控不变量提示 */}
        <div className="border-b border-line p-4 text-[11px]">
          <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-warn">
            <Lock className="h-3.5 w-3.5" /> AI 不可修改的硬风控红线
          </div>
          <div className="num grid grid-cols-2 gap-y-1 text-muted">
            <span>杠杆：3x 逐仓</span>
            <span>单笔风险：2.0%</span>
            <span>单仓上限：0.8x</span>
            <span>并发上限：3 仓</span>
            <span>熔断：6% / 20%</span>
            <span>滑点下界：0.10%</span>
            <span>手续费：0.05%</span>
            <span>成交：次根开盘</span>
          </div>
        </div>

        {/* 历史会话列表 */}
        <div className="flex-1 p-3">
          <div className="mb-2 px-1 text-xs font-semibold text-muted">历史实验会话</div>
          <div className="space-y-1.5">
            {(sessionsQuery.data ?? []).map((s) => {
              const m = STATUS_BADGE[s.status] ?? { label: s.status, variant: "default" as const };
              const selected = s.sessionId === activeSessionId;
              return (
                <button
                  key={s.sessionId}
                  type="button"
                  onClick={() => setSelectedSessionId(s.sessionId)}
                  className={cn(
                    "w-full rounded border p-2.5 text-left transition-colors",
                    selected
                      ? "border-accent bg-accent/10"
                      : "border-line/70 bg-elevated/40 hover:bg-hover"
                  )}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="num truncate text-[11px] font-semibold text-ink">
                      {s.sessionId.replace(/^opt_/, "")}
                    </span>
                    <Badge variant={m.variant} className="shrink-0 text-[10px]">
                      {m.label}
                    </Badge>
                  </div>
                  <div className="num mt-1 flex items-center justify-between text-[10px] text-muted">
                    <span>{s.symbols.length} 币 · R{s.currentRound + 1}/{s.maxRounds}</span>
                    <span>J={s.bestScore !== null ? s.bestScore.toFixed(3) : "--"}</span>
                  </div>
                </button>
              );
            })}
            {!sessionsQuery.data?.length ? (
              <div className="px-1 py-4 text-center text-xs text-muted">暂无历史优化会话</div>
            ) : null}
          </div>
        </div>
      </aside>

      {/* 右侧主分析区 */}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* 顶部流水线与进度条 */}
        <header className="shrink-0 border-b border-line bg-panel px-5 py-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <h1 className="text-sm font-semibold text-ink">
                {detail ? detail.sessionId : "请选择或启动优化会话"}
              </h1>
              {statusMeta ? <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge> : null}
              {detail ? (
                <span className="num text-xs text-muted">
                  Dev {formatFullTime(detail.devStartMs).slice(0, 10)} ~{" "}
                  {formatFullTime(detail.devEndMs).slice(0, 10)} · Holdout{" "}
                  {detail.holdoutAudit?.status === "CONSUMED" ? "已消费" : "密封锁箱"}
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {detail ? (
                <Button
                  size="xs"
                  variant="secondary"
                  onClick={() =>
                    openAgentWithPrompt(
                      "请结合真实账本数据，全面审计当前优化会话的样本外表现、参数高原稳健性、压力测试结果、AI 历史校验记录和过拟合风险，并给出是否建议解封盲测或上实盘的评估。",
                      detail.sessionId
                    )
                  }
                >
                  <Bot className="h-3.5 w-3.5 text-accent-soft" /> AI 审计此会话
                </Button>
              ) : null}
              <div className="flex items-center gap-1.5">
              {PIPELINE_STEPS.map((label, idx) => (
                <div key={label} className="flex items-center gap-1.5">
                  <span
                    className={cn(
                      "rounded px-2 py-0.5 text-[11px]",
                      idx < curStep
                        ? "bg-up/15 text-up"
                        : idx === curStep
                          ? "bg-accent/20 text-accent-soft font-semibold"
                          : "bg-elevated text-muted"
                    )}
                  >
                    {label}
                  </span>
                  {idx < PIPELINE_STEPS.length - 1 ? (
                    <span className="text-muted/50 text-[10px]">→</span>
                  ) : null}
                </div>
              ))}
              </div>
            </div>
          </div>

          {liveProgress && liveProgress.sessionId === activeSessionId && liveProgress.status === "RUNNING" ? (
            <div className="mt-2.5 space-y-1">
              <div className="flex justify-between text-[11px] text-muted">
                <span>{liveProgress.stage}</span>
                <span className="num">{liveProgress.progress}%</span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded bg-elevated">
                <div
                  className="h-full bg-accent transition-all duration-300"
                  style={{ width: `${liveProgress.progress}%` }}
                />
              </div>
            </div>
          ) : null}
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto p-5 space-y-4">
          {/* KPI 栏 */}
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {kpiCards.map((c) => (
              <div key={c.label} className="rounded-md border border-line bg-panel px-3 py-2.5">
                <div className="text-[11px] text-muted">{c.label}</div>
                <div className={cn("num mt-1 text-lg font-semibold", c.cls)}>{c.val}</div>
                <div className="num mt-0.5 truncate text-[10px] text-muted">{c.sub}</div>
              </div>
            ))}
          </div>

          {/* 准入门禁计分卡 */}
          {detail?.gateResult?.checks?.length ? (
            <div className="rounded-md border border-line bg-panel p-3">
              <div className="mb-2 flex items-center gap-2 text-xs font-semibold text-ink">
                <ShieldCheck className={cn("h-4 w-4", detail.gateResult.passed ? "text-up" : "text-down")} />
                冷酷准入门禁（Promotion Gate）· 唯一决定能否解封盲测
              </div>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-6">
                {detail.gateResult.checks.map((ck) => (
                  <div
                    key={ck.name}
                    className={cn(
                      "rounded border px-2.5 py-1.5 text-[11px]",
                      ck.passed
                        ? "border-up/35 bg-up/5"
                        : "border-down/40 bg-down/10"
                    )}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate text-muted">{ck.name}</span>
                      {ck.passed ? (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-up" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 shrink-0 text-down" />
                      )}
                    </div>
                    <div className="num mt-0.5 font-semibold text-ink">{String(ck.actual)}</div>
                    <div className="num text-[10px] text-muted">要求 {ck.threshold}</div>
                  </div>
                ))}
              </div>
            </div>
          ) : null}

          {/* 核心分析 Tabs */}
          <Tabs defaultValue="wfa" className="space-y-3">
            <TabsList className="flex-wrap">
              <TabsTrigger value="wfa">WFA 净值与演进</TabsTrigger>
              <TabsTrigger value="plateau">参数高原热力图</TabsTrigger>
              <TabsTrigger value="attribution">行情/币种/成本归因</TabsTrigger>
              <TabsTrigger value="ai">AI 诊断与证据审计</TabsTrigger>
              <TabsTrigger value="worst">最差亏损单</TabsTrigger>
              <TabsTrigger value="vault">盲测锁箱与实盘退化</TabsTrigger>
            </TabsList>

            <TabsContent value="wfa">
              <WfaEvolutionCharts trial={best} rounds={detail?.rounds ?? []} />
            </TabsContent>

            <TabsContent value="plateau">
              <PlateauHeatmapCharts
                neighborhood={best?.neighborhood}
                trials={detail?.trials ?? []}
              />
            </TabsContent>

            <TabsContent value="attribution">
              <AttributionCharts
                regimes={best?.regimeAttribution ?? []}
                symbols={best?.symbolBreakdown ?? []}
                cost={best?.costBreakdown}
              />
            </TabsContent>

            <TabsContent value="ai">
              <AiAuditTimeline
                decisions={detail?.aiDecisions ?? []}
                rounds={detail?.rounds ?? []}
              />
            </TabsContent>

            <TabsContent value="worst">
              <div className="rounded-md border border-line bg-panel overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-elevated text-muted">
                    <tr>
                      <th className="px-3 py-2 font-medium">交易 ID</th>
                      <th className="px-3 py-2 font-medium">币种/方向</th>
                      <th className="px-3 py-2 font-medium">状态</th>
                      <th className="px-3 py-2 font-medium">入/出场价</th>
                      <th className="px-3 py-2 font-medium">持仓(h)</th>
                      <th className="px-3 py-2 font-medium">ATR% / ADX</th>
                      <th className="px-3 py-2 font-medium">滑点 / 资费</th>
                      <th className="px-3 py-2 font-medium">净盈亏(U)</th>
                      <th className="px-3 py-2 font-medium">原因</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line-subtle num">
                    {(detail?.worstTrades ?? []).map((t) => (
                      <tr key={t.trade_id}>
                        <td className="px-3 py-2 font-mono text-[11px] text-accent-soft">{t.trade_id}</td>
                        <td className="px-3 py-2">{t.symbol} · {t.side}</td>
                        <td className="px-3 py-2 text-muted">{t.regime}</td>
                        <td className="px-3 py-2">{t.entry_price} → {t.exit_price}</td>
                        <td className="px-3 py-2">{t.hold_hours.toFixed(1)}</td>
                        <td className="px-3 py-2">{t.entry_atr_pct.toFixed(2)}% / {t.entry_adx.toFixed(1)}</td>
                        <td className="px-3 py-2">{t.slippage_usdt.toFixed(2)} / {t.funding_usdt.toFixed(2)}</td>
                        <td className={cn("px-3 py-2 font-semibold", t.net_pnl < 0 ? "text-down" : "text-up")}>
                          {t.net_pnl.toFixed(2)}
                        </td>
                        <td className="px-3 py-2 font-sans text-muted">{t.exit_reason}</td>
                      </tr>
                    ))}
                    {!detail?.worstTrades?.length ? (
                      <tr>
                        <td colSpan={9} className="px-3 py-6 text-center font-sans text-muted">
                          暂无亏损交易切片
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </TabsContent>

            <TabsContent value="vault">
              <DriftAndHoldoutPanel
                detail={detail}
                profiles={profilesQuery.data ?? []}
                drift={driftQuery.data}
                unsealing={unsealing}
                activatingId={activatingId}
                resettingDrift={resettingDrift}
                onUnseal={handleUnseal}
                onActivateProfile={handleActivateProfile}
                onResetDrift={handleResetDrift}
              />
            </TabsContent>
          </Tabs>
        </div>
      </main>
    </div>
  );
}
