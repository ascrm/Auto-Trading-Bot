import type { UTCTimestamp } from "lightweight-charts";
import type { KLineBar } from "@/types/market";

export interface LineDatum {
  time: UTCTimestamp;
  value: number;
}

export interface HistogramDatum {
  time: UTCTimestamp;
  value: number;
  color: string;
}

export function toUtcSec(tsMs: number): UTCTimestamp {
  return Math.floor(tsMs / 1000) as UTCTimestamp;
}

export function calcSMA(bars: KLineBar[], period: number): LineDatum[] {
  const out: LineDatum[] = [];
  if (period < 1 || bars.length < period) return out;
  let sum = 0;
  for (let i = 0; i < bars.length; i++) {
    sum += bars[i].close;
    if (i >= period) sum -= bars[i - period].close;
    if (i >= period - 1) {
      out.push({ time: toUtcSec(bars[i].ts), value: sum / period });
    }
  }
  return out;
}

export function calcEMA(bars: KLineBar[], period: number): LineDatum[] {
  const out: LineDatum[] = [];
  if (period < 1 || bars.length < period) return out;
  let sma = 0;
  for (let i = 0; i < period; i++) sma += bars[i].close;
  let prev = sma / period;
  const k = 2 / (period + 1);
  out.push({ time: toUtcSec(bars[period - 1].ts), value: prev });
  for (let i = period; i < bars.length; i++) {
    const curr = bars[i].close * k + prev * (1 - k);
    out.push({ time: toUtcSec(bars[i].ts), value: curr });
    prev = curr;
  }
  return out;
}

export function calcBollingerBands(
  bars: KLineBar[],
  period: number = 20,
  stdMult: number = 2
): { upper: LineDatum[]; middle: LineDatum[]; lower: LineDatum[] } {
  const upper: LineDatum[] = [];
  const middle: LineDatum[] = [];
  const lower: LineDatum[] = [];
  if (bars.length < period) return { upper, middle, lower };
  for (let i = period - 1; i < bars.length; i++) {
    let sum = 0;
    for (let j = i - period + 1; j <= i; j++) sum += bars[j].close;
    const mean = sum / period;
    let varSum = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const diff = bars[j].close - mean;
      varSum += diff * diff;
    }
    const std = Math.sqrt(varSum / period);
    const t = toUtcSec(bars[i].ts);
    upper.push({ time: t, value: mean + stdMult * std });
    middle.push({ time: t, value: mean });
    lower.push({ time: t, value: mean - stdMult * std });
  }
  return { upper, middle, lower };
}

export function calcDonchian(
  bars: KLineBar[],
  period: number = 20
): { high: LineDatum[]; low: LineDatum[] } {
  const high: LineDatum[] = [];
  const low: LineDatum[] = [];
  if (bars.length <= period) return { high, low };
  for (let i = period; i < bars.length; i++) {
    let maxH = -Infinity;
    let minL = Infinity;
    for (let j = i - period; j < i; j++) {
      if (bars[j].high > maxH) maxH = bars[j].high;
      if (bars[j].low < minL) minL = bars[j].low;
    }
    const t = toUtcSec(bars[i].ts);
    high.push({ time: t, value: maxH });
    low.push({ time: t, value: minL });
  }
  return { high, low };
}

export function calcMACD(
  bars: KLineBar[],
  fast: number = 12,
  slow: number = 26,
  signal: number = 9
): { dif: LineDatum[]; dea: LineDatum[]; hist: HistogramDatum[] } {
  const fastEma = calcEMA(bars, fast);
  const slowEma = calcEMA(bars, slow);
  const fastMap = new Map<number, number>();
  for (const item of fastEma) fastMap.set(item.time, item.value);

  const dif: LineDatum[] = [];
  for (const item of slowEma) {
    const fVal = fastMap.get(item.time);
    if (fVal !== undefined) {
      dif.push({ time: item.time, value: fVal - item.value });
    }
  }
  const dea: LineDatum[] = [];
  const hist: HistogramDatum[] = [];
  if (dif.length < signal) return { dif, dea, hist };

  let sum = 0;
  for (let i = 0; i < signal; i++) sum += dif[i].value;
  let prevDea = sum / signal;
  const k = 2 / (signal + 1);
  for (let i = signal - 1; i < dif.length; i++) {
    const currDea = i === signal - 1 ? prevDea : dif[i].value * k + prevDea * (1 - k);
    const h = (dif[i].value - currDea) * 2;
    dea.push({ time: dif[i].time, value: currDea });
    hist.push({
      time: dif[i].time,
      value: h,
      color: h >= 0 ? "rgba(14, 203, 129, 0.72)" : "rgba(246, 70, 93, 0.72)",
    });
    prevDea = currDea;
  }
  return { dif, dea, hist };
}
