import { memo, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Plus,
  Search,
  Settings,
  Star,
  Tag,
} from "lucide-react";
import { toast } from "sonner";
import { fetchMarketSymbols } from "@/api/endpoints";
import type { TagAssignTarget } from "@/components/market/TagAssignPopover";
import { Input } from "@/components/ui/input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { wsClient } from "@/services/wsClient";
import { tickerKey, useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type { MarketSymbolItem, MarketType, WatchlistItem, WatchlistTag } from "@/types/market";
import { formatPct, formatPrice, formatVolume, pnlColorClass } from "@/utils/format";
import { TAG_COLOR_STYLES, watchlistItemKey } from "@/utils/tagColors";
import { cn } from "@/utils/cn";

type ViewTab = "watchlist" | "futures" | "spot";
type SearchMarketFilter = "all" | MarketType;
type SortField = "symbol" | "price" | "change";
type SortDir = "none" | "desc" | "asc";

type VirtualListRow =
  | {
      kind: "header";
      key: string;
      title: string;
      count: number;
      showMarketFilter?: boolean;
    }
  | {
      kind: "item";
      key: string;
      symbol: string;
      market: MarketType;
      label: string;
      isFavorite: boolean;
      tagIds: string[];
      fallbackPrice?: number | null;
      fallbackChangePct?: number | null;
      fallbackVolume?: number | null;
    };

interface WatchlistRowProps {
  row: Extract<VirtualListRow, { kind: "item" }>;
  isActive: boolean;
  onSelect: (symbol: string, market: MarketType) => void;
  onToggleFavorite: (
    symbol: string,
    market: MarketType,
    label: string,
    anchorEl: HTMLElement | null
  ) => void;
  onOpenTagAssign: (target: TagAssignTarget) => void;
}

const WatchlistRow = memo(function WatchlistRow({
  row,
  isActive,
  onSelect,
  onToggleFavorite,
  onOpenTagAssign,
}: WatchlistRowProps) {
  const ticker = useMarketStore((s) => s.tickers[tickerKey(row.market, row.symbol)]);
  const price = ticker?.last ?? row.fallbackPrice ?? null;
  const changePct = ticker?.changePct ?? row.fallbackChangePct ?? null;
  const volume = ticker?.volume ?? row.fallbackVolume ?? null;

  const handleContextMenu = (e: MouseEvent<HTMLDivElement>) => {
    if (!row.isFavorite) return;
    e.preventDefault();
    onOpenTagAssign({
      symbol: row.symbol,
      market: row.market,
      label: row.label,
      anchorPoint: { x: e.clientX, y: e.clientY },
    });
  };

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onSelect(row.symbol, row.market)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(row.symbol, row.market);
        }
      }}
      onContextMenu={handleContextMenu}
      className={cn(
        "group flex h-[46px] w-full cursor-pointer flex-col justify-center border-b border-line/50 border-l-2 px-2 transition-colors select-none",
        isActive
          ? "border-l-accent bg-accent/10"
          : "border-l-transparent hover:bg-hover/70"
      )}
    >
      {/* 第 1 行：星标 + 币种 + 市场徽标 | 最新价 */}
      <div className="flex items-center justify-between gap-2 min-w-0">
        <div className="flex items-center gap-1 min-w-0">
          <button
            type="button"
            aria-label={row.isFavorite ? "移出自选" : "加入自选"}
            title={row.isFavorite ? "移出自选" : "加入自选"}
            onClick={(e) => {
              e.stopPropagation();
              onToggleFavorite(row.symbol, row.market, row.label, e.currentTarget);
            }}
            className={cn(
              "flex h-6 w-6 shrink-0 items-center justify-center rounded transition-colors hover:bg-elevated",
              row.isFavorite ? "text-[#F0B90B]" : "text-muted hover:text-[#F0B90B]"
            )}
          >
            <Star className={cn("h-3.5 w-3.5", row.isFavorite && "fill-current")} />
          </button>
          <span className="font-mono text-xs font-semibold text-ink truncate">
            {row.symbol}
          </span>
          <span
            className={cn(
              "shrink-0 rounded px-1 py-0 text-[10px] leading-4 font-medium",
              row.market === "futures"
                ? "bg-accent/15 text-[#7fa4ff]"
                : "bg-elevated text-muted"
            )}
          >
            {row.market === "futures" ? "永" : "现"}
          </span>
        </div>
        <span className="num shrink-0 text-right text-xs font-medium text-ink">
          {formatPrice(price)}
        </span>
      </div>

      {/* 第 2 行：非自选显示 24h额，自选默认留白仅 hover 显示标签入口 | 24h 涨跌幅 */}
      <div className="mt-0.5 flex items-center justify-between gap-2 pl-7 min-w-0">
        <div className="flex min-h-[16px] items-center min-w-0 overflow-hidden">
          {row.isFavorite ? (
            <button
              type="button"
              aria-label="编辑标签"
              title="分配分类标签"
              onClick={(e) => {
                e.stopPropagation();
                onOpenTagAssign({
                  symbol: row.symbol,
                  market: row.market,
                  label: row.label,
                  anchorEl: e.currentTarget,
                });
              }}
              className="hidden items-center gap-1 rounded px-1 py-0 text-[10px] leading-4 text-muted hover:bg-elevated hover:text-ink group-hover:inline-flex"
            >
              <Tag className="h-3 w-3" />
              <span>标签</span>
            </button>
          ) : (
            <span className="num text-[10px] text-muted truncate">
              24h额 {formatVolume(volume)}
            </span>
          )}
        </div>
        <span className={cn("num shrink-0 text-right text-[11px] font-medium", pnlColorClass(changePct))}>
          {formatPct(changePct)}
        </span>
      </div>
    </div>
  );
});

