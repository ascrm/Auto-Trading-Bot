import { useEffect, useRef, useState } from "react";
import { Controller, useForm, type FieldErrors } from "react-hook-form";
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
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { NumberInput } from "@/components/ui/number-input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { switchMockMode } from "@/services/switchMockMode";
import { wsClient } from "@/services/wsClient";
import { useMarketStore } from "@/stores/useMarketStore";
import { useSystemStore, type MockDisconnectMode } from "@/stores/useSystemStore";
import type { SettingsResponse, TestConnectionResponse } from "@/types/ledger";
import type { TradingMode } from "@/types/trading";
import { formatFullTime, formatVolume } from "@/utils/format";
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
  paper_initial_usdt: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(10, "模拟盘初始本金至少 10 USDT"),
  leverage: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .int("杠杆须为整数")
    .min(1, "杠杆范围 1–10x")
    .max(10, "杠杆范围 1–10x"),
  risk_per_trade_pct: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0.2, "单笔风险比例范围 0.2–10%")
    .max(10, "单笔风险比例范围 0.2–10%"),
  max_notional_equity_ratio: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0.1, "仓位/净值比范围 0.1–3")
    .max(3, "仓位/净值比范围 0.1–3"),
  max_concurrent_positions: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .int("须为整数")
    .min(1, "持仓数范围 1–10")
    .max(10, "持仓数范围 1–10"),
  daily_max_loss_pct: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(1, "单日最大亏损范围 1–30%")
    .max(30, "单日最大亏损范围 1–30%"),
  max_drawdown_pct: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(5, "最大回撤急停范围 5–60%")
    .max(60, "最大回撤急停范围 5–60%"),
  max_single_order_usdt: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(10, "单笔名义上限至少 10 USDT"),
  fat_finger_confirm_usdt: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0, "胖手指阈值不能为负数"),
  fee_rate: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0, "手续费率范围 0–0.02")
    .max(0.02, "手续费率范围 0–0.02"),
  slippage_rate: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0, "滑点率范围 0–0.02")
    .max(0.02, "滑点率范围 0–0.02"),
  enable_s1_donchian: z.boolean(),
  s1_enable_short: z.boolean(),
  s1_min_quote_volume: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0, "成交额不能为负数"),
  enable_s2a_squeeze_long: z.boolean(),
  enable_s2b_exhaustion_short: z.boolean(),
  s2_min_quote_volume: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .min(0, "成交额不能为负数"),
  include_watchlist_in_scan: z.boolean(),
  s1_pool_text: z.string(),
  poll_interval_sec: z.coerce
    .number({ invalid_type_error: "请输入数字" })
    .int("须为整数")
    .min(10, "扫描间隔范围 10–300 秒")
    .max(300, "扫描间隔范围 10–300 秒"),
  notify_on_fill: z.boolean(),
  notify_on_stop_loss: z.boolean(),
  notify_on_disconnect: z.boolean(),
  notify_on_error: z.boolean(),
  notify_sound: z.boolean(),
});

type SettingsFormValues = z.infer<typeof settingsSchema>;

const FIELD_SECTION_MAP: Partial<Record<keyof SettingsFormValues, SectionId>> = {
  mode: "account",
  confirmLiveText: "account",
  proxy: "account",
  apiKey: "account",
  apiSecret: "account",
  testnetApiKey: "account",
  testnetApiSecret: "account",
  notifyWebhookUrl: "notify",
};

const NAV_ITEMS: Array<{ id: SectionId; label: string; subtitle: string; icon: typeof KeyRound }> = [
  {
    id: "account",
    label: "环境与账户",
    subtitle: "密钥与代理均以脱敏占位符回显；留空或未修改时保存将保留原值。",
    icon: KeyRound,
  },
  {
    id: "strategy_risk",
    label: "策略与风控护栏",
    subtitle: "配置双策略开关、候选池门槛与全局硬性风控熔断阈值。",
    icon: ShieldAlert,
  },
  {
    id: "notify",
    label: "通知与告警",
    subtitle: "配置告警 Webhook 推送通道及各类事件的提醒开关。",
    icon: Bell,
  },
  {
    id: "system",
    label: "系统与诊断",
    subtitle: "管理前端网关地址、Mock 离线演示模式、断线演练与心跳诊断。",
    icon: Activity,
  },
];

