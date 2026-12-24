import { toDec } from "./math";

export function formatPrice(val: number | string | null | undefined): string {
  if (val === null || val === undefined || val === "") return "--";
  const d = toDec(val, "NaN");
  if (!d.isFinite() || d.lte(0)) return "--";
  if (d.gte(1000)) return d.toFixed(2);
  if (d.gte(1)) return d.toFixed(4);
  return d.toFixed(6);
}

export function formatQty(val: number | string | null | undefined, digits: number = 4): string {
  if (val === null || val === undefined || val === "") return "--";
  const d = toDec(val, "NaN");
  if (!d.isFinite()) return "--";
  return d.toFixed(digits);
}

export function formatUsdt(val: number | string | null | undefined, digits: number = 2): string {
  if (val === null || val === undefined || val === "") return "--";
  const d = toDec(val, "NaN");
  if (!d.isFinite()) return "--";
  return d.toFixed(digits);
}

export function formatSignedUsdt(val: number | string | null | undefined, digits: number = 2): string {
  if (val === null || val === undefined || val === "") return "--";
  const d = toDec(val, "NaN");
  if (!d.isFinite()) return "--";
  const sign = d.gte(0) ? "+" : "";
  return `${sign}${d.toFixed(digits)}`;
}

export function formatPct(val: number | string | null | undefined, digits: number = 2, signed: boolean = true): string {
  if (val === null || val === undefined || val === "") return "--";
  const d = toDec(val, "NaN");
  if (!d.isFinite()) return "--";
  const sign = signed && d.gte(0) ? "+" : "";
  return `${sign}${d.toFixed(digits)}%`;
}

export function formatVolume(val: number | string | null | undefined): string {
  const d = toDec(val);
  if (d.lte(0)) return "0";
  if (d.gte(1e9)) return `${d.div(1e9).toFixed(2)}B`;
  if (d.gte(1e6)) return `${d.div(1e6).toFixed(2)}M`;
  if (d.gte(1e3)) return `${d.div(1e3).toFixed(2)}K`;
  return d.toFixed(2);
}

export function formatTime(tsMs: number | null | undefined, withSeconds: boolean = false): string {
  if (!tsMs) return "--";
  const d = new Date(tsMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  const date = `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return withSeconds ? `${date} ${hm}:${pad(d.getSeconds())}` : `${date} ${hm}`;
}

export function formatFullTime(tsMs: number | null | undefined): string {
  if (!tsMs) return "--";
  const d = new Date(tsMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h >= 24) return `${Math.floor(h / 24)}d ${h % 24}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s % 60}s`;
  return `${s}s`;
}

export function formatCountdown(targetTsMs: number | null | undefined): string {
  if (!targetTsMs) return "--";
  const diff = Math.max(0, Math.floor((targetTsMs - Date.now()) / 1000));
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(Math.floor(diff / 3600))}:${pad(Math.floor((diff % 3600) / 60))}:${pad(diff % 60)}`;
}

export function pnlColorClass(val: number | string | null | undefined): string {
  const d = toDec(val);
  if (d.gt(0)) return "text-up";
  if (d.lt(0)) return "text-down";
  return "text-muted";
}

export function normalizeBinanceSymbol(raw: string): string {
  return String(raw || "").replace("/", "").toUpperCase();
}

export function exportToCsv(filename: string, headers: string[], rows: Array<Array<string | number>>): void {
  const escapeCell = (cell: string | number) => {
    const str = String(cell ?? "");
    if (/[",\n\r]/.test(str)) {
      return `"${str.replace(/"/g, '""')}"`;
    }
    return str;
  };
  const lines = [headers.map(escapeCell).join(","), ...rows.map((r) => r.map(escapeCell).join(","))];
  const blob = new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
