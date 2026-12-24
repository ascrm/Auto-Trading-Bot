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
import type { KLineBar, KLineInterval, SignalMarker } from "@/types/market";
import {
  calcBollingerBands,
  calcDonchian,
  calcEMA,
  calcMACD,
  calcSMA,
  toUtcSec,
} from "@/utils/indicators";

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
  focusRange: (fromTsMs: number, toTsMs: number) => void;
}

interface KLineChartProps {
  symbol: string;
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
  interval,
  bars,
  indicators,
  priceLines = [],
  markers = [],
  live = false,
  onChartReady,
}: KLineChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const markerApiRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const indicatorSeriesRef = useRef<Array<ISeriesApi<"Line"> | ISeriesApi<"Histogram">>>([]);
  const activePriceLinesRef = useRef<IPriceLine[]>([]);

  // 初始化图表实例与 ResizeObserver，卸载时彻底销毁防内存泄漏
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#0B0E11" },
        textColor: "#848E9C",
        fontSize: 11,
        fontFamily: '"JetBrains Mono", "Consolas", monospace',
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
        scaleMargins: { top: 0.08, bottom: 0.24 },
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
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: { top: 0.78, bottom: 0.0 },
    });

    const markerApi = createSeriesMarkers(candleSeries, []);

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volSeriesRef.current = volSeries;
    markerApiRef.current = markerApi;

    const handle: KLineChartHandle = {
      chart,
      candleSeries,
      focusRange: (fromTsMs: number, toTsMs: number) => {
        const pad = Math.max(3600_000 * 6, (toTsMs - fromTsMs) * 2);
        chart.timeScale().setVisibleRange({
          from: toUtcSec(fromTsMs - pad),
          to: toUtcSec(toTsMs + pad),
        });
      },
    };
    onChartReady?.(handle);

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const { width, height } = entry.contentRect;
        if (width > 0 && height > 0) {
          chart.applyOptions({ width: Math.floor(width), height: Math.floor(height) });
        }
      }
    });
    observer.observe(el);

    return () => {
      onChartReady?.(null);
      observer.disconnect();
      indicatorSeriesRef.current = [];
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

    const candleData = bars.map((b) => ({
      time: toUtcSec(b.ts),
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
    }));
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
    } else {
      volSeries.applyOptions({ visible: false });
    }

    // 清理旧指标序列
    for (const old of indicatorSeriesRef.current) {
      try {
        chart.removeSeries(old);
      } catch {
        // 忽略已移除序列
      }
    }
    indicatorSeriesRef.current = [];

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
    if (indicators.macd) {
      const macd = calcMACD(bars);
      chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.06, bottom: 0.34 } });
      chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.68, bottom: 0.2 } });
      const histS = chart.addSeries(HistogramSeries, { priceScaleId: "macd", priceLineVisible: false, lastValueVisible: false });
      histS.setData(macd.hist);
      const difS = chart.addSeries(LineSeries, { color: "#F0B90B", lineWidth: 1, priceScaleId: "macd", priceLineVisible: false, lastValueVisible: false });
      difS.setData(macd.dif);
      const deaS = chart.addSeries(LineSeries, { color: "#2962FF", lineWidth: 1, priceScaleId: "macd", priceLineVisible: false, lastValueVisible: false });
      deaS.setData(macd.dea);
      chart.priceScale("macd").applyOptions({ scaleMargins: { top: 0.82, bottom: 0.02 } });
      indicatorSeriesRef.current.push(histS, difS, deaS);
    } else {
      chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.08, bottom: 0.24 } });
      chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.78, bottom: 0.0 } });
    }

    if (bars.length > 0) {
      chart.timeScale().fitContent();
    }
  }, [bars, indicators.ma, indicators.ema200, indicators.boll, indicators.dc20, indicators.volume, indicators.macd]);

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
      if (evt.symbol !== normSym || evt.interval !== interval) return;
      const candleSeries = candleSeriesRef.current;
      const volSeries = volSeriesRef.current;
      if (!candleSeries) return;
      const t = toUtcSec(evt.bar.ts);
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
    });
  }, [live, symbol, interval, indicators.volume]);

  return <div ref={containerRef} className="h-full w-full min-h-[180px]" />;
}
