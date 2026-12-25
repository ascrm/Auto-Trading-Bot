import type { MarketType, TagColorKey } from "@/types/market";

export interface TagColorStyle {
  key: TagColorKey;
  label: string;
  dot: string;
  pill: string;
  ring: string;
}

export const TAG_COLOR_OPTIONS: TagColorKey[] = [
  "blue",
  "green",
  "yellow",
  "red",
  "purple",
  "cyan",
  "slate",
];

export const TAG_COLOR_STYLES: Record<TagColorKey, TagColorStyle> = {
  blue: {
    key: "blue",
    label: "蓝色",
    dot: "bg-[#2962FF]",
    pill: "border-[#2962FF]/40 bg-[#2962FF]/15 text-[#7fa4ff]",
    ring: "ring-[#2962FF]",
  },
  green: {
    key: "green",
    label: "绿色",
    dot: "bg-[#0ECB81]",
    pill: "border-[#0ECB81]/40 bg-[#0ECB81]/15 text-[#3ee2a2]",
    ring: "ring-[#0ECB81]",
  },
  yellow: {
    key: "yellow",
    label: "黄色",
    dot: "bg-[#F0B90B]",
    pill: "border-[#F0B90B]/40 bg-[#F0B90B]/15 text-[#f7cf52]",
    ring: "ring-[#F0B90B]",
  },
  red: {
    key: "red",
    label: "红色",
    dot: "bg-[#F6465D]",
    pill: "border-[#F6465D]/40 bg-[#F6465D]/15 text-[#ff7f90]",
    ring: "ring-[#F6465D]",
  },
  purple: {
    key: "purple",
    label: "紫色",
    dot: "bg-[#A855F7]",
    pill: "border-[#A855F7]/40 bg-[#A855F7]/15 text-[#c78bff]",
    ring: "ring-[#A855F7]",
  },
  cyan: {
    key: "cyan",
    label: "青色",
    dot: "bg-[#06B6D4]",
    pill: "border-[#06B6D4]/40 bg-[#06B6D4]/15 text-[#57d8ec]",
    ring: "ring-[#06B6D4]",
  },
  slate: {
    key: "slate",
    label: "灰色",
    dot: "bg-[#848E9C]",
    pill: "border-[#848E9C]/40 bg-[#848E9C]/15 text-[#b3bcc8]",
    ring: "ring-[#848E9C]",
  },
};

export function watchlistItemKey(market: MarketType | string, symbol: string): string {
  return `${String(market || "futures").toLowerCase()}:${symbol.replace("/", "").toUpperCase()}`;
}
