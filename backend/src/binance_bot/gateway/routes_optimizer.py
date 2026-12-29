"""AI 防过拟合优化器、盲测锁箱、参数包与退化监控 REST 子路由。"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Query, Request

from binance_bot.bus.base import SNAP_ACCOUNT, SNAP_DRIFT
from binance_bot.config.schemas import (
    ActivateProfileResponseDTO,
    CancelOptimizerSessionResponse,
    CreateOptimizerSessionRequest,
    CreateOptimizerSessionResponse,
    DeleteOptimizerSessionResponse,
    DriftStatusDTO,
    OptimizerMetaResponseDTO,
    OptimizerSessionDetailDTO,
    OptimizerSessionSummaryDTO,
    StrategyProfileDTO,
    UnsealHoldoutResponseDTO,
)
from binance_bot.gateway.route_deps import ApiError, load_cfg, send_engine_cmd, state_of
from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.vault import HoldoutVaultError, RiskInvariantGuard

optimizer_router = APIRouter(prefix="/optimizer")


@optimizer_router.post("/sessions", response_model=CreateOptimizerSessionResponse)
async def create_optimizer_session(
    body: CreateOptimizerSessionRequest, request: Request
) -> dict[str, Any]:
    st = state_of(request)
    cfg = await load_cfg(request)
    try:
        return await st.optimizer_manager.start_session(body.model_dump(exclude_none=True), cfg)
    except ValueError as exc:
        raise ApiError(400, "INVALID_OPTIMIZER_PARAMS", str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise ApiError(500, "OPTIMIZER_START_FAILED", f"启动优化会话失败: {exc}") from exc


@optimizer_router.get("/meta", response_model=OptimizerMetaResponseDTO)
async def get_optimizer_meta(request: Request) -> dict[str, Any]:
    st = state_of(request)
    cfg = await load_cfg(request)
    return await st.optimizer_manager.get_meta(cfg)


@optimizer_router.get("/sessions", response_model=list[OptimizerSessionSummaryDTO])
async def list_optimizer_sessions(
    request: Request, limit: int = Query(30, ge=1, le=100)
) -> list[dict[str, Any]]:
    mgr = state_of(request).optimizer_manager
    rows = await mgr.ledger.list_sessions(limit=limit)
    for row in rows:
        row["liveProgress"] = mgr.get_live_progress(str(row["sessionId"]))
    return rows


@optimizer_router.get("/sessions/{session_id}", response_model=OptimizerSessionDetailDTO)
async def get_optimizer_session_detail(session_id: str, request: Request) -> dict[str, Any]:
    st = state_of(request)
    mgr = st.optimizer_manager
    detail = await mgr.ledger.get_session_detail(session_id)
    if detail is None:
        raise ApiError(404, "SESSION_NOT_FOUND", f"未找到优化会话: {session_id}")
    cfg = await load_cfg(request)
    active_params, _ = await mgr.resolve_active_s1_params(cfg)
    detail["liveProgress"] = mgr.get_live_progress(session_id)
    detail["activeS1Params"] = active_params
    sess_locked = (detail.get("config") or {}).get("lockedRisk")
    detail["lockedRiskInvariants"] = (
        sess_locked if isinstance(sess_locked, dict) and sess_locked else RiskInvariantGuard.locked_dict(cfg)
    )
    return detail


@optimizer_router.post(
    "/sessions/{session_id}/cancel", response_model=CancelOptimizerSessionResponse
)
async def cancel_optimizer_session(session_id: str, request: Request) -> dict[str, Any]:
    ok = await state_of(request).optimizer_manager.cancel_session(session_id)
    return {"canceled": ok, "sessionId": session_id}


@optimizer_router.delete(
    "/sessions/{session_id}", response_model=DeleteOptimizerSessionResponse
)
async def delete_optimizer_session(session_id: str, request: Request) -> dict[str, Any]:
    try:
        deleted = await state_of(request).optimizer_manager.delete_session(session_id)
    except ValueError as exc:
        raise ApiError(400, "SESSION_DELETE_FORBIDDEN", str(exc)) from exc
    if not deleted:
        raise ApiError(404, "SESSION_NOT_FOUND", f"未找到优化会话: {session_id}")
    return {"deleted": True, "sessionId": session_id}


@optimizer_router.post(
    "/sessions/{session_id}/unseal-holdout", response_model=UnsealHoldoutResponseDTO
)
async def unseal_optimizer_holdout(session_id: str, request: Request) -> dict[str, Any]:
    st = state_of(request)
    cfg = await load_cfg(request)
    try:
        return await st.optimizer_manager.unseal_holdout(session_id, cfg)
    except HoldoutVaultError as exc:
        raise ApiError(403, "HOLDOUT_VAULT_LOCKED", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_UNSEAL_REQUEST", str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise ApiError(500, "HOLDOUT_UNSEAL_FAILED", f"盲测解封失败: {exc}") from exc


@optimizer_router.get("/profiles", response_model=list[StrategyProfileDTO])
async def list_strategy_profiles(request: Request) -> list[dict[str, Any]]:
    st = state_of(request)
    cfg = await load_cfg(request)
    store = StrategyProfileStore(st.repo)
    return await store.list_profiles(cfg.active_s1_profile_id)


@optimizer_router.post(
    "/profiles/{profile_id}/activate", response_model=ActivateProfileResponseDTO
)
async def activate_strategy_profile(profile_id: str, request: Request) -> dict[str, Any]:
    st = state_of(request)
    store = StrategyProfileStore(st.repo)
    try:
        await store.load_and_verify_profile(profile_id)
    except FileNotFoundError as exc:
        raise ApiError(404, "PROFILE_NOT_FOUND", str(exc)) from exc
    except ProfileTamperedError as exc:
        raise ApiError(403, "PROFILE_TAMPERED", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(400, "INVALID_PROFILE_ID", str(exc)) from exc

    cfg = await load_cfg(request)
    snap = await st.bus.get_snapshot(SNAP_ACCOUNT)
    active_s1 = [
        p
        for p in ((snap or {}).get("positions") or [])
        if str(p.get("strategy") or "") == "s1_donchian"
    ]
    if not active_s1:
        pos_db = await st.repo.get_positions(cfg.mode)
        active_s1 = [
            p for p in pos_db.values() if str(p.get("strategy") or "") == "s1_donchian"
        ]
    if active_s1:
        raise ApiError(
            400,
            "ACTIVE_S1_POSITIONS_EXIST",
            "当前存在活跃 S1 持仓，请先平仓后再切换策略参数包以免影响在途追踪参数",
        )

    doc = await store.mark_profile_active(profile_id)
    updated = cfg.model_copy(update={"active_s1_profile_id": profile_id})
    await st.repo.save_bot_config(updated, source="activate_profile")

    engine_synced = True
    sync_warning = ""
    try:
        reply = await st.bus.send_command(
            "ACTIVATE_PROFILE", {"profileId": profile_id, "persisted": True}, timeout=6.0
        )
        if not reply.ok:
            engine_synced = False
            sync_warning = reply.error_message
    except (TimeoutError, OSError, RuntimeError) as exc:
        engine_synced = False
        sync_warning = f"参数包已写入配置，但未实时通知交易引擎: {exc}"

    return {
        "profile": doc,
        "engineSynced": engine_synced,
        "syncWarning": sync_warning,
    }


@optimizer_router.get("/drift", response_model=DriftStatusDTO)
async def get_drift_status(request: Request) -> dict[str, Any]:
    st = state_of(request)
    snap = await st.bus.get_snapshot(SNAP_DRIFT)
    if snap is not None:
        return snap
    cfg = await load_cfg(request)
    saved = await st.repo.get_state(f"drift_state:{cfg.mode.upper()}:s1_donchian")
    if isinstance(saved, dict):
        return saved
    return {
        "level": "NORMAL",
        "riskScale": 1.0,
        "strategy": "s1_donchian",
        "mode": cfg.mode.upper(),
        "triggers": [],
        "metrics": {},
        "baseline": {},
        "updatedAtTs": int(time.time() * 1000),
    }


@optimizer_router.post("/drift/reset", response_model=DriftStatusDTO)
async def reset_drift_status(request: Request) -> dict[str, Any]:
    return await send_engine_cmd(request, "RESET_DRIFT", {}, timeout=8.0)
