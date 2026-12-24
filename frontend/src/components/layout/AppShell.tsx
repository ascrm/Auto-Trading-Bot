import { useEffect } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { AlertTriangle, PauseCircle, RefreshCw, Search, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { controlStrategy, fetchHealth, fetchTradingSnapshot } from "@/api/endpoints";
import { CommandMenu } from "@/components/layout/CommandMenu";
import { KillSwitchModal } from "@/components/layout/KillSwitchModal";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { eventBus } from "@/services/eventBus";
import { wsClient } from "@/services/wsClient";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import { useTradingStore } from "@/stores/useTradingStore";
import type { KLineInterval } from "@/types/market";

const NAV_ITEMS = [
  { to: "/terminal", label: "盘面" },
  { to: "/backtest", label: "回测" },
  { to: "/records", label: "账本" },
  { to: "/settings", label: "设置" },
];

const INTERVAL_KEYS: Record<string, KLineInterval> = {
  "1": "1m",
  "2": "5m",
  "3": "15m",
  "4": "1h",
  "5": "4h",
  "6": "1d",
};

export function AppShell() {
  const location = useLocation();
  const mockMode = useSystemStore((s) => s.mockMode);
  const setMockMode = useSystemStore((s) => s.setMockMode);
  const setCommandOpen = useSystemStore((s) => s.setCommandMenuOpen);
  const setKillOpen = useSystemStore((s) => s.setKillSwitchModalOpen);

  const activeSymbol = useMarketStore((s) => s.activeSymbol);
  const wsStatus = useMarketStore((s) => s.wsStatus);
  const latencyMs = useMarketStore((s) => s.latencyMs);
  const setIntervalTf = useMarketStore((s) => s.setInterval);
  const setWatchlist = useMarketStore((s) => s.setWatchlist);
  const setHealth = useMarketStore((s) => s.setHealth);

  const mode = useTradingStore((s) => s.mode);
  const halted = useTradingStore((s) => s.killSwitchState.systemHalted);
  const applySnapshot = useTradingStore((s) => s.applySnapshot);

  // 全局单例 WS 连接与断线重连快照对齐（切换路由不卸载）
  useEffect(() => {
    const loadSnapshot = () => {
      void fetchTradingSnapshot()
        .then((snap) => {
          applySnapshot(snap);
          if (snap.watchlist?.length) setWatchlist(snap.watchlist);
        })
        .catch(() => undefined);
      void fetchHealth()
        .then((h) => setHealth(h))
        .catch(() => undefined);
    };

    wsClient.setOnReconnect(loadSnapshot);
    wsClient.start();
    wsClient.subscribe(["account", "logs", "backtest"]);
    loadSnapshot();

    const offAlert = eventBus.on("risk:alert", (alert) => {
      if (alert.level === "CRITICAL") {
        toast.error(`[${alert.code}] ${alert.message}`, { duration: 8000 });
      } else {
        toast.warning(`[${alert.code}] ${alert.message}`, { duration: 5000 });
      }
    });

    const healthTimer = window.setInterval(() => {
      void fetchHealth()
        .then((h) => setHealth(h))
        .catch(() => undefined);
    }, 15_000);

    return () => {
      offAlert();
      window.clearInterval(healthTimer);
    };
  }, [applySnapshot, setHealth, setWatchlist]);

  // 全局快捷键：Ctrl/Cmd+K 命令面板 + 盘面页数字键 1-6 切换周期
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCommandOpen(true);
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (location.pathname.startsWith("/terminal") && INTERVAL_KEYS[e.key]) {
        setIntervalTf(INTERVAL_KEYS[e.key]);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [location.pathname, setCommandOpen, setIntervalTf]);

  const wsDotClass =
    wsStatus === "CONNECTED"
      ? "bg-up"
      : wsStatus === "STALE" || wsStatus === "CONNECTING"
        ? "bg-warn"
        : "bg-down";

  const wsText =
    wsStatus === "CONNECTED"
      ? `WS ${latencyMs !== null ? `${latencyMs}ms` : "实时"}`
      : wsStatus === "STALE"
        ? "WS 超时"
        : wsStatus === "CONNECTING"
          ? "WS 连接中"
          : "WS 断开";

  const isDegraded = wsStatus === "DISCONNECTED" || wsStatus === "STALE";

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-canvas text-ink">
      <header className="flex h-11 shrink-0 items-center justify-between border-b border-line bg-panel px-3">
        <div className="flex items-center gap-4 min-w-0">
          <div className="flex items-center gap-2 shrink-0">
            <span className="h-2.5 w-2.5 rounded-sm bg-accent" />
            <span className="text-[13px] font-semibold tracking-tight">QuantTerminal</span>
          </div>
          <nav className="flex items-center gap-1 h-11">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `flex h-11 items-center border-b-2 px-3 text-xs font-medium transition-colors ${
                    isActive
                      ? "border-accent text-ink"
                      : "border-transparent text-muted hover:text-ink"
                  }`
                }
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
        </div>

        <div className="hidden md:flex items-center gap-2">
          <button
            type="button"
            onClick={() => setCommandOpen(true)}
            className="flex h-7 items-center gap-2 rounded border border-line bg-canvas px-2.5 text-xs text-muted hover:bg-hover hover:text-ink"
          >
            <Search className="h-3 w-3" />
            <span className="font-mono text-ink">{activeSymbol}</span>
            <kbd className="rounded border border-line bg-panel px-1 py-0.5 text-[10px] font-mono">
              Ctrl K
            </kbd>
          </button>

          {mockMode ? (
            <Badge variant="warn">MOCK 本地演示</Badge>
          ) : mode === "LIVE" ? (
            <Badge variant="down">LIVE 实盘</Badge>
          ) : (
            <Badge variant="accent">{mode === "TESTNET" ? "TESTNET 测试网" : "PAPER 模拟盘"}</Badge>
          )}
          {halted ? <Badge variant="down">已熔断停机</Badge> : null}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <div className="flex items-center gap-1.5 rounded-full border border-line bg-canvas px-2.5 py-1 text-[11px] font-mono tabular-nums">
            <span className={`h-1.5 w-1.5 rounded-full ${wsDotClass}`} />
            <span className={isDegraded ? "text-warn" : "text-ink"}>{wsText}</span>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              void controlStrategy({ action: "PAUSE" })
                .then(() => toast.info("已暂停全部策略"))
                .catch((err: unknown) => toast.error(err instanceof Error ? err.message : "操作失败"));
            }}
            title="暂停全部自动策略"
          >
            <PauseCircle className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">暂停策略</span>
          </Button>
          <Button
            variant="danger"
            size="sm"
            onClick={() => setKillOpen(true)}
            title="全局熔断：暂停策略、撤全单并一键全平"
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            <span>一键全平</span>
          </Button>
        </div>
      </header>

      {isDegraded && !mockMode ? (
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-warn/40 bg-warn/10 px-4 py-1.5 text-xs text-warn">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>
              {wsStatus === "STALE"
                ? "行情推送已超时，已自动锁定盘面下单按钮防止盲下。"
                : "与后端 WebSocket 网关断开连接，已锁定下单按钮并正在自动重连..."}
            </span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <Button variant="warn" size="xs" onClick={() => wsClient.reconnectNow()}>
              <RefreshCw className="h-3 w-3" /> 立即重连
            </Button>
            <Button
              variant="outline"
              size="xs"
              className="border-warn/40 text-warn hover:bg-warn/15"
              onClick={() => {
                setMockMode(true);
                wsClient.reconnectNow();
                toast.info("已切至本地 Mock 模式，可独立预览全部功能");
              }}
            >
              切换 Mock 演示
            </Button>
          </div>
        </div>
      ) : null}

      <div className="flex-1 min-h-0 overflow-hidden">
        <Outlet />
      </div>

      <CommandMenu />
      <KillSwitchModal />
    </div>
  );
}
