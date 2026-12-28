"""REST 路由共享依赖与统一业务异常。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Request

from binance_bot.config.settings import load_config, load_env_settings


class ApiError(Exception):
    """统一业务异常，序列化为 {code, message, detail}。"""

    def __init__(
        self, status_code: int, code: str, message: str, detail: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = detail or {}


def state_of(request: Request) -> Any:
    return request.app.state


def repo_or_none(request: Request | None) -> Any:
    if request is None:
        return None
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    return getattr(state, "repo", None)


async def load_cfg(request: Request | None = None) -> Any:
    fallback = await asyncio.to_thread(load_config)
    repo = repo_or_none(request)
    if repo is not None:
        return await repo.ensure_bot_config_seeded(fallback)
    return fallback


async def load_env() -> Any:
    return await asyncio.to_thread(load_env_settings)


async def send_engine_cmd(
    request: Request, action: str, payload: dict[str, Any] | None = None, timeout: float = 8.0
) -> dict[str, Any]:
    try:
        reply = await state_of(request).bus.send_command(action, payload, timeout=timeout)
    except TimeoutError as exc:
        raise ApiError(504, "ENGINE_TIMEOUT", str(exc)) from exc
    if not reply.ok:
        raise ApiError(400, reply.error_code or "ENGINE_REJECTED", reply.error_message or "引擎拒绝请求")
    return reply.data
