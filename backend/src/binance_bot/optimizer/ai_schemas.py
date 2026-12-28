"""AI 优化诊断强制输出 Pydantic v2 Schema（extra=forbid 杜绝幻觉字段）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceRef(StrictModel):
    ref_id: str = Field(..., pattern=r"^E\d+$")
    ref_type: Literal[
        "OOS_METRIC",
        "REGIME_STAT",
        "SYMBOL_STAT",
        "TRADE_ID",
        "NEIGHBORHOOD",
        "STRESS_TEST",
    ]
    trial_id: str = Field(..., min_length=1, max_length=80)
    trade_id: str | None = Field(default=None, max_length=120)
    metric_or_field: str = Field(..., min_length=1, max_length=80)
    observed_value: float | int | str


class LossAttributionItem(StrictModel):
    root_cause: str = Field(..., min_length=10, max_length=500)
    affected_regime_or_symbol: str = Field(..., min_length=1, max_length=80)
    loss_share_pct: float = Field(..., ge=0.0, le=100.0)
    supporting_evidence_ids: list[str] = Field(..., min_length=1)


class SearchSpaceAdjustmentItem(StrictModel):
    param_name: str = Field(..., min_length=1, max_length=60)
    new_min: float
    new_max: float
    hypothesis: str = Field(..., min_length=15, max_length=800)
    supporting_evidence_ids: list[str] = Field(..., min_length=1)


class AIOptimizationDecision(StrictModel):
    round_id: int = Field(..., ge=0)
    action: Literal["REFINE_SEARCH_SPACE", "STOP_AND_PROMOTE", "STOP_NO_EDGE"]
    diagnosis_summary: str = Field(..., min_length=20, max_length=1500)
    overfitting_risk_score: float = Field(..., ge=0.0, le=1.0)
    overfitting_signals: list[str] = Field(default_factory=list, max_length=12)
    loss_attribution: list[LossAttributionItem] = Field(..., min_length=1, max_length=6)
    evidence_refs: list[EvidenceRef] = Field(..., min_length=2, max_length=40)
    search_space_adjustment: list[SearchSpaceAdjustmentItem] = Field(default_factory=list, max_length=4)
    stop_reason: str | None = Field(default=None, max_length=600)
