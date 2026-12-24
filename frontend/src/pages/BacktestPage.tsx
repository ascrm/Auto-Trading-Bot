import { useEffect, useMemo, useRef, useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import type { LogicalRange, MouseEventParams, Time } from "lightweight-charts";
import {
  BookOpen,
  ChevronLeft,
  ChevronRight,
  History,
  Play,
  Square,
} from "lucide-react";
import { toast } from "sonner";
import { z } from "zod";
import {
  cancelBacktest,
  fetchBacktestDetail,
  fetchBacktestHistory,
  fetchBacktestStrategies,
  runBacktest,
} from "@/api/endpoints";
import { BacktestCharts } from "@/components/charts/BacktestCharts";
import {
  KLineChart,
  type KLineChartHandle,
  type KLineIndicatorsState,
} from "@/components/charts/KLineChart";
import {
  SyncedEquityChart,
  type SyncedEquityChartHandle,
} from "@/components/charts/SyncedEquityChart";
import { VirtualDataTable } from "@/components/tables/VirtualDataTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { eventBus } from "@/services/eventBus";
import { useMarketStore } from "@/stores/useMarketStore";
import type {
  BacktestProgress,
  BacktestResult,
  BacktestTradeRecord,
} from "@/types/backtest";
import type { KLineInterval, MarketType } from "@/types/market";
import {
  formatFullTime,
  formatPct,
  formatPrice,
  formatQty,
  formatSignedUsdt,
  formatTime,
  formatUsdt,
  normalizeBinanceSymbol,
  pnlColorClass,
} from "@/utils/format";
import { cn } from "@/utils/cn";

const backtestFormSchema = z.object({
  strategy: z.enum(["s1_donchian", "s2_oi_funding"]),
  symbol: z.string().trim().min(3, "请输入交易对"),
  market: z.enum(["futures", "spot"]),
  timeframe: z.enum(["15m", "1h", "4h", "1d"]),
  limit: z.coerce.number().int().min(220, "至少 220 根 K 线").max(5000, "最多 5000 根"),
  days: z.coerce.number().int().min(2).max(28),
  initialUsdt: z.coerce.number().min(10, "初始资金至少 10 USDT"),
  feeRate: z.coerce.number().min(0).max(0.02),
  slippageRate: z.coerce.number().min(0).max(0.02),
  enableShort: z.boolean(),
  enable2a: z.boolean(),
  enable2b: z.boolean(),
});

type BacktestFormValues = z.infer<typeof backtestFormSchema>;

const TERM_GLOSSARY: Array<{ term: string; plain: string }> = [
  { term: "EMA200（200 周期指数均线）", plain: "把最近 200 根 K 线的收盘价算出一条“大趋势分界线”，越近的价格权重越大。价格在它上方偏多头，下方偏空头。" },
  { term: "DC20（唐奇安 20 周期通道）", plain: "过去 20 根已收盘 K 线里的最高价和最低价（不含当前这根）。突破上沿说明买盘把价格推创新高，跌破下沿说明卖盘压创新低。" },
  { term: "DC10（唐奇安 10 周期通道）", plain: "比 DC20 更灵敏的最近 10 根高低点。趋势走完、价格反向跌破 DC10 时，用来落袋止盈。" },
  { term: "VOL_MA20（20 周期成交量均线）", plain: "过去 20 根 K 线的平均成交量。突破时成交量要放大，过滤掉没人跟风的“假突破”。" },
  { term: "ADX14（趋势强度指标）", plain: "给“当前有没有单边趋势”打分（0~100）。大于 20 说明行情走得干脆，小于 20 多半在来回震荡，容易反复打损。" },
  { term: "ATR14（平均真实波幅）", plain: "衡量近 14 根 K 线平均晃多大幅度。波动大的币止损放宽点，波动小的币止损收紧点，避免被正常杂波扫出局。" },
  { term: "OI（未平仓合约量）", plain: "市场里还没平掉的合约总仓位。价格涨同时 OI 飙升 = 新钱涌入押注；高位横盘但 OI 下降 = 主力在偷偷撤退。" },
  { term: "5m 主动买卖比", plain: "5 分钟内直接吃单买入与吃单卖出的成交额比值。大于 1.3 说明买家急着抢筹，小于 0.8 说明卖家急着砸盘。" },
  { term: "资金费率与轧空", plain: "永续合约多空双方每 8 小时互付的“持仓利息”。费率为负时，空头要持续付钱给多头；一旦上涨，空头被逼平仓反买，会把价格推得更猛（轧空）。" },
  { term: "2R 分批止盈", plain: "假设你这笔单子最大愿意亏 10 USDT（1R）。当浮盈达到 20 USDT（2R）时先平一半落袋，再把剩下仓位的止损移到成本价，后面几乎立于不败之地。" },
  { term: "以损定仓", plain: "先决定“这单最多亏总资金的 1%~2%”，再反推该开多少数量。止损越远仓位越小，保证单次踩雷不会伤筋动骨。" },
  { term: "逐仓杠杆", plain: "每笔合约单独分配保证金，最坏情况只亏掉这一单的保证金，不会把账户里其他闲钱一起拖爆。" },
  { term: "Kill Switch（全局急停）", plain: "触发单日亏损上限或最大回撤上限，或人工点击右上角急停时，立即撤掉所有挂单、市价平仓并暂停策略自动开仓。" },
];

const FORM_FIELD_ROLES: Array<{ field: string; s1: string; s2: string }> = [
  {
    field: "市场（Market）",
    s1: "可选永续合约（futures）或现货（spot）。合约支持双向做多/做空与资金费率，现货只做多。",
    s2: "仅支持永续合约（futures），因为 OI 和资金费率都是合约市场独有数据。",
  },
  {
    field: "交易对（Symbol）",
    s1: "决定回测哪一只币的历史 K 线。可直接从自选列表挑选，也可手动输入如 SOLUSDT。",
    s2: "决定回测哪一只异动币的 K 线、OI 与主动买卖比。新币或冷门币历史 OI 可能较短。",
  },
  {
    field: "周期（Timeframe）",
    s1: "默认 1h（波段趋势）；改小（15m）信号变多但噪音也多，改大（4h）交易次数少但趋势更稳。",
    s2: "固定 15m，用来高频捕捉资金涌入与高位撤退的短线转折窗口。",
  },
  {
    field: "K线根数 / 回测天数",
    s1: "填 K 线根数（220~5000）。注意：前 200 根要给 EMA200 预热“热身”，真正产生交易的是第 201 根之后。",
    s2: "填回测天数（3/7/14/28 天）。系统自动拉取对应时长的 15m K 线及币安历史 OI / 主动买卖比。",
  },
  {
    field: "初始资金（USDT）",
    s1: "模拟账户起步本金，决定单笔以损定仓的可开仓位规模和净值曲线纵坐标起点。",
    s2: "同左，作为策略起步本金计算收益率、手续费与最大回撤金额。",
  },
  {
    field: "做空 / 2A / 2B 开关",
    s1: "勾选“允许做空”后，价格跌破 DC20 下沿且在 EMA200 下方时也会反向做空；取消则只做多。",
    s2: "2A 捕捉暴拉轧空做多，2B 捕捉暴涨后滞涨撤退做空；可单独开启检验各自表现。",
  },
];

function KpiCell({
  label,
  value,
  sub,
  className,
}: {
  label: string;
  value: string;
  sub?: string;
  className?: string;
}) {
  return (
    <div className="flex flex-col justify-between rounded border border-line bg-elevated px-2.5 py-2">
      <span className="text-[10px] text-muted">{label}</span>
      <span className={cn("num mt-0.5 text-sm font-semibold text-ink", className)}>
        {value}
      </span>
      {sub && <span className="num mt-0.5 text-[10px] text-muted">{sub}</span>}
    </div>
  );
}

export function BacktestPage() {
  const queryClient = useQueryClient();
  const watchlist = useMarketStore((s) => s.watchlist);

  const [panelCollapsed, setPanelCollapsed] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [progress, setProgress] = useState<BacktestProgress | null>(null);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [selectedTradeKey, setSelectedTradeKey] = useState<string | null>(null);

  const [indicators, setIndicators] = useState<KLineIndicatorsState>({
    ma: false,
    ema200: true,
    boll: false,
    dc20: true,
    volume: true,
    macd: false,
    showMarkers: true,
    showPriceLines: false,
  });

  const [klineHandle, setKlineHandle] = useState<KLineChartHandle | null>(null);
  const [equityHandle, setEquityHandle] = useState<SyncedEquityChartHandle | null>(null);
  const syncingRangeRef = useRef(false);
  const syncingCrosshairRef = useRef(false);

  const strategiesQuery = useQuery({
    queryKey: ["backtest-strategies"],
    queryFn: fetchBacktestStrategies,
  });

  const historyQuery = useQuery({
    queryKey: ["backtest-history"],
    queryFn: fetchBacktestHistory,
  });

  const form = useForm<BacktestFormValues>({
    resolver: zodResolver(backtestFormSchema),
    defaultValues: {
      strategy: "s1_donchian",
      symbol: "ETHUSDT",
      market: "futures",
      timeframe: "1h",
      limit: 720,
      days: 7,
      initialUsdt: 500,
      feeRate: 0.0005,
      slippageRate: 0.0003,
      enableShort: true,
      enable2a: true,
      enable2b: true,
    },
  });

  const watchStrategy = form.watch("strategy");
  const isS2 = watchStrategy === "s2_oi_funding";

  // 切换到策略二时自动锁定合约市场与 15m 周期
  useEffect(() => {
    if (isS2) {
      form.setValue("market", "futures");
      form.setValue("timeframe", "15m");
    }
  }, [isS2, form]);

  // 监听后端 WS 推送的回测进度
  useEffect(() => {
    return eventBus.on("backtest:progress", (evt) => {
      setProgress(evt);
      if (evt.status === "RUNNING") {
        setActiveJobId(evt.jobId);
      }
    });
  }, []);

  // K 线图与净值/回撤图双向严格同步（缩放、拖拽与十字光标联动，带防递归锁）
  useEffect(() => {
    if (!klineHandle || !equityHandle) return;
    const kChart = klineHandle.chart;
    const eChart = equityHandle.chart;

    const syncRange = (src: typeof kChart, dst: typeof kChart) => {
      if (syncingRangeRef.current) return;
      const range = src.timeScale().getVisibleRange();
      if (!range) return;
      syncingRangeRef.current = true;
      try {
        dst.timeScale().setVisibleRange(range);
      } catch {
        // 忽略时间范围暂无交集时的瞬态异常
      } finally {
        syncingRangeRef.current = false;
      }
    };

    const onKRange = (_r: LogicalRange | null) => syncRange(kChart, eChart);
    const onERange = (_r: LogicalRange | null) => syncRange(eChart, kChart);

    const onKCrosshair = (param: MouseEventParams<Time>) => {
      if (syncingCrosshairRef.current) return;
      syncingCrosshairRef.current = true;
      try {
        if (!param.time) {
          eChart.clearCrosshairPosition();
        } else {
          const val = result?.equityCurve.find(
            (pt) => Math.floor(pt.ts / 1000) === Number(param.time)
          )?.equity;
          if (val !== undefined) {
            eChart.setCrosshairPosition(val, param.time, equityHandle.equitySeries);
          }
        }
      } catch {
        // 忽略无效时间点
      } finally {
        syncingCrosshairRef.current = false;
      }
    };

    const onECrosshair = (param: MouseEventParams<Time>) => {
      if (syncingCrosshairRef.current) return;
      syncingCrosshairRef.current = true;
      try {
        if (!param.time) {
          kChart.clearCrosshairPosition();
        } else {
          const bar = result?.klines.find(
            (b) => Math.floor(b.ts / 1000) === Number(param.time)
          );
          if (bar) {
            kChart.setCrosshairPosition(bar.close, param.time, klineHandle.candleSeries);
          }
        }
      } catch {
        // 忽略无效时间点
      } finally {
        syncingCrosshairRef.current = false;
      }
    };

    kChart.timeScale().subscribeVisibleLogicalRangeChange(onKRange);
    eChart.timeScale().subscribeVisibleLogicalRangeChange(onERange);
    kChart.subscribeCrosshairMove(onKCrosshair);
    eChart.subscribeCrosshairMove(onECrosshair);

    return () => {
      kChart.timeScale().unsubscribeVisibleLogicalRangeChange(onKRange);
      eChart.timeScale().unsubscribeVisibleLogicalRangeChange(onERange);
      kChart.unsubscribeCrosshairMove(onKCrosshair);
      eChart.unsubscribeCrosshairMove(onECrosshair);
    };
  }, [klineHandle, equityHandle, result]);

  const handleSubmit = form.handleSubmit(async (values) => {
    setIsRunning(true);
    setSelectedTradeKey(null);
    setProgress({ jobId: "pending", progress: 5, stage: "正在提交回测任务", status: "RUNNING" });
    try {
      const payload = {
        strategy: values.strategy,
        symbol: normalizeBinanceSymbol(values.symbol),
        market: values.strategy === "s2_oi_funding" ? ("futures" as MarketType) : values.market,
        timeframe:
          values.strategy === "s2_oi_funding" ? ("15m" as KLineInterval) : values.timeframe,
        limit: values.limit,
        days: values.days,
        initialUsdt: values.initialUsdt,
        feeRate: values.feeRate,
        slippageRate: values.slippageRate,
        enableShort: values.enableShort,
        enable2a: values.enable2a,
        enable2b: values.enable2b,
      };
      const res = await runBacktest(payload);
      setResult(res);
      setActiveJobId(null);
      setProgress({ jobId: res.jobId, progress: 100, stage: "回测完成", status: res.status });
      void queryClient.invalidateQueries({ queryKey: ["backtest-history"] });
      toast.success(`回测完成：${res.metrics.tradeCount} 笔成交，总收益 ${formatPct(res.metrics.totalReturnPct)}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "回测失败";
      toast.error(msg);
      setProgress({ jobId: "", progress: 0, stage: msg, status: "FAILED" });
    } finally {
      setIsRunning(false);
    }
  });

  const handleCancel = async () => {
    if (!activeJobId || activeJobId === "pending") return;
    try {
      await cancelBacktest(activeJobId);
      toast.info("已发送取消回测指令");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消失败");
    }
  };

  const handleLoadHistory = async (runId: string) => {
    try {
      const detail = await fetchBacktestDetail(runId);
      setResult(detail);
      setSelectedTradeKey(null);
      toast.success(`已加载历史回测 #${runId.slice(0, 8)}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "加载历史失败");
    }
  };

  const tradeColumns = useMemo<ColumnDef<BacktestTradeRecord, unknown>[]>(
    () => [
      {
        accessorKey: "ts",
        header: "时间",
        size: 130,
        cell: ({ row }) => (
          <span className="num text-muted">{formatTime(row.original.ts, true)}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 100,
        cell: ({ row }) => {
          const s = row.original.side;
          const isLong = s.includes("LONG") || s === "BUY";
          return (
            <Badge variant={isLong ? "up" : "down"}>
              {s === "OPEN_LONG"
                ? "开多"
                : s === "OPEN_SHORT"
                  ? "开空"
                  : s === "CLOSE_LONG"
                    ? "平多"
                    : s === "CLOSE_SHORT"
                      ? "平空"
                      : s}
            </Badge>
          );
        },
      },
      {
        accessorKey: "price",
        header: "成交价 (USDT)",
        cell: ({ row }) => <span className="num">{formatPrice(row.original.price)}</span>,
      },
      {
        accessorKey: "amount",
        header: "数量",
        cell: ({ row }) => <span className="num">{formatQty(row.original.amount)}</span>,
      },
      {
        accessorKey: "cost",
        header: "成交额 (USDT)",
        cell: ({ row }) => <span className="num">{formatUsdt(row.original.cost)}</span>,
      },
      {
        accessorKey: "fee",
        header: "手续费 (USDT)",
        cell: ({ row }) => <span className="num text-muted">{formatUsdt(row.original.fee, 4)}</span>,
      },
      {
        accessorKey: "pnl",
        header: "净盈亏 (USDT)",
        cell: ({ row }) =>
          row.original.pnl === null ? (
            <span className="text-muted">--</span>
          ) : (
            <span className={cn("num font-medium", pnlColorClass(row.original.pnl))}>
              {formatSignedUsdt(row.original.pnl)}
            </span>
          ),
      },
      {
        accessorKey: "reason",
        header: "原因",
        cell: ({ row }) => (
          <span className="text-muted" title={row.original.reason}>
            {row.original.reason || "--"}
          </span>
        ),
      },
    ],
    []
  );

  const activeStrategyMeta = strategiesQuery.data?.find((s) => s.id === watchStrategy);
  const metrics = result?.metrics;
  const chartSymbol = normalizeBinanceSymbol(
    (result?.config.symbol as string | undefined) ?? form.getValues("symbol")
  );
  const chartInterval = ((result?.config.timeframe as KLineInterval | undefined) ??
    form.getValues("timeframe")) as KLineInterval;

  return (
    <div className="flex h-[calc(100vh-44px)] min-h-0 overflow-hidden bg-canvas">
      {/* 左侧可折叠参数面板 */}
      <aside
        className={cn(
          "relative flex shrink-0 flex-col border-r border-line bg-panel transition-[width] duration-150",
          panelCollapsed ? "w-10" : "w-[300px]"
        )}
      >
        <div className="flex h-10 items-center justify-between border-b border-line px-2.5">
          {!panelCollapsed && (
            <span className="text-xs font-semibold text-ink">回测参数</span>
          )}
          <Button
            size="icon"
            variant="ghost"
            onClick={() => setPanelCollapsed((v) => !v)}
            title={panelCollapsed ? "展开参数面板" : "折叠参数面板"}
          >
            {panelCollapsed ? (
              <ChevronRight className="h-4 w-4" />
            ) : (
              <ChevronLeft className="h-4 w-4" />
            )}
          </Button>
        </div>

        {!panelCollapsed && (
          <div className="flex-1 overflow-y-auto p-3">
            <form onSubmit={handleSubmit} className="space-y-3">
              {/* 策略选择（严格 2 个主策略）+ 策略核心弹窗入口 */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <label className="text-[11px] font-medium text-muted">交易策略</label>
                  <button
                    type="button"
                    onClick={() => setGuideOpen(true)}
                    className="inline-flex items-center gap-1 rounded border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-[10px] font-medium text-[#7fa4ff] hover:bg-accent/20"
                  >
                    <BookOpen className="h-3 w-3" />
                    策略核心
                  </button>
                </div>
                <Controller
                  control={form.control}
                  name="strategy"
                  render={({ field }) => (
                    <Select value={field.value} onValueChange={field.onChange}>
                      <SelectTrigger>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="s1_donchian">
                          策略一 · 唐奇安通道突破 (1h)
                        </SelectItem>
                        <SelectItem value="s2_oi_funding">
                          策略二 · OI+资金费率异动 (15m)
                        </SelectItem>
                      </SelectContent>
                    </Select>
                  )}
                />
                {activeStrategyMeta && (
                  <p className="text-[11px] leading-relaxed text-muted">
                    {activeStrategyMeta.summary}
                  </p>
                )}
              </div>

              {/* 交易对（自选快速切换 + 自定义输入） */}
              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-muted">交易对</label>
                <div className="flex flex-wrap gap-1">
                  {watchlist.map((item) => {
                    const sym = normalizeBinanceSymbol(item.symbol);
                    const active = normalizeBinanceSymbol(form.watch("symbol")) === sym;
                    return (
                      <button
                        key={sym}
                        type="button"
                        onClick={() => form.setValue("symbol", sym)}
                        className={cn(
                          "rounded border px-1.5 py-0.5 text-[10px] transition-colors",
                          active
                            ? "border-accent bg-accent/20 text-ink"
                            : "border-line bg-canvas text-muted hover:text-ink"
                        )}
                      >
                        {sym.replace("USDT", "")}
                      </button>
                    );
                  })}
                </div>
                <Input
                  placeholder="例如 ETHUSDT"
                  className="num uppercase"
                  {...form.register("symbol")}
                />
                {form.formState.errors.symbol && (
                  <p className="text-[10px] text-down">
                    {form.formState.errors.symbol.message}
                  </p>
                )}
              </div>

              {/* 市场与周期 */}
              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-muted">市场</label>
                  <Controller
                    control={form.control}
                    name="market"
                    render={({ field }) => (
                      <Select
                        value={field.value}
                        onValueChange={field.onChange}
                        disabled={isS2}
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="futures">永续合约</SelectItem>
                          <SelectItem value="spot">现货市场</SelectItem>
                        </SelectContent>
                      </Select>
                    )}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-muted">周期</label>
                  <Controller
                    control={form.control}
                    name="timeframe"
                    render={({ field }) => (
                      <Select
                        value={field.value}
                        onValueChange={field.onChange}
                        disabled={isS2}
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="15m">15m</SelectItem>
                          <SelectItem value="1h">1h</SelectItem>
                          <SelectItem value="4h">4h</SelectItem>
                          <SelectItem value="1d">1d</SelectItem>
                        </SelectContent>
                      </Select>
                    )}
                  />
                </div>
              </div>

              {/* 策略专属参数 */}
              {isS2 ? (
                <div className="space-y-2 rounded border border-line bg-canvas p-2.5">
                  <div className="space-y-1">
                    <label className="text-[11px] font-medium text-muted">
                      回测天数（15m 合约 + 历史 OI）
                    </label>
                    <Controller
                      control={form.control}
                      name="days"
                      render={({ field }) => (
                        <Select
                          value={String(field.value)}
                          onValueChange={(v) => field.onChange(Number(v))}
                        >
                          <SelectTrigger>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="3">近 3 天</SelectItem>
                            <SelectItem value="7">近 7 天</SelectItem>
                            <SelectItem value="14">近 14 天</SelectItem>
                            <SelectItem value="28">近 28 天</SelectItem>
                          </SelectContent>
                        </Select>
                      )}
                    />
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] text-ink">2A 轧空加速做多</span>
                    <Controller
                      control={form.control}
                      name="enable2a"
                      render={({ field }) => (
                        <Switch
                          checked={field.value}
                          onCheckedChange={field.onChange}
                        />
                      )}
                    />
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] text-ink">2B 滞涨撤退做空</span>
                    <Controller
                      control={form.control}
                      name="enable2b"
                      render={({ field }) => (
                        <Switch
                          checked={field.value}
                          onCheckedChange={field.onChange}
                        />
                      )}
                    />
                  </div>
                </div>
              ) : (
                <div className="space-y-2 rounded border border-line bg-canvas p-2.5">
                  <div className="space-y-1">
                    <label className="text-[11px] font-medium text-muted">
                      K 线根数（前 200 根用于 EMA200 预热）
                    </label>
                    <Input
                      type="number"
                      className="num"
                      min={220}
                      max={5000}
                      {...form.register("limit")}
                    />
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] text-ink">允许顺势做空</span>
                    <Controller
                      control={form.control}
                      name="enableShort"
                      render={({ field }) => (
                        <Switch
                          checked={field.value}
                          onCheckedChange={field.onChange}
                        />
                      )}
                    />
                  </div>
                </div>
              )}

              {/* 资金与成本 */}
              <div className="space-y-1">
                <label className="text-[11px] font-medium text-muted">
                  初始资金（USDT）
                </label>
                <div className="relative">
                  <Input
                    type="number"
                    step="10"
                    className="num pr-12"
                    {...form.register("initialUsdt")}
                  />
                  <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-[10px] text-muted">
                    USDT
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-muted">手续费率</label>
                  <Input
                    type="number"
                    step="0.0001"
                    className="num"
                    {...form.register("feeRate")}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-muted">滑点率</label>
                  <Input
                    type="number"
                    step="0.0001"
                    className="num"
                    {...form.register("slippageRate")}
                  />
                </div>
              </div>

              {/* 运行 / 取消 + 进度条 */}
              <div className="flex gap-2 pt-1">
                <Button
                  type="submit"
                  className="flex-1"
                  disabled={isRunning}
                >
                  <Play className="h-3.5 w-3.5" />
                  {isRunning ? "回测计算中..." : "开始回测"}
                </Button>
                {isRunning && activeJobId && activeJobId !== "pending" && (
                  <Button
                    type="button"
                    variant="danger"
                    size="icon"
                    onClick={handleCancel}
                    title="取消回测"
                  >
                    <Square className="h-3.5 w-3.5" />
                  </Button>
                )}
              </div>

              {progress && (isRunning || progress.status === "FAILED") && (
                <div className="space-y-1 rounded border border-line bg-canvas p-2">
                  <div className="flex items-center justify-between text-[10px]">
                    <span
                      className={
                        progress.status === "FAILED" ? "text-down" : "text-muted"
                      }
                    >
                      {progress.stage}
                    </span>
                    <span className="num text-ink">{Math.round(progress.progress)}%</span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded bg-elevated">
                    <div
                      className={cn(
                        "h-full transition-all duration-150",
                        progress.status === "FAILED" ? "bg-down" : "bg-accent"
                      )}
                      style={{ width: `${Math.min(100, Math.max(0, progress.progress))}%` }}
                    />
                  </div>
                </div>
              )}
            </form>

            {/* 历史回测列表 */}
            <div className="mt-5 border-t border-line pt-3">
              <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium text-muted">
                <History className="h-3.5 w-3.5" />
                历史回测记录
              </div>
              <div className="space-y-1.5">
                {historyQuery.data?.length ? (
                  historyQuery.data.slice(0, 12).map((item) => (
                    <button
                      key={item.runId}
                      type="button"
                      onClick={() => handleLoadHistory(item.runId)}
                      className={cn(
                        "flex w-full flex-col gap-0.5 rounded border px-2 py-1.5 text-left transition-colors",
                        result?.runId === item.runId
                          ? "border-accent bg-accent/10"
                          : "border-line bg-canvas hover:bg-hover"
                      )}
                    >
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="font-medium text-ink">
                          {item.symbol} · {item.timeframe}
                        </span>
                        <span
                          className={cn(
                            "num font-semibold",
                            pnlColorClass(item.metrics.totalReturnPct)
                          )}
                        >
                          {formatPct(item.metrics.totalReturnPct)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between text-[10px] text-muted">
                        <span>
                          {item.strategy === "s1_donchian" ? "策略一" : "策略二"} ·{" "}
                          {item.metrics.tradeCount}笔
                        </span>
                        <span className="num">{formatTime(item.createdAtTs)}</span>
                      </div>
                    </button>
                  ))
                ) : (
                  <p className="py-3 text-center text-[11px] text-muted">暂无历史回测</p>
                )}
              </div>
            </div>
          </div>
        )}
      </aside>

      {/* 右侧主分析区 */}
      <main className="flex min-w-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3">
        {!result ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 rounded border border-dashed border-line bg-panel/50 p-8 text-center">
            <p className="text-sm font-medium text-ink">尚未执行回测</p>
            <p className="max-w-md text-xs text-muted">
              在左侧选择交易策略、币种与初始资金（USDT），点击「开始回测」。可点击「策略核心」查看通俗易懂的指标与参数说明，回测完成后支持净值曲线动态生成与 K 线联动复盘。
            </p>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setGuideOpen(true)}>
                <BookOpen className="h-3.5 w-3.5" />
                查看策略核心
              </Button>
            </div>
          </div>
        ) : (
          <>
            {/* 9 格核心 KPI 条 */}
            {metrics && (
              <div className="space-y-1.5">
                <div className="grid grid-cols-3 gap-2 xl:grid-cols-9">
                  <KpiCell
                    label="总收益率"
                    value={formatPct(metrics.totalReturnPct)}
                    sub={`期末 ${formatUsdt(metrics.finalEquity)} USDT`}
                    className={pnlColorClass(metrics.totalReturnPct)}
                  />
                  <KpiCell
                    label="年化收益率"
                    value={formatPct(metrics.annualizedReturnPct)}
                    className={pnlColorClass(metrics.annualizedReturnPct)}
                  />
                  <KpiCell
                    label="买入持有基准"
                    value={formatPct(metrics.buyAndHoldPct)}
                    className={pnlColorClass(metrics.buyAndHoldPct)}
                  />
                  <KpiCell
                    label="最大回撤"
                    value={formatPct(-Math.abs(metrics.maxDrawdownPct), 2, false)}
                    className="text-down"
                  />
                  <KpiCell label="夏普比率" value={metrics.sharpeRatio.toFixed(2)} />
                  <KpiCell label="索提诺比率" value={metrics.sortinoRatio.toFixed(2)} />
                  <KpiCell
                    label="胜率"
                    value={formatPct(metrics.winRatePct, 1, false)}
                    sub={`${metrics.winTrades}胜 / ${metrics.lossTrades}负`}
                  />
                  <KpiCell
                    label="盈亏比 (PF)"
                    value={metrics.profitFactor.toFixed(2)}
                    sub={`连亏最多 ${metrics.maxConsecutiveLosses}`}
                  />
                  <KpiCell
                    label="交易笔数"
                    value={`${metrics.tradeCount}`}
                    sub={`平仓 ${metrics.closedTrades} 笔`}
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-panel px-3 py-1.5 text-[11px] text-muted">
                  <div className="flex flex-wrap items-center gap-3 num">
                    <span>
                      本金 <strong className="text-ink">{formatUsdt(metrics.initialUsdt)} USDT</strong>
                    </span>
                    <span>
                      手续费 <strong className="text-ink">{formatUsdt(metrics.totalFees, 4)} USDT</strong>
                    </span>
                    <span>
                      滑点损耗 <strong className="text-ink">{formatUsdt(metrics.slippageLoss, 4)} USDT</strong>
                    </span>
                    <span>
                      资金费盈亏{" "}
                      <strong className={pnlColorClass(metrics.fundingPnl)}>
                        {formatSignedUsdt(metrics.fundingPnl, 4)} USDT
                      </strong>
                    </span>
                    <span>K 线 {metrics.barCount} 根</span>
                    <span>
                      {metrics.startTime} ~ {metrics.endTime}
                    </span>
                  </div>
                  {result.note && (
                    <Badge variant="warn">{result.note}</Badge>
                  )}
                </div>
              </div>
            )}

            {/* 上下严格联动的 K 线图与净值/水下回撤图 */}
            <div className="overflow-hidden rounded border border-line bg-panel">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-elevated px-3 py-1.5 text-[11px]">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-ink">
                    {chartSymbol} · {chartInterval}
                  </span>
                  <span className="text-muted">与下方净值曲线双向联动（缩放 / 拖拽 / 十字光标）</span>
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  {(
                    [
                      ["ema200", "EMA200"],
                      ["dc20", "DC20"],
                      ["ma", "MA"],
                      ["boll", "BOLL"],
                      ["volume", "VOL"],
                      ["showMarkers", "买卖点"],
                    ] as const
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() =>
                        setIndicators((prev) => ({ ...prev, [key]: !prev[key] }))
                      }
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[10px] border transition-colors",
                        indicators[key]
                          ? "border-accent bg-accent/15 text-ink"
                          : "border-transparent text-muted hover:text-ink"
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="h-[310px] w-full border-b border-line">
                <KLineChart
                  symbol={chartSymbol}
                  interval={chartInterval}
                  bars={result.klines}
                  indicators={indicators}
                  markers={result.markers}
                  live={false}
                  onChartReady={setKlineHandle}
                />
              </div>

              <div className="h-[255px] w-full">
                <SyncedEquityChart
                  equityCurve={result.equityCurve}
                  drawdownCurve={result.drawdownCurve}
                  initialUsdt={result.metrics.initialUsdt}
                  replayKey={result.runId}
                  onChartReady={setEquityHandle}
                />
              </div>
            </div>

            {/* ECharts 3 Tab 诊断图 */}
            <BacktestCharts
              monthlyReturns={result.monthlyReturns}
              pnlDistribution={result.pnlDistribution}
              holdingScatter={result.holdingScatter}
            />

            {/* 虚拟滚动成交明细表（点击行双向聚焦图表） */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[11px] text-muted">
                <span>
                  成交明细（共 <strong className="num text-ink">{result.trades.length}</strong>{" "}
                  笔 · 点击任意行在上方双图中定位该时刻）
                </span>
                {selectedTradeKey && (
                  <span className="num">
                    当前聚焦:{" "}
                    {formatFullTime(
                      result.trades.find(
                        (t, idx) => `${t.ts}-${idx}` === selectedTradeKey
                      )?.ts
                    )}
                  </span>
                )}
              </div>
              <VirtualDataTable
                data={result.trades}
                columns={tradeColumns}
                heightClassName="h-[300px]"
                getRowKey={(row, idx) => `${row.ts}-${idx}`}
                selectedRowKey={selectedTradeKey}
                onRowClick={(row, idx) => {
                  setSelectedTradeKey(`${row.ts}-${idx}`);
                  klineHandle?.focusRange(row.ts, row.ts);
                  equityHandle?.focusRange(row.ts, row.ts);
                }}
                emptyText="本次回测区间未触发交易信号"
              />
            </div>
          </>
        )}
      </main>

      {/* 「策略核心」通俗白话解释弹窗 */}
      <Dialog open={guideOpen} onOpenChange={setGuideOpen}>
        <DialogContent className="max-h-[85vh] w-[min(94vw,760px)] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>策略核心说明（通俗版）</DialogTitle>
            <DialogDescription>
              所有专有名词、指标与表单字段的作用都用白话说明，方便快速理解回测逻辑。
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 text-xs">
            <section className="grid gap-2 md:grid-cols-2">
              <div className="rounded border border-line bg-canvas p-3">
                <div className="mb-1 flex items-center gap-1.5 font-semibold text-ink">
                  <Badge variant="accent">策略一</Badge>
                  唐奇安通道突破 (1h)
                </div>
                <p className="leading-relaxed text-muted">
                  核心思路：<strong className="text-ink">顺大势、做突破、截亏损、让利润奔跑</strong>。
                  只有价格站在长期均线（EMA200）同侧、趋势有劲（ADX14 &gt; 20）且放量冲破前 20 根高低点（DC20）才入场；出场用更灵敏的 DC10 加波动止损动态跟踪，不猜顶也不死扛。
                </p>
              </div>
              <div className="rounded border border-line bg-canvas p-3">
                <div className="mb-1 flex items-center gap-1.5 font-semibold text-ink">
                  <Badge variant="warn">策略二</Badge>
                  OI + 资金费率异动 (15m)
                </div>
                <p className="leading-relaxed text-muted">
                  核心思路：<strong className="text-ink">看钱往哪边急着跑</strong>。
                  2A 在资金涌入（OI 飙升）、买盘凶猛（5m 主动买卖比高）时顺势追轧空；2B 在币价暴涨后出现滞涨、OI 回落（主力撤退）且卖盘压制时做空，并配合 2R 分批止盈。
                </p>
              </div>
            </section>

            <section className="space-y-2">
              <h4 className="font-semibold text-ink">每个表单字段在策略里起什么作用？</h4>
              <div className="overflow-hidden rounded border border-line">
                <table className="w-full border-collapse text-left text-[11px]">
                  <thead className="bg-elevated text-muted">
                    <tr>
                      <th className="w-32 px-2.5 py-2 font-medium">表单项</th>
                      <th className="px-2.5 py-2 font-medium">策略一中的作用</th>
                      <th className="px-2.5 py-2 font-medium">策略二中的作用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {FORM_FIELD_ROLES.map((item) => (
                      <tr key={item.field} className="border-t border-line/70">
                        <td className="px-2.5 py-2 font-medium text-ink">{item.field}</td>
                        <td className="px-2.5 py-2 text-muted leading-relaxed">{item.s1}</td>
                        <td className="px-2.5 py-2 text-muted leading-relaxed">{item.s2}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="space-y-2">
              <h4 className="font-semibold text-ink">专有名词与指标白话词典</h4>
              <div className="grid gap-2 md:grid-cols-2">
                {TERM_GLOSSARY.map((item) => (
                  <div
                    key={item.term}
                    className="rounded border border-line bg-canvas px-3 py-2"
                  >
                    <div className="font-medium text-ink">{item.term}</div>
                    <p className="mt-1 text-[11px] leading-relaxed text-muted">
                      {item.plain}
                    </p>
                  </div>
                ))}
              </div>
            </section>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
