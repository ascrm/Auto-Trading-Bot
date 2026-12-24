import { useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { HoldingPoint, MonthlyReturn, PnlBucket } from "@/types/backtest";

type ChartTab = "monthly" | "pnl" | "holding";

interface BacktestChartsProps {
  monthlyReturns: MonthlyReturn[];
  pnlDistribution: PnlBucket[];
  holdingScatter: HoldingPoint[];
}

export function BacktestCharts({
  monthlyReturns,
  pnlDistribution,
  holdingScatter,
}: BacktestChartsProps) {
  const [tab, setTab] = useState<ChartTab>("monthly");
  const containerRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    instanceRef.current = chart;

    const observer = new ResizeObserver(() => {
      chart.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      instanceRef.current = null;
      chart.dispose();
    };
  }, []);

  useEffect(() => {
    const chart = instanceRef.current;
    if (!chart) return;

    const baseText = {
      color: "#848E9C",
      fontFamily: '"JetBrains Mono", "Consolas", monospace',
      fontSize: 11,
    };

    if (tab === "monthly") {
      if (!monthlyReturns.length) {
        chart.clear();
        chart.setOption({
          title: {
            text: "暂无月度收益数据",
            left: "center",
            top: "middle",
            textStyle: { color: "#848E9C", fontSize: 12, fontWeight: "normal" },
          },
        });
        return;
      }

      const years = Array.from(
        new Set(monthlyReturns.map((m) => m.month.slice(0, 4)))
      ).sort();
      const months = [
        "01", "02", "03", "04", "05", "06",
        "07", "08", "09", "10", "11", "12",
      ];
      const cells: Array<[number, number, number]> = [];
      let absMax = 1;
      for (const item of monthlyReturns) {
        const yIdx = years.indexOf(item.month.slice(0, 4));
        const mIdx = months.indexOf(item.month.slice(5, 7));
        if (yIdx >= 0 && mIdx >= 0) {
          cells.push([mIdx, yIdx, Number(item.returnPct.toFixed(2))]);
          absMax = Math.max(absMax, Math.abs(item.returnPct));
        }
      }

      chart.setOption(
        {
          backgroundColor: "transparent",
          tooltip: {
            position: "top",
            backgroundColor: "#1C222B",
            borderColor: "#242B35",
            textStyle: { color: "#EAECEF", fontSize: 11 },
            formatter: (params: { value?: [number, number, number] }) => {
              const v = params.value;
              if (!v) return "";
              const label = `${years[v[1]]}-${months[v[0]]}`;
              return `${label}<br/>月收益率: <b>${v[2] >= 0 ? "+" : ""}${v[2].toFixed(2)}%</b>`;
            },
          },
          grid: { left: 56, right: 20, top: 20, bottom: 48 },
          xAxis: {
            type: "category",
            name: "月份",
            nameLocation: "middle",
            nameGap: 26,
            nameTextStyle: baseText,
            data: months.map((m) => `${m}月`),
            axisLabel: baseText,
            axisLine: { lineStyle: { color: "#242B35" } },
            splitArea: { show: false },
          },
          yAxis: {
            type: "category",
            name: "年份",
            nameTextStyle: baseText,
            data: years,
            axisLabel: baseText,
            axisLine: { lineStyle: { color: "#242B35" } },
          },
          visualMap: {
            min: -Math.ceil(absMax),
            max: Math.ceil(absMax),
            calculable: false,
            orient: "horizontal",
            left: "center",
            bottom: 0,
            itemWidth: 10,
            itemHeight: 140,
            textStyle: { color: "#848E9C", fontSize: 10 },
            inRange: {
              color: ["#F6465D", "#3B1D24", "#1C222B", "#0E3325", "#0ECB81"],
            },
          },
          series: [
            {
              name: "月收益率(%)",
              type: "heatmap",
              data: cells,
              label: {
                show: true,
                color: "#EAECEF",
                fontSize: 10,
                formatter: (p: { value?: [number, number, number] }) => {
                  const v = p.value?.[2];
                  if (v === undefined) return "";
                  return `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
                },
              },
              itemStyle: { borderColor: "#0B0E11", borderWidth: 2 },
            },
          ],
        },
        true
      );
      return;
    }

    if (tab === "pnl") {
      if (!pnlDistribution.length) {
        chart.clear();
        chart.setOption({
          title: {
            text: "暂无单笔盈亏分布数据",
            left: "center",
            top: "middle",
            textStyle: { color: "#848E9C", fontSize: 12, fontWeight: "normal" },
          },
        });
        return;
      }

      chart.setOption(
        {
          backgroundColor: "transparent",
          tooltip: {
            trigger: "axis",
            axisPointer: { type: "shadow" },
            backgroundColor: "#1C222B",
            borderColor: "#242B35",
            textStyle: { color: "#EAECEF", fontSize: 11 },
            formatter: (params: Array<{ name?: string; value?: number }>) => {
              const first = params[0];
              if (!first) return "";
              return `盈亏区间: ${first.name} USDT<br/>交易笔数: <b>${first.value ?? 0}</b>`;
            },
          },
          grid: { left: 52, right: 20, top: 24, bottom: 52 },
          xAxis: {
            type: "category",
            name: "单笔盈亏区间 (USDT)",
            nameLocation: "middle",
            nameGap: 32,
            nameTextStyle: baseText,
            data: pnlDistribution.map((b) => b.range),
            axisLabel: { ...baseText, rotate: pnlDistribution.length > 6 ? 20 : 0 },
            axisLine: { lineStyle: { color: "#242B35" } },
          },
          yAxis: {
            type: "value",
            name: "笔数",
            nameTextStyle: baseText,
            axisLabel: baseText,
            splitLine: { lineStyle: { color: "#1A2029" } },
          },
          series: [
            {
              type: "bar",
              data: pnlDistribution.map((b) => {
                const isNeg = b.range.trim().startsWith("-");
                return {
                  value: b.count,
                  itemStyle: {
                    color: isNeg ? "rgba(246, 70, 93, 0.8)" : "rgba(14, 203, 129, 0.8)",
                    borderRadius: [2, 2, 0, 0],
                  },
                };
              }),
              barMaxWidth: 36,
            },
          ],
        },
        true
      );
      return;
    }

    // 持仓时长 vs 盈亏散点图
    if (!holdingScatter.length) {
      chart.clear();
      chart.setOption({
        title: {
          text: "暂无持仓时长散点数据",
          left: "center",
          top: "middle",
          textStyle: { color: "#848E9C", fontSize: 12, fontWeight: "normal" },
        },
      });
      return;
    }

    chart.setOption(
      {
        backgroundColor: "transparent",
        tooltip: {
          trigger: "item",
          backgroundColor: "#1C222B",
          borderColor: "#242B35",
          textStyle: { color: "#EAECEF", fontSize: 11 },
          formatter: (p: { value?: [number, number, string] }) => {
            const v = p.value;
            if (!v) return "";
            return `方向: ${v[2]}<br/>持仓时长: ${v[0].toFixed(2)} 小时<br/>净盈亏: <b>${v[1] >= 0 ? "+" : ""}${v[1].toFixed(2)} USDT</b>`;
          },
        },
        grid: { left: 60, right: 24, top: 24, bottom: 48 },
        xAxis: {
          type: "value",
          name: "持仓时长 (小时)",
          nameLocation: "middle",
          nameGap: 28,
          nameTextStyle: baseText,
          axisLabel: baseText,
          splitLine: { lineStyle: { color: "#1A2029" } },
        },
        yAxis: {
          type: "value",
          name: "盈亏 (USDT)",
          nameTextStyle: baseText,
          axisLabel: baseText,
          splitLine: { lineStyle: { color: "#1A2029" } },
        },
        series: [
          {
            type: "scatter",
            symbolSize: 8,
            data: holdingScatter.map((pt) => ({
              value: [pt.hours, pt.pnl, pt.side],
              itemStyle: {
                color: pt.pnl >= 0 ? "rgba(14, 203, 129, 0.85)" : "rgba(246, 70, 93, 0.85)",
              },
            })),
          },
        ],
      },
      true
    );
  }, [tab, monthlyReturns, pnlDistribution, holdingScatter]);

  return (
    <div className="flex flex-col rounded border border-line bg-panel">
      <div className="flex items-center justify-between border-b border-line px-3">
        <Tabs value={tab} onValueChange={(v) => setTab(v as ChartTab)}>
          <TabsList className="border-b-0">
            <TabsTrigger value="monthly">月度收益热力图</TabsTrigger>
            <TabsTrigger value="pnl">盈亏分布</TabsTrigger>
            <TabsTrigger value="holding">持仓时长 vs 盈亏</TabsTrigger>
          </TabsList>
        </Tabs>
        <span className="text-[11px] text-muted">
          {tab === "monthly" ? "单位: %" : tab === "pnl" ? "单位: USDT / 笔" : "横轴: 小时 · 纵轴: USDT"}
        </span>
      </div>
      <div ref={containerRef} className="h-[240px] w-full p-1" />
    </div>
  );
}
