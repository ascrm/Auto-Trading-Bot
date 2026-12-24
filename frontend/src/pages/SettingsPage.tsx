import { useEffect, useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Bell,
  KeyRound,
  RefreshCw,
  Save,
  ShieldAlert,
  Wifi,
} from "lucide-react";
import { toast } from "sonner";
import { z } from "zod";
import {
  fetchHealth,
  fetchSettings,
  testConnection,
  updateSettings,
} from "@/api/endpoints";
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
import { Switch } from "@/components/ui/switch";
import { wsClient } from "@/services/wsClient";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore } from "@/stores/useSystemStore";
import type { TestConnectionResponse } from "@/types/ledger";
import type { TradingMode } from "@/types/trading";
import { formatFullTime } from "@/utils/format";
import { cn } from "@/utils/cn";

type SectionId = "account" | "strategy_risk" | "notify" | "system";

const settingsSchema = z.object({
  mode: z.enum(["PAPER", "TESTNET", "LIVE"]),
  confirmLiveText: z.string(),
  proxy: z.string(),
  apiKey: z.string(),
  apiSecret: z.string(),
  testnetApiKey: z.string(),
  testnetApiSecret: z.string(),
  notifyWebhookUrl: z.string(),
  paper_initial_usdt: z.coerce.number().min(10),
  leverage: z.coerce.number().int().min(1).max(10),
  risk_per_trade_pct: z.coerce.number().min(0.2).max(10),
  max_notional_equity_ratio: z.coerce.number().min(0.1).max(3),
  max_concurrent_positions: z.coerce.number().int().min(1).max(10),
  daily_max_loss_pct: z.coerce.number().min(1).max(30),
  max_drawdown_pct: z.coerce.number().min(5).max(60),
  max_single_order_usdt: z.coerce.number().min(10),
  fat_finger_confirm_usdt: z.coerce.number().min(0),
  fee_rate: z.coerce.number().min(0).max(0.02),
  slippage_rate: z.coerce.number().min(0).max(0.02),
  enable_s1_donchian: z.boolean(),
  s1_enable_short: z.boolean(),
  s1_min_quote_volume: z.coerce.number().min(0),
  enable_s2a_squeeze_long: z.boolean(),
  enable_s2b_exhaustion_short: z.boolean(),
  s2_min_quote_volume: z.coerce.number().min(0),
  include_watchlist_in_scan: z.boolean(),
  s1_pool_text: z.string(),
  poll_interval_sec: z.coerce.number().int().min(10).max(300),
  notify_on_fill: z.boolean(),
  notify_on_stop_loss: z.boolean(),
  notify_on_disconnect: z.boolean(),
  notify_on_error: z.boolean(),
  notify_sound: z.boolean(),
});

type SettingsFormValues = z.infer<typeof settingsSchema>;

const NAV_ITEMS: Array<{ id: SectionId; label: string; icon: typeof KeyRound }> = [
  { id: "account", label: "环境与账户", icon: KeyRound },
  { id: "strategy_risk", label: "策略与风控护栏", icon: ShieldAlert },
  { id: "notify", label: "通知与告警", icon: Bell },
  { id: "system", label: "系统与诊断", icon: Activity },
];

