import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { eventBus } from "@/services/eventBus";
import type { KLineBar, KLineInterval, MarketType, SignalMarker } from "@/types/market";
import {
  calcBollingerBands,
  calcDonchian,
  calcEMA,
  calcMACD,
  calcSMA,
  toUtcSec,
} from "@/utils/indicators";
import { formatPrice, formatVolume } from "@/utils/format";

export interface ChartPriceLine {
  price: number;
  title: string;
  color: string;
  lineStyle?: "solid" | "dashed" | "dotted";
}

export interface KLineIndicatorsState {
  ma: boolean;
  ema200: boolean;
  boll: boolean;
  dc20: boolean;
  volume: boolean;
  macd: boolean;
  showMarkers: boolean;
  showPriceLines: boolean;
}

export interface KLineChartHandle {
  chart: IChartApi;
  candleSeries: ISeriesApi<"Candlestick">;
  focusRange: (fromTsMs: number, toTsMs: number, intervalMs?: number) => void;
}

interface KLineChartProps {
  symbol: string;
  market?: MarketType;
  interval: KLineInterval;
  bars: KLineBar[];
  indicators: KLineIndicatorsState;
  priceLines?: ChartPriceLine[];
  markers?: SignalMarker[];
  live?: boolean;
  onChartReady?: (handle: KLineChartHandle | null) => void;
}

