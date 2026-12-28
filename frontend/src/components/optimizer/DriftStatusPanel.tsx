import { useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Lock,
  RotateCcw,
  ShieldCheck,
  Unlock,
} from "lucide-react";
import { ConfirmActionDialog } from "@/components/optimizer/ConfirmActionDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type {
  DriftStatus,
  OptimizerHoldoutAudit,
  OptimizerSessionDetail,
  StrategyProfile,
} from "@/types/optimizer";
import { cn } from "@/utils/cn";
import { formatFullTime, formatStrategyName, formatTradingMode } from "@/utils/format";

export const DRIFT_LEVEL_META: Record<
  string,
  { label: string; variant: "up" | "warn" | "down" }
> = {
  NORMAL: { label: "L0 正常", variant: "up" },
  WARN: { label: "L1 预警", variant: "warn" },
  REDUCED_RISK: { label: "L2 降仓 0.5x", variant: "warn" },
  PAUSED: { label: "L3 已停策略", variant: "down" },
};

const PROFILE_STATUS_META: Record<
  string,
  { label: string; variant: "up" | "down" | "default" | "muted" }
> = {
  ACTIVE: { label: "生效中", variant: "up" },
  CANDIDATE: { label: "候选待激活", variant: "default" },
  TAMPERED: { label: "校验异常", variant: "down" },
  RETIRED: { label: "已归档", variant: "muted" },
};

export const RISK_LABEL_MAP: Record<string, string> = {
  leverage: "杠杆上限",
  marginMode: "保证金模式",
  riskPerTradePct: "单笔风险上限",
  maxNotionalEquityRatio: "最大名义敞口比",
  maxConcurrentPositions: "最大并发持仓数",
  dailyMaxLossPct: "单日最大亏损",
  maxDrawdownPct: "账户最大回撤红线",
  feeRate: "保守手续费下界",
  slippageRate: "保守滑点下界",
  shortFundingBlockRate: "做空资金费拦截线",
  executionModel: "撮合时序模型",
};

export function formatRiskValue(key: string, val: string | number): string {
  if (key === "leverage") return `${val}x`;
  if (key === "marginMode") return val === "ISOLATED" ? "逐仓" : String(val);
  if (key === "executionModel") return val === "NEXT_BAR_OPEN" ? "次根开盘成交" : String(val);
  if (typeof val === "number") {
    if (key.endsWith("Pct")) return `${val}%`;
    if (
      key === "feeRate" ||
      key === "slippageRate" ||
      key === "shortFundingBlockRate"
    ) {
      return `${(val * 100).toFixed(2)}%`;
    }
    if (key === "maxNotionalEquityRatio") return `${(val * 100).toFixed(0)}%`;
  }
  return String(val);
}

const RISK_GROUPS: Array<{ title: string; keys: string[] }> = [
  {
    title: "仓位与杠杆约束",
    keys: [
      "leverage",
      "marginMode",
      "riskPerTradePct",
      "maxNotionalEquityRatio",
      "maxConcurrentPositions",
    ],
  },
  {
    title: "账户熔断红线",
    keys: ["dailyMaxLossPct", "maxDrawdownPct"],
  },
  {
    title: "撮合与保守成本模型",
    keys: ["executionModel", "feeRate", "slippageRate", "shortFundingBlockRate"],
  },
];

type HealthTone = "up" | "warn" | "down" | "neutral";

const HEALTH_TEXT_CLASS: Record<HealthTone, string> = {
  up: "text-up",
  warn: "text-warn",
  down: "text-down",
  neutral: "text-ink",
};

const HEALTH_BAR_CLASS: Record<HealthTone, string> = {
  up: "bg-up",
  warn: "bg-warn",
  down: "bg-down",
  neutral: "bg-accent",
};

