import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { Download, RefreshCw, Search } from "lucide-react";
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
  formatPct,
  formatPrice,
  formatQty,
  formatSignedUsdt,
  formatUsdt,
  normalizeBinanceSymbol,
  pnlColorClass,
} from "@/utils/format";
import { cn } from "@/utils/cn";

type RangePreset = "today" | "7d" | "30d" | "all";

function calcStartTs(preset: RangePreset): number | undefined {
  const now = new Date();
  if (preset === "today") {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return start.getTime();
  }
  if (preset === "7d") return Date.now() - 7 * 86_400_000;
  if (preset === "30d") return Date.now() - 30 * 86_400_000;
  return undefined;
}

const PAGE_SIZE = 500;

export function RecordsPage() {
  const watchlist = useMarketStore((s) => s.watchlist);

  const [tab, setTab] = useState<RecordTab>("fills");
  const [range, setRange] = useState<RangePreset>("all");
  const [symbol, setSymbol] = useState("ALL");
  const [side, setSide] = useState("ALL");
  const [strategy, setStrategy] = useState("ALL");
  const [keyword, setKeyword] = useState("");
  const [page, setPage] = useState(1);

  const startTs = useMemo(() => calcStartTs(range), [range]);

  const summaryQuery = useQuery({
    queryKey: ["records-summary"],
    queryFn: fetchRecordsSummary,
    refetchInterval: 15_000,
  });

  const listQuery = useQuery({
    queryKey: ["records-list", tab, symbol, side, strategy, startTs, keyword, page],
    queryFn: () =>
      fetchRecordsList({
        tab,
        symbol: symbol === "ALL" ? undefined : symbol,
        side: side === "ALL" ? undefined : side,
        strategy: strategy === "ALL" ? undefined : strategy,
        startTs,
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
        size: 148,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 76,
        cell: ({ row }) => {
          const s = row.original.side;
          const bull = s === "BUY" || s === "LONG";
          return <Badge variant={bull ? "up" : "down"}>{s}</Badge>;
        },
      },
      {
        accessorKey: "price",
        header: "成交价 (USDT)",
        cell: ({ row }) => <span className="num">{formatPrice(row.original.price)}</span>,
      },
      {
        accessorKey: "quantity",
        header: "数量",
        cell: ({ row }) => <span className="num">{formatQty(row.original.quantity)}</span>,
      },
      {
        accessorKey: "quote_amount",
        header: "成交额 (USDT)",
        cell: ({ row }) => (
          <span className="num">{formatUsdt(row.original.quote_amount)}</span>
        ),
      },
      {
        accessorKey: "role",
        header: "角色",
        size: 72,
        cell: ({ row }) => <span className="text-muted">{row.original.role || "--"}</span>,
      },
      {
        accessorKey: "fee",
        header: "手续费",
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
          <span className="text-muted">{row.original.strategy || "manual"}</span>
        ),
      },
      {
        accessorKey: "client_order_id",
        header: "客户单号",
        cell: ({ row }) => (
          <span className="num text-[11px] text-muted">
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
        size: 148,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.close_ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "方向",
        size: 76,
        cell: ({ row }) => (
          <Badge variant={row.original.side === "LONG" ? "up" : "down"}>
            {row.original.side}
          </Badge>
        ),
      },
      {
        accessorKey: "strategy",
        header: "策略",
        cell: ({ row }) => (
          <span className="text-muted">{row.original.strategy || "manual"}</span>
        ),
      },
      {
        accessorKey: "entry_price",
        header: "开仓均价",
        cell: ({ row }) => (
          <span className="num">{formatPrice(row.original.entry_price)}</span>
        ),
      },
      {
        accessorKey: "exit_price",
        header: "平仓均价",
        cell: ({ row }) => (
          <span className="num">{formatPrice(row.original.exit_price)}</span>
        ),
      },
      {
        accessorKey: "quantity",
        header: "数量",
        cell: ({ row }) => <span className="num">{formatQty(row.original.quantity)}</span>,
      },
      {
        accessorKey: "hold_sec",
        header: "持仓时长",
        cell: ({ row }) => (
          <span className="num text-muted">{formatDuration(row.original.hold_sec)}</span>
        ),
      },
      {
        accessorKey: "fee_total",
        header: "总手续费 (USDT)",
        cell: ({ row }) => (
          <span className="num text-muted">{formatUsdt(row.original.fee_total, 4)}</span>
        ),
      },
      {
        accessorKey: "net_pnl",
        header: "净盈亏 (USDT)",
        cell: ({ row }) => (
          <span className={cn("num font-semibold", pnlColorClass(row.original.net_pnl))}>
            {formatSignedUsdt(row.original.net_pnl)}
          </span>
        ),
      },
      {
        accessorKey: "return_pct",
        header: "收益率",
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
        size: 148,
        cell: ({ row }) => (
          <span className="num text-muted">{formatFullTime(row.original.ts_ms)}</span>
        ),
      },
      {
        accessorKey: "symbol",
        header: "交易对",
        cell: ({ row }) => (
          <span className="font-medium text-ink">{row.original.symbol}</span>
        ),
      },
      {
        accessorKey: "side",
        header: "持仓方向",
        cell: ({ row }) => (
          <Badge variant={row.original.side === "LONG" ? "up" : "down"}>
            {row.original.side}
          </Badge>
        ),
      },
      {
        accessorKey: "notional",
        header: "名义仓位 (USDT)",
        cell: ({ row }) => (
          <span className="num">{formatUsdt(row.original.notional)}</span>
        ),
      },
      {
        accessorKey: "funding_rate",
        header: "资金费率",
        cell: ({ row }) => (
          <span className="num">
            {formatPct(row.original.funding_rate * 100, 4)}
          </span>
        ),
      },
      {
        accessorKey: "amount",
        header: "结算金额 (USDT)",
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
        size: 148,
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
        cell: ({ row }) => (
          <span className={cn("num font-medium", pnlColorClass(row.original.amount))}>
            {formatSignedUsdt(row.original.amount)}
          </span>
        ),
      },
      {
        accessorKey: "balance_after",
        header: "变动后余额",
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
        r.strategy,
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
        r.strategy,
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

  const kpiCards = [
    {
      label: "账户总净值 (USDT)",
      value: summary ? formatUsdt(summary.totalEquity) : "--",
      cls: "text-ink",
    },
    {
      label: "可用余额 (USDT)",
      value: summary ? formatUsdt(summary.availableBalance) : "--",
      cls: "text-ink",
    },
    {
      label: "今日盈亏 (USDT)",
      value: summary ? formatSignedUsdt(summary.todayPnl) : "--",
      cls: pnlColorClass(summary?.todayPnl),
    },
    {
      label: "近 7 日盈亏 (USDT)",
      value: summary ? formatSignedUsdt(summary.pnl7d) : "--",
      cls: pnlColorClass(summary?.pnl7d),
    },
    {
      label: "近 30 日盈亏 (USDT)",
      value: summary ? formatSignedUsdt(summary.pnl30d) : "--",
      cls: pnlColorClass(summary?.pnl30d),
    },
    {
      label: "累计手续费 / 资金费 (USDT)",
      value: summary
        ? `${formatUsdt(summary.totalFees, 2)} / ${formatSignedUsdt(summary.totalFundingFees, 2)}`
        : "--",
      cls: "text-muted",
    },
  ];

  const items = listQuery.data?.items ?? [];

  return (
    <div className="flex h-[calc(100vh-44px)] min-h-0 flex-col gap-3 overflow-y-auto bg-canvas p-3">
      {/* 顶部 6 张资金 KPI 卡 */}
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        {kpiCards.map((card) => (
          <div
            key={card.label}
            className="flex flex-col justify-between rounded border border-line bg-panel px-3 py-2.5"
          >
            <span className="text-[11px] text-muted">{card.label}</span>
            <span className={cn("num mt-1 text-base font-semibold", card.cls)}>
              {card.value}
            </span>
          </div>
        ))}
      </div>

      {/* 多维筛选条 */}
      <div className="flex flex-wrap items-center gap-2 rounded border border-line bg-panel px-3 py-2">
        <div className="flex items-center gap-1 rounded border border-line bg-canvas p-0.5">
          {(
            [
              ["today", "今日"],
              ["7d", "7D"],
              ["30d", "30D"],
              ["all", "全部"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => {
                setRange(key);
                setPage(1);
              }}
              className={cn(
                "rounded px-2 py-1 text-[11px] font-medium transition-colors",
                range === key
                  ? "bg-accent text-white"
                  : "text-muted hover:text-ink"
              )}
            >
              {label}
            </button>
          ))}
        </div>

        <Select
          value={symbol}
          onValueChange={(v) => {
            setSymbol(v);
            setPage(1);
          }}
        >
          <SelectTrigger className="w-[120px]">
            <SelectValue placeholder="交易对" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部币种</SelectItem>
            {watchlist.map((w) => {
              const sym = normalizeBinanceSymbol(w.symbol);
              return (
                <SelectItem key={`${w.market}:${sym}`} value={sym}>
                  {sym}
                </SelectItem>
              );
            })}
          </SelectContent>
        </Select>

        <Select
          value={side}
          onValueChange={(v) => {
            setSide(v);
            setPage(1);
          }}
        >
          <SelectTrigger className="w-[105px]">
            <SelectValue placeholder="方向" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部方向</SelectItem>
            <SelectItem value="LONG">LONG</SelectItem>
            <SelectItem value="SHORT">SHORT</SelectItem>
            <SelectItem value="BUY">BUY</SelectItem>
            <SelectItem value="SELL">SELL</SelectItem>
          </SelectContent>
        </Select>

        <Select
          value={strategy}
          onValueChange={(v) => {
            setStrategy(v);
            setPage(1);
          }}
        >
          <SelectTrigger className="w-[155px]">
            <SelectValue placeholder="策略来源" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="ALL">全部策略</SelectItem>
            <SelectItem value="s1_donchian">s1_donchian</SelectItem>
            <SelectItem value="s2a_squeeze_long">s2a_squeeze_long</SelectItem>
            <SelectItem value="s2b_exhaustion_short">s2b_exhaustion_short</SelectItem>
            <SelectItem value="manual">manual</SelectItem>
          </SelectContent>
        </Select>

        <div className="relative min-w-[180px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <Input
            value={keyword}
            onChange={(e) => {
              setKeyword(e.target.value);
              setPage(1);
            }}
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

      {/* 4 Tab 账本切换 + 虚拟滚动表格 */}
      <div className="flex min-h-0 flex-1 flex-col gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-t border border-line bg-panel px-3">
          <Tabs
            value={tab}
            onValueChange={(v) => {
              setTab(v as RecordTab);
              setPage(1);
            }}
          >
            <TabsList className="border-b-0">
              <TabsTrigger value="fills">成交明细</TabsTrigger>
              <TabsTrigger value="closed_pnl">已实现盈亏</TabsTrigger>
              <TabsTrigger value="funding">资金费率流水</TabsTrigger>
              <TabsTrigger value="transfers">资金划转 / 调账</TabsTrigger>
            </TabsList>
          </Tabs>
          <span className="num text-[11px] text-muted">
            共 <strong className="text-ink">{total}</strong> 条 · 当前展示{" "}
            <strong className="text-ink">{items.length}</strong> 条
          </span>
        </div>

        <div className="min-h-0 flex-1">
          {tab === "fills" && (
            <VirtualDataTable
              data={items as FillRecord[]}
              columns={fillColumns}
              heightClassName="h-[calc(100vh-300px)] min-h-[340px]"
              getRowKey={(r) => r.id}
              emptyText={listQuery.isLoading ? "加载成交明细中..." : "暂无成交记录"}
            />
          )}
          {tab === "closed_pnl" && (
            <VirtualDataTable
              data={items as ClosedPnlRecord[]}
              columns={closedColumns}
              heightClassName="h-[calc(100vh-300px)] min-h-[340px]"
              getRowKey={(r) => r.id}
              emptyText={listQuery.isLoading ? "加载已实现盈亏中..." : "暂无平仓盈亏记录"}
            />
          )}
          {tab === "funding" && (
            <VirtualDataTable
              data={items as FundingFeeRecord[]}
              columns={fundingColumns}
              heightClassName="h-[calc(100vh-300px)] min-h-[340px]"
              getRowKey={(r) => r.id}
              emptyText={listQuery.isLoading ? "加载资金费率流水中..." : "暂无资金费率结算记录"}
            />
          )}
          {tab === "transfers" && (
            <VirtualDataTable
              data={items as TransferRecord[]}
              columns={transferColumns}
              heightClassName="h-[calc(100vh-300px)] min-h-[340px]"
              getRowKey={(r) => r.id}
              emptyText={listQuery.isLoading ? "加载划转记录中..." : "暂无资金划转记录"}
            />
          )}
        </div>

        {totalPages > 1 && (
          <div className="flex items-center justify-end gap-2 text-[11px] text-muted">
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
