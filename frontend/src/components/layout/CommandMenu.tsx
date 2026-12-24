import { Command } from "cmdk";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import {
  Activity,
  BarChart3,
  BookOpen,
  PauseCircle,
  Search,
  Settings,
  ShieldAlert,
  ToggleLeft,
} from "lucide-react";
import { toast } from "sonner";
import { controlStrategy } from "@/api/endpoints";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { switchMockMode } from "@/services/switchMockMode";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";

export function CommandMenu() {
  const queryClient = useQueryClient();
  const open = useSystemStore((s) => s.commandMenuOpen);
  const setOpen = useSystemStore((s) => s.setCommandMenuOpen);
  const mockMode = useSystemStore((s) => s.mockMode);
  const setKillOpen = useSystemStore((s) => s.setKillSwitchModalOpen);
  const watchlist = useMarketStore((s) => s.watchlist);
  const setActiveInstrument = useMarketStore((s) => s.setActiveInstrument);
  const navigate = useNavigate();

  const run = (fn: () => void) => {
    fn();
    setOpen(false);
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="p-0 overflow-hidden w-[min(92vw,520px)]">
        <DialogTitle className="sr-only">全局命令面板</DialogTitle>
        <DialogDescription className="sr-only">
          搜索交易对、跳转页面或执行快捷指令
        </DialogDescription>
        <Command className="bg-panel text-ink">
          <div className="flex items-center gap-2 border-b border-line px-3 pr-10">
            <Search className="h-3.5 w-3.5 text-muted" />
            <Command.Input
              placeholder="搜索交易对、跳转页面或执行指令…"
              className="flex h-11 w-full bg-transparent text-sm text-ink outline-none placeholder:text-muted"
            />
          </div>
          <Command.List className="max-h-[420px] overflow-y-auto p-1.5 text-sm">
            <Command.Empty className="py-6 text-center text-muted">未找到匹配指令</Command.Empty>

            <Command.Group heading="自选交易对" className="text-xs text-muted px-2 py-1">
              {watchlist.map((item) => (
                <Command.Item
                  key={`${item.market}:${item.symbol}`}
                  value={`${item.symbol} ${item.label}`}
                  onSelect={() =>
                    run(() => {
                      setActiveInstrument(item.symbol, item.market);
                      navigate("/terminal");
                    })
                  }
                  className="flex cursor-pointer items-center justify-between rounded px-2.5 py-2 text-sm text-ink aria-selected:bg-hover"
                >
                  <span className="font-mono font-medium">{item.symbol.replace("/", "")}</span>
                  <span className="text-xs text-muted">
                    {item.market === "futures" ? "永续" : "现货"} {item.label ? `· ${item.label}` : ""}
                  </span>
                </Command.Item>
              ))}
            </Command.Group>

            <Command.Group heading="页面导航" className="text-xs text-muted px-2 py-1">
              <Command.Item
                value="盘面 交易 终端 terminal"
                onSelect={() => run(() => navigate("/terminal"))}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <Activity className="h-3.5 w-3.5 text-accent" /> 盘面终端
              </Command.Item>
              <Command.Item
                value="回测 复盘 backtest"
                onSelect={() => run(() => navigate("/backtest"))}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <BarChart3 className="h-3.5 w-3.5 text-accent" /> 策略回测与复盘
              </Command.Item>
              <Command.Item
                value="账本 成交 records ledger"
                onSelect={() => run(() => navigate("/records"))}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <BookOpen className="h-3.5 w-3.5 text-accent" /> 账本与成交审计
              </Command.Item>
              <Command.Item
                value="设置 风控 api settings"
                onSelect={() => run(() => navigate("/settings"))}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <Settings className="h-3.5 w-3.5 text-accent" /> 系统与风控设置
              </Command.Item>
            </Command.Group>

            <Command.Group heading="快捷指令" className="text-xs text-muted px-2 py-1">
              <Command.Item
                value="mock 演示 切换 数据源"
                onSelect={() =>
                  run(() => {
                    const next = !mockMode;
                    switchMockMode(next, queryClient);
                    toast.info(next ? "已切换至本地 Mock 演示模式" : "已切换至真实后端模式");
                  })
                }
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <ToggleLeft className="h-3.5 w-3.5 text-warn" />
                {mockMode ? "关闭本地 Mock 模式（连接真实后端）" : "开启本地 Mock 演示模式"}
              </Command.Item>
              <Command.Item
                value="暂停 pause 停止策略"
                onSelect={() =>
                  run(() => {
                    void controlStrategy({ action: "PAUSE" })
                      .then(() => toast.info("已发送暂停全部策略指令"))
                      .catch((err: unknown) =>
                        toast.error(err instanceof Error ? err.message : "暂停策略失败")
                      );
                  })
                }
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 aria-selected:bg-hover"
              >
                <PauseCircle className="h-3.5 w-3.5 text-warn" /> 暂停全部自动策略
              </Command.Item>
              <Command.Item
                value="kill switch 熔断 一键全平"
                onSelect={() => run(() => setKillOpen(true))}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-2 text-down aria-selected:bg-down/15"
              >
                <ShieldAlert className="h-3.5 w-3.5" /> 打开全局熔断（一键全平）
              </Command.Item>
            </Command.Group>
          </Command.List>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