function secretToSend(raw: string): string | undefined {
  const val = raw.trim();
  if (!val || val.includes("****")) return undefined;
  return val;
}

function buildFormValues(data: SettingsResponse): SettingsFormValues {
  const c = data.config;
  return {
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
  };
}

export function SettingsPage() {
  const queryClient = useQueryClient();
  const focusTimerRef = useRef<number | null>(null);
  const [section, setSection] = useState<SectionId>("account");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResponse | null>(null);
  const [endpointErrors, setEndpointErrors] = useState<{
    rest?: string;
    ws?: string;
    fatFinger?: string;
  }>({});

  const mockMode = useSystemStore((s) => s.mockMode);
  const mockDisconnectMode = useSystemStore((s) => s.mockDisconnectMode);
  const restBaseUrl = useSystemStore((s) => s.restBaseUrl);
  const wsUrl = useSystemStore((s) => s.wsUrl);
  const fatFingerUsd = useSystemStore((s) => s.fatFingerUsd);
  const setMockDisconnectMode = useSystemStore((s) => s.setMockDisconnectMode);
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
      risk_per_trade_pct: 2,
      max_notional_equity_ratio: 0.8,
      max_concurrent_positions: 3,
      daily_max_loss_pct: 6,
      max_drawdown_pct: 20,
      max_single_order_usdt: 500,
      fat_finger_confirm_usdt: 200,
      fee_rate: 0.0005,
      slippage_rate: 0.0008,
      enable_s1_donchian: true,
      s1_enable_short: true,
      s1_min_quote_volume: 100_000_000,
      enable_s2a_squeeze_long: true,
      enable_s2b_exhaustion_short: true,
      s2_min_quote_volume: 30_000_000,
      include_watchlist_in_scan: true,
      s1_pool_text: "BTCUSDT,ETHUSDT,SOLUSDT",
      poll_interval_sec: 30,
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
    form.reset(buildFormValues(data));
  }, [settingsQuery.data, form]);

  useEffect(() => {
    return () => {
      if (focusTimerRef.current !== null) {
        window.clearTimeout(focusTimerRef.current);
        focusTimerRef.current = null;
      }
    };
  }, []);

  // 存在未保存修改时提示浏览器防误关
  useEffect(() => {
    if (!form.formState.isDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [form.formState.isDirty]);

  const watchMode = form.watch("mode") as TradingMode;
  const watchS1Vol = form.watch("s1_min_quote_volume");
  const watchS2Vol = form.watch("s2_min_quote_volume");
  const originalMode = settingsQuery.data?.mode ?? "PAPER";
  const needsLiveConfirm = watchMode === "LIVE" && originalMode !== "LIVE";
  const errors = form.formState.errors;

  const onInvalid = (fieldErrors: FieldErrors<SettingsFormValues>) => {
    const keys = Object.keys(fieldErrors) as Array<keyof SettingsFormValues>;
    const firstKey = keys[0];
    if (!firstKey) return;
    const targetSection = FIELD_SECTION_MAP[firstKey] ?? "strategy_risk";
    setSection(targetSection);
    const msg = fieldErrors[firstKey]?.message;
    toast.error(typeof msg === "string" ? `配置项有误：${msg}` : "存在非法配置项，请检查标红字段");
    if (focusTimerRef.current !== null) {
      window.clearTimeout(focusTimerRef.current);
    }
    focusTimerRef.current = window.setTimeout(() => {
      focusTimerRef.current = null;
      form.setFocus(firstKey);
    }, 30);
  };

  const handleSave = form.handleSubmit(async (values) => {
    if (needsLiveConfirm && values.confirmLiveText.trim().toUpperCase() !== "LIVE") {
      setSection("account");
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
        apiKey: secretToSend(values.apiKey),
        apiSecret: secretToSend(values.apiSecret),
        testnetApiKey: secretToSend(values.testnetApiKey),
        testnetApiSecret: secretToSend(values.testnetApiSecret),
        notifyWebhookUrl: secretToSend(values.notifyWebhookUrl),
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
      form.reset(buildFormValues(saved));
      if (saved.engineSynced === false) {
        toast.warning(saved.syncWarning || "配置已保存，但交易引擎未能实时同步，请检查引擎状态");
      } else {
        toast.success("配置已保存并下发");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存配置失败");
    } finally {
      setSaving(false);
    }
  }, onInvalid);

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
    const rest = localRest.trim();
    const ws = localWs.trim();
    const ff = Number(localFatFinger);
    const nextErrors: { rest?: string; ws?: string; fatFinger?: string } = {};

    if (rest && !/^https?:\/\//i.test(rest)) {
      nextErrors.rest = "REST URL 须以 http:// 或 https:// 开头（或留空）";
    }
    if (!/^wss?:\/\//i.test(ws)) {
      nextErrors.ws = "WebSocket URL 须以 ws:// 或 wss:// 开头";
    }
    if (!Number.isFinite(ff) || ff <= 0) {
      nextErrors.fatFinger = "胖手指确认阈值须为大于 0 的数字";
    }

    setEndpointErrors(nextErrors);
    if (nextErrors.rest || nextErrors.ws || nextErrors.fatFinger) {
      toast.error(nextErrors.ws ?? nextErrors.rest ?? nextErrors.fatFinger ?? "参数有误");
      return;
    }

    setEndpoints(rest, ws);
    setFatFingerUsd(ff);
    wsClient.reconnectNow();
    toast.success("前端网关地址与本地阈值已更新并触发重连");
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

  const handleMockDisconnect = (mode: MockDisconnectMode) => {
    setMockDisconnectMode(mode);
    if (mode === "ONLINE") {
      useMarketStore.getState().setWsStatus("CONNECTED", 18);
      toast.success("已恢复 Mock 模拟在线");
    } else if (mode === "DISCONNECTED") {
      useMarketStore.getState().setWsStatus("DISCONNECTED", null);
      toast.warning("已模拟 WS 断开，盘面开仓与策略启动已锁定");
    } else {
      useMarketStore.getState().setWsStatus("STALE", null);
      toast.warning("已模拟 WS 行情超时（STALE）");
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
    <div className="flex items-center justify-between gap-4 rounded border border-line bg-canvas px-3 py-2.5">
      <div>
        <div className="text-sm font-medium text-ink">{label}</div>
        {desc && <div className="text-xs text-muted">{desc}</div>}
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

  const numField = (
    name:
      | "paper_initial_usdt"
      | "leverage"
      | "risk_per_trade_pct"
      | "max_notional_equity_ratio"
      | "max_concurrent_positions"
      | "daily_max_loss_pct"
      | "max_drawdown_pct"
      | "max_single_order_usdt"
      | "fat_finger_confirm_usdt"
      | "fee_rate"
      | "slippage_rate"
      | "s1_min_quote_volume"
      | "s2_min_quote_volume"
      | "poll_interval_sec",
    label: string,
    opts?: { step?: number; min?: number; max?: number; unit?: string; integer?: boolean; stepper?: boolean; hint?: string }
  ) => {
    const errMsg = errors[name]?.message;
    return (
      <FormField
        label={label}
        extra={opts?.hint ? <span className="num">{opts.hint}</span> : undefined}
        error={errMsg}
      >
        <Controller
          control={form.control}
          name={name}
          render={({ field }) => (
            <NumberInput
              value={field.value}
              onValueChange={(val) => field.onChange(val)}
              onBlur={field.onBlur}
              name={field.name}
              step={opts?.step}
              min={opts?.min}
              max={opts?.max}
              unit={opts?.unit}
              integer={opts?.integer}
              stepper={opts?.stepper}
              invalid={Boolean(errMsg)}
            />
          )}
        />
      </FormField>
    );
  };

  const activeNav = NAV_ITEMS.find((i) => i.id === section);

  return (
    <div className="flex h-full min-h-0 overflow-hidden bg-canvas">
      {/* 左侧 4 区导航 */}
      <nav className="flex w-[228px] shrink-0 flex-col gap-1 border-r border-line bg-panel p-2.5">
        <div className="px-2 py-1 text-xs font-semibold text-muted">系统设置</div>
        {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setSection(id)}
            className={cn(
              "flex items-center gap-2 rounded px-3 py-2 text-left text-sm font-medium transition-colors",
              section === id
                ? "bg-accent/15 text-ink border border-accent/40"
                : "text-muted border border-transparent hover:bg-hover hover:text-ink"
            )}
          >
            <Icon className="h-4 w-4" />
            {label}
          </button>
        ))}
      </nav>

      {/* 右侧表单内容（放宽至 max-w-6xl 适配宽屏） */}
      <main className="flex-1 overflow-y-auto p-4 lg:p-6">
        <form onSubmit={handleSave} noValidate className="mx-auto max-w-6xl space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-base font-semibold text-ink">{activeNav?.label}</h2>
                {form.formState.isDirty ? <Badge variant="warn">有未保存变更</Badge> : null}
              </div>
              <p className="text-xs text-muted">{activeNav?.subtitle}</p>
            </div>
            {section !== "system" && (
              <Button type="submit" disabled={settingsQuery.isLoading} loading={saving}>
                {!saving ? <Save className="h-3.5 w-3.5" /> : null}
                {saving ? "保存中…" : "保存设置"}
              </Button>
            )}
          </div>

          {section === "account" && (
            <div className="space-y-4">
              <div className="grid gap-3 rounded border border-line bg-panel p-4 md:grid-cols-2">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-muted">运行环境</label>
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
                  <label className="text-xs font-medium text-muted">HTTP 代理地址</label>
                  <Input
                    placeholder="如 http://127.0.0.1:7890"
                    className="num"
                    {...form.register("proxy")}
                  />
                </div>

                {needsLiveConfirm && (
                  <div className="space-y-1.5 rounded border border-down/50 bg-down/10 p-3 md:col-span-2">
                    <div className="text-sm font-medium text-down">
                      危险操作：正在切换到实盘（LIVE）模式
                    </div>
                    <p className="text-xs text-muted">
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
                  <label className="text-xs font-medium text-muted">测试网 API Key</label>
                  <Input
                    placeholder="未配置（留空保持原值）"
                    className="num"
                    {...form.register("testnetApiKey")}
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-muted">测试网 API Secret</label>
                  <Input
                    passwordToggle
                    placeholder="未配置（留空保持原值）"
                    className="num"
                    {...form.register("testnetApiSecret")}
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-muted">实盘 API Key</label>
                  <Input
                    placeholder="未配置（留空保持原值）"
                    className="num"
                    {...form.register("apiKey")}
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-muted">实盘 API Secret</label>
                  <Input
                    passwordToggle
                    placeholder="未配置（留空保持原值）"
                    className="num"
                    {...form.register("apiSecret")}
                  />
                </div>
              </div>

              <div className="rounded border border-line bg-panel p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-sm font-semibold text-ink">连通性自检</div>
                    <p className="text-xs text-muted">
                      验证代理、币安 RTT、时钟偏移、API 鉴权及通知 Webhook 状态。
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={handleTestConnection}
                    loading={testing}
                  >
                    {!testing ? <Wifi className="h-3.5 w-3.5" /> : null}
                    {testing ? "检测中…" : "测试连接"}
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
                      <ul className="list-inside list-disc space-y-0.5 text-xs text-muted">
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
              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <h3 className="text-sm font-semibold text-ink">双策略运行开关与扫描池</h3>
                <div className="grid gap-2 md:grid-cols-2">
                  {switchField("enable_s1_donchian", "策略一 · 唐奇安通道突破 (1h)")}
                  {switchField("s1_enable_short", "策略一 · 允许顺势做空")}
                  {switchField("enable_s2a_squeeze_long", "策略二 2A · 轧空加速做多 (15m)")}
                  {switchField("enable_s2b_exhaustion_short", "策略二 2B · 滞涨撤退做空 (15m)")}
                  <div className="md:col-span-2">
                    {switchField("include_watchlist_in_scan", "将自选币列表加入扫描范围")}
                  </div>
                </div>
                <div className="grid gap-3 pt-1 md:grid-cols-3">
                  {numField("s1_min_quote_volume", "策略一最小成交额", {
                    unit: "USDT",
                    min: 0,
                    step: 10_000_000,
                    hint: `≈ ${formatVolume(watchS1Vol)} USDT`,
                  })}
                  {numField("s2_min_quote_volume", "策略二最小成交额", {
                    unit: "USDT",
                    min: 0,
                    step: 5_000_000,
                    hint: `≈ ${formatVolume(watchS2Vol)} USDT`,
                  })}
                  {numField("poll_interval_sec", "扫描轮询间隔", {
                    unit: "秒",
                    min: 10,
                    max: 300,
                    step: 5,
                    integer: true,
                    stepper: true,
                    hint: "10–300 秒",
                  })}
                </div>
                <div className="space-y-1">
                  <label className="text-xs text-muted">
                    策略一候选币池（逗号分隔，如 BTCUSDT,ETHUSDT,SOLUSDT）
                  </label>
                  <Input className="num uppercase" {...form.register("s1_pool_text")} />
                </div>
              </div>

              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <h3 className="text-sm font-semibold text-ink">资金与风控护栏（硬限制）</h3>
                <div className="grid gap-x-4 gap-y-2 md:grid-cols-3 xl:grid-cols-4">
                  {numField("paper_initial_usdt", "模拟盘初始本金", { unit: "USDT", min: 10, step: 50, hint: "≥ 10" })}
                  {numField("leverage", "默认逐仓杠杆", { unit: "x", min: 1, max: 10, step: 1, integer: true, stepper: true, hint: "1–10x" })}
                  {numField("risk_per_trade_pct", "单笔风险比例", { unit: "%", min: 0.2, max: 10, step: 0.1, hint: "0.2–10%" })}
                  {numField("max_notional_equity_ratio", "最大仓位/净值比", { min: 0.1, max: 3, step: 0.1, hint: "0.1–3" })}
                  {numField("max_concurrent_positions", "最大同时持仓数", { min: 1, max: 10, step: 1, integer: true, stepper: true, hint: "1–10" })}
                  {numField("daily_max_loss_pct", "单日最大亏损熔断", { unit: "%", min: 1, max: 30, step: 0.5, hint: "1–30%" })}
                  {numField("max_drawdown_pct", "总最大回撤急停", { unit: "%", min: 5, max: 60, step: 0.5, hint: "5–60%" })}
                  {numField("max_single_order_usdt", "单笔名义上限", { unit: "USDT", min: 10, step: 50, hint: "≥ 10" })}
                  {numField("fat_finger_confirm_usdt", "胖手指确认阈值", { unit: "USDT", min: 0, step: 50, hint: "≥ 0" })}
                  {numField("fee_rate", "模拟手续费率", { min: 0, max: 0.02, step: 0.0001, hint: "0–0.02" })}
                  {numField("slippage_rate", "模拟滑点率", { min: 0, max: 0.02, step: 0.0001, hint: "0–0.02" })}
                </div>
              </div>
            </div>
          )}

          {section === "notify" && (
            <div className="space-y-3 rounded border border-line bg-panel p-4">
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-muted">
                  告警 Webhook 地址（钉钉 / 飞书 / Telegram / 企业微信）
                </label>
                <Input
                  passwordToggle
                  className="num"
                  placeholder="https://…（留空保持原值）"
                  {...form.register("notifyWebhookUrl")}
                />
              </div>
              <div className="grid gap-2 md:grid-cols-2">
                {switchField("notify_on_fill", "成交通知", "策略或手动成交时发送提醒")}
                {switchField("notify_on_stop_loss", "止损 / 熔断通知", "触发止损或日亏熔断时立刻推送")}
                {switchField("notify_on_disconnect", "断线告警", "行情流或引擎心跳断开时通知")}
                {switchField("notify_on_error", "系统异常通知", "下单拒绝或未捕获异常时通知")}
                <div className="md:col-span-2">
                  {switchField("notify_sound", "浏览器提示音", "严重告警时播放本地提示音")}
                </div>
              </div>
            </div>
          )}

          {section === "system" && (
            <div className="space-y-4">
              <div className="space-y-3 rounded border border-line bg-panel p-4">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-sm font-semibold text-ink">前端 Mock 离线调试模式</div>
                    <p className="text-xs text-muted">
                      开启后无需启动后端或 Redis，切换时将自动清理旧缓存并重置自选币与行情基准价。
                    </p>
                  </div>
                  <Switch
                    checked={mockMode}
                    onCheckedChange={(checked) => {
                      switchMockMode(checked, queryClient);
                      toast.info(checked ? "已切换至 Mock 仿真模式" : "已切回真实后端模式");
                    }}
                  />
                </div>

                {mockMode ? (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-warn/40 bg-warn/10 px-3 py-2.5">
                    <div>
                      <div className="text-xs font-medium text-warn">模拟断线演练（Mock 专用）</div>
                      <div className="text-xs text-muted">
                        可在无后端环境下验证顶部断线横幅、盘面开仓锁定与 REST 应急提醒。
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {(
                        [
                          ["ONLINE", "正常在线"],
                          ["DISCONNECTED", "模拟 WS 断开"],
                          ["STALE", "模拟 WS 超时"],
                        ] as const
                      ).map(([modeKey, label]) => (
                        <Button
                          key={modeKey}
                          type="button"
                          size="xs"
                          variant={mockDisconnectMode === modeKey ? "warn" : "outline"}
                          onClick={() => handleMockDisconnect(modeKey)}
                        >
                          {label}
                        </Button>
                      ))}
                    </div>
                  </div>
                ) : null}

                <div className="grid gap-3 pt-1 md:grid-cols-3">
                  <FormField
                    label="REST Base URL"
                    hint="留空走 Vite 代理"
                    error={endpointErrors.rest}
                  >
                    <Input
                      value={localRest}
                      onChange={(e) => {
                        setLocalRest(e.target.value);
                        if (endpointErrors.rest) setEndpointErrors((p) => ({ ...p, rest: undefined }));
                      }}
                      placeholder="留空或如 http://127.0.0.1:8000"
                      invalid={Boolean(endpointErrors.rest)}
                      className="num"
                    />
                  </FormField>
                  <FormField
                    label="WebSocket URL"
                    error={endpointErrors.ws}
                  >
                    <Input
                      value={localWs}
                      onChange={(e) => {
                        setLocalWs(e.target.value);
                        if (endpointErrors.ws) setEndpointErrors((p) => ({ ...p, ws: undefined }));
                      }}
                      placeholder="ws://127.0.0.1:8000/ws"
                      invalid={Boolean(endpointErrors.ws)}
                      className="num"
                    />
                  </FormField>
                  <FormField
                    label="本地胖手指确认阈值"
                    hint="须 > 0"
                    error={endpointErrors.fatFinger}
                  >
                    <NumberInput
                      unit="USDT"
                      min={1}
                      step={50}
                      value={localFatFinger}
                      onValueChange={(v) => {
                        setLocalFatFinger(v);
                        if (endpointErrors.fatFinger) {
                          setEndpointErrors((p) => ({ ...p, fatFinger: undefined }));
                        }
                      }}
                      invalid={Boolean(endpointErrors.fatFinger)}
                    />
                  </FormField>
                </div>
                <div>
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
                  <div className="text-sm font-semibold text-ink">服务与心跳诊断</div>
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
                <div className="grid gap-2 text-sm md:grid-cols-3">
                  <div className="rounded border border-line bg-canvas p-2.5">
                    <div className="text-xs text-muted">前端 WS 状态</div>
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
                    <div className="text-xs text-muted">后端引擎心跳</div>
                    <div className="mt-1 flex items-center gap-2">
                      <Badge variant={health?.engineAlive ? "up" : "down"}>
                        {health?.engineAlive ? "ALIVE" : "OFFLINE"}
                      </Badge>
                      <span className="num text-xs text-muted">
                        {formatFullTime(health?.lastEngineHeartbeatTs)}
                      </span>
                    </div>
                  </div>
                  <div className="rounded border border-line bg-canvas p-2.5">
                    <div className="text-xs text-muted">行情流 / 私有流</div>
                    <div className="num mt-1 text-xs text-ink">
                      Spot: {health?.wsSpot ?? "--"} · Fut: {health?.wsFutures ?? "--"} · Priv:{" "}
                      {health?.wsPrivate ?? "--"}
                    </div>
                  </div>
                  <div className="rounded border border-line bg-canvas p-2.5 md:col-span-3">
                    <div className="text-xs text-muted">后端基础设施（只读）</div>
                    <div className="num mt-1 text-xs text-muted">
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
