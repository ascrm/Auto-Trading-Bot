import { create } from "zustand";
import { persist } from "zustand/middleware";
import { MOCK_WATCHLIST_ITEMS, MOCK_WATCHLIST_TAGS } from "@/api/mock/mockData";
import { useSystemStore } from "@/stores/useSystemStore";
import type { MarketType, TagColorKey, WatchlistItem, WatchlistTag } from "@/types/market";
import { normalizeBinanceSymbol } from "@/utils/format";

export type WatchlistSyncHandler = (items: WatchlistItem[], tags: WatchlistTag[]) => Promise<void>;

let syncHandler: WatchlistSyncHandler | null = null;
let syncQueue: Promise<void> = Promise.resolve();

export function setWatchlistSyncHandler(handler: WatchlistSyncHandler | null): void {
  syncHandler = handler;
}

function enqueueSync(items: WatchlistItem[], tags: WatchlistTag[]): void {
  if (useSystemStore.getState().mockMode || !syncHandler) return;
  const itemsCopy = items.map((item) => ({ ...item, tagIds: [...item.tagIds] }));
  const tagsCopy = tags.map((tag) => ({ ...tag }));
  const handler = syncHandler;
  syncQueue = syncQueue
    .catch(() => undefined)
    .then(() => handler(itemsCopy, tagsCopy))
    .catch(() => undefined);
}

function normalizeItems(items: WatchlistItem[], tags: WatchlistTag[]): WatchlistItem[] {
  const validTagIds = new Set(tags.map((t) => t.id));
  const seen = new Set<string>();
  const out: WatchlistItem[] = [];
  for (const raw of items) {
    const symbol = normalizeBinanceSymbol(raw.symbol);
    const market: MarketType = raw.market === "spot" ? "spot" : "futures";
    const key = `${market}:${symbol}`;
    if (!symbol || seen.has(key)) continue;
    seen.add(key);
    const tagIds = Array.from(
      new Set((raw.tagIds ?? []).filter((id) => validTagIds.has(id)))
    );
    out.push({
      symbol,
      market,
      label: raw.label ?? "",
      tagIds,
      addedAtTs: Number.isFinite(raw.addedAtTs) ? raw.addedAtTs : 0,
    });
  }
  return out;
}

function normalizeTags(tags: WatchlistTag[]): WatchlistTag[] {
  return [...tags]
    .sort((a, b) => a.order - b.order)
    .map((tag, idx) => ({ ...tag, order: idx }));
}

function cloneItems(items: WatchlistItem[]): WatchlistItem[] {
  return items.map((item) => ({ ...item, tagIds: [...item.tagIds] }));
}

function cloneTags(tags: WatchlistTag[]): WatchlistTag[] {
  return tags.map((tag) => ({ ...tag }));
}

function makeTagId(): string {
  const rand = Math.random().toString(16).slice(2, 8);
  return `tag_${Date.now().toString(36)}_${rand}`;
}

export interface ToggleFavoriteInput {
  symbol: string;
  market: MarketType;
  label?: string;
}

export interface ToggleFavoriteResult {
  added: boolean;
  item: WatchlistItem;
  removedItem?: WatchlistItem;
}

export interface TagMutationResult {
  ok: boolean;
  error?: string;
  tag?: WatchlistTag;
}

interface WatchlistState {
  items: WatchlistItem[];
  tags: WatchlistTag[];
  mockItems: WatchlistItem[];
  mockTags: WatchlistTag[];
  hydrated: boolean;
  hydrate: (items: WatchlistItem[], tags: WatchlistTag[]) => void;
  loadMockCache: () => void;
  toggleFavorite: (input: ToggleFavoriteInput) => ToggleFavoriteResult;
  restoreFavorite: (item: WatchlistItem) => void;
  createTag: (name: string, color: TagColorKey) => TagMutationResult;
  updateTag: (id: string, patch: { name?: string; color?: TagColorKey }) => TagMutationResult;
  moveTag: (id: string, direction: "up" | "down") => void;
  deleteTag: (id: string) => void;
  toggleItemTag: (symbol: string, market: MarketType, tagId: string) => void;
}

