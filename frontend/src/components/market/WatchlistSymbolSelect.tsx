import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, ChevronDown, Search, Star } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type { MarketType, WatchlistTag } from "@/types/market";
import { normalizeBinanceSymbol } from "@/utils/format";
import { TAG_COLOR_STYLES } from "@/utils/tagColors";
import { cn } from "@/utils/cn";

interface WatchlistSymbolSelectProps {
  value: string;
  market: MarketType;
  futuresOnly?: boolean;
  error?: string;
  onChange: (symbol: string, market: MarketType) => void;
  onGoAddWatchlist: () => void;
}

export function WatchlistSymbolSelect({
  value,
  market,
  futuresOnly = false,
  error,
  onChange,
  onGoAddWatchlist,
}: WatchlistSymbolSelectProps) {
  const items = useWatchlistStore((s) => s.items);
  const tags = useWatchlistStore((s) => s.tags);

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedTagId, setSelectedTagId] = useState<string>("ALL");
  const searchRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) {
      setQuery("");
      return;
    }
    const rafId = window.requestAnimationFrame(() => searchRef.current?.focus());
    return () => window.cancelAnimationFrame(rafId);
  }, [open]);

  useEffect(() => {
    if (selectedTagId === "ALL" || selectedTagId === "UNTAGGED") return;
    if (!tags.some((t) => t.id === selectedTagId)) {
      setSelectedTagId("ALL");
    }
  }, [tags, selectedTagId]);

  const tagsById = useMemo(() => {
    const map = new Map<string, WatchlistTag>();
    for (const tag of tags) map.set(tag.id, tag);
    return map;
  }, [tags]);

  const eligibleCount = useMemo(
    () => (futuresOnly ? items.filter((i) => i.market === "futures").length : items.length),
    [items, futuresOnly]
  );

  const normValue = normalizeBinanceSymbol(value);
  const selectedItem = useMemo(
    () => items.find((i) => i.symbol === normValue && i.market === market) ?? null,
    [items, normValue, market]
  );

  const filteredItems = useMemo(() => {
    const kw = query.trim().toLowerCase();
    return items.filter((item) => {
      if (selectedTagId === "UNTAGGED" && item.tagIds.length > 0) return false;
      if (selectedTagId !== "ALL" && selectedTagId !== "UNTAGGED" && !item.tagIds.includes(selectedTagId)) {
        return false;
      }
      if (!kw) return true;
      const tagNames = item.tagIds
        .map((tid) => tagsById.get(tid)?.name.toLowerCase() ?? "")
        .join(" ");
      return (
        item.symbol.toLowerCase().includes(kw) ||
        item.label.toLowerCase().includes(kw) ||
        tagNames.includes(kw)
      );
    });
  }, [items, selectedTagId, query, tagsById]);

  if (eligibleCount === 0) {
    return (
      <div className="space-y-2 rounded-md border border-dashed border-warn/50 bg-warn/10 p-3 text-center">
        <p className="text-xs leading-relaxed text-warn">
          {futuresOnly
            ? "当前自选中暂无可用（永续）币种"
            : "当前自选中暂无可用币种"}
        </p>
        <Button type="button" size="xs" variant="warn" onClick={onGoAddWatchlist}>
          前往盘面添加自选
          <ArrowRight className="h-3 w-3" />
        </Button>
      </div>
    );
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-expanded={open}
          className={cn(
            "group flex h-9 w-full items-center justify-between gap-2 rounded-md border bg-control px-2.5 text-left text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/25 data-[state=open]:border-accent",
            error
              ? "border-down focus-visible:border-down focus-visible:ring-down/25"
              : "border-line hover:border-line-strong"
          )}
        >
          <span className="flex items-center gap-1.5 min-w-0">
            <Star className="h-3.5 w-3.5 shrink-0 fill-[#F0B90B] text-[#F0B90B]" />
            <span className="font-mono font-medium text-ink truncate">
              {selectedItem ? selectedItem.symbol : "请选择自选币种"}
            </span>
            {selectedItem ? (
              <span
                className={cn(
                  "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium",
                  selectedItem.market === "futures"
                    ? "bg-accent/15 text-[#7fa4ff]"
                    : "bg-elevated text-muted"
                )}
              >
                {selectedItem.market === "futures" ? "永续" : "现货"}
              </span>
            ) : null}
          </span>
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted transition-transform duration-150 group-data-[state=open]:rotate-180" />
        </button>
      </PopoverTrigger>

      <PopoverContent className="w-[312px] p-0" align="start">
        <div className="flex flex-col">
          <div className="border-b border-line p-2">
            <Input
              ref={searchRef}
              size="sm"
              prefix={<Search className="h-3.5 w-3.5" />}
              clearable
              onClear={() => setQuery("")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="在自选币种中筛选…"
            />
          </div>

          <div className="flex items-center gap-1 overflow-x-auto border-b border-line px-2 py-1.5">
            <button
              type="button"
              onClick={() => setSelectedTagId("ALL")}
              className={cn(
                "shrink-0 rounded-full border px-2 py-0.5 text-[11px]",
                selectedTagId === "ALL"
                  ? "border-accent bg-accent/20 text-ink"
                  : "border-line bg-control text-muted hover:text-ink"
              )}
            >
              全部
            </button>
            {tags.map((tag) => {
              const style = TAG_COLOR_STYLES[tag.color];
              const active = selectedTagId === tag.id;
              return (
                <button
                  key={tag.id}
                  type="button"
                  onClick={() => setSelectedTagId(tag.id)}
                  className={cn(
                    "inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px]",
                    active ? style.pill : "border-line bg-control text-muted hover:text-ink"
                  )}
                >
                  <span className={cn("h-1.5 w-1.5 rounded-full", style.dot)} />
                  {tag.name}
                </button>
              );
            })}
            <button
              type="button"
              onClick={() => setSelectedTagId("UNTAGGED")}
              className={cn(
                "shrink-0 rounded-full border px-2 py-0.5 text-[11px]",
                selectedTagId === "UNTAGGED"
                  ? "border-accent bg-accent/20 text-ink"
                  : "border-line bg-control text-muted hover:text-ink"
              )}
            >
              未分组
            </button>
          </div>

          <div className="max-h-64 overflow-y-auto p-1 space-y-0.5">
            {filteredItems.length === 0 ? (
              <div className="py-6 text-center text-xs text-muted">无匹配自选币种</div>
            ) : (
              filteredItems.map((item) => {
                const disabled = futuresOnly && item.market === "spot";
                const isSelected = item.symbol === normValue && item.market === market;
                const rowTags = item.tagIds
                  .map((tid) => tagsById.get(tid))
                  .filter((t): t is WatchlistTag => Boolean(t));
                const visible = rowTags.slice(0, 2);
                const extra = Math.max(0, rowTags.length - 2);

                return (
                  <button
                    key={`${item.market}:${item.symbol}`}
                    type="button"
                    disabled={disabled}
                    onClick={() => {
                      onChange(item.symbol, item.market);
                      setOpen(false);
                    }}
                    className={cn(
                      "flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-left text-xs transition-colors",
                      disabled
                        ? "cursor-not-allowed opacity-45"
                        : isSelected
                          ? "bg-accent/15 text-ink"
                          : "text-ink hover:bg-hover"
                    )}
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center">
                        {isSelected ? <Check className="h-3.5 w-3.5 text-accent" /> : null}
                      </span>
                      <span className="font-mono font-medium truncate">{item.symbol}</span>
                      <span
                        className={cn(
                          "shrink-0 rounded px-1 py-0 text-[10px]",
                          item.market === "futures"
                            ? "bg-accent/15 text-[#7fa4ff]"
                            : "bg-elevated text-muted"
                        )}
                      >
                        {item.market === "futures" ? "永续" : "现货"}
                      </span>
                      {disabled ? (
                        <span className="shrink-0 text-[10px] text-muted">
                          (策略二仅支持永续)
                        </span>
                      ) : null}
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {visible.map((tag) => {
                        const style = TAG_COLOR_STYLES[tag.color];
                        return (
                          <span
                            key={tag.id}
                            className={cn(
                              "inline-flex items-center gap-1 rounded border px-1 py-0 text-[10px]",
                              style.pill
                            )}
                          >
                            <span className={cn("h-1.5 w-1.5 rounded-full", style.dot)} />
                            {tag.name}
                          </span>
                        );
                      })}
                      {extra > 0 ? (
                        <span className="num text-[10px] text-muted">+{extra}</span>
                      ) : null}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