export function SettingsPage() {
  const queryClient = useQueryClient();
  const [section, setSection] = useState<SectionId>("account");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResponse | null>(null);

  const mockMode = useSystemStore((s) => s.mockMode);
  const restBaseUrl = useSystemStore((s) => s.restBaseUrl);
  const wsUrl = useSystemStore((s) => s.wsUrl);
  const fatFingerUsd = useSystemStore((s) => s.fatFingerUsd);
  const setMockMode = useSystemStore((s) => s.setMockMode);
  const setEndpoints = useSystemStore((s) => s.setEndpoints);
  const setFatFingerUsd = useSystemStore((s) => s.setFatFingerUsd);
  const setSoundEnabled = useSystemStore((s) => s.setSoundEnabled);

  const health = useMarketStore((s) => s.health);
  const setHealth = useMarketStore((s) => s.setHealth);
  const wsStatus = useMarketStore((s) => s.wsStatus);

  const [localRest, setLocalRest] = useState(restBaseUrl);
  const [localWs, setLocalWs] = useState(wsUrl);
  const [localFatFinger, setLocalFatFinger] = useState(String(fatFingerUsd));

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: fetchSettings,
  });

  const form = useForm<SettingsFormValues>({
    resolver: zodResolver(settingsSchema),
    defaultValues: {
      mode: "PAPER",
      confirmLiveText: "",
      proxy: "",
      apiKey: "",
      apiSecret: "",
      testnetApiKey: "",
      testnetApiSecret: "",
      notifyWebhookUrl: "",
      paper_initial_usdt: 500,
      leverage: 3,
      risk_per_trade_pct: 1.5,
      max_notional_equity_ratio: 3,
      max_concurrent_positions: 3,
      daily_max_loss_pct: 5,
      max_drawdown_pct: 15,
      max_single_order_usdt: 500,
      fat_finger_confirm_usdt: 200,
      fee_rate: 0.0005,
      slippage_rate: 0.0003,
      enable_s1_donchian: true,
      s1_enable_short: true,
      s1_min_quote_volume: 10_000_000,
      enable_s2a_squeeze_long: true,
      enable_s2b_exhaustion_short: true,
      s2_min_quote_volume: 5_000_000,
      include_watchlist_in_scan: true,
      s1_pool_text: "BTCUSDT,ETHUSDT,SOLUSDT",
      poll_interval_sec: 10,
      notify_on_fill: true,
      notify_on_stop_loss: true,
      notify_on_disconnect: true,
      notify_on_error: true,
      notify_sound: false,
    },
  });

  useEffect(() => {
    const data = settingsQuery.data;
    if (!data) return;
    const c = data.config;
    form.reset({
      mode: data.mode,
      confirmLiveText: "",
      proxy: data.proxy,
      apiKey: data.apiKeyMasked,
      apiSecret: data.apiSecretMasked,
      testnetApiKey: data.testnetApiKeyMasked,
      testnetApiSecret: data.testnetApiSecretMasked,
      notifyWebhookUrl: data.notifyWebhookUrlMasked,
      paper_initial_usdt: c.paper_initial_usdt,
      leverage: c.leverage,
      risk_per_trade_pct: c.risk_per_trade_pct,
      max_notional_equity_ratio: c.max_notional_equity_ratio,
      max_concurrent_positions: c.max_concurrent_positions,
      daily_max_loss_pct: c.daily_max_loss_pct,
      max_drawdown_pct: c.max_drawdown_pct,
      max_single_order_usdt: c.max_single_order_usdt,
      fat_finger_confirm_usdt: c.fat_finger_confirm_usdt,
      fee_rate: c.fee_rate,
      slippage_rate: c.slippage_rate,
      enable_s1_donchian: c.enable_s1_donchian,
      s1_enable_short: c.s1_enable_short,
      s1_min_quote_volume: c.s1_min_quote_volume,
      enable_s2a_squeeze_long: c.enable_s2a_squeeze_long,
      enable_s2b_exhaustion_short: c.enable_s2b_exhaustion_short,
      s2_min_quote_volume: c.s2_min_quote_volume,
      include_watchlist_in_scan: c.include_watchlist_in_scan,
      s1_pool_text: (c.s1_pool ?? []).join(","),
      poll_interval_sec: c.poll_interval_sec,
      notify_on_fill: c.notify_on_fill,
      notify_on_stop_loss: c.notify_on_stop_loss,
      notify_on_disconnect: c.notify_on_disconnect,
      notify_on_error: c.notify_on_error,
      notify_sound: c.notify_sound,
    });
  }, [settingsQuery.data, form]);

  const watchMode = form.watch("mode") as TradingMode;
  const originalMode = settingsQuery.data?.mode ?? "PAPER";
  const needsLiveConfirm = watchMode === "LIVE" && originalMode !== "LIVE";

  const handleSave = form.handleSubmit(async (values) => {
    if (needsLiveConfirm && values.confirmLiveText.trim().toUpperCase() !== "LIVE") {
      toast.error("切换到实盘 LIVE 模式前，请在确认框中输入 LIVE");
      return;
    }

    setSaving(true);
    try {
      const s1Pool = values.s1_pool_text
        .split(/[,\s;]+/)
        .map((s) => s.trim().replace("/", "").toUpperCase())
        .filter(Boolean);

      const saved = await updateSettings({
        mode: values.mode,
        confirmLiveText: needsLiveConfirm ? values.confirmLiveText.trim() : undefined,
        proxy: values.proxy.trim(),
        apiKey: values.apiKey.trim(),
        apiSecret: values.apiSecret.trim(),
        testnetApiKey: values.testnetApiKey.trim(),
        testnetApiSecret: values.testnetApiSecret.trim(),
        notifyWebhookUrl: values.notifyWebhookUrl.trim(),
        config: {
          mode: values.mode,
          paper_initial_usdt: values.paper_initial_usdt,
          leverage: values.leverage,
          risk_per_trade_pct: values.risk_per_trade_pct,
          max_notional_equity_ratio: values.max_notional_equity_ratio,
          max_concurrent_positions: values.max_concurrent_positions,
          daily_max_loss_pct: values.daily_max_loss_pct,
          max_drawdown_pct: values.max_drawdown_pct,
          max_single_order_usdt: values.max_single_order_usdt,
          fat_finger_confirm_usdt: values.fat_finger_confirm_usdt,
          fee_rate: values.fee_rate,
          slippage_rate: values.slippage_rate,
          enable_s1_donchian: values.enable_s1_donchian,
          s1_enable_short: values.s1_enable_short,
          s1_min_quote_volume: values.s1_min_quote_volume,
          enable_s2a_squeeze_long: values.enable_s2a_squeeze_long,
          enable_s2b_exhaustion_short: values.enable_s2b_exhaustion_short,
          s2_min_quote_volume: values.s2_min_quote_volume,
          include_watchlist_in_scan: values.include_watchlist_in_scan,
          s1_pool: s1Pool,
          poll_interval_sec: values.poll_interval_sec,
          notify_on_fill: values.notify_on_fill,
          notify_on_stop_loss: values.notify_on_stop_loss,
          notify_on_disconnect: values.notify_on_disconnect,
          notify_on_error: values.notify_on_error,
          notify_sound: values.notify_sound,
        },
      });
      setSoundEnabled(values.notify_sound);
      setFatFingerUsd(values.fat_finger_confirm_usdt);
      setLocalFatFinger(String(values.fat_finger_confirm_usdt));
      queryClient.setQueryData(["settings"], saved);
      toast.success("配置已保存并下发");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存配置失败");
    } finally {
      setSaving(false);
    }
  });

  const handleTestConnection = async () => {
    setTesting(true);
    try {
      const res = await testConnection();
      setTestResult(res);
      if (res.ok) {
        toast.success("连通性测试通过");
      } else {
        toast.warning("连通性测试存在异常项，请查看下方报告");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "测试连接失败");
    } finally {
      setTesting(false);
    }
  };

  const handleApplyClientEndpoints = () => {
    const ff = Number(localFatFinger);
    setEndpoints(localRest.trim(), localWs.trim());
    if (Number.isFinite(ff) && ff > 0) setFatFingerUsd(ff);
    wsClient.reconnectNow();
    toast.success("前端网关地址已更新并触发重连");
  };

  const handleRefreshHealth = async () => {
    try {
      const h = await fetchHealth();
      setHealth(h);
      toast.success(`健康状态: ${h.status}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "拉取健康状态失败");
    }
  };

  const switchField = (
    name:
      | "enable_s1_donchian"
      | "s1_enable_short"
      | "enable_s2a_squeeze_long"
      | "enable_s2b_exhaustion_short"
      | "include_watchlist_in_scan"
      | "notify_on_fill"
      | "notify_on_stop_loss"
      | "notify_on_disconnect"
      | "notify_on_error"
      | "notify_sound",
    label: string,
    desc?: string
  ) => (
    <div className="flex items-center justify-between gap-4 rounded border border-line bg-canvas px-3 py-2">
      <div>
        <div className="text-xs font-medium text-ink">{label}</div>
        {desc && <div className="text-[11px] text-muted">{desc}</div>}
      </div>
      <Controller
        control={form.control}
        name={name}
        render={({ field }) => (
          <Switch checked={field.value} onCheckedChange={field.onChange} />
        )}
      />
    </div>
  );

  return (
    <div className="flex h-[calc(100vh-44px)] min-h-0 overflow-hidden bg-canvas">
      {/* 左侧 4 区导航 */}
      <nav className="flex w-[210px] shrink-0 flex-col gap-1 border-r border-line bg-panel p-2.5">
        <div className="px-2 py-1 text-[11px] font-semibold text-muted">系统设置</div>
        {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setSection(id)}
            className={cn(
              "flex items-center gap-2 rounded px-2.5 py-2 text-left text-xs font-medium transition-colors",
              section === id
                ? "bg-accent/15 text-ink border border-accent/40"
                : "text-muted border border-transparent hover:bg-hover hover:text-ink"
            )}
          >
            <Icon className="h-3.5 w-3.5" />
            {label}
          </button>
        ))}
      </nav>

      {/* 右侧表单内容 */}
      <main className="flex-1 overflow-y-auto p-4">
        <form onSubmit={handleSave} className="mx-auto max-w-4xl space-y-4">
          <div className="flex items-center justify-between border-b border-line pb-3">
            <div>
              <h2 className="text-sm font-semibold text-ink">
                {NAV_ITEMS.find((i) => i.id === section)?.label}
              </h2>
              <p className="text-[11px] text-muted">
                密钥与 Webhook 地址均以脱敏占位符回显；未修改时保存将保留原值。
              </p>
            </div>
            {section !== "system" && (
              <Button type="submit" disabled={saving || settingsQuery.isLoading}>
                <Save className="h-3.5 w-3.5" />
                {saving ? "保存中..." : "保存设置"}
              </Button>
            )}
          </div>

          {section === "account" && (
            <div className="space-y-4">
              <div className="grid gap-3 rounded border border-line bg-panel p-4 md:grid-cols-2">
                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">运行环境</label>
                  <Controller
                    control={form.control}
                    name="mode"
                    render={({ field }) => (
                      <Select value={field.value} onValueChange={field.onChange}>
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="PAPER">PAPER（本地模拟盘）</SelectItem>
                          <SelectItem value="TESTNET">TESTNET（币安测试网）</SelectItem>
                          <SelectItem value="LIVE">LIVE（实盘交易 · 谨慎）</SelectItem>
                        </SelectContent>
                      </Select>
                    )}
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">HTTP 代理地址</label>
                  <Input
                    placeholder="如 http://127.0.0.1:7890"
                    className="num"
                    {...form.register("proxy")}
                  />
                </div>

                {needsLiveConfirm && (
                  <div className="space-y-1.5 rounded border border-down/50 bg-down/10 p-3 md:col-span-2">
                    <div className="text-xs font-medium text-down">
                      危险操作：正在切换到实盘（LIVE）模式
                    </div>
                    <p className="text-[11px] text-muted">
                      请输入大写 <strong className="num text-ink">LIVE</strong> 确认切换。切换前请先完成测试连接并确认风控护栏阈值。
                    </p>
                    <Input
                      placeholder="输入 LIVE 以确认"
                      className="num max-w-[200px]"
                      {...form.register("confirmLiveText")}
                    />
                  </div>
                )}

                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">
                    测试网 API Key
                  </label>
                  <Input className="num" {...form.register("testnetApiKey")} />
                </div>
                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">
                    测试网 API Secret
                  </label>
                  <Input
                    type="password"
                    className="num"
                    {...form.register("testnetApiSecret")}
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">
                    实盘 API Key
                  </label>
                  <Input className="num" {...form.register("apiKey")} />
                </div>
                <div className="space-y-1.5">
                  <label className="text-[11px] font-medium text-muted">
                    实盘 API Secret
                  </label>
                  <Input
                    type="password"
                    className="num"
                    {...form.register("apiSecret")}
                  />
                </div>
              </div>

              <div className="rounded border border-line bg-panel p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-xs font-semibold text-ink">连通性自检</div>
                    <p className="text-[11px] text-muted">
                      验证代理、币安 RTT、时钟偏移、API 鉴权及通知 Webhook 状态。
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={handleTestConnection}
                    disabled={testing}
                  >
                    <Wifi className="h-3.5 w-3.5" />
                    {testing ? "检测中..." : "测试连接"}
                  </Button>
                </div>

                {testResult && (
                  <div className="mt-3 space-y-2 rounded border border-line bg-canvas p-3 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={testResult.ok ? "up" : "down"}>
                        {testResult.ok ? "总体通过" : "存在异常"}
                      </Badge>
                      <span className="num text-muted">
                        RTT: {testResult.binanceRttMs ?? "--"} ms
                      </span>
                      <span className="num text-muted">
                        时钟偏移: {testResult.clockDriftMs ?? "--"} ms
                      </span>
                      <span className="text-muted">
                        API 鉴权:{" "}
                        {testResult.apiAuthOk === null
                          ? "未配置"
                          : testResult.apiAuthOk
                            ? "正常"
                            : "失败"}
                      </span>
                      <span className="text-muted">
                        Webhook:{" "}
                        {testResult.webhookOk === null
                          ? "未配置"
                          : testResult.webhookOk
                            ? "正常"
                            : "失败"}
                      </span>
                    </div>
                    {testResult.messages.length > 0 && (
                      <ul className="list-inside list-disc space-y-0.5 text-[11px] text-muted">
                        {testResult.messages.map((m, idx) => (
                          <li key={idx}>{m}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {section === "strategy_risk" && (
            <div className="space-y-4">
              <div className="space-y-2 rounded border border-line bg-panel p-4">
                <h3 className="text-xs font-semibold text-ink">双策略运行开关与扫描池</h3>
                <div className="grid gap-2 md:grid-cols-2">
                  {switchField("enable_s1_donchian", "策略一 · 唐奇安通道突破 (1h)")}
                  {switchField("s1_enable_short", "策略一 · 允许顺势做空")}
                  {switchField("enable_s2a_squeeze_long", "策略二 2A · 轧空加速做多 (15m)")}
                  {switchField("enable_s2b_exhaustion_short", "策略二 2B · 滞涨撤退做空 (15m)")}
                  {switchField("include_watchlist_in_scan", "将自选币列表加入扫描范围")}
                </div>
                <div className="grid gap-3 pt-2 md:grid-cols-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">策略一最小成交额 (USDT)</label>
                    <Input type="number" className="num" {...form.register("s1_min_quote_volume")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">策略二最小成交额 (USDT)</label>
                    <Input type="number" className="num" {...form.register("s2_min_quote_volume")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">扫描轮询间隔 (秒)</label>
                    <Input type="number" className="num" {...form.register("poll_interval_sec")} />
                  </div>
                </div>
                <div className="space-y-1 pt-1">
                  <label className="text-[11px] text-muted">
                    策略一候选币池（逗号分隔，如 BTCUSDT,ETHUSDT,SOLUSDT）
                  </label>
                  <Input className="num uppercase" {...form.register("s1_pool_text")} />
                </div>
              </div>

              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <h3 className="text-xs font-semibold text-ink">资金与风控护栏（硬限制）</h3>
                <div className="grid gap-3 md:grid-cols-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">模拟盘初始本金 (USDT)</label>
                    <Input type="number" className="num" {...form.register("paper_initial_usdt")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">默认逐仓杠杆 (x)</label>
                    <Input type="number" className="num" {...form.register("leverage")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">单笔风险比例 (%)</label>
                    <Input type="number" step="0.1" className="num" {...form.register("risk_per_trade_pct")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">最大名义仓位/净值比</label>
                    <Input type="number" step="0.1" className="num" {...form.register("max_notional_equity_ratio")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">最大同时持仓数</label>
                    <Input type="number" className="num" {...form.register("max_concurrent_positions")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">单日最大亏损熔断 (%)</label>
                    <Input type="number" step="0.5" className="num" {...form.register("daily_max_loss_pct")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">总最大回撤急停 (%)</label>
                    <Input type="number" step="0.5" className="num" {...form.register("max_drawdown_pct")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">单笔名义上限 (USDT)</label>
                    <Input type="number" className="num" {...form.register("max_single_order_usdt")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">胖手指二次确认阈值 (USDT)</label>
                    <Input type="number" className="num" {...form.register("fat_finger_confirm_usdt")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">模拟手续费率</label>
                    <Input type="number" step="0.0001" className="num" {...form.register("fee_rate")} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">模拟滑点率</label>
                    <Input type="number" step="0.0001" className="num" {...form.register("slippage_rate")} />
                  </div>
                </div>
              </div>
            </div>
          )}

          {section === "notify" && (
            <div className="space-y-3 rounded border border-line bg-panel p-4">
              <div className="space-y-1.5">
                <label className="text-[11px] font-medium text-muted">
                  告警 Webhook 地址（钉钉 / 飞书 / Telegram / 企业微信）
                </label>
                <Input
                  type="password"
                  className="num"
                  placeholder="https://..."
                  {...form.register("notifyWebhookUrl")}
                />
              </div>
              <div className="grid gap-2 md:grid-cols-2">
                {switchField("notify_on_fill", "成交通知", "策略或手动成交时发送提醒")}
                {switchField("notify_on_stop_loss", "止损 / 熔断通知", "触发止损或日亏熔断时立刻推送")}
                {switchField("notify_on_disconnect", "断线告警", "行情流或引擎心跳断开时通知")}
                {switchField("notify_on_error", "系统异常通知", "下单拒绝或未捕获异常时通知")}
                {switchField("notify_sound", "浏览器提示音", "严重告警时播放本地提示音")}
              </div>
            </div>
          )}

          {section === "system" && (
            <div className="space-y-4">
              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-xs font-semibold text-ink">前端 Mock 离线调试模式</div>
                    <p className="text-[11px] text-muted">
                      开启后无需启动后端或 Redis，所有盘面、回测与账本数据均走本地高保真仿真。
                    </p>
                  </div>
                  <Switch
                    checked={mockMode}
                    onCheckedChange={(checked) => {
                      setMockMode(checked);
                      wsClient.reconnectNow();
                      toast.info(checked ? "已切换至 Mock 仿真模式" : "已切回真实后端模式");
                    }}
                  />
                </div>

                <div className="grid gap-3 pt-2 md:grid-cols-2">
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">
                      REST Base URL（留空走 Vite 代理）
                    </label>
                    <Input
                      value={localRest}
                      onChange={(e) => setLocalRest(e.target.value)}
                      placeholder="留空或如 http://127.0.0.1:8000"
                      className="num"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">WebSocket URL</label>
                    <Input
                      value={localWs}
                      onChange={(e) => setLocalWs(e.target.value)}
                      placeholder="ws://127.0.0.1:8000/ws"
                      className="num"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted">
                      本地胖手指确认阈值 (USDT)
                    </label>
                    <Input
                      type="number"
                      value={localFatFinger}
                      onChange={(e) => setLocalFatFinger(e.target.value)}
                      className="num"
                    />
                  </div>
                </div>
                <div className="pt-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={handleApplyClientEndpoints}
                  >
                    应用地址并重连
                  </Button>
                </div>
              </div>

              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <div className="flex items-center justify-between">
                  <div className="text-xs font-semibold text-ink">服务与心跳诊断</div>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={handleRefreshHealth}
                  >
                    <RefreshCw className="h-3 w-3" />
                    立即检测
                  </Button>
                </div>
                <div className="grid gap-2 text-xs md:grid-cols-3">
                  <div className="rounded border border-line bg-canvas p-2.5">
                    <div className="text-[10px] text-muted">前端 WS 状态</div>
                    <div className="mt-1">
                      <Badge
                        variant={
                          wsStatus === "CONNECTED"
                            ? "up"
                            : wsStatus === "STALE"
                              ? "warn"
                              : "down"
                        }
                      >
                        {wsStatus}
                      </Badge>
                    </div>
                  </div>
                  <div className="rounded border border-line bg-canvas p-2.5">
                    <div className="text-[10px] text-muted">后端引擎心跳</div>
                    <div className="mt-1 flex items-center gap-2">
                      <Badge variant={health?.engineAlive ? "up" : "down"}>
                        {health?.engineAlive ? "ALIVE" : "OFFLINE"}
                      </Badge>
                      <span className="num text-[10px] text-muted">
                        {formatFullTime(health?.lastEngineHeartbeatTs)}
                      </span>
                    </div>
                  </div>
                  <div className="rounded border border-line bg-canvas p-2.5">
                    <div className="text-[10px] text-muted">行情流 / 私有流</div>
                    <div className="num mt-1 text-[11px] text-ink">
                      Spot: {health?.wsSpot ?? "--"} · Fut: {health?.wsFutures ?? "--"} · Priv:{" "}
                      {health?.wsPrivate ?? "--"}
                    </div>
                  </div>
                  <div className="rounded border border-line bg-canvas p-2.5 md:col-span-3">
                    <div className="text-[10px] text-muted">后端基础设施（只读）</div>
                    <div className="num mt-1 text-[11px] text-muted">
                      Redis: {settingsQuery.data?.redisUrl ?? "--"} · Gateway:{" "}
                      {settingsQuery.data?.gatewayHost ?? "--"}:
                      {settingsQuery.data?.gatewayPort ?? "--"}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </form>
      </main>
    </div>
  );
}
