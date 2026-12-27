import { useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, Lock, RotateCcw, ShieldCheck, Unlock } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type {
  DriftStatus,
  OptimizerHoldoutAudit,
  OptimizerSessionDetail,
  StrategyProfile,
} from "@/types/optimizer";
import { cn } from "@/utils/cn";
import { formatFullTime } from "@/utils/format";

const DRIFT_LEVEL_META: Record<string, { label: string; variant: "up" | "warn" | "down" }> = {
  NORMAL: { label: "L0 正常", variant: "up" },
  WARN: { label: "L1 预警", variant: "warn" },
  REDUCED_RISK: { label: "L2 降仓 0.5x", variant: "warn" },
  PAUSED: { label: "L3 已停策略", variant: "down" },
};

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
  onUnseal: () => void;
  onActivateProfile: (profileId: string) => void;
  onResetDrift: () => void;
}) {
  const [confirmUnsealOpen, setConfirmUnsealOpen] = useState(false);
  const [pendingProfile, setPendingProfile] = useState<StrategyProfile | null>(null);

  const audit: OptimizerHoldoutAudit | null = detail?.holdoutAudit ?? null;
  const canUnseal = detail?.status === "GATE_PASSED" && audit?.status === "SEALED";
  const oosM = detail?.bestTrial?.oosMetrics;
  const hoM = audit?.holdoutMetrics;
  const hoS = audit?.holdoutStress;

  const driftMeta = DRIFT_LEVEL_META[String(drift?.level ?? "NORMAL")] ?? {
    label: String(drift?.level ?? "NORMAL"),
    variant: "up" as const,
  };

  return (
    <div className="space-y-4">
      {/* 盲测锁箱 Holdout Vault */}
      <section className="rounded-md border border-line bg-panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            {audit?.status === "CONSUMED" ? (
              <Unlock className="h-4 w-4 text-warn" />
            ) : (
              <Lock className="h-4 w-4 text-accent-soft" />
            )}
            <h3 className="text-sm font-semibold text-ink">Holdout Vault 绝密盲测锁箱（末尾 20% 物理隔离）</h3>
            <Badge variant={audit?.status === "CONSUMED" ? (audit.passed ? "up" : "down") : "default"}>
              {audit?.status === "CONSUMED"
                ? audit.passed
                  ? "已解封 · 盲测通过"
                  : "已解封 · 盲测淘汰"
                : "SEALED 已密封"}
            </Badge>
          </div>
          {canUnseal ? (
            <Button size="sm" variant="warn" loading={unsealing} onClick={() => setConfirmUnsealOpen(true)}>
              <Unlock className="h-3.5 w-3.5" /> 一次性解封盲测验证
            </Button>
          ) : null}
        </div>

        {audit ? (
          <div className="mt-3 space-y-3">
            <div className="num text-[11px] text-muted">
              数据集指纹 SHA256：{audit.datasetFingerprint} · 盲测窗：{formatFullTime(audit.devEndMs)} ~{" "}
              {formatFullTime(audit.holdoutEndMs)}
              {audit.unsealedAtTs ? ` · 解封于 ${formatFullTime(audit.unsealedAtTs)}` : ""}
            </div>

            {audit.status === "CONSUMED" ? (
              <div className="overflow-x-auto rounded border border-line/70">
                <table className="w-full text-left text-xs">
                  <thead className="bg-elevated text-muted">
                    <tr>
                      <th className="px-3 py-2 font-medium">指标</th>
                      <th className="px-3 py-2 font-medium">Dev WFA 样本外预期</th>
                      <th className="px-3 py-2 font-medium">Holdout 盲测真实表现</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line-subtle num">
                    <tr>
                      <td className="px-3 py-2 font-sans text-muted">净收益率</td>
                      <td className="px-3 py-2">{oosM?.totalReturnPct?.toFixed(2) ?? "--"}%</td>
                      <td className={cn("px-3 py-2 font-semibold", (hoM?.totalReturnPct ?? 0) > 0 ? "text-up" : "text-down")}>
                        {hoM?.totalReturnPct?.toFixed(2) ?? "--"}%
                      </td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 font-sans text-muted">最大回撤</td>
                      <td className="px-3 py-2">{oosM?.maxDrawdownPct?.toFixed(2) ?? "--"}%</td>
                      <td className={cn("px-3 py-2 font-semibold", (hoM?.maxDrawdownPct ?? 100) <= 18 ? "text-up" : "text-down")}>
                        {hoM?.maxDrawdownPct?.toFixed(2) ?? "--"}%
                      </td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 font-sans text-muted">Profit Factor</td>
                      <td className="px-3 py-2">{oosM?.profitFactor?.toFixed(2) ?? "--"}</td>
                      <td className="px-3 py-2">{hoM?.profitFactor?.toFixed(2) ?? "--"}</td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 font-sans text-muted">2x 滑点压测收益</td>
                      <td className="px-3 py-2">{detail?.bestTrial?.stress?.doubleSlippageReturnPct?.toFixed(2) ?? "--"}%</td>
                      <td className="px-3 py-2">{hoS?.doubleSlippageReturnPct?.toFixed(2) ?? "--"}%</td>
                    </tr>
                    <tr>
                      <td className="px-3 py-2 font-sans text-muted">剔除前5%暴利收益</td>
                      <td className="px-3 py-2">{detail?.bestTrial?.stress?.withoutTop5PctTradesReturnPct?.toFixed(2) ?? "--"}%</td>
                      <td className="px-3 py-2">{hoS?.withoutTop5PctTradesReturnPct?.toFixed(2) ?? "--"}%</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-xs text-muted">
                在多轮 WFA 搜索与 AI 诊断期间，底层代码已硬截断任何对 {formatFullTime(audit.devEndMs)} 之后数据的读取。仅在准入门禁全部通过后，允许人工一次性解封验证。
              </p>
            )}

            {audit.rejectReasons?.length ? (
              <div className="rounded border border-down/40 bg-down/10 p-2.5 text-xs text-down">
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
      </section>

      {/* 实盘退化监控 PerformanceDriftMonitor */}
      <section className="rounded-md border border-line bg-panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-accent-soft" />
            <h3 className="text-sm font-semibold text-ink">实盘退化监控（实盘 vs 样本外预期）</h3>
            <Badge variant={driftMeta.variant}>{driftMeta.label}</Badge>
            <span className="num text-xs text-muted">
              当前风险倍率：<strong>{(drift?.riskScale ?? 1).toFixed(1)}x</strong>
            </span>
          </div>
          {drift && drift.level !== "NORMAL" ? (
            <Button size="xs" variant="outline" loading={resettingDrift} onClick={onResetDrift}>
              <RotateCcw className="h-3 w-3" /> 复盘后重置为 NORMAL
            </Button>
          ) : null}
        </div>

        <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded border border-line/70 bg-elevated/40 p-2.5">
            <div className="text-[11px] text-muted">近 20 笔 PF（基线 {drift?.metrics?.baselinePf?.toFixed(2) ?? "--"}）</div>
            <div className="num mt-1 text-base font-semibold text-ink">
              {drift?.metrics?.rolling20Pf !== null && drift?.metrics?.rolling20Pf !== undefined
                ? drift.metrics.rolling20Pf.toFixed(2)
                : "--"}
            </div>
          </div>
          <div className="rounded border border-line/70 bg-elevated/40 p-2.5">
            <div className="text-[11px] text-muted">
              实盘滑点（基线 {((drift?.metrics?.baselineSlippageRate ?? 0.001) * 100).toFixed(2)}%）
            </div>
            <div className="num mt-1 text-base font-semibold text-ink">
              {((drift?.metrics?.avgSlippageRate ?? 0) * 100).toFixed(3)}%
            </div>
          </div>
          <div className="rounded border border-line/70 bg-elevated/40 p-2.5">
            <div className="text-[11px] text-muted">
              当前连亏（基线 MCL {drift?.metrics?.baselineMaxConsecLosses ?? "--"}）
            </div>
            <div className="num mt-1 text-base font-semibold text-ink">
              {drift?.metrics?.consecutiveLosses ?? 0} 笔
            </div>
          </div>
          <div className="rounded border border-line/70 bg-elevated/40 p-2.5">
            <div className="text-[11px] text-muted">Page-Hinkley 负偏离（L2 ≥ 4.5）</div>
            <div className="num mt-1 text-base font-semibold text-ink">
              {drift?.metrics?.pageHinkleyScore?.toFixed(2) ?? "0.00"}
            </div>
          </div>
        </div>

        {drift?.triggers?.length ? (
          <ul className="mt-3 list-inside list-disc space-y-0.5 text-xs text-warn">
            {drift.triggers.map((t, idx) => (
              <li key={idx}>{t}</li>
            ))}
          </ul>
        ) : null}
      </section>

      {/* 版本化候选策略参数包 */}
      <section className="rounded-md border border-line bg-panel p-4">
        <div className="mb-3 flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-up" />
          <h3 className="text-sm font-semibold text-ink">已签发策略参数包（SHA256 防篡改签名）</h3>
        </div>
        {!profiles.length ? (
          <div className="text-xs text-muted">暂无通过盲测锁箱验证的候选参数包。</div>
        ) : (
          <div className="overflow-x-auto rounded border border-line/70">
            <table className="w-full text-left text-xs">
              <thead className="bg-elevated text-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">参数包 ID</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium">核心 4 参数</th>
                  <th className="px-3 py-2 font-medium">盲测收益/回撤</th>
                  <th className="px-3 py-2 font-medium">签名</th>
                  <th className="px-3 py-2 font-medium">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line-subtle">
                {profiles.map((pf) => (
                  <tr key={pf.profileId}>
                    <td className="px-3 py-2 font-mono text-ink">{pf.profileId}</td>
                    <td className="px-3 py-2">
                      <Badge
                        variant={
                          pf.status === "ACTIVE"
                            ? "up"
                            : pf.status === "TAMPERED"
                              ? "down"
                              : "default"
                        }
                      >
                        {pf.status}
                      </Badge>
                    </td>
                    <td className="num px-3 py-2 text-[11px] text-muted">
                      DC={pf.params.dc_entry_period} · ADX={pf.params.adx_threshold} · SL={pf.params.init_sl_atr_mult} · TR={pf.params.trailing_atr_mult}
                    </td>
                    <td className="num px-3 py-2">
                      {pf.holdoutSummary?.metrics?.totalReturnPct?.toFixed(2) ?? "--"}% /{" "}
                      {pf.holdoutSummary?.metrics?.maxDrawdownPct?.toFixed(2) ?? "--"}%
                    </td>
                    <td className="num px-3 py-2 text-[11px] text-muted">
                      {pf.integrityOk === false ? (
                        <span className="text-down">校验失败</span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-up">
                          <CheckCircle2 className="h-3 w-3" /> {pf.sha256.slice(0, 8)}…
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2">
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
                        <span className="text-[11px] text-up">当前运行中</span>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <Dialog open={confirmUnsealOpen} onOpenChange={setConfirmUnsealOpen}>
        <DialogContent className="w-[min(92vw,460px)]">
          <DialogHeader>
            <DialogTitle>确认一次性解封盲测锁箱？</DialogTitle>
            <DialogDescription>
              同一数据集指纹全局仅允许解封 <strong>1 次</strong>。解封后无论通过与否，该盲测时间区间都将被永久标记为 CONSUMED，禁止二次用于新会话验证。
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" size="sm" onClick={() => setConfirmUnsealOpen(false)}>
              取消
            </Button>
            <Button
              variant="warn"
              size="sm"
              loading={unsealing}
              onClick={() => {
                setConfirmUnsealOpen(false);
                onUnseal();
              }}
            >
              确认解封验证
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={pendingProfile !== null} onOpenChange={(o) => !o && setPendingProfile(null)}>
        <DialogContent className="w-[min(92vw,480px)]">
          <DialogHeader>
            <DialogTitle>激活候选参数包到交易引擎</DialogTitle>
            <DialogDescription>
              强烈建议先在 <strong>PAPER / TESTNET</strong> 模式观察实盘退化监控至少 1~2 周，确认真实滑点与收益分布符合预期后，再上币安主网实盘。
            </DialogDescription>
          </DialogHeader>
          <div className="mt-3 rounded border border-line bg-elevated/50 p-3 font-mono text-xs text-ink">
            {pendingProfile?.profileId}
          </div>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="outline" size="sm" onClick={() => setPendingProfile(null)}>
              取消
            </Button>
            <Button
              size="sm"
              loading={Boolean(pendingProfile && activatingId === pendingProfile.profileId)}
              onClick={() => {
                if (!pendingProfile) return;
                const pid = pendingProfile.profileId;
                setPendingProfile(null);
                onActivateProfile(pid);
              }}
            >
              确认激活
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
