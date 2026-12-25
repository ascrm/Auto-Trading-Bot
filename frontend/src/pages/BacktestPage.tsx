import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Controller, useForm, type FieldErrors } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import type { LogicalRange, MouseEventParams, Time } from "lightweight-charts";
import {
  AlertTriangle,
  BarChart3,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  Maximize2,
  Play,
  RotateCcw,
  Square,
  X,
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
import { BacktestHistoryDrawer } from "@/components/backtest/BacktestHistoryDrawer";
import {
  BACKTEST_STRATEGY_META,
  getBacktestStrategyName,
  normalizeBacktestStrategyId,
  resolveS2SubFlags,
  type BacktestStrategyId,
  type S1RangeMode,
} from "@/components/backtest/strategyMeta";
import {
  BacktestCharts,
  type BacktestDiagnosticTab,
} from "@/components/charts/BacktestCharts";
import {
  KLineChart,
  type KLineChartHandle,
  type KLineIndicatorsState,
} from "@/components/charts/KLineChart";
import {
  SyncedEquityChart,
  type SyncedEquityChartHandle,
  type SyncedEquityReplayState,
} from "@/components/charts/SyncedEquityChart";
import { WatchlistSymbolSelect } from "@/components/market/WatchlistSymbolSelect";
import { VirtualDataTable } from "@/components/tables/VirtualDataTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DateRangePicker } from "@/components/ui/date-picker";
import { NumberInput } from "@/components/ui/number-input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { eventBus } from "@/services/eventBus";
import { useBacktestStore } from "@/stores/useBacktestStore";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type {
  BacktestHistoryItem,
  BacktestProgress,
  BacktestTradeRecord,
} from "@/types/backtest";
import type { KLineInterval, MarketType } from "@/types/market";
import { cn } from "@/utils/cn";
import { INTERVAL_MS_MAP } from "@/utils/constants";
import {
  formatFullTime,
  formatOrderSide,
  formatPct,
  formatPrice,
  formatQty,
  formatSignedUsdt,
  formatTime,
  formatUsdt,
  normalizeBinanceSymbol,
  pnlColorClass,
} from "@/utils/format";
import { toDec } from "@/utils/math";

type BottomTab = "trades" | BacktestDiagnosticTab;
type S1Timeframe = "15m" | "1h" | "4h" | "1d";

const DEFAULT_BT_INDICATORS: KLineIndicatorsState = {
  ma: false,
  ema200: true,
  boll: false,
  dc20: true,
  volume: false,
  macd: false,
  showMarkers: true,
  showPriceLines: false,
};

const INDICATOR_OPTIONS: Array<{
  title: string;
  items: Array<{ key: keyof KLineIndicatorsState; label: string }>;
}> = [
  {
    title: "主图叠加",
    items: [
      { key: "ema200", label: "EMA200" },
      { key: "dc20", label: "DC20" },
      { key: "ma", label: "MA" },
      { key: "boll", label: "BOLL" },
    ],
  },
  {
    title: "副图指标",
    items: [
      { key: "volume", label: "VOL" },
      { key: "macd", label: "MACD" },
    ],
  },
  {
    title: "交易图层",
    items: [{ key: "showMarkers", label: "买卖点" }],
  },
];

const S1_RANGE_DAYS: Record<"7d" | "30d" | "90d", number> = {
  "7d": 7,
  "30d": 30,
  "90d": 90,
};

const ADVANCED_FIELD_KEYS: Array<keyof BacktestFormValues> = [
  "initialUsdt",
  "feeRatePct",
  "slippageRatePct",
  "enable2a",
  "enable2b",
];

const backtestFormSchema = z
  .object({
    strategy: z.enum(["s1_donchian", "s2_oi_funding"]),
    symbol: z.string().trim().min(3, "请从自选池中选择有效交易对"),
    market: z.enum(["futures", "spot"]),
    timeframe: z.enum(["15m", "1h", "4h", "1d"]),
    limit: z.coerce
      .number({ invalid_type_error: "请输入有效数字" })
      .int("K 线根数须为整数")
      .min(220, "K 线根数须在 220–5000 之间")
      .max(5000, "K 线根数须在 220–5000 之间"),
    days: z.coerce
      .number({ invalid_type_error: "请输入有效数字" })
      .int("回测天数须为整数")
      .min(2, "回测天数须在 2–28 之间")
      .max(28, "回测天数须在 2–28 之间"),
    initialUsdt: z.coerce
      .number({ invalid_type_error: "请输入有效金额" })
      .min(10, "初始资金至少 10 USDT"),
    feeRatePct: z.coerce
      .number({ invalid_type_error: "请输入有效数字" })
      .min(0, "手续费率须在 0–2% 之间")
      .max(2, "手续费率须在 0–2% 之间"),
    slippageRatePct: z.coerce
      .number({ invalid_type_error: "请输入有效数字" })
      .min(0, "滑点率须在 0–2% 之间")
      .max(2, "滑点率须在 0–2% 之间"),
    enableShort: z.boolean(),
    enable2a: z.boolean(),
    enable2b: z.boolean(),
    startDate: z.string().optional(),
    endDate: z.string().optional(),
  })
  .superRefine((data, ctx) => {
    const wlItems = useWatchlistStore.getState().items;
    const normSym = normalizeBinanceSymbol(data.symbol);
    const effectiveMarket: MarketType =
      data.strategy === "s2_oi_funding" ? "futures" : data.market;
    const hit = wlItems.some(
      (item) =>
        normalizeBinanceSymbol(item.symbol) === normSym &&
        item.market === effectiveMarket
    );
    if (!hit) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["symbol"],
        message:
          data.strategy === "s2_oi_funding"
            ? "仅限选择自选池中的永续合约币种"
            : "仅限选择自选池中的币种，请先前往盘面添加自选",
      });
    }
    if (data.strategy === "s2_oi_funding" && !data.enable2a && !data.enable2b) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["enable2a"],
        message: "请至少开启一个交易方向",
      });
    }
  });

type BacktestFormValues = z.infer<typeof backtestFormSchema>;

function tradeRowKey(row: BacktestTradeRecord, index: number): string {
  return `${row.ts}-${row.side}-${row.price}-${row.amount}-${index}`;
}

function KpiCard({
  label,
  value,
  sub,
  valueClassName,
  title,
}: {
  label: string;
  value: string;
  sub: string;
  valueClassName?: string;
  title?: string;
}) {
  return (
    <div
      title={title}
      className="flex flex-col justify-start rounded-md border border-line/70 bg-panel px-3 py-2.5"
    >
      <span className="truncate text-[11px] text-muted">{label}</span>
      <span
        className={cn(
          "num mt-1 whitespace-nowrap text-[18px] font-semibold leading-tight text-ink",
          valueClassName
        )}
      >
        {value}
      </span>
      <span className="num mt-1 truncate text-[11px] text-muted">{sub}</span>
    </div>
  );
}

