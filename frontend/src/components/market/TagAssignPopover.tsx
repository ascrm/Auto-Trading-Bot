import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Plus, Search } from "lucide-react";
import { FloatingPopover } from "@/components/ui/popover";
import { Input } from "@/components/ui/input";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type { MarketType, TagColorKey } from "@/types/market";
import { normalizeBinanceSymbol } from "@/utils/format";
import { TAG_COLOR_OPTIONS, TAG_COLOR_STYLES } from "@/utils/tagColors";
import { cn } from "@/utils/cn";

export interface TagAssignTarget {
  symbol: string;
  market: MarketType;
  label?: string;
  anchorEl?: HTMLElement | null;
  anchorPoint?: { x: number; y: number } | null;
}

interface TagAssignPopoverProps {
  target: TagAssignTarget | null;
  onClose: () => void;
}

export function TagAssignPopover({ target, onClose }: TagAssignPopoverProps) {
  const items = useWatchlistStore((s) => s.items);
  const tags = useWatchlistStore((s) => s.tags);
  const toggleItemTag = useWatchlistStore((s) => s.toggleItemTag);
  const createTag = useWatchlistStore((s) => s.createTag);

  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  const open = target !== null;

  useEffect(() => {
    if (!open) {
      setQuery("");
      setError("");
      return;
    }
    const rafId = window.requestAnimationFrame(() => {
      inputRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [open, target?.symbol, target?.market]);

  const normSym = target ? normalizeBinanceSymbol(target.symbol) : "";
  const activeItem = useMemo(() => {
    if (!target) return null;
    return items.find((i) => i.symbol === normSym && i.market === target.market) ?? null;
  }, [items, normSym, target]);

  const tagCounts = useMemo(() => {
    const map = new Map<string, number>();
    for (const item of items) {
      for (const tid of item.tagIds) {
        map.set(tid, (map.get(tid) ?? 0) + 1);
      }
    }
    return map;
  }, [items]);

  const trimmed = query.trim();
  const filteredTags = useMemo(() => {
    if (!trimmed) return tags;
    const kw = trimmed.toLowerCase();
    return tags.filter((t) => t.name.toLowerCase().includes(kw));
  }, [tags, trimmed]);

  const exactExists = useMemo(() => {
    if (!trimmed) return true;
    return tags.some((t) => t.name.toLowerCase() === trimmed.toLowerCase());
  }, [tags, trimmed]);

  const canQuickCreate = trimmed.length >= 1 && trimmed.length <= 12 && !exactExists;

  const handleQuickCreate = () => {
    if (!target || !trimmed) return;
    const nextColor: TagColorKey = TAG_COLOR_OPTIONS[tags.length % TAG_COLOR_OPTIONS.length];
    const res = createTag(trimmed, nextColor);
    if (!res.ok || !res.tag) {
      setError(res.error ?? "创建标签失败");
      return;
    }
    toggleItemTag(normSym, target.market, res.tag.id);
    setQuery("");
    setError("");
  };

  return (
    <FloatingPopover
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      anchorEl={target?.anchorEl}
      anchorPoint={target?.anchorPoint}
      width={272}
    >
      {target ? (
        <div className="flex flex-col">
          <div className="flex items-center justify-between border-b border-line px-3 py-2 text-xs">
            <div className="flex items-center gap-1.5 min-w-0">
              <span className="font-mono font-semibold text-ink truncate">{normSym}</span>
              <span className="rounded bg-elevated px-1.5 py-0.5 text-[10px] text-muted shrink-0">
                {target.market === "futures" ? "永续" : "现货"}
              </span>
            </div>
            <span className="text-muted shrink-0">选择分类标签</span>
          </div>

          <div className="border-b border-line px-2.5 py-2">
            <Input
              ref={inputRef}
              size="sm"
              prefix={<Search className="h-3.5 w-3.5" />}
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                if (error) setError("");
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && canQuickCreate) {
                  e.preventDefault();
                  handleQuickCreate();
                }
              }}
              placeholder="搜索或输入新标签名…"
            />
            {error ? (
              <p className="mt-1 text-[11px] text-down">{error}</p>
            ) : trimmed.length > 12 ? (
              <p className="mt-1 text-[11px] text-down">标签名称最多 12 个字符</p>
            ) : null}
          </div>

          <div className="max-h-56 overflow-y-auto p-1.5 space-y-0.5">
            {filteredTags.length === 0 ? (
              <div className="py-4 text-center text-xs text-muted">
                {tags.length === 0 ? "暂无标签，直接在上方输入回车创建" : "无匹配标签"}
              </div>
            ) : (
              filteredTags.map((tag) => {
                const checked = activeItem?.tagIds.includes(tag.id) ?? false;
                const style = TAG_COLOR_STYLES[tag.color];
                return (
                  <button
                    key={tag.id}
                    type="button"
                    onClick={() => toggleItemTag(normSym, target.market, tag.id)}
                    className={cn(
                      "flex w-full items-center justify-between rounded px-2 py-1.5 text-left text-xs transition-colors",
                      checked ? "bg-accent/15 text-ink" : "text-ink hover:bg-hover"
                    )}
                  >
                    <span className="flex items-center gap-2 min-w-0">
                      <span
                        className={cn(
                          "flex h-4 w-4 shrink-0 items-center justify-center rounded border",
                          checked
                            ? "border-accent bg-accent text-white"
                            : "border-line bg-canvas text-transparent"
                        )}
                      >
                        <Check className="h-3 w-3" />
                      </span>
                      <span className={cn("h-2 w-2 shrink-0 rounded-full", style.dot)} />
                      <span className="truncate">{tag.name}</span>
                    </span>
                    <span className="num ml-2 shrink-0 text-[11px] text-muted">
                      ({tagCounts.get(tag.id) ?? 0})
                    </span>
                  </button>
                );
              })
            )}
          </div>

          {canQuickCreate ? (
            <button
              type="button"
              onClick={handleQuickCreate}
              className="flex items-center justify-between border-t border-line bg-elevated px-3 py-2 text-xs text-[#7fa4ff] hover:bg-hover"
            >
              <span className="flex items-center gap-1.5 min-w-0">
                <Plus className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">创建并勾选 &ldquo;{trimmed}&rdquo;</span>
              </span>
              <kbd className="rounded border border-line bg-canvas px-1 py-0.5 font-mono text-[10px] text-muted shrink-0">
                Enter
              </kbd>
            </button>
          ) : null}
        </div>
      ) : null}
    </FloatingPopover>
  );
}
