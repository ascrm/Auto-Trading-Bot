import { useEffect, useMemo, useRef, useState } from "react";
import {
  AreaSeries,
  ColorType,
  createChart,
  CrosshairMode,
  LineSeries,
  LineStyle,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { FastForward, Play, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { DrawdownPoint, EquityPoint } from "@/types/backtest";
import { formatPct, formatUsdt } from "@/utils/format";
import { toUtcSec } from "@/utils/indicators";

export interface SyncedEquityChartHandle {
  chart: IChartApi;
  equitySeries: ISeriesApi<"Line">;
  focusRange: (fromTsMs: number, toTsMs: number, intervalMs?: number) => void;
}

interface SyncedEquityChartProps {
  equityCurve: EquityPoint[];
  drawdownCurve: DrawdownPoint[];
  initialUsdt: number;
  replayKey?: string;
  onChartReady?: (handle: SyncedEquityChartHandle | null) => void;
  onReplayingChange?: (replaying: boolean) => void;
}

interface CleanEquityPoint {
  time: UTCTimestamp;
  equity: number;
  benchmark: number | null;
}

interface CleanDrawdownPoint {
  time: UTCTimestamp;
  drawdownPct: number;
}

function dedupeEquity(points: EquityPoint[]): CleanEquityPoint[] {
  const byTime = new Map<number, CleanEquityPoint>();
  for (const p of points) {
    if (!Number.isFinite(p.ts) || !Number.isFinite(p.equity)) continue;
    const t = toUtcSec(p.ts);
    byTime.set(t, {
      time: t,
      equity: p.equity,
      benchmark:
        p.benchmark !== undefined && p.benchmark !== null && Number.isFinite(p.benchmark)
          ? p.benchmark
          : null,
    });
  }
  return Array.from(byTime.values()).sort((a, b) => a.time - b.time);
}

function dedupeDrawdown(points: DrawdownPoint[]): CleanDrawdownPoint[] {
  const byTime = new Map<number, CleanDrawdownPoint>();
  for (const p of points) {
    if (!Number.isFinite(p.ts) || !Number.isFinite(p.drawdownPct)) continue;
    const t = toUtcSec(p.ts);
    byTime.set(t, {
      time: t,
      drawdownPct: p.drawdownPct > 0 ? -p.drawdownPct : p.drawdownPct,
    });
  }
  return Array.from(byTime.values()).sort((a, b) => a.time - b.time);
}

export function SyncedEquityChart({
  equityCurve,
  drawdownCurve,
  initialUsdt,
  replayKey,
  onChartReady,
  onReplayingChange,
}: SyncedEquityChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const replayPctRef = useRef<HTMLSpanElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const equitySeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const benchSeriesRef = useRef<ISeriesApi<"Line"> | null>(null);
  const ddSeriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const rafRef = useRef<number | null>(null);
  const replayIdxRef = useRef<number>(0);
  const onReplayingChangeRef = useRef(onReplayingChange);
  onReplayingChangeRef.current = onReplayingChange;

  const [isReplaying, setIsReplaying] = useState(false);
  const [completedOnce, setCompletedOnce] = useState(false);

  const setReplaying = (next: boolean) => {
    setIsReplaying(next);
    onReplayingChangeRef.current?.(next);
  };

  const cleanEq = useMemo(() => dedupeEquity(equityCurve), [equityCurve]);
  const cleanDd = useMemo(() => dedupeDrawdown(drawdownCurve), [drawdownCurve]);

  const stopRaf = () => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  };

  const renderAllData = () => {
    stopRaf();
    const chart = chartRef.current;
    const eqS = equitySeriesRef.current;
    const bmS = benchSeriesRef.current;
    const ddS = ddSeriesRef.current;
    if (!chart || !eqS || !bmS || !ddS) return;

    eqS.setData(cleanEq.map((p) => ({ time: p.time, value: p.equity })));
    bmS.setData(
      cleanEq
        .filter((p): p is CleanEquityPoint & { benchmark: number } => p.benchmark !== null)
        .map((p) => ({ time: p.time, value: p.benchmark }))
    );
    ddS.setData(cleanDd.map((p) => ({ time: p.time, value: p.drawdownPct })));
    if (cleanEq.length > 0) {
      chart.timeScale().fitContent();
    }
    setReplaying(false);
    setCompletedOnce(cleanEq.length > 0);
    if (replayPctRef.current) {
      replayPctRef.current.textContent = "回放中 100%";
    }
  };

  const startReplay = () => {
    stopRaf();
    const chart = chartRef.current;
    const eqS = equitySeriesRef.current;
    const bmS = benchSeriesRef.current;
    const ddS = ddSeriesRef.current;
    if (!chart || !eqS || !bmS || !ddS || cleanEq.length < 3) {
      renderAllData();
      return;
    }

    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) {
      renderAllData();
      return;
    }

    const ddMap = new Map<number, number>();
    for (const d of cleanDd) ddMap.set(d.time, d.drawdownPct);

    eqS.setData([]);
    bmS.setData([]);
    ddS.setData([]);
    replayIdxRef.current = 0;
    setReplaying(true);
    setCompletedOnce(false);
    if (replayPctRef.current) {
      replayPctRef.current.textContent = "回放中 0%";
    }

    // 约 1.8 秒内完成整条净值曲线回放，根据点数自适应每帧步长
    const step = Math.max(1, Math.ceil(cleanEq.length / 100));
    let frameCount = 0;

    const tick = () => {
      const start = replayIdxRef.current;
      const end = Math.min(cleanEq.length, start + step);
      for (let i = start; i < end; i++) {
        const pt = cleanEq[i];
        eqS.update({ time: pt.time, value: pt.equity });
        if (pt.benchmark !== null) {
          bmS.update({ time: pt.time, value: pt.benchmark });
        }
        const ddVal = ddMap.get(pt.time);
        if (ddVal !== undefined) {
          ddS.update({ time: pt.time, value: ddVal });
        }
      }
      replayIdxRef.current = end;
      frameCount += 1;
      if (replayPctRef.current) {
        replayPctRef.current.textContent = `回放中 ${Math.round((end / cleanEq.length) * 100)}%`;
      }

      if (end < cleanEq.length) {
        if (frameCount % 12 === 0) {
          chart.timeScale().fitContent();
        }
        rafRef.current = window.requestAnimationFrame(tick);
      } else {
        chart.timeScale().fitContent();
        rafRef.current = null;
        setCompletedOnce(true);
        setReplaying(false);
      }
    };

    rafRef.current = window.requestAnimationFrame(tick);
  };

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
      },
      grid: {
        vertLines: { color: "#1A2029" },
        horzLines: { color: "#1A2029" },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: "#3A4556",
          width: 1,
          style: LineStyle.Dashed,
          labelBackgroundColor: "#242B35",
        },
        horzLine: {
          color: "#3A4556",
          width: 1,
          style: LineStyle.Dashed,
          labelBackgroundColor: "#242B35",
        },
      },
      rightPriceScale: {
        borderColor: "#242B35",
        scaleMargins: { top: 0.1, bottom: 0.34 },
      },
      timeScale: {
        borderColor: "#242B35",
        timeVisible: true,
        secondsVisible: false,
      },
      width: el.clientWidth || 600,
      height: el.clientHeight || 220,
    });

    const equitySeries = chart.addSeries(LineSeries, {
      color: "#2962FF",
      lineWidth: 2,
      priceFormat: {
        type: "custom",
        minMove: 0.01,
        formatter: (price: number) => `${price.toFixed(1)} U`,
      },
      title: "策略净值",
    });

    const benchSeries = chart.addSeries(LineSeries, {
      color: "#848E9C",
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      priceFormat: {
        type: "custom",
        minMove: 0.01,
        formatter: (price: number) => `${price.toFixed(1)} U`,
      },
      title: "买入持有",
    });

    const ddSeries = chart.addSeries(AreaSeries, {
      priceScaleId: "dd",
      lineColor: "#F6465D",
      topColor: "rgba(246, 70, 93, 0.04)",
      bottomColor: "rgba(246, 70, 93, 0.32)",
      lineWidth: 1,
      invertFilledArea: true,
      priceFormat: {
        type: "custom",
        minMove: 0.01,
        formatter: (price: number) => `${price.toFixed(1)}%`,
      },
      title: "回撤%",
    });

    chart.priceScale("dd").applyOptions({
      scaleMargins: { top: 0.72, bottom: 0.02 },
      borderColor: "#242B35",
    });

    chartRef.current = chart;
    equitySeriesRef.current = equitySeries;
    benchSeriesRef.current = benchSeries;
    ddSeriesRef.current = ddSeries;

    onChartReady?.({
      chart,
      equitySeries,
      focusRange: (fromTsMs: number, toTsMs: number, intervalMs?: number) => {
        const pad = Math.max((intervalMs ?? 3_600_000) * 18, (toTsMs - fromTsMs) * 2);
        chart.timeScale().setVisibleRange({
          from: toUtcSec(fromTsMs - pad),
          to: toUtcSec(toTsMs + pad),
        });
      },
    });

    return () => {
      stopRaf();
      onReplayingChangeRef.current?.(false);
      onChartReady?.(null);
      equitySeriesRef.current = null;
      benchSeriesRef.current = null;
      ddSeriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
    // 仅在挂载/卸载时初始化与销毁图表实例
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 新回测结果到来时自动触发动态净值曲线回放动画
  useEffect(() => {
    if (cleanEq.length === 0) {
      stopRaf();
      equitySeriesRef.current?.setData([]);
      benchSeriesRef.current?.setData([]);
      ddSeriesRef.current?.setData([]);
      setReplaying(false);
      setCompletedOnce(false);
      return;
    }
    if (replayKey) {
      startReplay();
    } else {
      renderAllData();
    }
    return () => stopRaf();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cleanEq, cleanDd, replayKey]);

  const lastEq = cleanEq[cleanEq.length - 1];
  const minDd = cleanDd.reduce((acc, p) => Math.min(acc, p.drawdownPct), 0);

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-elevated px-3 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-medium text-ink">净值曲线（USDT）& 水下回撤（%）</span>
          <span className="inline-flex items-center gap-1 text-muted">
            <span className="h-0.5 w-3 bg-[#2962FF]" />
            策略净值:{" "}
            <strong className="num text-ink">
              {lastEq ? `${formatUsdt(lastEq.equity)} USDT` : `${formatUsdt(initialUsdt)} USDT`}
            </strong>
          </span>
          <span className="inline-flex items-center gap-1 text-muted">
            <span className="h-0 w-3 border-t border-dashed border-[#848E9C]" />
            买入持有（USDT）
          </span>
          <span className="inline-flex items-center gap-1 text-muted">
            <span className="h-2 w-2 rounded-sm bg-down/60" />
            最大回撤: <strong className="num text-down">{formatPct(minDd, 2, false)}</strong>
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {isReplaying ? (
            <>
              <span ref={replayPctRef} className="num text-accent">回放中 0%</span>
              <Button size="xs" variant="outline" onClick={renderAllData}>
                <FastForward className="h-3 w-3" />
                跳过动画
              </Button>
            </>
          ) : (
            <Button
              size="xs"
              variant="ghost"
              disabled={cleanEq.length < 3}
              onClick={startReplay}
              title="重新动态播放净值生成过程"
            >
              {completedOnce ? (
                <RotateCcw className="h-3 w-3" />
              ) : (
                <Play className="h-3 w-3" />
              )}
              重播曲线
            </Button>
          )}
        </div>
      </div>

      <div ref={containerRef} className="min-h-0 flex-1 w-full overflow-hidden" />
    </div>
  );
}
