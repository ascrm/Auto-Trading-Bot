import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { AlertTriangle, Download, RefreshCw, Search } from "lucide-react";
import { toast } from "sonner";
import { fetchRecordsList, fetchRecordsSummary } from "@/api/endpoints";
import { VirtualDataTable } from "@/components/tables/VirtualDataTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useMarketStore } from "@/stores/useMarketStore";
import type {
  ClosedPnlRecord,
  FillRecord,
  FundingFeeRecord,
  RecordTab,
  TransferRecord,
} from "@/types/ledger";
import {
  exportToCsv,
  formatDuration,
  formatFullTime,
  formatOrderSide,
  formatPct,
  formatPrice,
  formatQty,
  formatSignedUsdt,
  formatStrategyName,
  formatUsdt,
  normalizeBinanceSymbol,
  pnlColorClass,
} from "@/utils/format";
import { cn } from "@/utils/cn";

type RangePreset = "today" | "7d" | "30d" | "all" | "custom";

function calcDateRange(
  preset: RangePreset,
  customStart: string,
  customEnd: string
): { startTs?: number; endTs?: number } {
  const now = new Date();
  if (preset === "today") {
    return {
      startTs: Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()),
    };
  }
  if (preset === "7d") return { startTs: Date.now() - 7 * 86_400_000 };
  if (preset === "30d") return { startTs: Date.now() - 30 * 86_400_000 };
  if (preset === "custom") {
    const startTs = customStart ? new Date(`${customStart}T00:00:00`).getTime() : undefined;
    const endTs = customEnd ? new Date(`${customEnd}T23:59:59.999`).getTime() : undefined;
    return {
      startTs: startTs && Number.isFinite(startTs) ? startTs : undefined,
      endTs: endTs && Number.isFinite(endTs) ? endTs : undefined,
    };
  }
  return {};
}

const VALID_TABS: RecordTab[] = ["fills", "closed_pnl", "funding", "transfers"];
const VALID_RANGES: RangePreset[] = ["today", "7d", "30d", "all", "custom"];
const PAGE_SIZE = 500;

