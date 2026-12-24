import { useEffect, useMemo, useRef, useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { Panel, PanelGroup, PanelResizeHandle } from "react-resizable-panels";
import { AlertTriangle, Pause, Play, RefreshCw, ShieldAlert, Trash2, X } from "lucide-react";
import { toast } from "sonner";
import { z } from "zod";
import {
  cancelAllOrders,
  cancelOrder,
  closePosition,
  controlStrategy,
  fetchKlines,
  fetchSettings,
  placeOrder,
} from "@/api/endpoints";
import { generateMockTerminalMarkers } from "@/api/mock/mockData";
import { KLineChart, type ChartPriceLine, type KLineIndicatorsState } from "@/components/charts/KLineChart";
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
import { Slider } from "@/components/ui/slider";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { wsClient } from "@/services/wsClient";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import { useTradingStore } from "@/stores/useTradingStore";
import type { KLineInterval } from "@/types/market";
import type { Order, Position, StrategyLogItem, StrategyLogLevel } from "@/types/trading";
import {
  formatCountdown,
  formatPct,
  formatPrice,
  formatQty,
  formatSignedUsdt,
  formatTime,
  formatUsdt,
  formatVolume,
  pnlColorClass,
} from "@/utils/format";
import {
  calcFee,
  calcMargin,
  calcNotional,
  calcOrderQuantityFromPercent,
  calcRiskRewardRatio,
  toDec,
} from "@/utils/math";

const INTERVALS: KLineInterval[] = ["1m", "5m", "15m", "1h", "4h", "1d"];
const LOG_LEVELS: Array<"ALL" | StrategyLogLevel> = ["ALL", "INFO", "SIGNAL", "ORDER", "RISK", "ERROR"];

const orderSchema = z
  .object({
    side: z.enum(["LONG", "SHORT"]),
    type: z.enum(["MARKET", "LIMIT"]),
    price: z.string().optional(),
    quantity: z.string().refine((v) => toDec(v).gt(0), "数量必须大于 0"),
    tpPrice: z.string().optional(),
    slPrice: z.string().optional(),
  })
  .superRefine((data, ctx) => {
    if (data.type === "LIMIT" && !toDec(data.price).gt(0)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["price"],
        message: "限价单必须填写大于 0 的委托价格",
      });
    }
  });

type OrderFormValues = z.infer<typeof orderSchema>;

type PendingConfirm =
  | { kind: "CLOSE"; pos: Position }
  | { kind: "REVERSE"; pos: Position }
  | { kind: "CANCEL"; order: Order }
  | { kind: "CANCEL_ALL" };

function makeClientOrderId(): string {
  const rand = Math.random().toString(16).slice(2, 6);
  return `b_ui_ord_${Date.now()}_${rand}`.slice(0, 36);
}

function PositionRow({
  pos,
  onClose,
  onReverse,
}: {
  pos: Position;
  onClose: (pos: Position) => void;
  onReverse: (pos: Position) => void;
}) {
  const prevMarkRef = useRef<number>(pos.markPrice);
  const prevPnlRef = useRef<number>(pos.unrealizedPnl);
  const [markFlash, setMarkFlash] = useState("");
  const [pnlFlash, setPnlFlash] = useState("");

  useEffect(() => {
    if (prevMarkRef.current !== pos.markPrice) {
      setMarkFlash(pos.markPrice > prevMarkRef.current ? "flash-up" : "flash-down");
      const timer = window.setTimeout(() => setMarkFlash(""), 260);
      prevMarkRef.current = pos.markPrice;
      return () => window.clearTimeout(timer);
    }
    return undefined;
  }, [pos.markPrice]);

  useEffect(() => {
    if (prevPnlRef.current !== pos.unrealizedPnl) {
      setPnlFlash(pos.unrealizedPnl > prevPnlRef.current ? "flash-up" : "flash-down");
      const timer = window.setTimeout(() => setPnlFlash(""), 260);
      prevPnlRef.current = pos.unrealizedPnl;
      return () => window.clearTimeout(timer);
    }
    return undefined;
  }, [pos.unrealizedPnl]);

  return (
    <tr className="border-b border-line/60 hover:bg-hover/60">
      <td className="px-3 py-2">
        <div className="flex items-center gap-1.5">
          <span className="font-mono font-medium">{pos.symbol}</span>
          <Badge variant={pos.side === "LONG" ? "up" : "down"}>
            {pos.side === "LONG" ? "多" : "空"} {pos.leverage}x
          </Badge>
        </div>
      </td>
      <td className="px-3 py-2 text-right num">{formatQty(pos.quantity, 4)}</td>
      <td className="px-3 py-2 text-right num">{formatPrice(pos.entryPrice)}</td>
      <td className={`px-3 py-2 text-right num rounded-sm ${markFlash}`}>{formatPrice(pos.markPrice)}</td>
      <td className="px-3 py-2 text-right num text-warn">{formatPrice(pos.liquidationPrice)}</td>
      <td className="px-3 py-2 text-right num">{formatUsdt(pos.margin)}</td>
      <td className={`px-3 py-2 text-right num font-medium rounded-sm ${pnlColorClass(pos.unrealizedPnl)} ${pnlFlash}`}>
        {formatSignedUsdt(pos.unrealizedPnl)} ({formatPct(pos.roePct)})
      </td>
      <td className="px-3 py-2 text-right num text-xs text-muted">
        {pos.stopLoss ? formatPrice(pos.stopLoss) : "--"} / {pos.takeProfit ? formatPrice(pos.takeProfit) : "--"}
      </td>
      <td className="px-3 py-2 text-right">
        <div className="inline-flex items-center gap-1">
          <Button variant="outline" size="xs" onClick={() => onReverse(pos)}>
            反手
          </Button>
          <Button variant="danger" size="xs" onClick={() => onClose(pos)}>
            市价平仓
          </Button>
        </div>
      </td>
    </tr>
  );
}

