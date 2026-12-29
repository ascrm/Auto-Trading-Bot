"""盲测锁箱（Holdout Vault）、物理数据切分与硬风控不变量守卫。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from binance_bot.config.settings import BotConfig
from binance_bot.data.market_store import TIMEFRAME_MS, MarketDataStore


class HoldoutVaultError(RuntimeError):
    """盲测锁箱违规访问或重复解封异常。"""


class RiskInvariantGuard:
    """硬风控红线锁：确保任何优化、压测与候选回放均无法削弱实盘安全护栏。"""

    LOCKED_LEVERAGE = 3
    LOCKED_RISK_PER_TRADE_PCT = 2.0
    LOCKED_MAX_NOTIONAL_RATIO = 0.8
    LOCKED_MAX_CONCURRENT_POSITIONS = 3
    LOCKED_DAILY_MAX_LOSS_PCT = 6.0
    LOCKED_MAX_DRAWDOWN_PCT = 20.0
    MIN_FEE_RATE = 0.0005
    MIN_SLIPPAGE_RATE = 0.0010
    LOCKED_SHORT_FUNDING_BLOCK_RATE = -0.002

    @classmethod
    def locked_dict(
        cls,
        base_cfg: BotConfig | None = None,
        slippage_rate: float | None = None,
    ) -> dict[str, Any]:
        eff_fee = (
            max(cls.MIN_FEE_RATE, float(base_cfg.fee_rate))
            if base_cfg is not None
            else cls.MIN_FEE_RATE
        )
        raw_slip = (
            slippage_rate
            if slippage_rate is not None
            else (float(base_cfg.slippage_rate) if base_cfg is not None else cls.MIN_SLIPPAGE_RATE)
        )
        eff_slip = max(cls.MIN_SLIPPAGE_RATE, float(raw_slip))
        return {
            "leverage": cls.LOCKED_LEVERAGE,
            "marginMode": "ISOLATED",
            "riskPerTradePct": cls.LOCKED_RISK_PER_TRADE_PCT,
            "maxNotionalEquityRatio": cls.LOCKED_MAX_NOTIONAL_RATIO,
            "maxConcurrentPositions": cls.LOCKED_MAX_CONCURRENT_POSITIONS,
            "dailyMaxLossPct": cls.LOCKED_DAILY_MAX_LOSS_PCT,
            "maxDrawdownPct": cls.LOCKED_MAX_DRAWDOWN_PCT,
            "feeRate": eff_fee,
            "minFeeRate": cls.MIN_FEE_RATE,
            "slippageRate": eff_slip,
            "minSlippageRate": cls.MIN_SLIPPAGE_RATE,
            "shortFundingBlockRate": cls.LOCKED_SHORT_FUNDING_BLOCK_RATE,
            "executionModel": "NEXT_BAR_OPEN",
        }

    @classmethod
    def enforce(cls, base_cfg: BotConfig, slippage_rate: float | None = None) -> BotConfig:
        """返回强制应用硬风控红线与悲观摩擦下界的配置副本。"""
        eff_fee = max(cls.MIN_FEE_RATE, float(base_cfg.fee_rate))
        raw_slip = float(base_cfg.slippage_rate) if slippage_rate is None else float(slippage_rate)
        eff_slip = max(cls.MIN_SLIPPAGE_RATE, raw_slip)
        return base_cfg.model_copy(
            update={
                "leverage": cls.LOCKED_LEVERAGE,
                "risk_per_trade_pct": min(cls.LOCKED_RISK_PER_TRADE_PCT, float(base_cfg.risk_per_trade_pct)),
                "max_notional_equity_ratio": min(
                    cls.LOCKED_MAX_NOTIONAL_RATIO, float(base_cfg.max_notional_equity_ratio)
                ),
                "max_concurrent_positions": min(
                    cls.LOCKED_MAX_CONCURRENT_POSITIONS, int(base_cfg.max_concurrent_positions)
                ),
                "daily_max_loss_pct": min(cls.LOCKED_DAILY_MAX_LOSS_PCT, float(base_cfg.daily_max_loss_pct)),
                "max_drawdown_pct": min(cls.LOCKED_MAX_DRAWDOWN_PCT, float(base_cfg.max_drawdown_pct)),
                "fee_rate": eff_fee,
                "slippage_rate": eff_slip,
            }
        )


@dataclass(frozen=True)
class DatasetSplitSpec:
    """Dev / Holdout 物理切分规格与不可变 SHA256 指纹。"""

    strategy: str
    symbols: tuple[str, ...]
    timeframe: str
    start_ms: int
    dev_end_ms: int
    holdout_end_ms: int
    warmup_ms: int
    dataset_fingerprint: str


class DatasetSplitter:
    """将总历史区间按时间严格切分为前 80% Dev 与后 20% Holdout 盲测锁箱。"""

    @staticmethod
    def compute_fingerprint(
        *,
        strategy: str,
        symbols: list[str] | tuple[str, ...],
        timeframe: str,
        start_ms: int,
        dev_end_ms: int,
        holdout_end_ms: int,
    ) -> str:
        payload = json.dumps(
            {
                "strategy": strategy,
                "symbols": sorted(str(s).upper() for s in symbols),
                "timeframe": timeframe,
                "start_ms": int(start_ms),
                "dev_end_ms": int(dev_end_ms),
                "holdout_end_ms": int(holdout_end_ms),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def split(
        cls,
        *,
        strategy: str,
        symbols: list[str],
        timeframe: str,
        start_ms: int,
        end_ms: int,
        holdout_ratio: float = 0.20,
        warmup_bars: int = 210,
    ) -> DatasetSplitSpec:
        if end_ms <= start_ms:
            raise ValueError("结束时间必须晚于起始时间")
        if not (0.10 <= holdout_ratio <= 0.40):
            raise ValueError("盲测集比例须在 10%~40% 之间")
        step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
        total_span = int(end_ms) - int(start_ms)
        if total_span < step_ms * (warmup_bars + 200):
            raise ValueError("历史数据区间过短，不足以切分 WFA 开发集与盲测集")

        raw_dev_end = int(start_ms) + int(total_span * (1.0 - holdout_ratio))
        dev_end_ms = (raw_dev_end // step_ms) * step_ms
        holdout_end_ms = (int(end_ms) // step_ms) * step_ms
        if holdout_end_ms <= dev_end_ms + step_ms * 48:
            raise ValueError("盲测区间过短，请扩大历史回溯月数")

        norm_symbols = tuple(sorted({str(s).strip().upper() for s in symbols if str(s).strip()}))
        if not norm_symbols:
            raise ValueError("优化标的池不能为空")

        fp = cls.compute_fingerprint(
            strategy=strategy,
            symbols=norm_symbols,
            timeframe=timeframe,
            start_ms=int(start_ms),
            dev_end_ms=dev_end_ms,
            holdout_end_ms=holdout_end_ms,
        )
        return DatasetSplitSpec(
            strategy=strategy,
            symbols=norm_symbols,
            timeframe=timeframe,
            start_ms=int(start_ms),
            dev_end_ms=dev_end_ms,
            holdout_end_ms=holdout_end_ms,
            warmup_ms=int(warmup_bars) * step_ms,
            dataset_fingerprint=fp,
        )


class VaultSealedMarketReader:
    """带硬时间截断的数据读取网关：DEV 模式下物理禁止读取 dev_end_ms 之后的任何记录。"""

    def __init__(
        self,
        store: MarketDataStore,
        dev_end_ms: int,
        mode: Literal["DEV", "HOLDOUT"] = "DEV",
    ) -> None:
        self._store = store
        self.dev_end_ms = int(dev_end_ms)
        self.mode: Literal["DEV", "HOLDOUT"] = mode

    def load_klines(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        market: str = "futures",
    ) -> list[dict[str, Any]]:
        eff_end = min(int(end_ms), self.dev_end_ms - 1) if self.mode == "DEV" else int(end_ms)
        if eff_end <= int(start_ms):
            return []
        rows = self._store.load_klines(symbol, timeframe, int(start_ms), eff_end, market=market)
        if self.mode == "DEV":
            step_ms = TIMEFRAME_MS.get(timeframe, 3_600_000)
            return [r for r in rows if int(r["ts"]) + step_ms <= self.dev_end_ms]
        return rows

    def load_derivatives(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        eff_end = min(int(end_ms), self.dev_end_ms - 1) if self.mode == "DEV" else int(end_ms)
        if eff_end <= int(start_ms):
            return [], [], []
        oi_hist, ratio_hist, fund_hist = self._store.load_derivatives(symbol, int(start_ms), eff_end)
        if self.mode == "DEV":
            return (
                [r for r in oi_hist if int(r["ts"]) < self.dev_end_ms],
                [r for r in ratio_hist if int(r["ts"]) < self.dev_end_ms],
                [r for r in fund_hist if int(r["ts"]) < self.dev_end_ms],
            )
        return oi_hist, ratio_hist, fund_hist

    def load_funding_rates(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        eff_end = min(int(end_ms), self.dev_end_ms - 1) if self.mode == "DEV" else int(end_ms)
        if eff_end <= int(start_ms):
            return []
        fund_hist = self._store.load_funding_rates(symbol, int(start_ms), eff_end)
        if self.mode == "DEV":
            return [r for r in fund_hist if int(r["ts"]) < self.dev_end_ms]
        return fund_hist


def check_holdout_overlap(
    start_a: int,
    end_a: int,
    start_b: int,
    end_b: int,
) -> float:
    """计算两个盲测区间的对称最大覆盖重叠率（防止拉长回溯期绕过盲测锁定）。"""
    span_a = max(1, int(end_a) - int(start_a))
    span_b = max(1, int(end_b) - int(start_b))
    inter = max(0, min(int(end_a), int(end_b)) - max(int(start_a), int(start_b)))
    return inter / min(span_a, span_b)