interface TerminalWatchlistSidebarProps {
  collapsed: boolean;
  onCollapsedChange: (collapsed: boolean) => void;
  focusSearchToken: number;
  onOpenTagManager: () => void;
  onOpenTagAssign: (target: TagAssignTarget) => void;
}

export function TerminalWatchlistSidebar({
  collapsed,
  onCollapsedChange,
  focusSearchToken,
  onOpenTagManager,
  onOpenTagAssign,
}: TerminalWatchlistSidebarProps) {
  const mockMode = useSystemStore((s) => s.mockMode);
  const activeSymbol = useMarketStore((s) => s.activeSymbol);
  const activeMarket = useMarketStore((s) => s.activeMarket);
  const setActiveInstrument = useMarketStore((s) => s.setActiveInstrument);

  const items = useWatchlistStore((s) => s.items);
  const tags = useWatchlistStore((s) => s.tags);
  const toggleFavorite = useWatchlistStore((s) => s.toggleFavorite);
  const restoreFavorite = useWatchlistStore((s) => s.restoreFavorite);

  const [viewTab, setViewTab] = useState<ViewTab>("watchlist");
  const [selectedTagId, setSelectedTagId] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchMarketFilter, setSearchMarketFilter] = useState<SearchMarketFilter>("all");
  const [sortField, setSortField] = useState<SortField>("change");
  const [sortDir, setSortDir] = useState<SortDir>("none");

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const scrollParentRef = useRef<HTMLDivElement | null>(null);
  const prevAuxChannelsRef = useRef<string[]>([]);
  const lastFocusTokenRef = useRef<number>(focusSearchToken);

  const symbolsQuery = useQuery({
    queryKey: ["market-symbols", mockMode],
    queryFn: () => fetchMarketSymbols("all"),
    staleTime: 5 * 60_000,
    enabled: !collapsed || Boolean(searchQuery.trim()),
  });

  // 响应外部快捷展开并聚焦搜索框请求
  useEffect(() => {
    if (focusSearchToken === lastFocusTokenRef.current) return;
    lastFocusTokenRef.current = focusSearchToken;
    const timer = window.setTimeout(() => {
      searchInputRef.current?.focus();
    }, 170);
    return () => window.clearTimeout(timer);
  }, [focusSearchToken]);

  // 标签被删时自动回退筛选为全部
  useEffect(() => {
    if (selectedTagId === "ALL" || selectedTagId === "UNTAGGED") return;
    if (!tags.some((t) => t.id === selectedTagId)) {
      setSelectedTagId("ALL");
    }
  }, [tags, selectedTagId]);

  // 展开态下为自选列表中非当前活跃标的维持引用计数 Ticker 订阅；收起自动释放
  useEffect(() => {
    const nextChannels = collapsed
      ? []
      : items
          .filter((i) => !(i.symbol === activeSymbol && i.market === activeMarket))
          .map((i) => `ticker:${i.market}:${i.symbol}`);
    const nextSet = new Set(nextChannels);
    const prevSet = new Set(prevAuxChannelsRef.current);

    const toSub = nextChannels.filter((ch) => !prevSet.has(ch));
    const toUnsub = prevAuxChannelsRef.current.filter((ch) => !nextSet.has(ch));

    if (toSub.length > 0) wsClient.subscribe(toSub);
    if (toUnsub.length > 0) wsClient.unsubscribe(toUnsub);
    prevAuxChannelsRef.current = nextChannels;
  }, [collapsed, items, activeSymbol, activeMarket]);

  useEffect(() => {
    return () => {
      if (prevAuxChannelsRef.current.length > 0) {
        wsClient.unsubscribe(prevAuxChannelsRef.current);
        prevAuxChannelsRef.current = [];
      }
    };
  }, []);

  const tagsById = useMemo(() => {
    const map = new Map<string, WatchlistTag>();
    for (const tag of tags) map.set(tag.id, tag);
    return map;
  }, [tags]);

  const favoriteKeySet = useMemo(
    () => new Set(items.map((i) => watchlistItemKey(i.market, i.symbol))),
    [items]
  );

  const marketMetaMap = useMemo(() => {
    const map = new Map<string, MarketSymbolItem>();
    for (const m of symbolsQuery.data ?? []) {
      map.set(watchlistItemKey(m.market, m.symbol), m);
    }
    return map;
  }, [symbolsQuery.data]);

  const tagCounts = useMemo(() => {
    const map = new Map<string, number>();
    let untagged = 0;
    for (const item of items) {
      if (item.tagIds.length === 0) {
        untagged += 1;
      } else {
        for (const tid of item.tagIds) {
          map.set(tid, (map.get(tid) ?? 0) + 1);
        }
      }
    }
    return { map, untagged };
  }, [items]);

  const handleSortClick = (field: SortField) => {
    if (sortField !== field) {
      setSortField(field);
      setSortDir(field === "symbol" ? "asc" : "desc");
      return;
    }
    setSortDir((prev) => (prev === "none" ? "desc" : prev === "desc" ? "asc" : "none"));
  };

  const sortRows = useCallback(
    (rows: Array<Extract<VirtualListRow, { kind: "item" }>>) => {
      if (sortDir === "none") return rows;
      const tickerSnapshot = useMarketStore.getState().tickers;
      const factor = sortDir === "asc" ? 1 : -1;
      return [...rows].sort((a, b) => {
        if (sortField === "symbol") {
          return a.symbol.localeCompare(b.symbol) * factor;
        }
        const ta = tickerSnapshot[tickerKey(a.market, a.symbol)];
        const tb = tickerSnapshot[tickerKey(b.market, b.symbol)];
        if (sortField === "price") {
          const va = ta?.last ?? a.fallbackPrice ?? 0;
          const vb = tb?.last ?? b.fallbackPrice ?? 0;
          return (va - vb) * factor;
        }
        const va = ta?.changePct ?? a.fallbackChangePct ?? 0;
        const vb = tb?.changePct ?? b.fallbackChangePct ?? 0;
        return (va - vb) * factor;
      });
    },
    [sortField, sortDir]
  );

  const virtualRows = useMemo<VirtualListRow[]>(() => {
    const kw = searchQuery.trim().toLowerCase();
    const toItemRow = (item: WatchlistItem): Extract<VirtualListRow, { kind: "item" }> => {
      const key = watchlistItemKey(item.market, item.symbol);
      const meta = marketMetaMap.get(key);
      return {
        kind: "item",
        key: `fav:${key}`,
        symbol: item.symbol,
        market: item.market,
        label: item.label,
        isFavorite: true,
        tagIds: item.tagIds,
        fallbackPrice: meta?.lastPrice ?? null,
        fallbackChangePct: meta?.changePct24h ?? null,
        fallbackVolume: meta?.quoteVolume24h ?? null,
      };
    };

    const toMarketRow = (m: MarketSymbolItem): Extract<VirtualListRow, { kind: "item" }> => {
      const key = watchlistItemKey(m.market, m.symbol);
      const fav = items.find((i) => i.symbol === m.symbol && i.market === m.market);
      return {
        kind: "item",
        key: `mkt:${key}`,
        symbol: m.symbol,
        market: m.market,
        label: fav?.label ?? `${m.baseAsset} ${m.market === "futures" ? "永续" : "现货"}`,
        isFavorite: Boolean(fav),
        tagIds: fav?.tagIds ?? [],
        fallbackPrice: m.lastPrice ?? null,
        fallbackChangePct: m.changePct24h ?? null,
        fallbackVolume: m.quoteVolume24h ?? null,
      };
    };

    if (kw) {
      const favMatches = items
        .filter((item) => {
          const tagNames = item.tagIds
            .map((tid) => tagsById.get(tid)?.name.toLowerCase() ?? "")
            .join(" ");
          return (
            item.symbol.toLowerCase().includes(kw) ||
            item.label.toLowerCase().includes(kw) ||
            tagNames.includes(kw)
          );
        })
        .map(toItemRow);

      const mktMatches = (symbolsQuery.data ?? [])
        .filter((m) => {
          if (searchMarketFilter !== "all" && m.market !== searchMarketFilter) return false;
          if (favoriteKeySet.has(watchlistItemKey(m.market, m.symbol))) return false;
          return (
            m.symbol.toLowerCase().includes(kw) ||
            m.baseAsset.toLowerCase().includes(kw)
          );
        })
        .map(toMarketRow);

      return [
        { kind: "header", key: "hdr-fav", title: "自选匹配", count: favMatches.length },
        ...sortRows(favMatches),
        {
          kind: "header",
          key: "hdr-mkt",
          title: "全市场匹配",
          count: mktMatches.length,
          showMarketFilter: true,
        },
        ...sortRows(mktMatches),
      ];
    }

    if (viewTab === "watchlist") {
      const filtered = items.filter((item) => {
        if (selectedTagId === "ALL") return true;
        if (selectedTagId === "UNTAGGED") return item.tagIds.length === 0;
        return item.tagIds.includes(selectedTagId);
      });
      return sortRows(filtered.map(toItemRow));
    }

    const marketRows = (symbolsQuery.data ?? [])
      .filter((m) => m.market === viewTab)
      .map(toMarketRow);
    return sortRows(marketRows);
  }, [
    searchQuery,
    searchMarketFilter,
    viewTab,
    selectedTagId,
    items,
    tagsById,
    symbolsQuery.data,
    marketMetaMap,
    favoriteKeySet,
    sortRows,
  ]);

  const rowVirtualizer = useVirtualizer({
    count: virtualRows.length,
    getScrollElement: () => scrollParentRef.current,
    estimateSize: (idx) => (virtualRows[idx]?.kind === "header" ? 26 : 46),
    overscan: 8,
  });

  const handleSelect = useCallback(
    (symbol: string, market: MarketType) => {
      setActiveInstrument(symbol, market);
    },
    [setActiveInstrument]
  );

  const handleToggleFavorite = useCallback(
    (symbol: string, market: MarketType, label: string, anchorEl: HTMLElement | null) => {
      const res = toggleFavorite({ symbol, market, label });
      if (res.added) {
        toast.success(`已加入自选：${res.item.symbol}`, {
          action: {
            label: "打标签",
            onClick: () =>
              onOpenTagAssign({
                symbol: res.item.symbol,
                market: res.item.market,
                label: res.item.label,
                anchorEl,
              }),
          },
        });
      } else if (res.removedItem) {
        const removed = res.removedItem;
        toast(`已移出自选：${removed.symbol}`, {
          duration: 4000,
          action: {
            label: "撤销",
            onClick: () => restoreFavorite(removed),
          },
        });
      }
    },
    [toggleFavorite, restoreFavorite, onOpenTagAssign]
  );

  const renderSortIcon = (field: SortField) => {
    if (sortField !== field || sortDir === "none") {
      return <ArrowUpDown className="h-2.5 w-2.5 opacity-60" />;
    }
    return sortDir === "desc" ? (
      <ArrowDown className="h-2.5 w-2.5 text-accent" />
    ) : (
      <ArrowUp className="h-2.5 w-2.5 text-accent" />
    );
  };

  if (collapsed) {
    return (
      <aside className="flex w-10 shrink-0 flex-col items-center border-r border-line bg-panel py-2 transition-[width] duration-150">
        <button
          type="button"
          title="展开自选栏"
          aria-label="展开自选栏"
          onClick={() => onCollapsedChange(false)}
          className="flex h-7 w-7 items-center justify-center rounded text-muted hover:bg-hover hover:text-ink"
        >
          <ChevronRight className="h-4 w-4" />
        </button>

        <div className="my-2 h-px w-6 bg-line" />

        <div className="flex flex-col items-center gap-2">
          <button
            type="button"
            title="搜索全部币种"
            aria-label="搜索全部币种"
            onClick={() => {
              onCollapsedChange(false);
              window.setTimeout(() => searchInputRef.current?.focus(), 170);
            }}
            className="flex h-8 w-8 items-center justify-center rounded text-muted hover:bg-hover hover:text-ink"
          >
            <Search className="h-4 w-4" />
          </button>

          <button
            type="button"
            title={`自选列表（${items.length}）`}
            aria-label="展开自选列表"
            onClick={() => {
              setViewTab("watchlist");
              onCollapsedChange(false);
            }}
            className="flex flex-col items-center justify-center gap-0.5 rounded px-1 py-1.5 text-[#F0B90B] hover:bg-hover"
          >
            <Star className="h-4 w-4 fill-current" />
            <span className="num text-[10px] font-semibold leading-none text-ink">
              {items.length}
            </span>
          </button>

          <button
            type="button"
            title="自选标签管理"
            aria-label="自选标签管理"
            onClick={onOpenTagManager}
            className="flex h-8 w-8 items-center justify-center rounded text-muted hover:bg-hover hover:text-ink"
          >
            <Tag className="h-4 w-4" />
          </button>
        </div>
      </aside>
    );
  }

  const hasSearch = searchQuery.trim().length > 0;

  return (
    <aside className="flex h-full w-full flex-col bg-panel overflow-hidden">
      {/* 标题栏 */}
      <div className="flex h-10 shrink-0 items-center justify-between border-b border-line px-2.5">
        <span className="text-xs font-semibold text-ink">自选行情</span>
        <div className="flex items-center gap-0.5">
          <button
            type="button"
            title="管理分类标签"
            aria-label="管理分类标签"
            onClick={onOpenTagManager}
            className="flex h-7 w-7 items-center justify-center rounded text-muted hover:bg-hover hover:text-ink"
          >
            <Settings className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title="收起自选栏"
            aria-label="收起自选栏"
            onClick={() => onCollapsedChange(true)}
            className="flex h-7 w-7 items-center justify-center rounded text-muted hover:bg-hover hover:text-ink"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* 常驻搜索框 */}
      <div className="shrink-0 border-b border-line px-2 py-2">
        <Input
          ref={searchInputRef}
          size="sm"
          prefix={<Search className="h-3.5 w-3.5" />}
          clearable
          onClear={() => setSearchQuery("")}
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="搜索全部币种 (ETH/PEPE)…"
        />
      </div>

      {/* 视图切换栏 */}
      <div className="shrink-0 border-b border-line px-2 py-1.5">
        <SegmentedControl<ViewTab>
          fullWidth
          size="xs"
          value={hasSearch ? ("__search__" as ViewTab) : viewTab}
          onValueChange={(v) => {
            setViewTab(v);
            setSearchQuery("");
          }}
          options={[
            {
              value: "watchlist",
              label: (
                <>
                  <Star className="h-3 w-3 fill-[#F0B90B] text-[#F0B90B]" />
                  <span className="num">自选({items.length})</span>
                </>
              ),
            },
            { value: "futures", label: "永续" },
            { value: "spot", label: "现货" },
          ]}
        />
      </div>

      {/* 多对多标签筛选胶囊条（仅自选视图且无搜索词时展示） */}
      {viewTab === "watchlist" && !hasSearch ? (
        <div className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-line px-2 py-1.5">
          <button
            type="button"
            onClick={() => setSelectedTagId("ALL")}
            className={cn(
              "num shrink-0 rounded-full border px-2 py-0.5 text-[11px] transition-colors",
              selectedTagId === "ALL"
                ? "border-accent bg-accent/20 text-ink"
                : "border-line bg-canvas text-muted hover:text-ink"
            )}
          >
            全部 {items.length}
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
                  "num inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] transition-colors",
                  active ? style.pill : "border-line bg-canvas text-muted hover:text-ink"
                )}
              >
                <span className={cn("h-1.5 w-1.5 rounded-full", style.dot)} />
                <span>{tag.name}</span>
                <span className="opacity-75">{tagCounts.map.get(tag.id) ?? 0}</span>
              </button>
            );
          })}
          <button
            type="button"
            onClick={() => setSelectedTagId("UNTAGGED")}
            className={cn(
              "num shrink-0 rounded-full border px-2 py-0.5 text-[11px] transition-colors",
              selectedTagId === "UNTAGGED"
                ? "border-accent bg-accent/20 text-ink"
                : "border-line bg-canvas text-muted hover:text-ink"
            )}
          >
            未分组 {tagCounts.untagged}
          </button>
          <button
            type="button"
            onClick={onOpenTagManager}
            className="inline-flex shrink-0 items-center gap-0.5 rounded-full border border-dashed border-line px-2 py-0.5 text-[11px] text-muted hover:border-accent hover:text-ink"
          >
            <Plus className="h-3 w-3" />
            新建
          </button>
        </div>
      ) : null}

      {/* 实色排序条 */}
      <div className="flex h-7 shrink-0 items-center justify-between border-b border-line bg-panel px-2 text-[11px] text-muted">
        <button
          type="button"
          onClick={() => handleSortClick("symbol")}
          className="inline-flex items-center gap-1 hover:text-ink"
        >
          标的 {renderSortIcon("symbol")}
        </button>
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => handleSortClick("price")}
            className="inline-flex items-center gap-0.5 hover:text-ink"
          >
            最新价 {renderSortIcon("price")}
          </button>
          <button
            type="button"
            onClick={() => handleSortClick("change")}
            className="inline-flex items-center gap-0.5 hover:text-ink"
          >
            涨跌 {renderSortIcon("change")}
          </button>
        </div>
      </div>

      {/* 虚拟滚动列表 */}
      <div ref={scrollParentRef} className="min-h-0 flex-1 overflow-y-auto bg-canvas">
        {symbolsQuery.isLoading && (viewTab !== "watchlist" || hasSearch) ? (
          <div className="py-10 text-center text-xs text-muted">加载全市场交易对中…</div>
        ) : virtualRows.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-2 px-4 py-10 text-center">
            <p className="text-xs text-muted">
              {viewTab === "watchlist"
                ? selectedTagId === "ALL"
                  ? "暂无自选币种"
                  : "该分类下暂无币种"
                : "暂无匹配交易对"}
            </p>
            {viewTab === "watchlist" && items.length === 0 ? (
              <button
                type="button"
                onClick={() => setViewTab("futures")}
                className="rounded border border-accent/40 bg-accent/15 px-2.5 py-1 text-xs text-[#7fa4ff] hover:bg-accent/25"
              >
                去永续市场添加
              </button>
            ) : null}
          </div>
        ) : (
          <div
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              width: "100%",
              position: "relative",
            }}
          >
            {rowVirtualizer.getVirtualItems().map((vRow) => {
              const row = virtualRows[vRow.index];
              return (
                <div
                  key={row.key}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    height: `${vRow.size}px`,
                    transform: `translateY(${vRow.start}px)`,
                  }}
                >
                  {row.kind === "header" ? (
                    <div className="flex h-[26px] items-center justify-between border-b border-line bg-elevated px-2 text-[11px] text-muted">
                      <span className="num">
                        {row.title} ({row.count})
                      </span>
                      {row.showMarketFilter ? (
                        <div className="flex items-center gap-0.5">
                          {(
                            [
                              ["all", "全部"],
                              ["futures", "永续"],
                              ["spot", "现货"],
                            ] as const
                          ).map(([key, label]) => (
                            <button
                              key={key}
                              type="button"
                              onClick={() => setSearchMarketFilter(key)}
                              className={cn(
                                "rounded px-1.5 py-0 text-[10px]",
                                searchMarketFilter === key
                                  ? "bg-accent/25 text-[#7fa4ff]"
                                  : "text-muted hover:text-ink"
                              )}
                            >
                              {label}
                            </button>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <WatchlistRow
                      row={row}
                      isActive={row.symbol === activeSymbol && row.market === activeMarket}
                      onSelect={handleSelect}
                      onToggleFavorite={handleToggleFavorite}
                      onOpenTagAssign={onOpenTagAssign}
                    />
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </aside>
  );
}