export function TerminalPage() {
  const activeSymbol = useMarketStore((s) => s.activeSymbol);
  const activeMarket = useMarketStore((s) => s.activeMarket);
  const interval = useMarketStore((s) => s.interval);
  const setIntervalTf = useMarketStore((s) => s.setInterval);
  const ticker = useMarketStore((s) => s.tickers[activeSymbol]);
  const wsStatus = useMarketStore((s) => s.wsStatus);

  const balance = useTradingStore((s) => s.balance);
  const positions = useTradingStore((s) => s.positions);
  const openOrders = useTradingStore((s) => s.openOrders);
  const strategies = useTradingStore((s) => s.strategies);
  const killSwitch = useTradingStore((s) => s.killSwitchState);
  const logs = useTradingStore((s) => s.logs);

  const mockMode = useSystemStore((s) => s.mockMode);
  const fatFingerUsd = useSystemStore((s) => s.fatFingerUsd);

  const [indicators, setIndicators] = useState<KLineIndicatorsState>({
    ma: false,
    ema200: true,
    boll: false,
    dc20: true,
    volume: true,
    macd: false,
    showMarkers: true,
    showPriceLines: true,
  });
  const [logFilter, setLogFilter] = useState<"ALL" | StrategyLogLevel>("ALL");
  const [logPaused, setLogPaused] = useState(false);
  const [frozenLogs, setFrozenLogs] = useState<StrategyLogItem[]>([]);
  const [sizePct, setSizePct] = useState(25);
  const [submitting, setSubmitting] = useState(false);
  const [countdown, setCountdown] = useState("--");
  const [flashClass, setFlashClass] = useState("");
  const [pendingFatFinger, setPendingFatFinger] = useState<{
    values: OrderFormValues;
    notionalText: string;
  } | null>(null);
  const [confirmAction, setConfirmAction] = useState<PendingConfirm | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const prevPriceRef = useRef<number | null>(null);

  // 断线保护不再跳过 Mock 模式，方便离线演练断线锁定
  const isLocked = wsStatus === "DISCONNECTED" || wsStatus === "STALE";

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: fetchSettings,
    staleTime: 60_000,
  });
  const leverage = settingsQuery.data?.config.leverage ?? 3;

  // 订阅当前标的 K 线与 Ticker
  useEffect(() => {
    const chs = [`kline:${activeSymbol}:${interval}`, `ticker:${activeSymbol}`];
    wsClient.subscribe(chs);
    return () => {
      wsClient.unsubscribe(chs);
    };
  }, [activeSymbol, interval]);

  // 价格变动背景闪烁
  useEffect(() => {
    const next = ticker?.last;
    if (!next) return;
    if (prevPriceRef.current !== null && prevPriceRef.current !== next) {
      setFlashClass(next > prevPriceRef.current ? "flash-up" : "flash-down");
      const timer = window.setTimeout(() => setFlashClass(""), 260);
      prevPriceRef.current = next;
      return () => window.clearTimeout(timer);
    }
    prevPriceRef.current = next;
    return undefined;
  }, [ticker?.last]);

  // 资金费率倒计时
  useEffect(() => {
    const tick = () => setCountdown(formatCountdown(ticker?.nextFundingTs));
    tick();
    const t = window.setInterval(tick, 1000);
    return () => window.clearInterval(t);
  }, [ticker?.nextFundingTs]);

  const { data: bars = [], isFetching, refetch } = useQuery({
    queryKey: ["klines", activeSymbol, interval, activeMarket, mockMode],
    queryFn: () => fetchKlines(activeSymbol, interval, 320, activeMarket),
    staleTime: 10_000,
  });

  const lastPrice = ticker?.last ?? bars[bars.length - 1]?.close ?? 0;

  const terminalMarkers = useMemo(
    () => (mockMode ? generateMockTerminalMarkers(bars) : []),
    [mockMode, bars]
  );

  const form = useForm<OrderFormValues>({
    resolver: zodResolver(orderSchema),
    defaultValues: {
      side: "LONG",
      type: "MARKET",
      price: "",
      quantity: "",
      tpPrice: "",
      slPrice: "",
    },
  });

  const watchSide = form.watch("side");
  const watchType = form.watch("type");
  const watchPrice = form.watch("price");
  const watchQty = form.watch("quantity");
  const watchTp = form.watch("tpPrice");
  const watchSl = form.watch("slPrice");

  const refOrderPrice =
    watchType === "LIMIT" && toDec(watchPrice).gt(0) ? toDec(watchPrice) : toDec(lastPrice);
  const hasPositiveQty = toDec(watchQty).gt(0);
  const estNotional = hasPositiveQty ? calcNotional(refOrderPrice, watchQty) : null;
  const estMargin = estNotional ? calcMargin(estNotional, leverage) : null;
  const estFee = estNotional ? calcFee(estNotional, "0.0005") : null;
  const estRR = calcRiskRewardRatio(watchSide, refOrderPrice, watchTp, watchSl);

  const applyPctSize = (pct: number) => {
    setSizePct(pct);
    if (refOrderPrice.lte(0)) return;
    const qty = calcOrderQuantityFromPercent(
      balance.availableBalance,
      pct,
      leverage,
      refOrderPrice,
      "0.0005"
    );
    form.setValue("quantity", qty.toString(), { shouldValidate: true });
  };

  const executeOrder = async (values: OrderFormValues) => {
    setSubmitting(true);
    try {
      await placeOrder({
        clientOrderId: makeClientOrderId(),
        symbol: activeSymbol,
        side: values.side,
        type: values.type,
        quantity: toDec(values.quantity).toNumber(),
        price:
          values.type === "LIMIT" && toDec(values.price).gt(0)
            ? toDec(values.price).toNumber()
            : undefined,
        tpPrice: toDec(values.tpPrice).gt(0) ? toDec(values.tpPrice).toNumber() : undefined,
        slPrice: toDec(values.slPrice).gt(0) ? toDec(values.slPrice).toNumber() : undefined,
      });
      toast.success(`已提交 ${activeSymbol} ${values.side === "LONG" ? "开多" : "开空"} 委托`);
      form.setValue("quantity", "");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "下单失败");
    } finally {
      setSubmitting(false);
    }
  };

  const onSubmitOrder = form.handleSubmit(async (values) => {
    if (isLocked) {
      toast.error("行情已断开，禁止开仓下单");
      return;
    }
    const orderPx =
      values.type === "LIMIT" && toDec(values.price).gt(0)
        ? toDec(values.price)
        : toDec(lastPrice);
    const notional = calcNotional(orderPx, values.quantity);
    if (notional.gt(fatFingerUsd)) {
      setPendingFatFinger({ values, notionalText: notional.toFixed(2) });
      return;
    }
    await executeOrder(values);
  });

  const handleConfirmAction = async () => {
    if (!confirmAction) return;
    setConfirmBusy(true);
    try {
      if (confirmAction.kind === "CLOSE") {
        await closePosition({ symbol: confirmAction.pos.symbol, side: confirmAction.pos.side });
        toast.success(`已市价平仓 ${confirmAction.pos.symbol}`);
      } else if (confirmAction.kind === "REVERSE") {
        const pos = confirmAction.pos;
        await closePosition({ symbol: pos.symbol, side: pos.side });
        await placeOrder({
          clientOrderId: makeClientOrderId(),
          symbol: pos.symbol,
          side: pos.side === "LONG" ? "SHORT" : "LONG",
          type: "MARKET",
          quantity: pos.quantity,
        });
        toast.success(`已反手 ${pos.symbol}（${pos.side === "LONG" ? "转空" : "转多"}）`);
      } else if (confirmAction.kind === "CANCEL") {
        await cancelOrder(confirmAction.order.orderId, confirmAction.order.symbol);
        toast.info(`已撤单 ${confirmAction.order.symbol}`);
      } else {
        await cancelAllOrders();
        toast.info("已撤销全部挂单");
      }
      setConfirmAction(null);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "操作失败");
    } finally {
      setConfirmBusy(false);
    }
  };

  // 组装图表价格线：持仓均价 / 止盈 / 止损 / 未成交限价挂单
  const priceLines = useMemo<ChartPriceLine[]>(() => {
    const lines: ChartPriceLine[] = [];
    for (const pos of positions) {
      if (pos.symbol !== activeSymbol) continue;
      lines.push({
        price: pos.entryPrice,
        title: `${pos.side === "LONG" ? "多" : "空"}均价`,
        color: "#2962FF",
        lineStyle: "dashed",
      });
      if (pos.stopLoss) {
        lines.push({ price: pos.stopLoss, title: "止损 SL", color: "#F6465D", lineStyle: "dashed" });
      }
      if (pos.takeProfit) {
        lines.push({ price: pos.takeProfit, title: "止盈 TP", color: "#0ECB81", lineStyle: "dashed" });
      }
    }
    for (const od of openOrders) {
      if (od.symbol === activeSymbol && od.price > 0) {
        lines.push({
          price: od.price,
          title: `挂单 ${od.side}`,
          color: "#F0B90B",
          lineStyle: "dotted",
        });
      }
    }
    return lines;
  }, [positions, openOrders, activeSymbol]);

  const sourceLogs = logPaused ? frozenLogs : logs;
  const filteredLogs = useMemo(
    () => (logFilter === "ALL" ? sourceLogs : sourceLogs.filter((l) => l.level === logFilter)),
    [sourceLogs, logFilter]
  );
  const hasNewLogsWhilePaused =
    logPaused && logs.length > 0 && logs[0]?.id !== frozenLogs[0]?.id;

  const anyRunning = strategies.some((s) => s.running);

  const toggleIndicator = (key: keyof KLineIndicatorsState) => {
    setIndicators((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const toggleLogPause = () => {
    setLogPaused((prev) => {
      const next = !prev;
      if (next) {
        setFrozenLogs(logs);
      }
      return next;
    });
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-canvas">
      {/* 顶部行情概览条 */}
      <div className="flex h-12 shrink-0 items-center justify-between gap-4 border-b border-line bg-panel px-4">
        <div className="flex items-center gap-4 min-w-0 overflow-x-auto">
          <div className="flex items-center gap-2 shrink-0">
            <span className="text-base font-semibold font-mono">{activeSymbol}</span>
            <Badge variant={activeMarket === "futures" ? "accent" : "muted"}>
              {activeMarket === "futures" ? "永续" : "现货"}
            </Badge>
          </div>
          <span className={`rounded px-1.5 py-0.5 text-lg font-bold num ${pnlColorClass(ticker?.changePct)} ${flashClass}`}>
            {formatPrice(lastPrice)}
          </span>
          <div className="flex items-center gap-4 text-xs shrink-0">
            <div>
              <span className="text-muted mr-1">24h涨跌</span>
              <span className={`num font-medium ${pnlColorClass(ticker?.changePct)}`}>{formatPct(ticker?.changePct)}</span>
            </div>
            <div>
              <span className="text-muted mr-1">24h高</span>
              <span className="num text-ink">{formatPrice(ticker?.high)}</span>
            </div>
            <div>
              <span className="text-muted mr-1">24h低</span>
              <span className="num text-ink">{formatPrice(ticker?.low)}</span>
            </div>
            <div>
              <span className="text-muted mr-1">24h额</span>
              <span className="num text-ink">{formatVolume(ticker?.volume)}</span>
            </div>
            {activeMarket === "futures" ? (
              <>
                <div>
                  <span className="text-muted mr-1">标记价</span>
                  <span className="num text-ink">{formatPrice(ticker?.markPrice ?? lastPrice)}</span>
                </div>
                <div>
                  <span className="text-muted mr-1">资金费率</span>
                  <span className={`num ${pnlColorClass(ticker?.fundingRate)}`}>
                    {ticker?.fundingRate !== undefined && ticker?.fundingRate !== null
                      ? formatPct(ticker.fundingRate * 100, 4)
                      : "--"}
                  </span>
                  <span className="num text-muted ml-1">({countdown})</span>
                </div>
              </>
            ) : null}
          </div>
        </div>
        <Button variant="ghost" size="xs" onClick={() => void refetch()} disabled={isFetching}>
          <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} /> 刷新
        </Button>
      </div>

      {/* 三区可拖拽终端布局 */}
      <PanelGroup direction="horizontal" autoSaveId="quant-terminal-h" className="flex-1 min-h-0">
        {/* 主左区：上方 K 线 + 下方实时台账 */}
        <Panel defaultSize={72} minSize={48} className="min-w-0">
          <PanelGroup direction="vertical" autoSaveId="quant-terminal-v" className="h-full">
            <Panel defaultSize={68} minSize={40} className="flex flex-col min-h-0 bg-canvas">
              {/* 图表工具栏 */}
              <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line bg-panel/60 px-3 overflow-x-auto">
                <div className="flex items-center gap-1 shrink-0">
                  {INTERVALS.map((iv) => (
                    <button
                      key={iv}
                      type="button"
                      onClick={() => setIntervalTf(iv)}
                      className={`rounded px-2.5 py-1 text-xs font-mono transition-colors ${
                        interval === iv
                          ? "bg-accent/20 text-[#6694ff] font-semibold"
                          : "text-muted hover:bg-hover hover:text-ink"
                      }`}
                    >
                      {iv}
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {([
                    ["ma", "MA"],
                    ["ema200", "EMA200"],
                    ["boll", "BOLL"],
                    ["dc20", "DC20"],
                    ["volume", "VOL"],
                    ["macd", "MACD"],
                    ["showPriceLines", "持仓线"],
                    ["showMarkers", "买卖点"],
                  ] as Array<[keyof KLineIndicatorsState, string]>).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => toggleIndicator(key)}
                      title={
                        key === "showMarkers" && terminalMarkers.length === 0
                          ? "当前标的无策略信号标记"
                          : undefined
                      }
                      className={`rounded border px-2 py-1 text-xs transition-colors ${
                        indicators[key]
                          ? "border-accent/50 bg-accent/15 text-ink"
                          : "border-transparent text-muted hover:bg-hover hover:text-ink"
                      } ${key === "showMarkers" && terminalMarkers.length === 0 ? "opacity-60" : ""}`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex-1 min-h-0">
                <KLineChart
                  symbol={activeSymbol}
                  interval={interval}
                  bars={bars}
                  indicators={indicators}
                  priceLines={priceLines}
                  markers={terminalMarkers}
                  live
                />
              </div>
            </Panel>

            <PanelResizeHandle className="h-1 bg-line hover:bg-accent transition-colors cursor-row-resize" />

            {/* 左下实时台账 */}
            <Panel defaultSize={32} minSize={18} className="flex flex-col min-h-0 bg-panel">
              <Tabs defaultValue="positions" className="flex h-full min-h-0 flex-col">
                <div className="flex items-center justify-between border-b border-line px-3 shrink-0">
                  <TabsList className="border-b-0">
                    <TabsTrigger value="positions">
                      当前持仓 (<span className="num">{positions.length}</span>)
                    </TabsTrigger>
                    <TabsTrigger value="orders">
                      当前委托 (<span className="num">{openOrders.length}</span>)
                    </TabsTrigger>
                    <TabsTrigger value="logs">
                      策略日志 (<span className="num">{logs.length}</span>)
                    </TabsTrigger>
                  </TabsList>
                </div>

                <TabsContent value="positions" className="flex-1 min-h-0 overflow-auto">
                  <table className="w-full text-left text-[13px]">
                    <thead className="sticky top-0 z-10 bg-elevated text-xs text-muted border-b border-line">
                      <tr>
                        <th className="px-3 py-2 font-medium">合约 / 方向</th>
                        <th className="px-3 py-2 text-right font-medium">数量</th>
                        <th className="px-3 py-2 text-right font-medium">开仓均价</th>
                        <th className="px-3 py-2 text-right font-medium">标记价格</th>
                        <th className="px-3 py-2 text-right font-medium">强平价</th>
                        <th className="px-3 py-2 text-right font-medium">保证金</th>
                        <th className="px-3 py-2 text-right font-medium">未实现盈亏 (ROE)</th>
                        <th className="px-3 py-2 text-right font-medium">止损 / 止盈</th>
                        <th className="px-3 py-2 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {positions.length === 0 ? (
                        <tr>
                          <td colSpan={9} className="py-10 text-center text-muted">
                            当前空仓，等待策略信号或右侧手动下单
                          </td>
                        </tr>
                      ) : (
                        positions.map((pos) => (
                          <PositionRow
                            key={`${pos.symbol}:${pos.side}`}
                            pos={pos}
                            onClose={(p) => setConfirmAction({ kind: "CLOSE", pos: p })}
                            onReverse={(p) => setConfirmAction({ kind: "REVERSE", pos: p })}
                          />
                        ))
                      )}
                    </tbody>
                  </table>
                </TabsContent>

                <TabsContent
                  value="orders"
                  className="flex-1 min-h-0 flex-col overflow-hidden data-[state=active]:flex"
                >
                  <div className="flex items-center justify-end border-b border-line px-3 py-1.5 shrink-0">
                    <Button
                      variant="ghost"
                      size="xs"
                      disabled={openOrders.length === 0}
                      onClick={() => setConfirmAction({ kind: "CANCEL_ALL" })}
                    >
                      <Trash2 className="h-3 w-3" /> 一键撤全单
                    </Button>
                  </div>
                  <div className="flex-1 min-h-0 overflow-auto">
                    <table className="w-full text-left text-[13px]">
                      <thead className="sticky top-0 z-10 bg-elevated text-xs text-muted border-b border-line">
                        <tr>
                          <th className="px-3 py-2 font-medium">时间</th>
                          <th className="px-3 py-2 font-medium">交易对</th>
                          <th className="px-3 py-2 font-medium">类型</th>
                          <th className="px-3 py-2 font-medium">方向</th>
                          <th className="px-3 py-2 text-right font-medium">委托价</th>
                          <th className="px-3 py-2 text-right font-medium">数量 / 已成</th>
                          <th className="px-3 py-2 text-right font-medium">操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {openOrders.length === 0 ? (
                          <tr>
                            <td colSpan={7} className="py-10 text-center text-muted">暂无未成交委托</td>
                          </tr>
                        ) : (
                          openOrders.map((od) => (
                            <tr key={od.orderId} className="border-b border-line/60 hover:bg-hover/60">
                              <td className="px-3 py-2 num text-muted">{formatTime(od.createdAtTs, true)}</td>
                              <td className="px-3 py-2 font-mono">{od.symbol}</td>
                              <td className="px-3 py-2">{od.type}</td>
                              <td
                                className={`px-3 py-2 font-medium ${
                                  od.side.includes("LONG") || od.side === "BUY" ? "text-up" : "text-down"
                                }`}
                              >
                                {od.side}
                              </td>
                              <td className="px-3 py-2 text-right num">{formatPrice(od.price)}</td>
                              <td className="px-3 py-2 text-right num">
                                {formatQty(od.quantity, 4)} / {formatQty(od.filledQty, 4)}
                              </td>
                              <td className="px-3 py-2 text-right">
                                <Button
                                  variant="ghost"
                                  size="xs"
                                  onClick={() => setConfirmAction({ kind: "CANCEL", order: od })}
                                >
                                  <X className="h-3 w-3" /> 撤单
                                </Button>
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </TabsContent>

                <TabsContent
                  value="logs"
                  className="flex-1 min-h-0 flex-col overflow-hidden data-[state=active]:flex"
                >
                  <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-1.5 shrink-0">
                    <div className="flex items-center gap-1 overflow-x-auto">
                      {LOG_LEVELS.map((lvl) => (
                        <button
                          key={lvl}
                          type="button"
                          onClick={() => setLogFilter(lvl)}
                          className={`rounded px-2 py-0.5 text-xs font-mono ${
                            logFilter === lvl ? "bg-accent/20 text-[#6694ff]" : "text-muted hover:text-ink"
                          }`}
                        >
                          {lvl}
                        </button>
                      ))}
                      {hasNewLogsWhilePaused ? (
                        <Badge variant="warn" className="ml-1">已暂停 · 有新日志</Badge>
                      ) : null}
                    </div>
                    <Button variant="ghost" size="xs" onClick={toggleLogPause}>
                      {logPaused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
                      {logPaused ? "继续滚屏" : "暂停滚屏"}
                    </Button>
                  </div>
                  <div className="flex-1 overflow-y-auto px-3 py-2 font-mono text-xs space-y-1.5">
                    {filteredLogs.length === 0 ? (
                      <div className="py-6 text-center text-muted">暂无策略日志</div>
                    ) : (
                      filteredLogs.map((log) => (
                        <div key={log.id} className="flex gap-2 border-b border-line/40 pb-1">
                          <span className="shrink-0 text-muted tabular-nums">{formatTime(log.ts, true)}</span>
                          <span
                            className={`shrink-0 w-12 font-semibold ${
                              log.level === "ERROR" || log.level === "RISK"
                                ? "text-down"
                                : log.level === "ORDER"
                                  ? "text-up"
                                  : log.level === "SIGNAL"
                                    ? "text-warn"
                                    : "text-[#6694ff]"
                            }`}
                          >
                            {log.level}
                          </span>
                          <span className="text-ink break-all">{log.message}</span>
                        </div>
                      ))
                    )}
                  </div>
                </TabsContent>
              </Tabs>
            </Panel>
          </PanelGroup>
        </Panel>

        <PanelResizeHandle className="w-1 bg-line hover:bg-accent transition-colors cursor-col-resize" />

        {/* 主右区：策略运行控制 + 快捷交易面板（紧凑布局确保 1440×900 主按钮完整可见） */}
        <Panel defaultSize={28} minSize={22} maxSize={40} className="flex flex-col gap-2 overflow-y-auto bg-panel p-2.5">
          {/* 账户资金摘要 */}
          <div className="rounded border border-line bg-canvas p-2.5 space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-xs text-muted">总权益 (USDT)</span>
              <span className={`num text-xs ${pnlColorClass(balance.todayPnl)}`}>
                今日 {formatSignedUsdt(balance.todayPnl)}
              </span>
            </div>
            <div className="text-xl font-bold num leading-tight text-ink">{formatUsdt(balance.totalEquity)}</div>
            <div className="grid grid-cols-2 gap-2 border-t border-line pt-1.5 text-xs">
              <div>
                <div className="text-muted">可用保证金</div>
                <div className="num font-medium">{formatUsdt(balance.availableBalance)}</div>
              </div>
              <div className="text-right">
                <div className="text-muted">未实现盈亏</div>
                <div className={`num font-medium ${pnlColorClass(balance.unrealizedPnl)}`}>
                  {formatSignedUsdt(balance.unrealizedPnl)}
                </div>
              </div>
            </div>
            <div className="space-y-1 pt-0.5">
              <div className="flex justify-between text-xs text-muted num">
                <span>峰值回撤</span>
                <span>{killSwitch.drawdownPct.toFixed(2)}% / 20%</span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-hover">
                <div
                  className={`h-full transition-all ${killSwitch.drawdownPct >= 14 ? "bg-down" : "bg-accent"}`}
                  style={{ width: `${Math.min(100, (killSwitch.drawdownPct / 20) * 100)}%` }}
                />
              </div>
            </div>
          </div>

          {/* 策略运行控制卡 */}
          <div className="rounded border border-line bg-canvas p-2.5 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-sm font-semibold">自动策略控制</span>
              <Badge variant={killSwitch.systemHalted ? "down" : anyRunning ? "up" : "muted"}>
                {killSwitch.systemHalted ? "风控熔断" : anyRunning ? "运行中" : "已暂停"}
              </Badge>
            </div>

            {killSwitch.systemHalted ? (
              <div className="rounded border border-down/40 bg-down/10 p-2 text-xs text-down space-y-1.5">
                <div className="flex items-center gap-1.5">
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                  <span>{killSwitch.haltReason || "系统已触发熔断锁死"}</span>
                </div>
                <Button
                  variant="sell"
                  size="xs"
                  className="w-full"
                  onClick={() => {
                    void controlStrategy({ action: "RESUME_HALT" })
                      .then(() => toast.success("已解除熔断锁死"))
                      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "操作失败"));
                  }}
                >
                  解除熔断
                </Button>
              </div>
            ) : null}

            <div className="space-y-1">
              {strategies.map((st) => {
                const disableEnable = !st.enabled && isLocked;
                return (
                  <button
                    key={st.id}
                    type="button"
                    disabled={disableEnable}
                    onClick={() => {
                      void controlStrategy({ action: st.enabled ? "PAUSE" : "START", strategyId: st.id })
                        .then(() => toast.info(`${st.name} 已${st.enabled ? "暂停" : "开启"}`))
                        .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "切换失败"));
                    }}
                    className={`flex w-full items-center justify-between rounded border px-2 py-1 text-left text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                      st.enabled
                        ? "border-up/40 bg-up/10 text-ink"
                        : "border-line bg-panel text-muted hover:text-ink"
                    }`}
                  >
                    <span className="truncate font-medium">{st.name}</span>
                    <span className={`ml-2 shrink-0 text-xs font-mono ${st.enabled ? "text-up" : "text-muted"}`}>
                      {st.enabled ? "ON" : "OFF"}
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              <Button
                variant={anyRunning ? "danger" : "buy"}
                size="sm"
                disabled={!anyRunning && isLocked}
                onClick={() => {
                  void controlStrategy({ action: anyRunning ? "PAUSE" : "START" })
                    .then(() => toast.info(anyRunning ? "已暂停全部策略" : "已启动自动策略"))
                    .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "操作失败"));
                }}
              >
                {anyRunning ? "暂停引擎" : "启动引擎"}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                disabled={isLocked}
                onClick={() => {
                  void controlStrategy({ action: "SCAN_ONCE" })
                    .then(() => toast.success("已完成一轮全池扫描"))
                    .catch((e: unknown) => toast.error(e instanceof Error ? e.message : "扫描失败"));
                }}
              >
                立即扫一轮
              </Button>
            </div>
          </div>

          {/* 快捷下单与手动干预面板 */}
          <form onSubmit={onSubmitOrder} noValidate className="rounded border border-line bg-canvas p-2.5 space-y-2">
            <div className="text-sm font-semibold">快捷交易与干预</div>

            <div className="grid grid-cols-2 gap-1 rounded bg-panel p-0.5">
              <button
                type="button"
                onClick={() => form.setValue("side", "LONG")}
                className={`rounded py-1.5 text-sm font-semibold transition-colors ${
                  watchSide === "LONG" ? "bg-up text-[#061812]" : "text-muted hover:text-ink"
                }`}
              >
                做多 / 买入
              </button>
              <button
                type="button"
                onClick={() => form.setValue("side", "SHORT")}
                className={`rounded py-1.5 text-sm font-semibold transition-colors ${
                  watchSide === "SHORT" ? "bg-down text-white" : "text-muted hover:text-ink"
                }`}
              >
                做空 / 卖出
              </button>
            </div>

            <div className="flex gap-1.5 text-xs">
              {(["MARKET", "LIMIT"] as const).map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => form.setValue("type", t)}
                  className={`h-7 rounded border px-2.5 font-medium transition-colors ${
                    watchType === t
                      ? "border-accent bg-accent/15 text-ink"
                      : "border-line bg-panel text-muted hover:text-ink"
                  }`}
                >
                  {t === "MARKET" ? "市价单" : "限价单"}
                </button>
              ))}
            </div>

            {watchType === "LIMIT" ? (
              <div className="space-y-0.5">
                <div className="flex justify-between text-xs text-muted">
                  <span>委托价格</span>
                  <button
                    type="button"
                    className="text-[#6694ff] hover:underline"
                    onClick={() => form.setValue("price", formatPrice(lastPrice), { shouldValidate: true })}
                  >
                    填入最新价
                  </button>
                </div>
                <Input
                  {...form.register("price")}
                  placeholder="USDT"
                  aria-invalid={Boolean(form.formState.errors.price)}
                  className={`num h-8 ${form.formState.errors.price ? "border-down" : ""}`}
                />
                <p className="min-h-[16px] text-xs text-down">
                  {form.formState.errors.price?.message ?? ""}
                </p>
              </div>
            ) : null}

            <div className="space-y-0.5">
              <div className="flex justify-between text-xs text-muted">
                <span>下单数量</span>
                <span className="num">比例 {sizePct}%</span>
              </div>
              <Input
                {...form.register("quantity")}
                placeholder="0.00"
                aria-invalid={Boolean(form.formState.errors.quantity)}
                className={`num h-8 ${form.formState.errors.quantity ? "border-down" : ""}`}
              />
              <p className="min-h-[16px] text-xs text-down">
                {form.formState.errors.quantity?.message ?? ""}
              </p>
              <Slider
                value={[sizePct]}
                min={0}
                max={100}
                step={5}
                onValueChange={([v]) => applyPctSize(v)}
                className="py-1"
              />
              <div className="grid grid-cols-5 gap-1">
                {[10, 25, 50, 75, 100].map((p) => (
                  <button
                    key={p}
                    type="button"
                    onClick={() => applyPctSize(p)}
                    className="rounded border border-line bg-panel py-1 text-xs font-mono text-muted hover:border-accent hover:text-ink"
                  >
                    {p}%
                  </button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <div className="space-y-0.5">
                <span className="text-xs text-muted">止盈 TP（可选）</span>
                <Input {...form.register("tpPrice")} placeholder="USDT" className="num h-8" />
              </div>
              <div className="space-y-0.5">
                <span className="text-xs text-muted">止损 SL（可选）</span>
                <Input {...form.register("slPrice")} placeholder="USDT" className="num h-8" />
              </div>
            </div>

            <div className="space-y-1 border-t border-line pt-1.5 text-xs">
              <div className="flex justify-between">
                <span className="text-muted">预估保证金 ({leverage}x)</span>
                <span className="num">{estMargin ? `${estMargin.toFixed(2)} USDT` : "--"}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">预估手续费</span>
                <span className="num">{estFee ? `${estFee.toFixed(4)} USDT` : "--"}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">预估盈亏比</span>
                <span className="num">{estRR ? `${estRR.toFixed(2)} : 1` : "--"}</span>
              </div>
            </div>

            <Button
              type="submit"
              variant={isLocked ? "secondary" : watchSide === "LONG" ? "buy" : "sell"}
              className={`w-full ${isLocked ? "border-warn/40 bg-warn/10 text-warn opacity-100" : ""}`}
              disabled={isLocked || submitting}
            >
              {isLocked
                ? "行情已断开，禁止下单"
                : submitting
                  ? "提交中…"
                  : watchSide === "LONG"
                    ? `开多 ${activeSymbol}`
                    : `开空 ${activeSymbol}`}
            </Button>
          </form>
        </Panel>
      </PanelGroup>

      {/* 胖手指保护确认弹窗（替代原生 window.confirm） */}
      <Dialog open={pendingFatFinger !== null} onOpenChange={(o) => !o && setPendingFatFinger(null)}>
        <DialogContent className="border-warn/50">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-warn">
              <AlertTriangle className="h-4 w-4" />
              胖手指大额下单确认
            </DialogTitle>
            <DialogDescription>
              当前委托名义价值超过本地确认阈值（{fatFingerUsd} USDT），请核对后再提交。
            </DialogDescription>
          </DialogHeader>
          {pendingFatFinger ? (
            <div className="mb-3 rounded border border-line bg-canvas p-3 text-sm space-y-1">
              <div className="num">
                标的：<strong className="text-ink">{activeSymbol}</strong> · 方向：
                <strong className={pendingFatFinger.values.side === "LONG" ? "text-up" : "text-down"}>
                  {pendingFatFinger.values.side === "LONG" ? "开多" : "开空"}
                </strong>
              </div>
              <div className="num text-muted">
                名义额：<strong className="text-warn">{pendingFatFinger.notionalText} USDT</strong> · 数量：
                <strong className="text-ink">{pendingFatFinger.values.quantity}</strong>
              </div>
            </div>
          ) : null}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setPendingFatFinger(null)}>取消</Button>
            <Button
              variant={pendingFatFinger?.values.side === "LONG" ? "buy" : "sell"}
              disabled={submitting}
              onClick={() => {
                const payload = pendingFatFinger?.values;
                setPendingFatFinger(null);
                if (payload) void executeOrder(payload);
              }}
            >
              确认提交委托
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* 平仓 / 反手 / 撤单 统一暗色二次确认弹窗 */}
      <Dialog open={confirmAction !== null} onOpenChange={(o) => !o && setConfirmAction(null)}>
        <DialogContent className={isLocked ? "border-warn/50" : undefined}>
          <DialogHeader>
            <DialogTitle>
              {confirmAction?.kind === "CLOSE"
                ? `确认市价平仓 ${confirmAction.pos.symbol}`
                : confirmAction?.kind === "REVERSE"
                  ? `确认一键反手 ${confirmAction.pos.symbol}`
                  : confirmAction?.kind === "CANCEL"
                    ? `确认撤单 ${confirmAction.order.symbol}`
                    : "确认撤销全部挂单"}
            </DialogTitle>
            <DialogDescription>
              {confirmAction?.kind === "CLOSE"
                ? `将以市价平掉 ${confirmAction.pos.side === "LONG" ? "多单" : "空单"} 数量 ${confirmAction.pos.quantity}。`
                : confirmAction?.kind === "REVERSE"
                  ? `将先平掉当前 ${confirmAction.pos.side === "LONG" ? "多单" : "空单"}，再以同数量市价开出反向仓位。`
                  : confirmAction?.kind === "CANCEL"
                    ? `撤回 ${confirmAction.order.side} ${confirmAction.order.quantity} @ ${formatPrice(confirmAction.order.price)} 挂单。`
                    : `将撤销当前全部 ${openOrders.length} 笔未成交挂单。`}
            </DialogDescription>
          </DialogHeader>
          {isLocked ? (
            <div className="mb-3 rounded border border-warn/40 bg-warn/10 p-2.5 text-xs text-warn">
              注意：当前 WebSocket 已断开，指令将通过 REST 应急提交，可能存在成交滑点与状态回报延迟。
            </div>
          ) : null}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirmAction(null)}>取消</Button>
            <Button
              variant={confirmAction?.kind === "CANCEL" || confirmAction?.kind === "CANCEL_ALL" ? "warn" : "sell"}
              disabled={confirmBusy}
              onClick={handleConfirmAction}
            >
              {confirmBusy ? "执行中…" : "确认执行"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
