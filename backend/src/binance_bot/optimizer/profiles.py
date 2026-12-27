"""版本化候选策略参数包签发、SHA256 防篡改校验与读取。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from binance_bot.config.settings import STRATEGY_PROFILES_DIR
from binance_bot.core.strategy import S1Params

_SAFE_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")


class ProfileTamperedError(RuntimeError):
    """策略参数包 SHA256 校验失败，怀疑被外部篡改。"""


def _canonical_hash(profile_body: dict[str, Any]) -> str:
    unsigned = {
        k: v
        for k, v in profile_body.items()
        if k not in ("sha256", "status", "activatedAtTs")
    }
    encoded = json.dumps(unsigned, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class StrategyProfileStore:
    """管理 data/strategy_profiles/{profile_id}.json 不可变参数包。"""

    def __init__(self, profiles_dir: Path | None = None) -> None:
        self.profiles_dir = profiles_dir or STRATEGY_PROFILES_DIR
        self.profiles_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, profile_id: str) -> Path:
        pid = str(profile_id or "").strip()
        if not _SAFE_PROFILE_ID_RE.match(pid):
            raise ValueError(f"非法的策略参数包 ID: {profile_id}")
        return self.profiles_dir / f"{pid}.json"

    def issue_candidate_profile(
        self,
        *,
        strategy: str,
        session_id: str,
        trial_id: str,
        s1_params: S1Params,
        oos_metrics: dict[str, Any],
        holdout_metrics: dict[str, Any],
        holdout_stress: dict[str, Any],
        dataset_fingerprint: str,
        assumed_slippage_rate: float = 0.0010,
    ) -> dict[str, Any]:
        ts = int(time.time() * 1000)
        profile_id = f"{strategy}_{time.strftime('%Y%m%d_%H%M%S', time.gmtime(ts / 1000))}_{uuid.uuid4().hex[:6]}"
        body: dict[str, Any] = {
            "profileId": profile_id,
            "strategy": strategy,
            "version": 1,
            "status": "CANDIDATE",
            "sessionId": session_id,
            "trialId": trial_id,
            "datasetFingerprint": dataset_fingerprint,
            "params": asdict(s1_params),
            "oosBaseline": {
                "expectancyR": float(oos_metrics.get("expectancyR") or 0.0),
                "stdR": float(oos_metrics.get("stdR") or 1.0),
                "profitFactor": float(oos_metrics.get("profitFactor") or 1.0),
                "winRatePct": float(oos_metrics.get("winRatePct") or 0.0),
                "maxConsecutiveLosses": int(oos_metrics.get("maxConsecutiveLosses") or 5),
                "oosMaxDrawdownPct": float(oos_metrics.get("maxDrawdownPct") or 0.0),
                "assumedSlippageRate": float(assumed_slippage_rate),
            },
            "holdoutSummary": {
                "metrics": holdout_metrics,
                "stress": holdout_stress,
            },
            "createdAtTs": ts,
            "activatedAtTs": None,
        }
        body["sha256"] = _canonical_hash(body)
        target = self._path(profile_id)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return body

    def load_and_verify_profile(self, profile_id: str) -> dict[str, Any]:
        target = self._path(profile_id)
        if not target.exists():
            raise FileNotFoundError(f"未找到策略参数包: {profile_id}")
        data = json.loads(target.read_text(encoding="utf-8"))
        expected = str(data.get("sha256") or "")
        actual = _canonical_hash(data)
        if not expected or expected != actual:
            raise ProfileTamperedError(
                f"参数包 {profile_id} SHA256 校验不匹配（预期 {expected[:12]}...，实际 {actual[:12]}...）"
            )
        return data

    def list_profiles(self, active_profile_id: str | None = None) -> list[dict[str, Any]]:
        if not self.profiles_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        for path in sorted(self.profiles_dir.glob("*.json"), reverse=True):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                pid = str(raw.get("profileId") or path.stem)
                expected = str(raw.get("sha256") or "")
                actual = _canonical_hash(raw)
                integrity_ok = bool(expected) and expected == actual
                status = "TAMPERED" if not integrity_ok else ("ACTIVE" if pid == active_profile_id else str(raw.get("status") or "CANDIDATE"))
                items.append({**raw, "status": status, "integrityOk": integrity_ok})
            except (OSError, ValueError, TypeError):
                continue
        items.sort(key=lambda x: int(x.get("createdAtTs") or 0), reverse=True)
        return items

    def mark_profile_active(self, profile_id: str) -> dict[str, Any]:
        data = self.load_and_verify_profile(profile_id)
        data["status"] = "ACTIVE"
        data["activatedAtTs"] = int(time.time() * 1000)
        target = self._path(profile_id)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return data