export function LockedRiskInvariantsSection({
  invariants,
}: {
  invariants: Record<string, string | number>;
}) {
  const entries = Object.entries(invariants);
  const groupedKeySet = new Set(RISK_GROUPS.flatMap((g) => g.keys));
  const extraEntries = entries.filter(([k]) => !groupedKeySet.has(k));

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2.5 rounded-lg border border-up/35 bg-up/10 px-3.5 py-2.5 text-xs text-ink">
        <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-up" />
        <span className="leading-relaxed">
          后端引擎强制锁死，优化器与 AI 对话均无权修改以下红线参数；所有回测、盲测与实盘均严格在此约束内运行。
        </span>
      </div>

      {entries.length === 0 ? (
        <div className="flex h-[160px] items-center justify-center rounded-lg border border-dashed border-line bg-control/40 text-xs text-muted">
          正在读取硬风控红线配置…
        </div>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {RISK_GROUPS.map((group) => {
            const groupItems = group.keys
              .filter((k) => k in invariants)
              .map((k) => [k, invariants[k]] as const);
            if (groupItems.length === 0) return null;
            return (
              <div
                key={group.title}
                className="rounded-lg border border-line bg-control/60 p-3.5"
              >
                <div className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold text-ink">
                  <ShieldCheck className="h-3.5 w-3.5 text-up" />
                  <span>{group.title}</span>
                </div>
                <div className="divide-y divide-line-subtle">
                  {groupItems.map(([k, v]) => (
                    <div
                      key={k}
                      className="flex items-center justify-between gap-3 py-1.5 text-xs first:pt-0 last:pb-0"
                    >
                      <span className="text-muted">{RISK_LABEL_MAP[k] ?? k}</span>
                      <span className="num font-medium text-ink">
                        {formatRiskValue(k, v)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}

          {extraEntries.length > 0 ? (
            <div className="rounded-lg border border-line bg-control/60 p-3.5">
              <div className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold text-ink">
                <Lock className="h-3.5 w-3.5 text-muted" />
                <span>其他不变量</span>
              </div>
              <div className="divide-y divide-line-subtle">
                {extraEntries.map(([k, v]) => (
                  <div
                    key={k}
                    className="flex items-center justify-between gap-3 py-1.5 text-xs first:pt-0 last:pb-0"
                  >
                    <span className="text-muted">{RISK_LABEL_MAP[k] ?? k}</span>
                    <span className="num font-medium text-ink">
                      {formatRiskValue(k, v)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}

export function HoldoutVaultSection({
  detail,
  unsealing,
  onUnseal,
}: {
  detail: OptimizerSessionDetail | null;
  unsealing: boolean;
  onUnseal: () => Promise<boolean> | void;
}) {
  const [confirmUnsealOpen, setConfirmUnsealOpen] = useState(false);

  const audit: OptimizerHoldoutAudit | null = detail?.holdoutAudit ?? null;
  const canUnseal = detail?.status === "GATE_PASSED" && audit?.status === "SEALED";
  const oosM = detail?.bestTrial?.oosMetrics;
  const hoM = audit?.holdoutMetrics;
  const hoS = audit?.holdoutStress;

  return (
    <section className="rounded-lg border border-line bg-panel p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {audit?.status === "CONSUMED" ? (
            <Unlock className="h-4 w-4 text-warn" />
          ) : (
            <Lock className="h-4 w-4 text-accent-soft" />
          )}
          <h3 className="text-sm font-semibold text-ink">
            Holdout Vault 绝密盲测锁箱（末尾 20% 物理隔离）
          </h3>
          <Badge
            variant={
              audit?.status === "CONSUMED"
                ? audit.passed
                  ? "up"
                  : "down"
                : "default"
            }
          >
            {audit?.status === "CONSUMED"
              ? audit.passed
                ? "已解封 · 盲测通过"
                : "已解封 · 盲测淘汰"
              : "已密封"}
          </Badge>
        </div>
        {canUnseal ? (
          <Button
            size="sm"
            variant="warn"
            loading={unsealing}
            onClick={() => setConfirmUnsealOpen(true)}
          >
            <Unlock className="h-3.5 w-3.5" /> 一次性解封盲测验证
          </Button>
        ) : null}
      </div>

      {audit ? (
        <div className="mt-3 space-y-3">
          <div className="num text-[11px] text-muted">
            数据集指纹 SHA256：{audit.datasetFingerprint} · 盲测窗：
            {formatFullTime(audit.devEndMs)} ~ {formatFullTime(audit.holdoutEndMs)}
            {audit.unsealedAtTs ? ` · 解封于 ${formatFullTime(audit.unsealedAtTs)}` : ""}
          </div>

          {audit.status === "CONSUMED" ? (
            <div className="overflow-x-auto rounded-md border border-line/70">
              <table className="w-full text-left text-xs">
                <thead className="bg-elevated/80 text-[11px] text-muted">
                  <tr>
                    <th className="px-3 py-2 font-medium">指标</th>
                    <th className="px-3 py-2 text-right font-medium">
                      Dev WFA 样本外预期
                    </th>
                    <th className="px-3 py-2 text-right font-medium">
                      Holdout 盲测真实表现
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  <tr>
                    <td className="px-3 py-2 text-muted">净收益率</td>
                    <td className="num px-3 py-2 text-right">
                      {oosM?.totalReturnPct?.toFixed(2) ?? "--"}%
                    </td>
                    <td
                      className={cn(
                        "num px-3 py-2 text-right font-semibold",
                        (hoM?.totalReturnPct ?? 0) > 0 ? "text-up" : "text-down"
                      )}
                    >
                      {hoM?.totalReturnPct?.toFixed(2) ?? "--"}%
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-2 text-muted">最大回撤</td>
                    <td className="num px-3 py-2 text-right">
                      {oosM?.maxDrawdownPct?.toFixed(2) ?? "--"}%
                    </td>
                    <td
                      className={cn(
                        "num px-3 py-2 text-right font-semibold",
                        (hoM?.maxDrawdownPct ?? 100) <= 18 ? "text-up" : "text-down"
                      )}
                    >
                      {hoM?.maxDrawdownPct?.toFixed(2) ?? "--"}%
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-2 text-muted">Profit Factor</td>
                    <td className="num px-3 py-2 text-right">
                      {oosM?.profitFactor?.toFixed(2) ?? "--"}
                    </td>
                    <td className="num px-3 py-2 text-right">
                      {hoM?.profitFactor?.toFixed(2) ?? "--"}
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-2 text-muted">2x 滑点压测收益</td>
                    <td className="num px-3 py-2 text-right">
                      {detail?.bestTrial?.stress?.doubleSlippageReturnPct?.toFixed(2) ??
                        "--"}
                      %
                    </td>
                    <td className="num px-3 py-2 text-right">
                      {hoS?.doubleSlippageReturnPct?.toFixed(2) ?? "--"}%
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-2 text-muted">剔除前5%暴利收益</td>
                    <td className="num px-3 py-2 text-right">
                      {detail?.bestTrial?.stress?.withoutTop5PctTradesReturnPct?.toFixed(
                        2
                      ) ?? "--"}
                      %
                    </td>
                    <td className="num px-3 py-2 text-right">
                      {hoS?.withoutTop5PctTradesReturnPct?.toFixed(2) ?? "--"}%
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-xs leading-relaxed text-muted">
              在多轮 WFA 搜索与 AI 诊断期间，底层代码已硬截断任何对{" "}
              {formatFullTime(audit.devEndMs)} 之后数据的读取。仅在准入门禁全部通过后，允许人工一次性解封验证。
            </p>
          )}

          {audit.rejectReasons?.length ? (
            <div className="rounded-md border border-down/40 bg-down/10 p-2.5 text-xs text-down">
              <div className="mb-1 flex items-center gap-1.5 font-semibold">
                <AlertTriangle className="h-3.5 w-3.5" /> 盲测淘汰原因：
              </div>
              <ul className="list-inside list-disc space-y-0.5">
                {audit.rejectReasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : (
        <p className="mt-2 text-xs text-muted">请先选择或运行一个优化会话。</p>
      )}

      <ConfirmActionDialog
        open={confirmUnsealOpen}
        onOpenChange={setConfirmUnsealOpen}
        tone="warn"
        title="确认一次性解封盲测锁箱？"
        description={
          <>
            同一数据集指纹全局仅允许解封 <strong>1 次</strong>
            。解封后无论通过与否，该盲测时间区间都将被永久标记为已消费，禁止二次用于新会话验证。
          </>
        }
        summary={
          audit ? (
            <div className="space-y-1">
              <div className="text-[11px] text-muted">即将消耗的盲测区间</div>
              <div className="num font-medium text-ink">
                {formatFullTime(audit.devEndMs)} ~ {formatFullTime(audit.holdoutEndMs)}
              </div>
              <div className="num truncate text-[10.5px] text-muted">
                指纹：{audit.datasetFingerprint}
              </div>
            </div>
          ) : undefined
        }
        confirmText="确认解封验证"
        loading={unsealing}
        onConfirm={() => {
          void Promise.resolve(onUnseal()).then((ok) => {
            if (ok !== false) setConfirmUnsealOpen(false);
          });
        }}
      />
    </section>
  );
}

export function DriftMonitorSection({
  drift,
  resettingDrift,
  onResetDrift,
  embedded = false,
}: {
  drift: DriftStatus | undefined;
  resettingDrift: boolean;
  onResetDrift: () => Promise<boolean> | void;
  embedded?: boolean;
}) {
  const [confirmResetOpen, setConfirmResetOpen] = useState(false);

  const driftMeta = DRIFT_LEVEL_META[String(drift?.level ?? "NORMAL")] ?? {
    label: String(drift?.level ?? "正常"),
    variant: "up" as const,
  };

  const m = drift?.metrics;
  const rolling15Pf = m?.rolling15Pf;
  const rollingPf = m?.rolling20Pf;
  const basePf = m?.baselinePf;
  const pfTone: HealthTone =
    rollingPf === null || rollingPf === undefined
      ? rolling15Pf !== null && rolling15Pf !== undefined && rolling15Pf < 0.85
        ? "warn"
        : "neutral"
      : rollingPf < 0.7
        ? "down"
        : (rolling15Pf !== null && rolling15Pf !== undefined && rolling15Pf < 0.85) ||
            rollingPf < 0.85
          ? "warn"
          : "up";

  const slippage = m?.avgSlippageRate ?? 0;
  const baseSlippage = m?.baselineSlippageRate ?? 0.001;
  const slipRatio = baseSlippage > 0 ? slippage / baseSlippage : 0;
  const slipTone: HealthTone = slipRatio > 1.8 ? "warn" : "up";
  const slipBarPct = Math.min(100, Math.max(0, (slipRatio / 2.0) * 100));

  const consec = m?.consecutiveLosses ?? 0;
  const baseMcl = m?.baselineMaxConsecLosses;
  const l1Mcl = baseMcl && baseMcl > 0 ? Math.ceil(1.1 * baseMcl) : null;
  const l2Mcl = baseMcl && baseMcl > 0 ? Math.ceil(1.4 * baseMcl) : null;
  const mclRatio = l2Mcl ? consec / l2Mcl : 0;
  const mclTone: HealthTone =
    l2Mcl && l1Mcl
      ? consec >= l2Mcl
        ? "down"
        : consec >= l1Mcl
          ? "warn"
          : "up"
      : "neutral";
  const mclBarPct = l2Mcl ? Math.min(100, Math.max(0, mclRatio * 100)) : 0;

  const phScore = m?.pageHinkleyScore ?? 0;
  const phTone: HealthTone = phScore >= 4.5 ? "down" : phScore >= 3.5 ? "warn" : "up";
  const phBarPct = Math.min(100, Math.max(0, (phScore / 4.5) * 100));

  const content = (
    <div className="space-y-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-lg border border-line bg-control/70 px-3.5 py-2.5">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Activity className="h-4 w-4 text-accent-soft" />
          <span className="font-medium text-ink">
            {formatStrategyName(drift?.strategy || "s1_donchian")}
          </span>
          {drift?.mode ? (
            <Badge variant="muted" className="text-[10px]">
              {formatTradingMode(drift.mode).badge}
            </Badge>
          ) : null}
          <Badge variant={driftMeta.variant}>{driftMeta.label}</Badge>
          <span className="num text-muted">
            风险倍率 <strong className="text-ink">{(drift?.riskScale ?? 1).toFixed(1)}x</strong>
          </span>
        </div>
        {drift && drift.level !== "NORMAL" ? (
          <Button
            size="xs"
            variant="outline"
            loading={resettingDrift}
            onClick={() => setConfirmResetOpen(true)}
          >
            <RotateCcw className="h-3 w-3" /> 复盘后重置为正常
          </Button>
        ) : null}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {/* 近 20 笔 PF */}
        <div className="rounded-lg border border-line bg-control/60 p-3">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
            <span>近 20 笔 PF</span>
            <span className="num">基线 {basePf?.toFixed(2) ?? "--"}</span>
          </div>
          <div
            className={cn(
              "num mt-1.5 text-lg font-semibold leading-none",
              HEALTH_TEXT_CLASS[pfTone]
            )}
          >
            {rollingPf !== null && rollingPf !== undefined ? rollingPf.toFixed(2) : "--"}
          </div>
          <div className="num mt-2 text-[10.5px] text-muted">
            近 15 笔 PF {rolling15Pf !== null && rolling15Pf !== undefined ? rolling15Pf.toFixed(2) : "--"} · L1 &lt; 0.85 / L2 &lt; 0.70
          </div>
        </div>

        {/* 实盘滑点 */}
        <div className="rounded-lg border border-line bg-control/60 p-3">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
            <span>实盘平均滑点</span>
            <span className="num">基线 {(baseSlippage * 100).toFixed(2)}%</span>
          </div>
          <div
            className={cn(
              "num mt-1.5 text-lg font-semibold leading-none",
              HEALTH_TEXT_CLASS[slipTone]
            )}
          >
            {(slippage * 100).toFixed(3)}%
          </div>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-canvas">
            <div
              className={cn("h-full rounded-full transition-all", HEALTH_BAR_CLASS[slipTone])}
              style={{ width: `${slipBarPct}%` }}
            />
          </div>
          <div className="num mt-1 flex justify-between text-[10px] text-muted">
            <span>当前为基线 {slipRatio.toFixed(2)}x</span>
            <span>L1 预警 &gt; 1.8x</span>
          </div>
        </div>

        {/* 当前连亏 */}
        <div className="rounded-lg border border-line bg-control/60 p-3">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
            <span>当前连续亏损</span>
            <span className="num">基线 MCL {baseMcl ?? "--"}</span>
          </div>
          <div
            className={cn(
              "num mt-1.5 text-lg font-semibold leading-none",
              HEALTH_TEXT_CLASS[mclTone]
            )}
          >
            {consec} 笔
          </div>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-canvas">
            <div
              className={cn("h-full rounded-full transition-all", HEALTH_BAR_CLASS[mclTone])}
              style={{ width: `${mclBarPct}%` }}
            />
          </div>
          <div className="num mt-1 flex justify-between text-[10px] text-muted">
            <span>
              {l2Mcl ? `距降仓线 ${(mclRatio * 100).toFixed(0)}%` : "暂无连亏基线"}
            </span>
            <span>
              {l1Mcl && l2Mcl
                ? `L1 ≥ ${l1Mcl} 笔 / L2 ≥ ${l2Mcl} 笔`
                : "L1 ≥ 1.1x / L2 ≥ 1.4x"}
            </span>
          </div>
        </div>

        {/* Page-Hinkley 偏移 */}
        <div className="rounded-lg border border-line bg-control/60 p-3">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
            <span>Page-Hinkley 负偏离</span>
            <span className="num">阈值 4.50</span>
          </div>
          <div
            className={cn(
              "num mt-1.5 text-lg font-semibold leading-none",
              HEALTH_TEXT_CLASS[phTone]
            )}
          >
            {phScore.toFixed(2)}
          </div>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-canvas">
            <div
              className={cn("h-full rounded-full transition-all", HEALTH_BAR_CLASS[phTone])}
              style={{ width: `${phBarPct}%` }}
            />
          </div>
          <div className="num mt-1 flex justify-between text-[10px] text-muted">
            <span>进度 {phBarPct.toFixed(0)}%</span>
            <span>L2 降仓 ≥ 4.50</span>
          </div>
        </div>
      </div>

      {drift?.triggers?.length ? (
        <div className="space-y-1.5">
          {drift.triggers.map((t, idx) => (
            <div
              key={idx}
              className={cn(
                "flex items-start gap-2 rounded-lg border px-3 py-2 text-xs",
                drift.level === "PAUSED"
                  ? "border-down/45 bg-down/10 text-down"
                  : "border-warn/45 bg-warn/10 text-warn"
              )}
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{t}</span>
            </div>
          ))}
        </div>
      ) : (
        <div className="flex items-center gap-2 rounded-lg border border-up/35 bg-up/10 px-3.5 py-2.5 text-xs text-up">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>全部指标处于安全基线内，实盘表现与样本外预期未出现显著退化。</span>
        </div>
      )}

      <ConfirmActionDialog
        open={confirmResetOpen}
        onOpenChange={setConfirmResetOpen}
        tone="danger"
        title="确认复盘后重置实盘退化监控？"
        description={
          <>
            重置后将解除当前的 <strong>L2 降仓（0.5x）</strong> 或{" "}
            <strong>L3 自动停策略</strong> 保护，恢复至 <strong>1.0x 满仓风险</strong>。请确保已完成亏损复盘并确认原因已处理。
          </>
        }
        summary={
          drift ? (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-ink">
                  {formatStrategyName(drift.strategy)}
                </span>
                <Badge variant={driftMeta.variant} className="text-[10px]">
                  {driftMeta.label}
                </Badge>
                <span className="num text-[11px] text-muted">
                  当前倍率 {(drift.riskScale ?? 1).toFixed(1)}x → 1.0x
                </span>
              </div>
              {drift.triggers?.length ? (
                <ul className="list-inside list-disc space-y-0.5 text-[11px] text-down">
                  {drift.triggers.map((t, idx) => (
                    <li key={idx}>{t}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : undefined
        }
        confirmText="确认重置为正常"
        loading={resettingDrift}
        onConfirm={() => {
          void Promise.resolve(onResetDrift()).then((ok) => {
            if (ok !== false) setConfirmResetOpen(false);
          });
        }}
      />
    </div>
  );

  if (embedded) return content;

  return (
    <section className="rounded-lg border border-line bg-panel p-4">
      <div className="mb-3 text-sm font-semibold text-ink">
        实盘退化监控（实盘 vs 样本外预期）
      </div>
      {content}
    </section>
  );
}

export function StrategyProfilesSection({
  profiles,
  activatingId,
  onActivateProfile,
  embedded = false,
}: {
  profiles: StrategyProfile[];
  activatingId: string | null;
  onActivateProfile: (profileId: string) => Promise<boolean> | void;
  embedded?: boolean;
}) {
  const [pendingProfile, setPendingProfile] = useState<StrategyProfile | null>(null);

  const content = (
    <>
      {!profiles.length ? (
        <div className="flex h-[180px] flex-col items-center justify-center rounded-lg border border-dashed border-line bg-control/40 px-4 text-center">
          <ShieldCheck className="mb-2 h-6 w-6 text-muted/70" />
          <div className="text-xs font-medium text-ink">暂无已签发参数包</div>
          <p className="mt-1 max-w-[300px] text-[11.5px] text-muted">
            当优化会话通过准入门禁并完成 Holdout 盲测锁箱验证后，会自动签发带 SHA256 签名的候选参数包。
          </p>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line bg-control/50">
          <table className="w-full text-left text-xs">
            <thead className="bg-elevated/80 text-[11px] text-muted">
              <tr>
                <th className="whitespace-nowrap px-3 py-2 font-medium">参数包 ID</th>
                <th className="whitespace-nowrap px-3 py-2 font-medium">状态</th>
                <th className="whitespace-nowrap px-3 py-2 font-medium">核心 4 参数</th>
                <th className="whitespace-nowrap px-3 py-2 text-right font-medium">
                  盲测收益 / 回撤
                </th>
                <th className="whitespace-nowrap px-3 py-2 font-medium">签名</th>
                <th className="whitespace-nowrap px-3 py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line-subtle">
              {profiles.map((pf) => {
                const stMeta = PROFILE_STATUS_META[pf.status] ?? {
                  label: pf.status,
                  variant: "default" as const,
                };
                const shortId =
                  pf.profileId.length > 18
                    ? `${pf.profileId.slice(0, 8)}…${pf.profileId.slice(-6)}`
                    : pf.profileId;
                return (
                  <tr key={pf.profileId} className="hover:bg-hover/40">
                    <td
                      title={pf.profileId}
                      className="whitespace-nowrap px-3 py-2 font-mono text-ink"
                    >
                      {shortId}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2">
                      <Badge variant={pf.integrityOk === false ? "down" : stMeta.variant}>
                        {pf.integrityOk === false ? "校验异常" : stMeta.label}
                      </Badge>
                    </td>
                    <td className="num whitespace-nowrap px-3 py-2 text-[11px] text-muted">
                      DC={pf.params.dc_entry_period} · ADX={pf.params.adx_threshold} · SL=
                      {pf.params.init_sl_atr_mult} · TR={pf.params.trailing_atr_mult}
                    </td>
                    <td className="num whitespace-nowrap px-3 py-2 text-right text-ink">
                      {pf.holdoutSummary?.metrics?.totalReturnPct?.toFixed(2) ?? "--"}% /{" "}
                      {pf.holdoutSummary?.metrics?.maxDrawdownPct?.toFixed(2) ?? "--"}%
                    </td>
                    <td className="num whitespace-nowrap px-3 py-2 text-[11px] text-muted">
                      {pf.integrityOk === false ? (
                        <span className="text-down">校验失败</span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-up">
                          <CheckCircle2 className="h-3 w-3" /> {pf.sha256.slice(0, 8)}…
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-right">
                      {pf.status === "CANDIDATE" && pf.integrityOk !== false ? (
                        <Button
                          size="xs"
                          variant="secondary"
                          loading={activatingId === pf.profileId}
                          onClick={() => setPendingProfile(pf)}
                        >
                          激活为 S1 参数
                        </Button>
                      ) : pf.status === "ACTIVE" ? (
                        <span className="text-[11px] font-medium text-up">当前运行中</span>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <ConfirmActionDialog
        open={pendingProfile !== null}
        onOpenChange={(o) => !o && setPendingProfile(null)}
        tone="warn"
        title="激活候选参数包到交易引擎"
        description={
          <>
            强烈建议先在 <strong>模拟盘 / 测试网</strong>{" "}
            模式观察实盘退化监控至少 1~2 周，确认真实滑点与收益分布符合预期后，再上币安主网实盘。
          </>
        }
        summary={
          pendingProfile ? (
            <div className="space-y-1.5">
              <div className="font-mono font-medium text-ink">
                {pendingProfile.profileId}
              </div>
              <div className="num text-[11px] text-muted">
                DC={pendingProfile.params.dc_entry_period} · ADX=
                {pendingProfile.params.adx_threshold} · SL=
                {pendingProfile.params.init_sl_atr_mult} · TR=
                {pendingProfile.params.trailing_atr_mult}
              </div>
            </div>
          ) : undefined
        }
        confirmText="确认激活"
        loading={Boolean(pendingProfile && activatingId === pendingProfile.profileId)}
        onConfirm={() => {
          if (!pendingProfile) return;
          const pid = pendingProfile.profileId;
          void Promise.resolve(onActivateProfile(pid)).then((ok) => {
            if (ok !== false) setPendingProfile(null);
          });
        }}
      />
    </>
  );

  if (embedded) return content;

  return (
    <section className="rounded-lg border border-line bg-panel p-4">
      <div className="mb-3 flex items-center gap-2">
        <ShieldCheck className="h-4 w-4 text-up" />
        <h3 className="text-sm font-semibold text-ink">
          已签发策略参数包（SHA256 防篡改签名）
        </h3>
      </div>
      {content}
    </section>
  );
}

export function DriftAndHoldoutPanel({
  detail,
  profiles,
  drift,
  unsealing,
  activatingId,
  resettingDrift,
  onUnseal,
  onActivateProfile,
  onResetDrift,
}: {
  detail: OptimizerSessionDetail | null;
  profiles: StrategyProfile[];
  drift: DriftStatus | undefined;
  unsealing: boolean;
  activatingId: string | null;
  resettingDrift: boolean;
  onUnseal: () => Promise<boolean> | void;
  onActivateProfile: (profileId: string) => Promise<boolean> | void;
  onResetDrift: () => Promise<boolean> | void;
}) {
  return (
    <div className="space-y-4">
      <HoldoutVaultSection
        detail={detail}
        unsealing={unsealing}
        onUnseal={onUnseal}
      />
      <DriftMonitorSection
        drift={drift}
        resettingDrift={resettingDrift}
        onResetDrift={onResetDrift}
      />
      <StrategyProfilesSection
        profiles={profiles}
        activatingId={activatingId}
        onActivateProfile={onActivateProfile}
      />
    </div>
  );
}