export const useWatchlistStore = create<WatchlistState>()(
  persist(
    (set, get) => {
      const commit = (nextItems: WatchlistItem[], nextTags: WatchlistTag[]) => {
        const cleanTags = normalizeTags(nextTags);
        const cleanItems = normalizeItems(nextItems, cleanTags);
        const isMock = useSystemStore.getState().mockMode;
        if (isMock) {
          set({
            items: cleanItems,
            tags: cleanTags,
            mockItems: cloneItems(cleanItems),
            mockTags: cloneTags(cleanTags),
            hydrated: true,
          });
        } else {
          set({
            items: cleanItems,
            tags: cleanTags,
            hydrated: true,
          });
          enqueueSync(cleanItems, cleanTags);
        }
      };

      return {
        items: cloneItems(MOCK_WATCHLIST_ITEMS),
        tags: cloneTags(MOCK_WATCHLIST_TAGS),
        mockItems: cloneItems(MOCK_WATCHLIST_ITEMS),
        mockTags: cloneTags(MOCK_WATCHLIST_TAGS),
        hydrated: false,

        hydrate: (rawItems, rawTags) => {
          const cleanTags = normalizeTags(rawTags);
          const cleanItems = normalizeItems(rawItems, cleanTags);
          set({ items: cleanItems, tags: cleanTags, hydrated: true });
        },

        loadMockCache: () => {
          const { mockItems, mockTags } = get();
          const cleanTags = normalizeTags(mockTags);
          const cleanItems = normalizeItems(mockItems, cleanTags);
          set({ items: cleanItems, tags: cleanTags, hydrated: true });
        },

        toggleFavorite: ({ symbol, market, label }) => {
          const normSym = normalizeBinanceSymbol(symbol);
          const { items, tags } = get();
          const idx = items.findIndex((i) => i.symbol === normSym && i.market === market);
          if (idx >= 0) {
            const removed = { ...items[idx], tagIds: [...items[idx].tagIds] };
            const nextItems = items.filter((_, i) => i !== idx);
            commit(nextItems, tags);
            return { added: false, item: removed, removedItem: removed };
          }
          const created: WatchlistItem = {
            symbol: normSym,
            market,
            label: label ?? `${normSym.replace(/USDT$/, "")} ${market === "futures" ? "永续" : "现货"}`,
            tagIds: [],
            addedAtTs: Date.now(),
          };
          commit([created, ...items], tags);
          return { added: true, item: created };
        },

        restoreFavorite: (item) => {
          const { items, tags } = get();
          const normSym = normalizeBinanceSymbol(item.symbol);
          const exists = items.some((i) => i.symbol === normSym && i.market === item.market);
          if (exists) return;
          commit([{ ...item, symbol: normSym, tagIds: [...item.tagIds] }, ...items], tags);
        },

        createTag: (rawName, color) => {
          const name = rawName.trim();
          if (!name) return { ok: false, error: "标签名称不能为空" };
          if (name.length > 12) return { ok: false, error: "标签名称最多 12 个字符" };
          const { items, tags } = get();
          if (tags.length >= 30) return { ok: false, error: "最多支持创建 30 个标签" };
          if (tags.some((t) => t.name.toLowerCase() === name.toLowerCase())) {
            return { ok: false, error: "标签名称已存在" };
          }
          const newTag: WatchlistTag = {
            id: makeTagId(),
            name,
            color,
            order: tags.length,
          };
          commit(items, [...tags, newTag]);
          return { ok: true, tag: newTag };
        },

        updateTag: (id, patch) => {
          const { items, tags } = get();
          const target = tags.find((t) => t.id === id);
          if (!target) return { ok: false, error: "未找到该标签" };

          let nextName = target.name;
          if (patch.name !== undefined) {
            const trimmed = patch.name.trim();
            if (!trimmed) return { ok: false, error: "标签名称不能为空" };
            if (trimmed.length > 12) return { ok: false, error: "标签名称最多 12 个字符" };
            if (tags.some((t) => t.id !== id && t.name.toLowerCase() === trimmed.toLowerCase())) {
              return { ok: false, error: "标签名称已存在" };
            }
            nextName = trimmed;
          }

          const updated: WatchlistTag = {
            ...target,
            name: nextName,
            color: patch.color ?? target.color,
          };
          commit(
            items,
            tags.map((t) => (t.id === id ? updated : t))
          );
          return { ok: true, tag: updated };
        },

        moveTag: (id, direction) => {
          const { items, tags } = get();
          const sorted = normalizeTags(tags);
          const idx = sorted.findIndex((t) => t.id === id);
          if (idx < 0) return;
          const swapIdx = direction === "up" ? idx - 1 : idx + 1;
          if (swapIdx < 0 || swapIdx >= sorted.length) return;
          const next = [...sorted];
          const [moved] = next.splice(idx, 1);
          next.splice(swapIdx, 0, moved);
          commit(items, next);
        },

        deleteTag: (id) => {
          const { items, tags } = get();
          const nextTags = tags.filter((t) => t.id !== id);
          const nextItems = items.map((item) => ({
            ...item,
            tagIds: item.tagIds.filter((tid) => tid !== id),
          }));
          commit(nextItems, nextTags);
        },

        toggleItemTag: (symbol, market, tagId) => {
          const normSym = normalizeBinanceSymbol(symbol);
          const { items, tags } = get();
          if (!tags.some((t) => t.id === tagId)) return;

          const idx = items.findIndex((i) => i.symbol === normSym && i.market === market);
          if (idx < 0) {
            const created: WatchlistItem = {
              symbol: normSym,
              market,
              label: `${normSym.replace(/USDT$/, "")} ${market === "futures" ? "永续" : "现货"}`,
              tagIds: [tagId],
              addedAtTs: Date.now(),
            };
            commit([created, ...items], tags);
            return;
          }

          const target = items[idx];
          const hasTag = target.tagIds.includes(tagId);
          const nextTagIds = hasTag
            ? target.tagIds.filter((tid) => tid !== tagId)
            : [...target.tagIds, tagId];
          const nextItems = items.map((item, i) =>
            i === idx ? { ...item, tagIds: nextTagIds } : item
          );
          commit(nextItems, tags);
        },
      };
    },
    {
      name: "quant-terminal-watchlist",
      partialize: (state) => ({
        mockItems: state.mockItems,
        mockTags: state.mockTags,
      }),
    }
  )
);
