"""版本化候选策略参数包：以 SQLite strategy_profiles 表为单一事实源，保留 SHA256 防篡改验签与旧 JSON 一次性迁移。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from binance_bot.config.settings import STRATEGY_PROFILES_DIR
from binance_bot.core.strategy import S1Params
from binance_bot.data.repository import TradingRepository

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


def _canonical_bytes(profile_body: dict[str, Any]) -> bytes:
    unsigned = {
        k: v
        for k, v in profile_body.items()
        if k not in ("sha256", "status", "activatedAtTs")
    }
    return json.dumps(unsigned, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sign_profile(profile_body: dict[str, Any], secret: bytes) -> str:
    digest = hmac.new(secret, _canonical_bytes(profile_body), hashlib.sha256).hexdigest()
    return f"hmac:{digest}"


def _verify_profile_sig(profile_body: dict[str, Any], stored_sig: str, secret: bytes) -> bool:
    if not stored_sig:
        return False
    if stored_sig.startswith("hmac:"):
        expected = _sign_profile(profile_body, secret)
        return hmac.compare_digest(stored_sig, expected)
    # 兼容历史无前缀 SHA256 参数包记录
    return hmac.compare_digest(stored_sig, _canonical_hash(profile_body))


def _load_or_create_hmac_secret(secret_path: Path) -> bytes:
    env_secret = (os.getenv("PROFILE_SIGNING_SECRET") or "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    if secret_path.exists():
        raw = secret_path.read_text(encoding="utf-8").strip()
        if raw:
            return raw.encode("utf-8")
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    secret_path.write_text(generated, encoding="utf-8")
    return generated.encode("utf-8")


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _row_to_profile(row: Any) -> dict[str, Any]:
    return {
        "profileId": str(row["profile_id"]),
        "strategy": str(row["strategy"]),
        "version": int(row["version"]),
        "status": str(row["status"]),
        "sessionId": str(row["session_id"]),
        "trialId": str(row["trial_id"]),
        "datasetFingerprint": str(row["dataset_fingerprint"]),
        "params": _loads(row["params_json"], {}),
        "oosBaseline": _loads(row["oos_baseline_json"], {}),
        "holdoutSummary": _loads(row["holdout_summary_json"], {}),
        "sha256": str(row["sha256"]),
        "createdAtTs": int(row["created_at_ms"]),
        "activatedAtTs": int(row["activated_at_ms"]) if row["activated_at_ms"] else None,
    }


class StrategyProfileStore:
    """基于 SQLite strategy_profiles 表的不可变候选参数包仓库。"""

    def __init__(
        self,
        repo: TradingRepository,
        legacy_dir: Path | None = None,
    ) -> None:
        self.repo = repo
        self.legacy_dir = legacy_dir or STRATEGY_PROFILES_DIR
        self._legacy_imported = False
        self._hmac_secret: bytes | None = None

    async def _get_hmac_secret(self) -> bytes:
        if self._hmac_secret is None:
            key_path = self.repo.db_path.parent / ".profile_hmac.key"
            self._hmac_secret = await asyncio.to_thread(_load_or_create_hmac_secret, key_path)
        return self._hmac_secret

    @staticmethod
    def _validate_id(profile_id: str) -> str:
        pid = str(profile_id or "").strip()
        if not _SAFE_PROFILE_ID_RE.match(pid):
            raise ValueError(f"非法的策略参数包 ID: {profile_id}")
        return pid

    async def _import_legacy_json_once(self) -> None:
        """首次访问时把遗留的 data/strategy_profiles/*.json 单向幂等导入 SQLite。"""
        if self._legacy_imported:
            return
        self._legacy_imported = True

        def _read_legacy_files() -> list[tuple[str, dict[str, Any]]]:
            if not self.legacy_dir.exists():
                return []
            loaded: list[tuple[str, dict[str, Any]]] = []
            for path in sorted(self.legacy_dir.glob("*.json")):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    pid = self._validate_id(str(raw.get("profileId") or path.stem))
                except (OSError, ValueError, TypeError):
                    continue
                loaded.append((pid, raw))
            return loaded

        records = await asyncio.to_thread(_read_legacy_files)
        if not records:
            return
        async with self.repo._write_scope() as conn:
            for pid, raw in records:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO strategy_profiles (
                        profile_id, strategy, version, status, session_id, trial_id,
                        dataset_fingerprint, params_json, oos_baseline_json,
                        holdout_summary_json, sha256, created_at_ms, activated_at_ms
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        str(raw.get("strategy") or "s1_donchian"),
                        int(raw.get("version") or 1),
                        str(raw.get("status") or "CANDIDATE"),
                        str(raw.get("sessionId") or ""),
                        str(raw.get("trialId") or ""),
                        str(raw.get("datasetFingerprint") or ""),
                        json.dumps(raw.get("params") or {}, ensure_ascii=False),
                        json.dumps(raw.get("oosBaseline") or {}, ensure_ascii=False),
                        json.dumps(raw.get("holdoutSummary") or {}, ensure_ascii=False),
                        str(raw.get("sha256") or ""),
                        int(raw.get("createdAtTs") or int(time.time() * 1000)),
                        int(raw["activatedAtTs"]) if raw.get("activatedAtTs") else None,
                    ),
                )

    async def issue_candidate_profile(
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
        timeframe: str = "1h",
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
                "timeframe": str(timeframe or "1h"),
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
        secret = await self._get_hmac_secret()
        body["sha256"] = _sign_profile(body, secret)
        async with self.repo._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO strategy_profiles (
                    profile_id, strategy, version, status, session_id, trial_id,
                    dataset_fingerprint, params_json, oos_baseline_json,
                    holdout_summary_json, sha256, created_at_ms, activated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    strategy,
                    1,
                    "CANDIDATE",
                    session_id,
                    trial_id,
                    dataset_fingerprint,
                    json.dumps(body["params"], ensure_ascii=False),
                    json.dumps(body["oosBaseline"], ensure_ascii=False),
                    json.dumps(body["holdoutSummary"], ensure_ascii=False),
                    body["sha256"],
                    ts,
                    None,
                ),
            )
        return body

    async def load_and_verify_profile(self, profile_id: str) -> dict[str, Any]:
        pid = self._validate_id(profile_id)
        await self._import_legacy_json_once()
        conn = self.repo._require_conn()
        cur = await conn.execute(
            "SELECT * FROM strategy_profiles WHERE profile_id = ?",
            (pid,),
        )
        row = await cur.fetchone()
        if row is None:
            raise FileNotFoundError(f"未找到策略参数包: {pid}")
        data = _row_to_profile(row)
        expected = str(data.get("sha256") or "")
        secret = await self._get_hmac_secret()
        if not _verify_profile_sig(data, expected, secret):
            raise ProfileTamperedError(
                f"参数包 {pid} 完整性签名校验不匹配（预期 {expected[:12]}...）"
            )
        return data

    async def list_profiles(self, active_profile_id: str | None = None) -> list[dict[str, Any]]:
        await self._import_legacy_json_once()
        secret = await self._get_hmac_secret()
        conn = self.repo._require_conn()
        cur = await conn.execute(
            "SELECT * FROM strategy_profiles ORDER BY created_at_ms DESC"
        )
        items: list[dict[str, Any]] = []
        for row in await cur.fetchall():
            raw = _row_to_profile(row)
            pid = str(raw["profileId"])
            expected = str(raw.get("sha256") or "")
            integrity_ok = _verify_profile_sig(raw, expected, secret)
            status = (
                "TAMPERED"
                if not integrity_ok
                else ("ACTIVE" if pid == active_profile_id else str(raw.get("status") or "CANDIDATE"))
            )
            items.append({**raw, "status": status, "integrityOk": integrity_ok})
        return items

    async def mark_profile_active(self, profile_id: str) -> dict[str, Any]:
        data = await self.load_and_verify_profile(profile_id)
        ts = int(time.time() * 1000)
        pid = data["profileId"]
        strategy = str(data.get("strategy") or "s1_donchian")
        async with self.repo._write_scope() as conn:
            await conn.execute(
                "UPDATE strategy_profiles SET status = 'CANDIDATE' WHERE strategy = ? AND status = 'ACTIVE' AND profile_id != ?",
                (strategy, pid),
            )
            await conn.execute(
                "UPDATE strategy_profiles SET status = 'ACTIVE', activated_at_ms = ? WHERE profile_id = ?",
                (ts, pid),
            )
        data["status"] = "ACTIVE"
        data["activatedAtTs"] = ts
        return data

    async def export_profile_json(self, profile_id: str, dest: Path) -> Path:
        """按需导出已验签的参数包 JSON 快照（不在日常流程自动落盘）。"""
        data = await self.load_and_verify_profile(profile_id)

        def _write() -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, dest)

        await asyncio.to_thread(_write)
        return dest