export function KLineChart({
  symbol,
  market,
  interval,
  bars,
  indicators,
  priceLines = [],
  markers = [],
  live = false,
  onChartReady,
}: KLineChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const legendRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const markerApiRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const indicatorSeriesRef = useRef<Array<ISeriesApi<"Line"> | ISeriesApi<"Histogram">>>([]);
  const macdSeriesRef = useRef<Array<ISeriesApi<"Line"> | ISeriesApi<"Histogram">>>([]);
  const activePriceLinesRef = useRef<IPriceLine[]>([]);
  const barsBySecRef = useRef<Map<number, KLineBar>>(new Map());
  const latestBarRef = useRef<KLineBar | null>(null);
  const latestBarSecRef = useRef<number>(0);
  const symbolRef = useRef<string>(symbol);
  const intervalRef = useRef<KLineInterval>(interval);
  const lastFitTargetRef = useRef<string>("");

  symbolRef.current = symbol;
  intervalRef.current = interval;

  const renderLegend = (bar: KLineBar | null) => {
    const node = legendRef.current;
    if (!node) return;
    const symLabel = symbolRef.current.replace("/", "").toUpperCase();
    const ivLabel = intervalRef.current;
    if (!bar) {
      node.textContent = `${symLabel} · ${ivLabel}  O --  H --  L --  C --  V --`;
      return;
    }
    node.textContent = `${symLabel} · ${ivLabel}  O ${formatPrice(bar.open)}  H ${formatPrice(bar.high)}  L ${formatPrice(bar.low)}  C ${formatPrice(bar.close)}  V ${formatVolume(bar.volume)}`;
  };

  // 初始化图表实例与 ResizeObserver，卸载时彻底销毁防内存泄漏
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#0B0E11" },
        textColor: "#848E9C",
        fontSize: 12,
        fontFamily: '"JetBrains Mono Variable", "JetBrains Mono", "Consolas", monospace',
        panes: {
          enableResize: true,
          separatorColor: "#242B35",
          separatorHoverColor: "rgba(41, 98, 255, 0.35)",
        },
      },
      grid: {
        vertLines: { color: "#1A2029" },
        horzLines: { color: "#1A2029" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#3A4556", width: 1, style: LineStyle.Dashed, labelBackgroundColor: "#242B35" },
        horzLine: { color: "#3A4556", width: 1, style: LineStyle.Dashed, labelBackgroundColor: "#242B35" },
      },
      rightPriceScale: {
        borderColor: "#242B35",
        scaleMargins: { top: 0.08, bottom: 0.22 },
      },
      timeScale: {
        borderColor: "#242B35",
        timeVisible: true,
        secondsVisible: false,
      },
      width: el.clientWidth || 600,
      height: el.clientHeight || 360,
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#0ECB81",
      downColor: "#F6465D",
      borderUpColor: "#0ECB81",
      borderDownColor: "#F6465D",
      wickUpColor: "#0ECB81",
      wickDownColor: "#F6465D",
    });

    const volSeries = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
      priceLineVisible: false,
      lastValueVisible: false,
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: { top: 0.8, bottom: 0.0 },
    });

    const markerApi = createSeriesMarkers(candleSeries, []);

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volSeriesRef.current = volSeries;
    markerApiRef.current = markerApi;

    const handle: KLineChartHandle = {
      chart,
      candleSeries,
      focusRange: (fromTsMs: number, toTsMs: number, intervalMs?: number) => {
        const pad = Math.max((intervalMs ?? 3_600_000) * 18, (toTsMs - fromTsMs) * 2);
        chart.timeScale().setVisibleRange({
          from: toUtcSec(fromTsMs - pad),
          to: toUtcSec(toTsMs + pad),
        });
      },
    };
    onChartReady?.(handle);

    chart.subscribeCrosshairMove((param) => {
      if (!param.time) {
        renderLegend(latestBarRef.current);
        return;
      }
      const hovered = barsBySecRef.current.get(Number(param.time));
      renderLegend(hovered ?? latestBarRef.current);
    });

    const rafId = window.requestAnimationFrame(() => {
      if (!chart.autoSizeActive() && el.clientWidth > 0 && el.clientHeight > 0) {
        chart.resize(Math.floor(el.clientWidth), Math.floor(el.clientHeight));
      }
    });

    return () => {
      window.cancelAnimationFrame(rafId);
      onChartReady?.(null);
      indicatorSeriesRef.current = [];
      macdSeriesRef.current = [];
      activePriceLinesRef.current = [];
      markerApiRef.current = null;
      candleSeriesRef.current = null;
      volSeriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
    // 仅在挂载/卸载时重建图表实例，其余数据通过 series API 增量刷新
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 渲染完整历史 K 线与叠加指标
  useEffect(() => {
    const chart = chartRef.current;
    const candleSeries = candleSeriesRef.current;
    const volSeries = volSeriesRef.current;
    if (!chart || !candleSeries || !volSeries) return;

    const nextMap = new Map<number, KLineBar>();
    const candleData = bars.map((b) => {
      const t = toUtcSec(b.ts);
      nextMap.set(t, b);
      return {
        time: t,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      };
    });
    barsBySecRef.current = nextMap;
    const tail = bars.length > 0 ? bars[bars.length - 1] : null;
    latestBarRef.current = tail;
    latestBarSecRef.current = tail ? toUtcSec(tail.ts) : 0;
    renderLegend(latestBarRef.current);
    candleSeries.setData(candleData);

    if (indicators.volume) {
      volSeries.setData(
        bars.map((b) => ({
          time: toUtcSec(b.ts),
          value: b.volume,
          color: b.close >= b.open ? "rgba(14, 203, 129, 0.32)" : "rgba(246, 70, 93, 0.32)",
        }))
      );
      volSeries.applyOptions({ visible: true });
      chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.08, bottom: 0.22 } });
    } else {
      volSeries.applyOptions({ visible: false });
      chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.08, bottom: 0.08 } });
    }

    // 清理旧主图叠加指标序列
    for (const old of indicatorSeriesRef.current) {
      try {
        chart.removeSeries(old);
      } catch {
        // 忽略已移除序列
      }
    }
    indicatorSeriesRef.current = [];

    // 清理旧副图 MACD 序列
    for (const old of macdSeriesRef.current) {
      try {
        chart.removeSeries(old);
      } catch {
        // 忽略已移除序列
      }
    }
    macdSeriesRef.current = [];

    const addLine = (data: Array<{ time: UTCTimestamp; value: number }>, color: string, lineWidth: 1 | 2 = 1, style: LineStyle = LineStyle.Solid) => {
      if (!data.length) return;
      const s = chart.addSeries(LineSeries, {
        color,
        lineWidth,
        lineStyle: style,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      s.setData(data);
      indicatorSeriesRef.current.push(s);
    };

    if (indicators.ma) {
      addLine(calcSMA(bars, 7), "#F0B90B", 1);
      addLine(calcSMA(bars, 25), "#A855F7", 1);
      addLine(calcSMA(bars, 99), "#2962FF", 1);
    }
    if (indicators.ema200) {
      addLine(calcEMA(bars, 200), "#F0B90B", 2);
    }
    if (indicators.boll) {
      const bb = calcBollingerBands(bars, 20, 2);
      addLine(bb.upper, "#3B82F6", 1, LineStyle.Dashed);
      addLine(bb.middle, "#848E9C", 1);
      addLine(bb.lower, "#3B82F6", 1, LineStyle.Dashed);
    }
    if (indicators.dc20) {
      const dc = calcDonchian(bars, 20);
      addLine(dc.high, "#0ECB81", 1, LineStyle.Dotted);
      addLine(dc.low, "#F6465D", 1, LineStyle.Dotted);
    }

    // MACD 使用 Lightweight Charts v5 独立副图 Pane，杜绝与成交量柱挤压
    if (indicators.macd) {
      const macd = calcMACD(bars);
      const histS = chart.addSeries(
        HistogramSeries,
        { priceLineVisible: false, lastValueVisible: false },
        1
      );
      histS.setData(macd.hist);
      const difS = chart.addSeries(
        LineSeries,
        { color: "#F0B90B", lineWidth: 1, priceLineVisible: false, lastValueVisible: false },
        1
      );
      difS.setData(macd.dif);
      const deaS = chart.addSeries(
        LineSeries,
        { color: "#2962FF", lineWidth: 1, priceLineVisible: false, lastValueVisible: false },
        1
      );
      deaS.setData(macd.dea);
      macdSeriesRef.current.push(histS, difS, deaS);
      const panes = chart.panes();
      panes[0]?.setStretchFactor(0.74);
      panes[1]?.setStretchFactor(0.26);
    } else if (chart.panes().length > 1) {
      try {
        chart.removePane(1);
      } catch {
        // 忽略空副图清理异常
      }
    }

    // 仅在切换标的/周期或首次加载数据时重置缩放，开关指标保留当前视角
    const fitKey = `${market ?? "any"}:${symbol.replace("/", "").toUpperCase()}:${interval}`;
    if (bars.length > 0 && lastFitTargetRef.current !== fitKey) {
      lastFitTargetRef.current = fitKey;
      chart.timeScale().fitContent();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bars, symbol, market, interval, indicators.ma, indicators.ema200, indicators.boll, indicators.dc20, indicators.volume, indicators.macd]);

  // 买卖信号打标
  useEffect(() => {
    const api = markerApiRef.current;
    if (!api) return;
    if (!indicators.showMarkers || !markers.length) {
      api.setMarkers([]);
      return;
    }
    const formatted: Array<SeriesMarker<Time>> = markers
      .slice()
      .sort((a, b) => a.ts - b.ts)
      .map((m) => {
        const isBull =
          m.side === "OPEN_LONG" || m.side === "CLOSE_SHORT" || m.side === "PARTIAL_SHORT" || m.side === "BUY";
        const text =
          m.side === "OPEN_LONG"
            ? "开多"
            : m.side === "OPEN_SHORT"
              ? "开空"
              : m.side.startsWith("PARTIAL_")
                ? "分批"
                : m.side.startsWith("CLOSE_")
                  ? "平仓"
                  : m.side;
        return {
          time: toUtcSec(m.ts),
          position: isBull ? "belowBar" : "aboveBar",
          color: isBull ? "#0ECB81" : "#F6465D",
          shape: isBull ? "arrowUp" : "arrowDown",
          text,
        };
      });
    api.setMarkers(formatted);
  }, [markers, indicators.showMarkers]);

  // 动态持仓均价 / 止盈 / 止损 / 挂单价格线
  useEffect(() => {
    const series = candleSeriesRef.current;
    if (!series) return;
    for (const old of activePriceLinesRef.current) {
      series.removePriceLine(old);
    }
    activePriceLinesRef.current = [];
    if (!indicators.showPriceLines) return;

    for (const line of priceLines) {
      if (!Number.isFinite(line.price) || line.price <= 0) continue;
      const style =
        line.lineStyle === "solid"
          ? LineStyle.Solid
          : line.lineStyle === "dotted"
            ? LineStyle.Dotted
            : LineStyle.Dashed;
      const pl = series.createPriceLine({
        price: line.price,
        color: line.color,
        lineWidth: 1,
        lineStyle: style,
        axisLabelVisible: true,
        title: line.title,
      });
      activePriceLinesRef.current.push(pl);
    }
  }, [priceLines, indicators.showPriceLines]);

  // 高频实时 Tick 经 eventBus 直通 series.update()，完全绕过 React 重渲染
  useEffect(() => {
    if (!live) return;
    const normSym = symbol.replace("/", "").toUpperCase();
    return eventBus.on("kline:update", (evt) => {
      if (evt.symbol.replace("/", "").toUpperCase() !== normSym || evt.interval !== interval) return;
      if (market && evt.market && evt.market.toLowerCase() !== market.toLowerCase()) return;
      const candleSeries = candleSeriesRef.current;
      const volSeries = volSeriesRef.current;
      if (!candleSeries) return;
      const t = toUtcSec(evt.bar.ts);
      if (latestBarSecRef.current > 0 && t < latestBarSecRef.current) return;
      barsBySecRef.current.set(t, evt.bar);
      latestBarRef.current = evt.bar;
      latestBarSecRef.current = t;
      renderLegend(evt.bar);
      try {
        candleSeries.update({
          time: t,
          open: evt.bar.open,
          high: evt.bar.high,
          low: evt.bar.low,
          close: evt.bar.close,
        });
        if (volSeries && indicators.volume) {
          volSeries.update({
            time: t,
            value: evt.bar.volume,
            color: evt.bar.close >= evt.bar.open ? "rgba(14, 203, 129, 0.32)" : "rgba(246, 70, 93, 0.32)",
          });
        }
      } catch {
        // 忽略图表切换瞬间的乱序时间戳异常
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, symbol, market, interval, indicators.volume]);

  return (
    <div className="relative h-full w-full min-h-[180px] overflow-hidden">
      <div
        ref={legendRef}
        className="pointer-events-none absolute left-2.5 top-2 z-10 rounded bg-canvas/75 px-2 py-1 font-mono text-xs tabular-nums text-muted backdrop-blur-[2px]"
      />
      <div ref={containerRef} className="h-full w-full" />
    </div>
  );
}