export function BacktestPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const watchlist = useWatchlistStore((s) => s.items);
  const watchlistHydrated = useWatchlistStore((s) => s.hydrated);

  const result = useBacktestStore((s) => s.result);
  const selectedTradeKey = useBacktestStore((s) => s.selectedTradeKey);
  const selectedTradeTs = useBacktestStore((s) => s.selectedTradeTs);
  const lastConfig = useBacktestStore((s) => s.lastConfig);
  const advancedOpen = useBacktestStore((s) => s.advancedOpen);
  const panelCollapsed = useBacktestStore((s) => s.panelCollapsed);
  const s1RangeMode = useBacktestStore((s) => s.s1RangeMode);
  const storedStartDate = useBacktestStore((s) => s.startDate);
  const storedEndDate = useBacktestStore((s) => s.endDate);

  const setResult = useBacktestStore((s) => s.setResult);
  const setSelectedTrade = useBacktestStore((s) => s.setSelectedTrade);
  const setLastConfig = useBacktestStore((s) => s.setLastConfig);
  const setAdvancedOpen = useBacktestStore((s) => s.setAdvancedOpen);
  const setPanelCollapsed = useBacktestStore((s) => s.setPanelCollapsed);
  const setRangeDraft = useBacktestStore((s) => s.setRangeDraft);

  const [historyOpen, setHistoryOpen] = useState(false);
  const [bottomTab, setBottomTab] = useState<BottomTab>("trades");
  const [isRunning, setIsRunning] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [progress, setProgress] = useState<BacktestProgress | null>(null);
  const [indicators, setIndicators] = useState<KLineIndicatorsState>(DEFAULT_BT_INDICATORS);

  const [klineHandle, setKlineHandle] = useState<KLineChartHandle | null>(null);
  const [equityHandle, setEquityHandle] = useState<SyncedEquityChartHandle | null>(null);
  const [replayState, setReplayState] = useState<SyncedEquityReplayState>({
    replaying: false,
    pct: 0,
    canReplay: false,
  });
  const syncingRangeRef = useRef(false);
  const syncingCrosshairRef = useRef(false);
  const isReplayingRef = useRef(false);
  const handleReplayStateChange = useCallback((next: SyncedEquityReplayState) => {
    isReplayingRef.current = next.replaying;
    setReplayState(next);
  }, []);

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
      strategy:
        lastConfig?.strategy === "s2_oi_funding" ? "s2_oi_funding" : "s1_donchian",
      symbol: (lastConfig?.symbol as string | undefined) ?? "ETHUSDT",
      market: (lastConfig?.market as MarketType | undefined) ?? "futures",
      timeframe:
        lastConfig?.timeframe === "15m" ||
        lastConfig?.timeframe === "1h" ||
        lastConfig?.timeframe === "4h" ||
        lastConfig?.timeframe === "1d"
          ? lastConfig.timeframe
          : "1h",
      limit: lastConfig?.limit ?? 720,
      days: lastConfig?.days ?? 7,
      initialUsdt: lastConfig?.initialUsdt ?? 500,
      feeRatePct: Number(toDec(lastConfig?.feeRate ?? 0.0005).mul(100).toFixed(4)),
      slippageRatePct: Number(toDec(lastConfig?.slippageRate ?? 0.0003).mul(100).toFixed(4)),
      enableShort: lastConfig?.enableShort ?? true,
      enable2a: lastConfig?.enable2a ?? true,
      enable2b: lastConfig?.enable2b ?? true,
      startDate: storedStartDate,
      endDate: storedEndDate,
    },
  });

  const watchStrategy = form.watch("strategy");
  const watchSymbol = form.watch("symbol");
  const watchMarket = form.watch("market");
  const watchInitialUsdt = form.watch("initialUsdt");
  const watchFeeRatePct = form.watch("feeRatePct");
  const watchSlippageRatePct = form.watch("slippageRatePct");
  const watchEnableShort = form.watch("enableShort");
  const watchEnable2a = form.watch("enable2a");
  const watchEnable2b = form.watch("enable2b");
  const watchStartDate = form.watch("startDate") ?? "";
  const watchEndDate = form.watch("endDate") ?? "";

  const isS2 = watchStrategy === "s2_oi_funding";

  const s1TimeframeOptions = useMemo<S1Timeframe[]>(() => {
    const allowed: S1Timeframe[] = ["15m", "1h", "4h", "1d"];
    const schema = strategiesQuery.data?.find((s) => s.id === "s1_donchian")?.paramsSchema;
    const tfParam = schema?.find((p) => p.key === "timeframe");
    const parsed = Array.isArray(tfParam?.options)
      ? tfParam.options
          .map((opt) => String(opt))
          .filter((opt): opt is S1Timeframe => allowed.includes(opt as S1Timeframe))
      : [];
    return parsed.length > 0 ? parsed : ["15m", "1h", "4h"];
  }, [strategiesQuery.data]);

  const eligibleWatchlist = useMemo(
    () => (isS2 ? watchlist.filter((i) => i.market === "futures") : watchlist),
    [watchlist, isS2]
  );
  const hasEligibleSymbol = eligibleWatchlist.length > 0;

  // 自选水合完成后再做合规回退，避免首屏误切币种
  useEffect(() => {
    if (!watchlistHydrated) return;
    const normSym = normalizeBinanceSymbol(watchSymbol);
    const currentValid = eligibleWatchlist.some(
      (i) => normalizeBinanceSymbol(i.symbol) === normSym && i.market === watchMarket
    );
    if (currentValid) return;

    const fallback = eligibleWatchlist[0];
    if (fallback) {
      form.setValue("symbol", normalizeBinanceSymbol(fallback.symbol), { shouldValidate: true });
      form.setValue("market", fallback.market, { shouldValidate: true });
      if (normSym) {
        toast.info(
          isS2
            ? `主力资金异动仅支持永续合约，已切换至 ${fallback.symbol}`
            : `原选币种已不在自选池中，已切换至 ${fallback.symbol}`
        );
      }
    } else if (normSym) {
      form.setValue("symbol", "", { shouldValidate: false });
    }
  }, [watchlistHydrated, eligibleWatchlist, isS2, watchSymbol, watchMarket, form]);

  useEffect(() => {
    if (isS2) {
      form.setValue("timeframe", "15m");
    } else if (!s1TimeframeOptions.includes(form.getValues("timeframe"))) {
      form.setValue(
        "timeframe",
        s1TimeframeOptions.includes("1h") ? "1h" : s1TimeframeOptions[0]
      );
    }
  }, [isS2, form, s1TimeframeOptions]);

  useEffect(() => {
    return eventBus.on("backtest:progress", (evt) => {
      setProgress(evt);
      if (evt.status === "RUNNING") {
        setActiveJobId(evt.jobId);
      }
    });
  }, []);

  const eqBySec = useMemo(() => {
    const map = new Map<number, number>();
    if (!result?.equityCurve) return map;
    for (const pt of result.equityCurve) {
      map.set(Math.floor(pt.ts / 1000), pt.equity);
    }
    return map;
  }, [result?.equityCurve]);

  const klineCloseBySec = useMemo(() => {
    const map = new Map<number, number>();
    if (!result?.klines) return map;
    for (const bar of result.klines) {
      map.set(Math.floor(bar.ts / 1000), bar.close);
    }
    return map;
  }, [result?.klines]);

  // K 线图与净值/回撤图双向严格同步（缩放、拖拽与十字光标联动，带防递归锁）
  useEffect(() => {
    if (!klineHandle || !equityHandle) return;
    const kChart = klineHandle.chart;
    const eChart = equityHandle.chart;

    const syncRange = (src: typeof kChart, dst: typeof kChart) => {
      if (syncingRangeRef.current || isReplayingRef.current) return;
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
          const val = eqBySec.get(Number(param.time));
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
          const close = klineCloseBySec.get(Number(param.time));
          if (close !== undefined) {
            kChart.setCrosshairPosition(close, param.time, klineHandle.candleSeries);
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
  }, [klineHandle, equityHandle, eqBySec, klineCloseBySec]);

  const hasCustomAdvanced = useMemo(() => {
    const baseChanged =
      Number(watchInitialUsdt) !== 500 ||
      Number(watchFeeRatePct) !== 0.05 ||
      Number(watchSlippageRatePct) !== 0.03;
    const dirChanged = isS2 ? !watchEnable2a || !watchEnable2b : !watchEnableShort;
    return baseChanged || dirChanged;
  }, [
    watchInitialUsdt,
    watchFeeRatePct,
    watchSlippageRatePct,
    isS2,
    watchEnableShort,
    watchEnable2a,
    watchEnable2b,
  ]);

  const advancedSummary = useMemo(() => {
    const capital = `${Number(watchInitialUsdt) || 500} USDT`;
    const feeStr = `${Number(watchFeeRatePct || 0).toFixed(2)}%`;
    const slipStr = `${Number(watchSlippageRatePct || 0).toFixed(2)}%`;
    if (isS2) {
      const dirLabel =
        watchEnable2a && watchEnable2b
          ? "轧空+撤退"
          : watchEnable2a
            ? "仅轧空做多"
            : watchEnable2b
              ? "仅撤退做空"
              : "未开启方向";
      return `${capital} · ${dirLabel} · 费率 ${feeStr}`;
    }
    return `${capital} · ${watchEnableShort ? "允许做空" : "仅做多"} · 费率 ${feeStr} · 滑点 ${slipStr}`;
  }, [
    watchInitialUsdt,
    watchFeeRatePct,
    watchSlippageRatePct,
    isS2,
    watchEnableShort,
    watchEnable2a,
    watchEnable2b,
  ]);

  const enabledIndicatorCount = useMemo(
    () =>
      INDICATOR_OPTIONS.reduce(
        (acc, g) => acc + g.items.filter((i) => indicators[i.key]).length,
        0
      ),
    [indicators]
  );

  const onInvalid = (errors: FieldErrors<BacktestFormValues>) => {
    const keys = Object.keys(errors) as Array<keyof BacktestFormValues>;
    const firstKey = keys[0];
    if (!firstKey) return;
    const hasAdvError = keys.some((k) => ADVANCED_FIELD_KEYS.includes(k));
    if (hasAdvError) {
      setAdvancedOpen(true);
    }
    const msg = errors[firstKey]?.message;
    toast.error(typeof msg === "string" ? msg : "回测参数校验未通过，请检查标红字段");
    window.requestAnimationFrame(() => {
      form.setFocus(firstKey);
    });
  };

  const handleSubmit = form.handleSubmit(async (values) => {
    const effectiveMarket: MarketType =
      values.strategy === "s2_oi_funding" ? "futures" : values.market;
    const normSym = normalizeBinanceSymbol(values.symbol);
    const inWatchlist = useWatchlistStore
      .getState()
      .items.some(
        (item) =>
          normalizeBinanceSymbol(item.symbol) === normSym &&
          item.market === effectiveMarket
      );
    if (!inWatchlist) {
      toast.error("所选币种不在自选列表中，请先前往盘面添加自选");
      return;
    }

    const effectiveTf: KLineInterval =
      values.strategy === "s2_oi_funding" ? "15m" : values.timeframe;

    let limit = values.limit;
    let startTs: number | undefined;
    let endTs: number | undefined;

    if (values.strategy === "s1_donchian") {
      if (s1RangeMode === "7d" || s1RangeMode === "30d" || s1RangeMode === "90d") {
        const rangeDays = S1_RANGE_DAYS[s1RangeMode];
        // 额外增加 200 根 K 线用于 EMA200 预热
        limit = Math.min(
          5000,
          Math.max(220, Math.ceil((rangeDays * 86_400_000) / INTERVAL_MS_MAP[effectiveTf]) + 200)
        );
      } else if (s1RangeMode === "custom") {
        if (!values.startDate || !values.endDate) {
          toast.error("请选择完整的自定义起止日期");
          return;
        }
        startTs = new Date(`${values.startDate}T00:00:00`).getTime();
        endTs = new Date(`${values.endDate}T23:59:59.999`).getTime();
        if (!Number.isFinite(startTs) || !Number.isFinite(endTs) || startTs >= endTs) {
          toast.error("开始日期必须早于结束日期");
          return;
        }
        limit = 720;
      }
    }

    setIsRunning(true);
    setSelectedTrade(null, null);
    setProgress({ jobId: "pending", progress: 5, stage: "正在提交回测任务", status: "RUNNING" });
    const payload = {
      strategy: values.strategy,
      symbol: normSym,
      market: effectiveMarket,
      timeframe: effectiveTf,
      limit,
      days: values.days,
      initialUsdt: values.initialUsdt,
      feeRate: toDec(values.feeRatePct).div(100).toNumber(),
      slippageRate: toDec(values.slippageRatePct).div(100).toNumber(),
      enableShort: values.enableShort,
      enable2a: values.enable2a,
      enable2b: values.enable2b,
      startTs,
      endTs,
    };
    setLastConfig(payload);
    setRangeDraft({
      s1RangeMode,
      startDate: values.startDate ?? "",
      endDate: values.endDate ?? "",
    });

    try {
      const res = await runBacktest(payload);
      setResult(res);
      setBottomTab("trades");
      setActiveJobId(null);
      setProgress({ jobId: res.jobId, progress: 100, stage: "回测完成", status: res.status });
      void queryClient.invalidateQueries({ queryKey: ["backtest-history"] });
      toast.success(
        `回测完成：${res.metrics.tradeCount} 笔成交，总收益 ${formatPct(res.metrics.totalReturnPct)}`
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : "回测失败";
      toast.error(msg);
      setProgress({ jobId: "", progress: 0, stage: msg, status: "FAILED" });
    } finally {
      setIsRunning(false);
    }
  }, onInvalid);

  const handleCancel = async () => {
    if (!activeJobId || activeJobId === "pending") return;
    try {
      await cancelBacktest(activeJobId);
      toast.info("已发送取消回测指令");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消失败");
    }
  };

  const handleLoadHistory = useCallback(
    async (runId: string) => {
      try {
        const detail = await fetchBacktestDetail(runId);
        setResult(detail);
        setBottomTab("trades");
        setSelectedTrade(null, null);
        toast.success(`已加载历史回测 #${runId.slice(0, 8)}`);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "加载历史失败");
      }
    },
    [setResult, setSelectedTrade]
  );

  const handlePrefillConfig = useCallback(
    (item: BacktestHistoryItem) => {
      const strat: BacktestStrategyId = normalizeBacktestStrategyId(item.strategy);
      const cfg = item.config ?? {};
      const subFlags = resolveS2SubFlags(item.strategy, cfg);
      const targetMarket: MarketType =
        strat === "s2_oi_funding" ? "futures" : (cfg.market ?? item.market ?? "futures");
      const targetSym = normalizeBinanceSymbol(cfg.symbol ?? item.symbol);

      const wlItems = useWatchlistStore.getState().items;
      const eligible = strat === "s2_oi_funding" ? wlItems.filter((i) => i.market === "futures") : wlItems;
      const exists = eligible.some(
        (i) => normalizeBinanceSymbol(i.symbol) === targetSym && i.market === targetMarket
      );
      const chosen = exists ? { symbol: targetSym, market: targetMarket } : eligible[0];

      const tfRaw = cfg.timeframe ?? item.timeframe;
      const tf: S1Timeframe =
        strat === "s2_oi_funding"
          ? "15m"
          : tfRaw === "15m" || tfRaw === "1h" || tfRaw === "4h" || tfRaw === "1d"
            ? tfRaw
            : "1h";

      const feeRateDec = toDec(cfg.feeRate ?? 0.0005);
      const slippageRateDec = toDec(cfg.slippageRate ?? 0.0003);

      form.reset({
        strategy: strat,
        symbol: chosen ? normalizeBinanceSymbol(chosen.symbol) : "",
        market: chosen ? chosen.market : targetMarket,
        timeframe: tf,
        limit: cfg.limit ?? 720,
        days: cfg.days ?? 7,
        initialUsdt: cfg.initialUsdt ?? 500,
        feeRatePct: Number(feeRateDec.mul(100).toFixed(4)),
        slippageRatePct: Number(slippageRateDec.mul(100).toFixed(4)),
        enableShort: cfg.enableShort ?? true,
        enable2a: subFlags.enable2a,
        enable2b: subFlags.enable2b,
        startDate: "",
        endDate: "",
      });
      if (strat === "s1_donchian") {
        setRangeDraft({ s1RangeMode: "limit", startDate: "", endDate: "" });
      }
      setLastConfig({
        strategy: strat,
        symbol: chosen ? normalizeBinanceSymbol(chosen.symbol) : "",
        market: chosen ? chosen.market : targetMarket,
        timeframe: tf,
        limit: cfg.limit ?? 720,
        days: cfg.days ?? 7,
        initialUsdt: cfg.initialUsdt ?? 500,
        feeRate: feeRateDec.toNumber(),
        slippageRate: slippageRateDec.toNumber(),
        enableShort: cfg.enableShort ?? true,
        enable2a: subFlags.enable2a,
        enable2b: subFlags.enable2b,
      });
      setHistoryOpen(false);
      if (exists || !chosen) {
        toast.success(`已回填 ${item.symbol} 参数至左侧表单`);
      } else {
        toast.info(`${targetSym} 已不在自选池，已回填其余参数并切换至 ${chosen.symbol}`);
      }
    },
    [form, setLastConfig, setRangeDraft]
  );

  const handleResetView = useCallback(() => {
    klineHandle?.chart.timeScale().fitContent();
    equityHandle?.chart.timeScale().fitContent();
  }, [klineHandle, equityHandle]);

  const tradeColumns = useMemo<ColumnDef<BacktestTradeRecord, unknown>[]>(
    () => [
      {
        accessorKey: "ts",
        header: "时间",
        size: 136,
        cell: ({ row }) => (
          <span className="num text-muted">{formatTime(row.original.ts, true)}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 84,
        cell: ({ row }) => {
          const info = formatOrderSide(row.original.side);
          return <Badge variant={info.variant}>{info.label}</Badge>;
        },
      },
      {
        accessorKey: "price",
        header: "成交价 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatPrice(row.original.price)}</span>,
      },
      {
        accessorKey: "amount",
        header: "数量",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatQty(row.original.amount)}</span>,
      },
      {
        accessorKey: "cost",
        header: "成交额 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatUsdt(row.original.cost)}</span>,
      },
      {
        accessorKey: "fee",
        header: "手续费 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num text-muted">{formatUsdt(row.original.fee, 4)}</span>,
      },
      {
        accessorKey: "pnl",
        header: "净盈亏 (USDT)",
        meta: { align: "right" },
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

  const metrics = result?.metrics;
  const resultStrategyId = String(result?.config.strategy ?? "s1_donchian");
  const resultMarket: MarketType =
    result?.config.market === "spot" ? "spot" : "futures";
  const chartSymbol = normalizeBinanceSymbol(
    (result?.config.symbol as string | undefined) ?? form.getValues("symbol")
  );
  const chartInterval = ((result?.config.timeframe as KLineInterval | undefined) ??
    form.getValues("timeframe")) as KLineInterval;
  const errors = form.formState.errors;
  const historyItems = historyQuery.data ?? [];
  const recentThree = historyItems.slice(0, 3);
  const totalFriction = metrics ? metrics.totalFees + metrics.slippageLoss : 0;

  return (
    <div className="flex h-full min-h-0 overflow-hidden bg-canvas">
      {/* 左侧参数配置栏 */}
      <aside
        className={cn(
          "flex shrink-0 flex-col border-r border-line bg-panel transition-[width] duration-150",
          panelCollapsed ? "w-10" : "w-[288px]"
        )}
      >
        <div
          className={cn(
            "flex h-11 shrink-0 items-center border-b border-line",
            panelCollapsed ? "justify-center" : "justify-between px-3.5"
          )}
        >
          {!panelCollapsed ? (
            <span className="text-sm font-semibold text-ink">回测配置</span>
          ) : null}
          <Button
            size="icon"
            variant="ghost"
            onClick={() => setPanelCollapsed(!panelCollapsed)}
            title={panelCollapsed ? "展开参数栏" : "收起参数栏"}
          >
            {panelCollapsed ? (
              <ChevronRight className="h-4 w-4" />
            ) : (
              <ChevronLeft className="h-4 w-4" />
            )}
          </Button>
        </div>

        {panelCollapsed ? (
          <div className="mt-auto flex flex-col items-center p-1.5">
            <Button
              size="icon"
              disabled={!hasEligibleSymbol || isRunning}
              loading={isRunning}
              onClick={() => void handleSubmit()}
              title="使用当前参数开始回测"
            >
              {!isRunning ? <Play className="h-3.5 w-3.5" /> : null}
            </Button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} noValidate className="flex min-h-0 flex-1 flex-col">
            <div className="flex-1 space-y-4 overflow-y-auto px-3.5 py-3.5">
              {strategiesQuery.isError ? (
                <div className="flex items-center justify-between gap-2 rounded-md border border-down/40 bg-down/10 px-2.5 py-2 text-xs text-down">
                  <span className="flex items-center gap-1.5">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    策略元数据加载失败
                  </span>
                  <Button
                    type="button"
                    size="xs"
                    variant="outline"
                    onClick={() => void strategiesQuery.refetch()}
                  >
                    重试
                  </Button>
                </div>
              ) : null}

              {/* 交易策略 */}
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-muted">交易策略</label>
                <Controller
                  control={form.control}
                  name="strategy"
                  render={({ field }) => (
                    <Select
                      disabled={isRunning}
                      value={field.value}
                      onValueChange={(v) => field.onChange(v as BacktestStrategyId)}
                    >
                      <SelectTrigger>
                        <SelectValue>{BACKTEST_STRATEGY_META[field.value].name}</SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        {(["s1_donchian", "s2_oi_funding"] as BacktestStrategyId[]).map(
                          (id) => (
                            <SelectItem key={id} value={id} className="py-2">
                              <div className="flex flex-col gap-0.5">
                                <span className="text-[13px] font-medium text-ink">
                                  {BACKTEST_STRATEGY_META[id].name}
                                </span>
                                <span className="text-[11px] text-muted">
                                  {BACKTEST_STRATEGY_META[id].subtitle}
                                </span>
                              </div>
                            </SelectItem>
                          )
                        )}
                      </SelectContent>
                    </Select>
                  )}
                />
              </div>

              {/* 自选币种 */}
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-muted">自选币种</label>
                <WatchlistSymbolSelect
                  value={watchSymbol}
                  market={watchMarket}
                  futuresOnly={isS2}
                  disabled={isRunning}
                  error={errors.symbol?.message}
                  onChange={(sym, mkt) => {
                    form.setValue("symbol", sym, { shouldValidate: true });
                    form.setValue("market", mkt, { shouldValidate: true });
                  }}
                  onGoAddWatchlist={() => navigate("/terminal?picker=open")}
                />
                {errors.symbol?.message ? (
                  <p className="text-[11px] text-down">{errors.symbol.message}</p>
                ) : null}
              </div>

              {/* 周期与范围 */}
              {isS2 ? (
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium text-muted">回测范围</label>
                    <span className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted">
                      固定 15m
                    </span>
                  </div>
                  <Controller
                    control={form.control}
                    name="days"
                    render={({ field }) => (
                      <div className={cn(isRunning && "pointer-events-none opacity-50")}>
                        <SegmentedControl<string>
                          fullWidth
                          size="sm"
                          aria-label="主力资金异动回测天数"
                          value={String(field.value)}
                          onValueChange={(v) => {
                            if (!isRunning) field.onChange(Number(v));
                          }}
                          options={[
                            { value: "3", label: "3天" },
                            { value: "7", label: "7天" },
                            { value: "14", label: "14天" },
                            { value: "28", label: "28天" },
                          ]}
                        />
                      </div>
                    )}
                  />
                  {errors.days?.message ? (
                    <p className="text-[11px] text-down">{errors.days.message}</p>
                  ) : null}
                </div>
              ) : (
                <div className="space-y-2">
                  <label className="text-xs font-medium text-muted">周期与范围</label>
                  <div className="grid grid-cols-[2fr_3fr] gap-2">
                    <Controller
                      control={form.control}
                      name="timeframe"
                      render={({ field }) => (
                        <Select
                          disabled={isRunning}
                          value={field.value}
                          onValueChange={(v) => field.onChange(v)}
                        >
                          <SelectTrigger size="sm" className="font-mono">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {s1TimeframeOptions.map((tf) => (
                              <SelectItem key={tf} value={tf} className="font-mono">
                                {tf}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      )}
                    />
                    <Select
                      disabled={isRunning}
                      value={s1RangeMode}
                      onValueChange={(v) =>
                        setRangeDraft({ s1RangeMode: v as S1RangeMode })
                      }
                    >
                      <SelectTrigger size="sm">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="7d">近 7 天</SelectItem>
                        <SelectItem value="30d">近 30 天</SelectItem>
                        <SelectItem value="90d">近 90 天</SelectItem>
                        <SelectItem value="custom">自定义日期</SelectItem>
                        <SelectItem value="limit">按 K 线根数</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  {s1RangeMode === "custom" ? (
                    <DateRangePicker
                      size="sm"
                      disabled={isRunning}
                      placeholder="选择起止日期"
                      value={{ start: watchStartDate, end: watchEndDate }}
                      onChange={(next) => {
                        form.setValue("startDate", next.start);
                        form.setValue("endDate", next.end);
                        setRangeDraft({ startDate: next.start, endDate: next.end });
                      }}
                    />
                  ) : null}

                  {s1RangeMode === "limit" ? (
                    <div className="space-y-1">
                      <Controller
                        control={form.control}
                        name="limit"
                        render={({ field }) => (
                          <NumberInput
                            size="sm"
                            integer
                            stepper
                            unit="根"
                            min={220}
                            max={5000}
                            step={10}
                            disabled={isRunning}
                            value={field.value}
                            onValueChange={field.onChange}
                            onBlur={field.onBlur}
                            name={field.name}
                            invalid={Boolean(errors.limit)}
                          />
                        )}
                      />
                      {errors.limit?.message ? (
                        <p className="text-[11px] text-down">{errors.limit.message}</p>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              )}

              {/* 高级参数（默认折叠，无外框） */}
              <div className="space-y-2 pt-0.5">
                <button
                  type="button"
                  onClick={() => setAdvancedOpen(!advancedOpen)}
                  className="flex w-full items-center justify-between gap-2 text-left transition-colors hover:text-ink"
                >
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-muted hover:text-ink">
                    {advancedOpen ? (
                      <ChevronDown className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5" />
                    )}
                    高级参数
                    {hasCustomAdvanced ? (
                      <span className="h-1.5 w-1.5 rounded-full bg-accent" title="已修改默认参数" />
                    ) : null}
                  </span>
                </button>

                {!advancedOpen ? (
                  <p className="num pl-5 text-[11px] leading-relaxed text-muted">{advancedSummary}</p>
                ) : (
                  <div className="space-y-3 pt-1">
                    {isS2 ? (
                      <div className="space-y-2">
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-ink">主力轧空（做多）</span>
                          <Controller
                            control={form.control}
                            name="enable2a"
                            render={({ field }) => (
                              <Switch
                                checked={field.value}
                                disabled={isRunning}
                                onCheckedChange={field.onChange}
                              />
                            )}
                          />
                        </div>
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-ink">高位撤退（做空）</span>
                          <Controller
                            control={form.control}
                            name="enable2b"
                            render={({ field }) => (
                              <Switch
                                checked={field.value}
                                disabled={isRunning}
                                onCheckedChange={field.onChange}
                              />
                            )}
                          />
                        </div>
                        {errors.enable2a?.message ? (
                          <p className="text-[11px] text-down">{errors.enable2a.message}</p>
                        ) : null}
                      </div>
                    ) : (
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-ink">允许顺势做空</span>
                        <Controller
                          control={form.control}
                          name="enableShort"
                          render={({ field }) => (
                            <Switch
                              checked={field.value}
                              disabled={isRunning}
                              onCheckedChange={field.onChange}
                            />
                          )}
                        />
                      </div>
                    )}

                    <div className="space-y-1">
                      <label className="text-xs font-medium text-muted">初始资金</label>
                      <Controller
                        control={form.control}
                        name="initialUsdt"
                        render={({ field }) => (
                          <NumberInput
                            size="sm"
                            unit="USDT"
                            min={10}
                            step={50}
                            disabled={isRunning}
                            value={field.value}
                            onValueChange={field.onChange}
                            onBlur={field.onBlur}
                            name={field.name}
                            invalid={Boolean(errors.initialUsdt)}
                          />
                        )}
                      />
                      {errors.initialUsdt?.message ? (
                        <p className="text-[11px] text-down">{errors.initialUsdt.message}</p>
                      ) : null}
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                      <div className="space-y-1">
                        <label className="text-xs font-medium text-muted">手续费率</label>
                        <Controller
                          control={form.control}
                          name="feeRatePct"
                          render={({ field }) => (
                            <NumberInput
                              size="sm"
                              unit="%"
                              min={0}
                              max={2}
                              step={0.01}
                              disabled={isRunning}
                              value={field.value}
                              onValueChange={field.onChange}
                              onBlur={field.onBlur}
                              name={field.name}
                              invalid={Boolean(errors.feeRatePct)}
                            />
                          )}
                        />
                        {errors.feeRatePct?.message ? (
                          <p className="text-[11px] text-down">{errors.feeRatePct.message}</p>
                        ) : null}
                      </div>

                      <div className="space-y-1">
                        <label className="text-xs font-medium text-muted">滑点率</label>
                        <Controller
                          control={form.control}
                          name="slippageRatePct"
                          render={({ field }) => (
                            <NumberInput
                              size="sm"
                              unit="%"
                              min={0}
                              max={2}
                              step={0.01}
                              disabled={isRunning}
                              value={field.value}
                              onValueChange={field.onChange}
                              onBlur={field.onBlur}
                              name={field.name}
                              invalid={Boolean(errors.slippageRatePct)}
                            />
                          )}
                        />
                        {errors.slippageRatePct?.message ? (
                          <p className="text-[11px] text-down">{errors.slippageRatePct.message}</p>
                        ) : null}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* 底部固定执行区 */}
            <div className="mt-auto shrink-0 space-y-2 border-t border-line/70 p-3">
              {progress && (isRunning || progress.status === "FAILED") ? (
                <div className="space-y-1">
                  <div className="flex items-center justify-between text-[11px]">
                    <span
                      className={cn(
                        "truncate",
                        progress.status === "FAILED" ? "text-down" : "text-muted"
                      )}
                    >
                      {progress.stage}
                    </span>
                    <span className="num shrink-0 text-ink">
                      {Math.round(progress.progress)}%
                    </span>
                  </div>
                  <div className="h-1 w-full overflow-hidden rounded-full bg-elevated">
                    <div
                      className={cn(
                        "h-full transition-all duration-150",
                        progress.status === "FAILED" ? "bg-down" : "bg-accent"
                      )}
                      style={{ width: `${Math.min(100, Math.max(0, progress.progress))}%` }}
                    />
                  </div>
                </div>
              ) : null}

              <div className="flex gap-2">
                <Button
                  type="submit"
                  className="flex-1"
                  disabled={!hasEligibleSymbol}
                  loading={isRunning}
                >
                  {!isRunning ? <Play className="h-3.5 w-3.5" /> : null}
                  {isRunning ? "回测计算中…" : "开始回测"}
                </Button>
                {isRunning && activeJobId && activeJobId !== "pending" ? (
                  <Button
                    type="button"
                    variant="danger"
                    size="icon"
                    onClick={handleCancel}
                    title="取消回测"
                  >
                    <Square className="h-3.5 w-3.5" />
                  </Button>
                ) : null}
              </div>
            </div>
          </form>
        )}
      </aside>

      {/* 右侧主复盘区 */}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* 44px 顶部结果头栏 */}
        <header className="flex h-11 shrink-0 items-center justify-between gap-3 border-b border-line bg-panel px-3.5">
          {result && metrics ? (
            <div className="flex min-w-0 items-center gap-2 text-xs">
              <span className="shrink-0 font-mono text-sm font-semibold text-ink">
                {chartSymbol}
              </span>
              <span
                className={cn(
                  "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium",
                  resultMarket === "futures"
                    ? "bg-accent/15 text-accent-soft"
                    : "bg-elevated text-muted"
                )}
              >
                {resultMarket === "futures" ? "永续" : "现货"}
              </span>
              <span className="text-muted">·</span>
              <span className="shrink-0 text-ink">
                {getBacktestStrategyName(resultStrategyId)}
              </span>
              <span className="text-muted">·</span>
              <span className="num shrink-0 text-ink">{chartInterval}</span>
              <span className="num hidden truncate text-muted lg:inline">
                {metrics.startTime} ~ {metrics.endTime} ({metrics.barCount} 根)
              </span>
              {result.note ? (
                <span
                  title={result.note}
                  className="inline-flex shrink-0 items-center text-warn"
                >
                  <AlertTriangle className="h-3.5 w-3.5" />
                </span>
              ) : null}
            </div>
          ) : (
            <span className="text-sm font-semibold text-ink">策略回测与复盘</span>
          )}

          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => setHistoryOpen(true)}
            className="shrink-0"
          >
            <Clock className="h-3.5 w-3.5" />
            <span>
              历史 (<span className="num">{historyItems.length}</span>)
            </span>
          </Button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {!result ? (
            <div className="flex h-full min-h-[420px] flex-col items-center justify-center gap-4 rounded-lg border border-dashed border-line bg-panel/40 p-8 text-center">
              <div className="flex h-11 w-11 items-center justify-center rounded-full border border-line bg-elevated text-muted">
                <BarChart3 className="h-5 w-5" />
              </div>
              <div className="space-y-1">
                <p className="text-base font-medium text-ink">准备就绪，等待回测</p>
                <p className="text-xs text-muted">
                  在左侧选定策略与自选币种后点击开始回测
                </p>
              </div>
              <Button
                type="button"
                disabled={!hasEligibleSymbol || isRunning}
                loading={isRunning}
                onClick={() => void handleSubmit()}
              >
                {!isRunning ? <Play className="h-3.5 w-3.5" /> : null}
                立即使用当前参数回测
              </Button>

              {recentThree.length > 0 ? (
                <div className="mt-4 w-full max-w-2xl space-y-2 text-left">
                  <div className="text-[11px] font-medium text-muted">最近回测</div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                    {recentThree.map((item) => (
                      <button
                        key={item.runId}
                        type="button"
                        onClick={() => void handleLoadHistory(item.runId)}
                        className="flex flex-col gap-1 rounded-md border border-line/70 bg-panel px-3 py-2.5 text-left transition-colors hover:border-line-strong hover:bg-hover/60"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-xs font-medium text-ink">
                            {item.symbol}
                          </span>
                          <span
                            className={cn(
                              "num shrink-0 text-xs font-semibold",
                              pnlColorClass(item.metrics.totalReturnPct)
                            )}
                          >
                            {formatPct(item.metrics.totalReturnPct)}
                          </span>
                        </div>
                        <div className="flex items-center justify-between text-[11px] text-muted">
                          <span className="truncate">
                            {getBacktestStrategyName(item.strategy)} · {item.timeframe}
                          </span>
                          <span className="num shrink-0">{item.metrics.tradeCount} 笔</span>
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="space-y-3">
              {/* 单行 5 格核心 KPI 条 */}
              {metrics ? (
                <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-5">
                  <KpiCard
                    label="总收益率"
                    value={formatPct(metrics.totalReturnPct)}
                    sub={`期末 ${formatUsdt(metrics.finalEquity)} USDT · 基准 ${formatPct(metrics.buyAndHoldPct)}`}
                    valueClassName={pnlColorClass(metrics.totalReturnPct)}
                  />
                  <KpiCard
                    label="最大回撤"
                    value={formatPct(-Math.abs(metrics.maxDrawdownPct), 2, false)}
                    sub={`夏普 ${metrics.sharpeRatio.toFixed(2)} · 索提诺 ${metrics.sortinoRatio.toFixed(2)}`}
                    valueClassName="text-down"
                  />
                  <KpiCard
                    label="胜率"
                    value={formatPct(metrics.winRatePct, 1, false)}
                    sub={`${metrics.winTrades} 胜 / ${metrics.lossTrades} 负`}
                  />
                  <KpiCard
                    label="盈亏比 (PF)"
                    value={metrics.profitFactor.toFixed(2)}
                    sub={`最大连亏 ${metrics.maxConsecutiveLosses} 次`}
                  />
                  <KpiCard
                    label="交易笔数"
                    value={`${metrics.tradeCount} 笔`}
                    sub={`总磨损 ${formatUsdt(totalFriction)} USDT`}
                    title={`手续费 ${formatUsdt(metrics.totalFees, 4)} USDT · 滑点 ${formatUsdt(metrics.slippageLoss, 4)} USDT · 资金费 ${formatSignedUsdt(metrics.fundingPnl, 4)} USDT · 年化收益 ${formatPct(metrics.annualizedReturnPct)}`}
                  />
                </div>
              ) : null}

              {/* 双向联动双图卡片 */}
              <div className="overflow-hidden rounded-lg border border-line bg-panel">
                <div className="flex h-9 items-center justify-between border-b border-line bg-elevated px-3 text-xs">
                  <span className="font-mono font-medium text-ink">
                    {chartSymbol} · {chartInterval}
                  </span>
                  <div className="flex items-center gap-1.5">
                    <Popover>
                      <PopoverTrigger asChild>
                        <button
                          type="button"
                          className="group flex h-7 items-center gap-1 rounded border border-line bg-control px-2 text-xs text-ink transition-colors hover:border-line-strong data-[state=open]:border-accent"
                        >
                          <span>
                            指标 (<span className="num">{enabledIndicatorCount}</span>)
                          </span>
                          <ChevronDown className="h-3 w-3 text-muted transition-transform duration-150 group-data-[state=open]:rotate-180" />
                        </button>
                      </PopoverTrigger>
                      <PopoverContent align="end" className="w-[196px] p-1.5">
                        <div className="space-y-1">
                          {INDICATOR_OPTIONS.map((group, gIdx) => (
                            <div
                              key={group.title}
                              className={gIdx > 0 ? "border-t border-line-subtle pt-1" : ""}
                            >
                              <div className="px-2 py-0.5 text-[11px] font-medium text-muted">
                                {group.title}
                              </div>
                              {group.items.map(({ key, label }) => {
                                const checked = indicators[key];
                                return (
                                  <button
                                    key={key}
                                    type="button"
                                    onClick={() =>
                                      setIndicators((prev) => ({
                                        ...prev,
                                        [key]: !prev[key],
                                      }))
                                    }
                                    className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-xs text-ink transition-colors hover:bg-hover"
                                  >
                                    <span
                                      className={cn(
                                        "flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded border transition-colors",
                                        checked
                                          ? "border-accent bg-accent text-white"
                                          : "border-line-strong bg-control"
                                      )}
                                    >
                                      {checked ? (
                                        <Check className="h-2.5 w-2.5 stroke-[3]" />
                                      ) : null}
                                    </span>
                                    <span>{label}</span>
                                  </button>
                                );
                              })}
                            </div>
                          ))}
                          <div className="flex justify-end border-t border-line-subtle px-1 pt-1">
                            <button
                              type="button"
                              onClick={() => setIndicators({ ...DEFAULT_BT_INDICATORS })}
                              className="rounded px-2 py-0.5 text-xs text-muted hover:bg-hover hover:text-ink"
                            >
                              重置默认
                            </button>
                          </div>
                        </div>
                      </PopoverContent>
                    </Popover>

                    {replayState.replaying ? (
                      <>
                        <span className="num rounded bg-control px-2 py-0.5 text-[11px] text-accent-soft">
                          回放中 {replayState.pct}%
                        </span>
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          className="h-7 px-2 text-[11px]"
                          onClick={() => equityHandle?.skipReplay()}
                        >
                          跳过
                        </Button>
                      </>
                    ) : (
                      <Button
                        type="button"
                        size="xs"
                        variant="outline"
                        className="h-7 px-2 text-[11px]"
                        disabled={!replayState.canReplay}
                        onClick={() => equityHandle?.startReplay()}
                        title="动态播放净值生成过程"
                      >
                        <RotateCcw className="h-3 w-3" />
                        重播
                      </Button>
                    )}

                    <button
                      type="button"
                      onClick={handleResetView}
                      title="重置双图视角"
                      aria-label="重置双图视角"
                      className="flex h-7 w-7 items-center justify-center rounded border border-line bg-control text-muted transition-colors hover:border-line-strong hover:text-ink"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                <div className="h-[300px] w-full border-b border-line">
                  <KLineChart
                    symbol={chartSymbol}
                    market={resultMarket}
                    interval={chartInterval}
                    bars={result.klines}
                    indicators={indicators}
                    markers={result.markers}
                    live={false}
                    onChartReady={setKlineHandle}
                  />
                </div>

                <div className="h-[210px] w-full">
                  <SyncedEquityChart
                    equityCurve={result.equityCurve}
                    drawdownCurve={result.drawdownCurve}
                    initialUsdt={result.metrics.initialUsdt}
                    replayKey={result.runId}
                    onChartReady={setEquityHandle}
                    onReplayStateChange={handleReplayStateChange}
                  />
                </div>
              </div>

              {/* 合并 4 Tab 复盘面板 */}
              <div className="overflow-hidden rounded-lg border border-line bg-panel">
                <div className="flex items-center justify-between gap-2 border-b border-line px-3">
                  <Tabs
                    value={bottomTab}
                    onValueChange={(v) => setBottomTab(v as BottomTab)}
                  >
                    <TabsList className="border-b-0">
                      <TabsTrigger value="trades" className="py-2 text-xs">
                        成交明细 (<span className="num">{result.trades.length}</span>)
                      </TabsTrigger>
                      <TabsTrigger value="pnl" className="py-2 text-xs">
                        盈亏分布
                      </TabsTrigger>
                      <TabsTrigger value="holding" className="py-2 text-xs">
                        持仓时长
                      </TabsTrigger>
                      <TabsTrigger value="monthly" className="py-2 text-xs">
                        月度热力
                      </TabsTrigger>
                    </TabsList>
                  </Tabs>

                  <div className="flex shrink-0 items-center gap-2 text-xs text-muted">
                    {bottomTab === "trades" && selectedTradeTs !== null ? (
                      <>
                        <span className="num text-ink">
                          当前聚焦：{formatFullTime(selectedTradeTs)}
                        </span>
                        <button
                          type="button"
                          onClick={() => setSelectedTrade(null, null)}
                          className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-hover hover:text-ink"
                        >
                          <X className="h-3 w-3" />
                          清除聚焦
                        </button>
                      </>
                    ) : bottomTab === "pnl" ? (
                      <span>单位: USDT / 笔</span>
                    ) : bottomTab === "holding" ? (
                      <span>横轴: 小时 · 纵轴: USDT</span>
                    ) : bottomTab === "monthly" ? (
                      <span>单位: %</span>
                    ) : null}
                  </div>
                </div>

                {bottomTab === "trades" ? (
                  <VirtualDataTable
                    data={result.trades}
                    columns={tradeColumns}
                    heightClassName="h-[300px]"
                    className="rounded-none border-0"
                    resetSortKey={result.runId}
                    resetScrollKey={result.runId}
                    getRowKey={(row, idx) => tradeRowKey(row, idx)}
                    selectedRowKey={selectedTradeKey}
                    onRowClick={(row, idx) => {
                      if (isReplayingRef.current) {
                        equityHandle?.skipReplay();
                      }
                      const key = tradeRowKey(row, idx);
                      const stepMs = INTERVAL_MS_MAP[chartInterval];
                      setSelectedTrade(key, row.ts);
                      klineHandle?.focusRange(row.ts, row.ts, stepMs);
                      equityHandle?.focusRange(row.ts, row.ts, stepMs);
                    }}
                    emptyText="本次回测区间未触发交易信号"
                  />
                ) : (
                  <BacktestCharts
                    activeChart={bottomTab}
                    monthlyReturns={result.monthlyReturns}
                    pnlDistribution={result.pnlDistribution}
                    holdingScatter={result.holdingScatter}
                  />
                )}
              </div>
            </div>
          )}
        </div>
      </main>

      <BacktestHistoryDrawer
        open={historyOpen}
        onOpenChange={setHistoryOpen}
        items={historyItems}
        activeRunId={result?.runId ?? null}
        isLoading={historyQuery.isLoading}
        isError={historyQuery.isError}
        onRetry={() => void historyQuery.refetch()}
        onSelectRun={(runId) => void handleLoadHistory(runId)}
        onPrefillConfig={handlePrefillConfig}
      />
    </div>
  );
}