export function RecordsPage() {
  const watchlist = useMarketStore((s) => s.watchlist);
  const [searchParams, setSearchParams] = useSearchParams();

  const rawTab = searchParams.get("tab") as RecordTab | null;
  const tab: RecordTab = rawTab && VALID_TABS.includes(rawTab) ? rawTab : "fills";

  const rawRange = searchParams.get("range") as RangePreset | null;
  const range: RangePreset = rawRange && VALID_RANGES.includes(rawRange) ? rawRange : "all";

  const symbol = searchParams.get("symbol") || "ALL";
  const side = searchParams.get("side") || "ALL";
  const strategy = searchParams.get("strategy") || "ALL";
  const keyword = searchParams.get("q") || "";
  const customStart = searchParams.get("start") || "";
  const customEnd = searchParams.get("end") || "";
  const [page, setPage] = useState(1);

  const patchParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (!v || v === "ALL" || (k === "tab" && v === "fills") || (k === "range" && v === "all")) {
        next.delete(k);
      } else {
        next.set(k, v);
      }
    }
    setSearchParams(next, { replace: true });
    setPage(1);
  };

  const dedupedSymbols = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const w of watchlist) {
      const sym = normalizeBinanceSymbol(w.symbol);
      if (seen.has(sym)) continue;
      seen.add(sym);
      out.push(sym);
    }
    return out;
  }, [watchlist]);

  const { startTs, endTs } = useMemo(
    () => calcDateRange(range, customStart, customEnd),
    [range, customStart, customEnd]
  );

  const summaryQuery = useQuery({
    queryKey: ["records-summary"],
    queryFn: fetchRecordsSummary,
    refetchInterval: 15_000,
  });

  const listQuery = useQuery({
    queryKey: ["records-list", tab, symbol, side, strategy, startTs, endTs, keyword, page],
    queryFn: () =>
      fetchRecordsList({
        tab,
        symbol: symbol === "ALL" ? undefined : symbol,
        side: side === "ALL" ? undefined : side,
        strategy: strategy === "ALL" ? undefined : strategy,
        startTs,
        endTs,
        q: keyword.trim() || undefined,
        page,
        pageSize: PAGE_SIZE,
      }),
  });

  const summary = summaryQuery.data;
  const total = listQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const fillColumns = useMemo<ColumnDef<FillRecord, unknown>[]>(
    () => [
      {
        accessorKey: "ts_ms",
        header: "成交时间",
        size: 154,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-mono font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 86,
        cell: ({ row }) => {
          const info = formatOrderSide(row.original.side);
          return <Badge variant={info.variant}>{info.label}</Badge>;
        },
      },
      {
        accessorKey: "price",
        header: "成交价 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatPrice(row.original.price)}</span>,
      },
      {
        accessorKey: "quantity",
        header: "数量",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatQty(row.original.quantity)}</span>,
      },
      {
        accessorKey: "quote_amount",
        header: "成交额 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">{formatUsdt(row.original.quote_amount)}</span>
        ),
      },
      {
        accessorKey: "role",
        header: "角色",
        size: 76,
        cell: ({ row }) => <span className="text-muted">{row.original.role || "--"}</span>,
      },
      {
        accessorKey: "fee",
        header: "手续费",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num text-muted">
            {formatUsdt(row.original.fee, 4)} {row.original.fee_asset}
          </span>
        ),
      },
      {
        accessorKey: "strategy",
        header: "来源策略",
        cell: ({ row }) => (
          <span className="text-muted">{formatStrategyName(row.original.strategy)}</span>
        ),
      },
      {
        accessorKey: "client_order_id",
        header: "客户单号",
        cell: ({ row }) => (
          <span className="num text-xs text-muted">
            {row.original.client_order_id}
          </span>
        ),
      },
    ],
    []
  );

  const closedColumns = useMemo<ColumnDef<ClosedPnlRecord, unknown>[]>(
    () => [
      {
        accessorKey: "close_ts_ms",
        header: "平仓时间",
        size: 154,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.close_ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-mono font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 80,
        cell: ({ row }) => {
          const info = formatOrderSide(row.original.side);
          return <Badge variant={info.variant}>{info.label}</Badge>;
        },
      },
      {
        accessorKey: "strategy",
        header: "策略",
        cell: ({ row }) => (
          <span className="text-muted">{formatStrategyName(row.original.strategy)}</span>
        ),
      },
      {
        accessorKey: "entry_price",
        header: "开仓均价",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">{formatPrice(row.original.entry_price)}</span>
        ),
      },
      {
        accessorKey: "exit_price",
        header: "平仓均价",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">{formatPrice(row.original.exit_price)}</span>
        ),
      },
      {
        accessorKey: "quantity",
        header: "数量",
        meta: { align: "right" },
        cell: ({ row }) => <span className="num">{formatQty(row.original.quantity)}</span>,
      },
      {
        accessorKey: "hold_sec",
        header: "持仓时长",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num text-muted">{formatDuration(row.original.hold_sec)}</span>
        ),
      },
      {
        accessorKey: "fee_total",
        header: "总手续费 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num text-muted">{formatUsdt(row.original.fee_total, 2)}</span>
        ),
      },
      {
        accessorKey: "net_pnl",
        header: "净盈亏 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className={cn("num font-semibold", pnlColorClass(row.original.net_pnl))}>
            {formatSignedUsdt(row.original.net_pnl)}
          </span>
        ),
      },
      {
        accessorKey: "return_pct",
        header: "收益率",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className={cn("num", pnlColorClass(row.original.return_pct))}>
            {formatPct(row.original.return_pct)}
          </span>
        ),
      },
      {
        accessorKey: "close_reason",
        header: "平仓原因",
        cell: ({ row }) => (
          <span className="text-muted">{row.original.close_reason || "--"}</span>
        ),
      },
    ],
    []
  );

  const fundingColumns = useMemo<ColumnDef<FundingFeeRecord, unknown>[]>(
    () => [
      {
        accessorKey: "ts_ms",
        header: "结算时间",
        size: 154,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-mono font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "持仓方向",
        cell: ({ row }) => {
          const info = formatOrderSide(row.original.side);
          return <Badge variant={info.variant}>{info.label}</Badge>;
        },
      },
      {
        accessorKey: "notional",
        header: "名义仓位 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">{formatUsdt(row.original.notional)}</span>
        ),
      },
      {
        accessorKey: "funding_rate",
        header: "资金费率",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">
            {formatPct(row.original.funding_rate * 100, 4)}
          </span>
        ),
      },
      {
        accessorKey: "amount",
        header: "结算金额 (USDT)",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className={cn("num font-medium", pnlColorClass(row.original.amount))}>
            {formatSignedUsdt(row.original.amount, 4)}
          </span>
        ),
      },
    ],
    []
  );

  const transferColumns = useMemo<ColumnDef<TransferRecord, unknown>[]>(
    () => [
      {
        accessorKey: "ts_ms",
        header: "时间",
        size: 154,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.ts_ms)}</span>
        ),
      },
      {
        accessorKey: "transfer_type",
        header: "类型",
        cell: ({ row }) => <Badge>{row.original.transfer_type}</Badge>,
      },
      {
        accessorKey: "asset",
        header: "资产",
        cell: ({ row }) => <span className="font-medium text-ink">{row.original.asset}</span>,
      },
      {
        accessorKey: "amount",
        header: "变动金额",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className={cn("num font-medium", pnlColorClass(row.original.amount))}>
            {formatSignedUsdt(row.original.amount)}
          </span>
        ),
      },
      {
        accessorKey: "balance_after",
        header: "变动后余额",
        meta: { align: "right" },
        cell: ({ row }) => (
          <span className="num">{formatUsdt(row.original.balance_after)}</span>
        ),
      },
      {
        accessorKey: "status",
        header: "状态",
        cell: ({ row }) => <Badge variant="up">{row.original.status}</Badge>,
      },
      {
        accessorKey: "note",
        header: "备注",
        cell: ({ row }) => <span className="text-muted">{row.original.note || "--"}</span>,
      },
    ],
    []
  );

  const handleExportCsv = () => {
    const items = listQuery.data?.items ?? [];
    if (!items.length) {
      toast.info("当前无可导出记录");
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10);
    if (tab === "fills") {
      const rows = (items as FillRecord[]).map((r) => [
        formatFullTime(r.ts_ms),
        r.symbol,
        r.side,
        r.price,
        r.quantity,
        r.quote_amount,
        r.role,
        r.fee,
        r.fee_asset,
        formatStrategyName(r.strategy),
        r.client_order_id,
      ]);
      exportToCsv(
        `fills_${stamp}.csv`,
        ["时间", "交易对", "方向", "成交价", "数量", "成交额(USDT)", "角色", "手续费", "手续费币种", "策略", "客户单号"],
        rows
      );
    } else if (tab === "closed_pnl") {
      const rows = (items as ClosedPnlRecord[]).map((r) => [
        formatFullTime(r.close_ts_ms),
        r.symbol,
        r.side,
        formatStrategyName(r.strategy),
        r.entry_price,
        r.exit_price,
        r.quantity,
        r.hold_sec,
        r.gross_pnl,
        r.fee_total,
        r.net_pnl,
        r.return_pct,
        r.close_reason,
      ]);
      exportToCsv(
        `closed_pnl_${stamp}.csv`,
        ["平仓时间", "交易对", "方向", "策略", "开仓价", "平仓价", "数量", "持仓秒", "毛盈亏", "手续费", "净盈亏", "收益率%", "原因"],
        rows
      );
    } else if (tab === "funding") {
      const rows = (items as FundingFeeRecord[]).map((r) => [
        formatFullTime(r.ts_ms),
        r.symbol,
        r.side,
        r.notional,
        r.funding_rate,
        r.amount,
      ]);
      exportToCsv(
        `funding_${stamp}.csv`,
        ["结算时间", "交易对", "方向", "名义仓位(USDT)", "资金费率", "金额(USDT)"],
        rows
      );
    } else {
      const rows = (items as TransferRecord[]).map((r) => [
        formatFullTime(r.ts_ms),
        r.transfer_type,
        r.asset,
        r.amount,
        r.balance_after,
        r.status,
        r.note,
      ]);
      exportToCsv(
        `transfers_${stamp}.csv`,
        ["时间", "类型", "资产", "变动金额", "变动后余额", "状态", "备注"],
        rows
      );
    }
    toast.success(`已导出 ${items.length} 条记录（UTF-8 BOM CSV）`);
  };

  const items = listQuery.data?.items ?? [];

  return (
    <div className="flex h-full min-h-0 flex-col gap-2.5 overflow-hidden bg-canvas p-3">
      {/* 顶部 6 张资金 KPI 卡（固定不滚出） */}
      <div className="grid shrink-0 grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">账户总净值 (USDT)</span>
          <span className="num mt-1 text-lg font-semibold text-ink">
            {summary ? formatUsdt(summary.totalEquity) : "--"}
          </span>
        </div>
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">可用余额 (USDT)</span>
          <span className="num mt-1 text-lg font-semibold text-ink">
            {summary ? formatUsdt(summary.availableBalance) : "--"}
          </span>
        </div>
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">今日盈亏 (USDT)</span>
          <span className={cn("num mt-1 text-lg font-semibold", pnlColorClass(summary?.todayPnl))}>
            {summary ? formatSignedUsdt(summary.todayPnl) : "--"}
          </span>
        </div>
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">近 7 日盈亏 (USDT)</span>
          <span className={cn("num mt-1 text-lg font-semibold", pnlColorClass(summary?.pnl7d))}>
            {summary ? formatSignedUsdt(summary.pnl7d) : "--"}
          </span>
        </div>
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">近 30 日盈亏 (USDT)</span>
          <span className={cn("num mt-1 text-lg font-semibold", pnlColorClass(summary?.pnl30d))}>
            {summary ? formatSignedUsdt(summary.pnl30d) : "--"}
          </span>
        </div>
        <div className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5">
          <span className="text-xs text-muted">累计手续费 / 资金费 (USDT)</span>
          <span className="num mt-1 text-lg font-semibold text-muted">
            {summary ? (
              <>
                <span className="text-ink">{formatUsdt(summary.totalFees, 2)}</span>
                <span className="mx-1 text-muted">/</span>
                <span className={pnlColorClass(summary.totalFundingFees)}>
                  {formatSignedUsdt(summary.totalFundingFees, 2)}
                </span>
              </>
            ) : (
              "--"
            )}
          </span>
        </div>
      </div>

      {summaryQuery.isError ? (
        <div className="flex shrink-0 items-center justify-between rounded border border-down/40 bg-down/10 px-3 py-1.5 text-xs text-down">
          <span className="flex items-center gap-1.5">
            <AlertTriangle className="h-3.5 w-3.5" />
            汇总 KPI 加载失败
          </span>
          <Button size="xs" variant="outline" onClick={() => void summaryQuery.refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {/* 多维筛选条 */}
      <div className="flex shrink-0 flex-wrap items-center gap-2 rounded border border-line bg-panel px-3 py-2">
        <div className="flex items-center gap-1 rounded border border-line bg-canvas p-0.5">
          {(
            [
              ["today", "今日"],
              ["7d", "7D"],
              ["30d", "30D"],
              ["all", "全部"],
              ["custom", "自定义"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => patchParams({ range: key })}
              className={cn(
                "rounded px-2.5 py-1 text-xs font-medium transition-colors",
                range === key
                  ? "bg-accent text-white"
                  : "text-muted hover:text-ink"
              )}
            >
              {label}
            </button>
          ))}
        </div>

        {range === "custom" ? (
          <div className="flex items-center gap-1.5 text-xs text-muted">
            <Input
              type="date"
              value={customStart}
              onChange={(e) => patchParams({ start: e.target.value || null })}
              className="num h-8 w-[142px]"
            />
            <span>至</span>
            <Input
              type="date"
              value={customEnd}
              onChange={(e) => patchParams({ end: e.target.value || null })}
              className="num h-8 w-[142px]"
            />
          </div>
        ) : null}

        <Select
          value={symbol}
          onValueChange={(v) => patchParams({ symbol: v })}
        >
          <SelectTrigger className="w-[136px]">
            <SelectValue placeholder="交易对" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部币种</SelectItem>
            {dedupedSymbols.map((sym) => (
              <SelectItem key={sym} value={sym}>
                {sym}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        <Select value={side} onValueChange={(v) => patchParams({ side: v })}>
          <SelectTrigger className="w-[126px]">
            <SelectValue placeholder="方向" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部方向</SelectItem>
            <SelectItem value="OPEN_LONG">开多 (OPEN_LONG)</SelectItem>
            <SelectItem value="OPEN_SHORT">开空 (OPEN_SHORT)</SelectItem>
            <SelectItem value="CLOSE_LONG">平多 (CLOSE_LONG)</SelectItem>
            <SelectItem value="CLOSE_SHORT">平空 (CLOSE_SHORT)</SelectItem>
            <SelectItem value="LONG">多单 (LONG)</SelectItem>
            <SelectItem value="SHORT">空单 (SHORT)</SelectItem>
            <SelectItem value="BUY">买入 (BUY)</SelectItem>
            <SelectItem value="SELL">卖出 (SELL)</SelectItem>
          </SelectContent>
        </Select>

        <Select
          value={strategy}
          onValueChange={(v) => patchParams({ strategy: v })}
        >
          <SelectTrigger className="w-[178px]">
            <SelectValue placeholder="策略来源" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部策略</SelectItem>
            <SelectItem value="s1_donchian">策略一 · 唐奇安</SelectItem>
            <SelectItem value="s2a_squeeze_long">策略二 2A · 轧空多</SelectItem>
            <SelectItem value="s2b_exhaustion_short">策略二 2B · 撤退空</SelectItem>
            <SelectItem value="manual">手动交易</SelectItem>
          </SelectContent>
        </Select>

        <div className="relative min-w-[180px] max-w-[360px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <Input
            value={keyword}
            onChange={(e) => patchParams({ q: e.target.value || null })}
            placeholder="搜索单号 / 原因 / 备注"
            className="pl-8"
          />
        </div>

        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            void summaryQuery.refetch();
            void listQuery.refetch();
          }}
        >
          <RefreshCw className={cn("h-3.5 w-3.5", listQuery.isFetching && "animate-spin")} />
          刷新
        </Button>

        <Button variant="secondary" size="sm" onClick={handleExportCsv}>
          <Download className="h-3.5 w-3.5" />
          导出 CSV
        </Button>
      </div>

      {/* 4 Tab 账本切换 + 真正内部虚拟滚动表格 */}
      <div className="flex min-h-0 flex-1 flex-col gap-2">
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-t border border-line bg-panel px-3">
          <Tabs value={tab} onValueChange={(v) => patchParams({ tab: v })}>
            <TabsList className="border-b-0">
              <TabsTrigger value="fills">成交明细</TabsTrigger>
              <TabsTrigger value="closed_pnl">已实现盈亏</TabsTrigger>
              <TabsTrigger value="funding">资金费率流水</TabsTrigger>
              <TabsTrigger value="transfers">资金划转 / 调账</TabsTrigger>
            </TabsList>
          </Tabs>
          <span className="num text-xs text-muted">
            共 <strong className="text-ink">{total}</strong> 条 · 当前展示{" "}
            <strong className="text-ink">{items.length}</strong> 条
          </span>
        </div>

        <div className="min-h-0 flex-1">
          {listQuery.isError ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 rounded border border-down/40 bg-panel p-8 text-center">
              <AlertTriangle className="h-6 w-6 text-down" />
              <p className="text-sm text-down">
                账本数据加载失败：{listQuery.error instanceof Error ? listQuery.error.message : "请稍后重试"}
              </p>
              <Button variant="outline" size="sm" onClick={() => void listQuery.refetch()}>
                <RefreshCw className="h-3.5 w-3.5" />
                重新加载
              </Button>
            </div>
          ) : (
            <>
              {tab === "fills" && (
                <VirtualDataTable
                  data={items as FillRecord[]}
                  columns={fillColumns}
                  className="h-full"
                  heightClassName=""
                  getRowKey={(r) => r.id}
                  emptyText={listQuery.isLoading ? "加载成交明细中…" : "暂无成交记录"}
                />
              )}
              {tab === "closed_pnl" && (
                <VirtualDataTable
                  data={items as ClosedPnlRecord[]}
                  columns={closedColumns}
                  className="h-full"
                  heightClassName=""
                  getRowKey={(r) => r.id}
                  emptyText={listQuery.isLoading ? "加载已实现盈亏中…" : "暂无平仓盈亏记录"}
                />
              )}
              {tab === "funding" && (
                <VirtualDataTable
                  data={items as FundingFeeRecord[]}
                  columns={fundingColumns}
                  className="h-full"
                  heightClassName=""
                  getRowKey={(r) => r.id}
                  emptyText={listQuery.isLoading ? "加载资金费率流水中…" : "暂无资金费率结算记录"}
                />
              )}
              {tab === "transfers" && (
                <VirtualDataTable
                  data={items as TransferRecord[]}
                  columns={transferColumns}
                  className="h-full"
                  heightClassName=""
                  getRowKey={(r) => r.id}
                  emptyText={listQuery.isLoading ? "加载划转记录中…" : "暂无资金划转记录"}
                />
              )}
            </>
          )}
        </div>

        {totalPages > 1 && (
          <div className="flex shrink-0 items-center justify-end gap-2 pt-0.5 text-xs text-muted">
            <Button
              size="xs"
              variant="outline"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              上一页
            </Button>
            <span className="num">
              第 {page} / {totalPages} 页
            </span>
            <Button
              size="xs"
              variant="outline"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              下一页
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
