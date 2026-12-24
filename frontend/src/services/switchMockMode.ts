import type { QueryClient } from "@tanstack/react-query";
import { fetchTradingSnapshot } from "@/api/endpoints";
import { wsClient } from "@/services/wsClient";
import { DEFAULT_WATCHLIST, useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import { useTradingStore } from "@/stores/useTradingStore";

export function switchMockMode(next: boolean, queryClient: QueryClient): void {
  const sys = useSystemStore.getState();
  const market = useMarketStore.getState();

  sys.setMockMode(next);
  sys.setMockDisconnectMode("ONLINE");
  market.clearTickers();
  if (next) {
    market.setWatchlist(DEFAULT_WATCHLIST);
  }

  wsClient.reconnectNow();

  void fetchTradingSnapshot()
    .then((snap) => {
      useTradingStore.getState().applySnapshot(snap);
      if (snap.watchlist?.length) {
        useMarketStore.getState().setWatchlist(snap.watchlist);
      }
    })
    .catch(() => undefined);

  void queryClient.invalidateQueries();
}
