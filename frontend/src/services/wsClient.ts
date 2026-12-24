import { eventBus } from "./eventBus";
import { MockWsEngine } from "@/api/mock/mockWsEngine";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import { useTradingStore } from "@/stores/useTradingStore";
import type { TickerData } from "@/types/market";
import type { TradingSnapshot } from "@/types/trading";
import type { WsClientMessage, WsServerMessage } from "@/types/ws";

class TradingWsClient {
  private ws: WebSocket | null = null;
  private mockEngine = new MockWsEngine();
  private channels = new Set<string>();
  private reconnectTimer: number | null = null;
  private heartbeatTimer: number | null = null;
  private staleTimer: number | null = null;
  private flushTimer: number | null = null;
  private backoffMs = 1000;
  private intentionallyClosed = false;
  private isMock = false;
  private onReconnectCallback: (() => void) | null = null;

  // 高频数据内存缓冲，100ms 批量提交 Zustand
  private pendingTickers: Record<string, TickerData> = {};
  private pendingSnapshot: TradingSnapshot | null = null;

  setOnReconnect(cb: () => void): void {
    this.onReconnectCallback = cb;
  }

  start(): void {
    const sys = useSystemStore.getState();
    this.isMock = sys.mockMode;
    this.intentionallyClosed = false;

    if (this.isMock) {
      this.stopRealSocket();
      this.startFlushLoop();
      this.mockEngine.start();
      return;
    }

    this.mockEngine.stop();
    this.startFlushLoop();
    this.startStaleWatcher();
    this.connectRealSocket(sys.wsUrl);
  }

  stop(): void {
    this.intentionallyClosed = true;
    this.mockEngine.stop();
    this.stopRealSocket();
    if (this.flushTimer !== null) {
      window.clearInterval(this.flushTimer);
      this.flushTimer = null;
    }
    if (this.staleTimer !== null) {
      window.clearInterval(this.staleTimer);
      this.staleTimer = null;
    }
  }

  reconnectNow(): void {
    this.stop();
    this.backoffMs = 1000;
    this.start();
  }

  subscribe(channels: string[]): void {
    const fresh: string[] = [];
    for (const ch of channels) {
      if (!ch || this.channels.has(ch)) continue;
      this.channels.add(ch);
      fresh.push(ch);
    }
    if (fresh.length > 0 && !this.isMock) {
      this.send({ type: "SUBSCRIBE", channels: fresh });
    }
  }

  unsubscribe(channels: string[]): void {
    const removed: string[] = [];
    for (const ch of channels) {
      if (!this.channels.has(ch)) continue;
      this.channels.delete(ch);
      removed.push(ch);
    }
    if (removed.length > 0 && !this.isMock) {
      this.send({ type: "UNSUBSCRIBE", channels: removed });
    }
  }

  private send(msg: WsClientMessage): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
    }
  }

  private stopRealSocket(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.heartbeatTimer !== null) {
      window.clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onclose = null;
      this.ws.onerror = null;
      this.ws.close();
      this.ws = null;
    }
  }

  private connectRealSocket(url: string): void {
    this.stopRealSocket();
    useMarketStore.getState().setWsStatus("CONNECTING");
    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onopen = () => {
      const wasReconnect = this.backoffMs > 1000;
      this.backoffMs = 1000;
      useMarketStore.getState().setWsStatus("CONNECTED");
      useMarketStore.getState().markMessageReceived();

      if (this.channels.size > 0) {
        this.send({ type: "SUBSCRIBE", channels: Array.from(this.channels) });
      }
      this.startHeartbeat();
      if (wasReconnect && this.onReconnectCallback) {
        this.onReconnectCallback();
        eventBus.emit("ws:reconnected", { ts: Date.now() });
      }
    };

    ws.onmessage = (evt: MessageEvent<string>) => {
      useMarketStore.getState().markMessageReceived();
      let msg: WsServerMessage;
      try {
        msg = JSON.parse(evt.data) as WsServerMessage;
      } catch {
        return;
      }
      this.handleMessage(msg);
    };

    ws.onerror = () => {
      if (!this.intentionallyClosed) {
        useMarketStore.getState().setWsStatus("DISCONNECTED", null);
      }
    };

    ws.onclose = () => {
      if (this.heartbeatTimer !== null) {
        window.clearInterval(this.heartbeatTimer);
        this.heartbeatTimer = null;
      }
      if (this.intentionallyClosed || this.isMock) return;
      useMarketStore.getState().setWsStatus("DISCONNECTED", null);
      const delay = this.backoffMs;
      this.backoffMs = Math.min(this.backoffMs * 2, 15_000);
      this.reconnectTimer = window.setTimeout(() => {
        if (!this.intentionallyClosed && !this.isMock) {
          this.connectRealSocket(useSystemStore.getState().wsUrl);
        }
      }, delay);
    };
  }

  private startHeartbeat(): void {
    if (this.heartbeatTimer !== null) {
      window.clearInterval(this.heartbeatTimer);
    }
    this.send({ type: "PING", ts: Date.now() });
    this.heartbeatTimer = window.setInterval(() => {
      this.send({ type: "PING", ts: Date.now() });
    }, 5000);
  }

  private startStaleWatcher(): void {
    if (this.staleTimer !== null) {
      window.clearInterval(this.staleTimer);
    }
    this.staleTimer = window.setInterval(() => {
      if (this.isMock || this.intentionallyClosed) return;
      const market = useMarketStore.getState();
      if (market.wsStatus === "CONNECTED" && market.lastMessageTs > 0) {
        if (Date.now() - market.lastMessageTs > 6000) {
          market.setWsStatus("STALE");
        }
      }
    }, 1500);
  }

  private startFlushLoop(): void {
    if (this.flushTimer !== null) return;
    this.flushTimer = window.setInterval(() => {
      if (Object.keys(this.pendingTickers).length > 0) {
        const batch = this.pendingTickers;
        this.pendingTickers = {};
        useMarketStore.getState().upsertTickers(batch);
      }
      if (this.pendingSnapshot !== null) {
        const snap = this.pendingSnapshot;
        this.pendingSnapshot = null;
        useTradingStore.getState().applySnapshot(snap);
      }
    }, 100);
  }

  private handleMessage(msg: WsServerMessage): void {
    switch (msg.type) {
      case "PONG": {
        const rtt = Math.max(0, Date.now() - Number(msg.ts || Date.now()));
        useMarketStore.getState().setWsStatus("CONNECTED", rtt);
        break;
      }
      case "KLINE_UPDATE":
        eventBus.emit("kline:update", {
          symbol: msg.symbol,
          interval: msg.interval,
          bar: msg.data,
        });
        break;
      case "TICKER_UPDATE":
        this.pendingTickers[msg.data.symbol.toUpperCase()] = msg.data;
        break;
      case "ACCOUNT_UPDATE":
        this.pendingSnapshot = msg.data;
        break;
      case "STRATEGY_LOG":
        useTradingStore.getState().appendLog(msg.data);
        break;
      case "RISK_ALERT":
        useSystemStore.getState().setLastRiskAlert(msg.data);
        eventBus.emit("risk:alert", msg.data);
        break;
      case "BACKTEST_PROGRESS":
        eventBus.emit("backtest:progress", msg.data);
        break;
    }
  }
}

export const wsClient = new TradingWsClient();
