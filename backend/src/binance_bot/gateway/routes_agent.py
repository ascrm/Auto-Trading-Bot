"""全局只读量化对话 Agent REST 与 SSE 流式子路由。"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from binance_bot.config.schemas import (
    AgentChatMessageDTO,
    AgentChatReplyDTO,
    AgentChatRequest,
    AgentChatThreadDTO,
    CreateAgentThreadRequest,
    DeleteThreadResponseDTO,
    LinkSessionRequest,
    LinkSessionResponseDTO,
    PatchAgentThreadRequest,
)
from binance_bot.gateway.route_deps import ApiError, state_of
from binance_bot.optimizer.chat_agent import QuantChatAgent

agent_router = APIRouter(prefix="/agent")


@agent_router.get("/threads", response_model=list[AgentChatThreadDTO])
async def list_agent_threads(
    request: Request, limit: int = Query(30, ge=1, le=100)
) -> list[dict[str, Any]]:
    return await state_of(request).repo.list_chat_threads(limit=limit)


@agent_router.post("/threads", response_model=AgentChatThreadDTO)
async def create_agent_thread(body: CreateAgentThreadRequest, request: Request) -> dict[str, Any]:
    tid = f"chat_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    title = body.title.strip()[:60] or "新量化对话"
    ctx = body.context.model_dump(exclude_none=True)
    return await state_of(request).repo.create_chat_thread(thread_id=tid, title=title, context=ctx)


@agent_router.patch("/threads/{thread_id}", response_model=AgentChatThreadDTO)
async def patch_agent_thread(
    thread_id: str, body: PatchAgentThreadRequest, request: Request
) -> dict[str, Any]:
    repo = state_of(request).repo
    existing = await repo.get_chat_thread(thread_id)
    if existing is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    title = body.title.strip()[:60] if body.title is not None else None
    if title == "":
        raise ApiError(400, "INVALID_TITLE", "对话标题不能为空")
    ctx: dict[str, Any] | None = None
    if body.context is not None:
        ctx = {**(existing.get("context") or {}), **body.context.model_dump(exclude_none=True)}
    await repo.touch_chat_thread(thread_id, title=title, context=ctx)
    updated = await repo.get_chat_thread(thread_id)
    return updated or existing


@agent_router.post("/threads/{thread_id}/link-session", response_model=LinkSessionResponseDTO)
async def link_session_to_agent_thread(
    thread_id: str, body: LinkSessionRequest, request: Request
) -> dict[str, Any]:
    st = state_of(request)
    session_id = body.sessionId.strip()
    if not session_id:
        raise ApiError(400, "INVALID_SESSION_ID", "缺少 sessionId")
    if await st.repo.get_chat_thread(thread_id) is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    if await st.optimizer_manager.ledger.get_session_audit_summary(session_id) is None:
        raise ApiError(404, "SESSION_NOT_FOUND", f"未找到优化会话: {session_id}")
    return await st.repo.link_session_to_chat_thread(
        thread_id,
        session_id,
        append_card=body.appendCard,
        card_type=body.cardType.strip() or "session_linked",
        summary=body.summary.strip(),
    )


@agent_router.get("/threads/{thread_id}/messages", response_model=list[AgentChatMessageDTO])
async def list_agent_messages(
    thread_id: str, request: Request, limit: int = Query(80, ge=1, le=200)
) -> list[dict[str, Any]]:
    repo = state_of(request).repo
    if await repo.get_chat_thread(thread_id) is None:
        raise ApiError(404, "THREAD_NOT_FOUND", f"未找到对话线程: {thread_id}")
    return await repo.list_chat_messages(thread_id, limit=limit)


@agent_router.delete("/threads/{thread_id}", response_model=DeleteThreadResponseDTO)
async def delete_agent_thread(thread_id: str, request: Request) -> dict[str, Any]:
    ok = await state_of(request).repo.delete_chat_thread(thread_id)
    return {"deleted": ok, "threadId": thread_id}


@agent_router.post("/chat", response_model=AgentChatReplyDTO)
async def post_agent_chat(body: AgentChatRequest, request: Request) -> dict[str, Any]:
    message = body.message.strip()
    if not message:
        raise ApiError(400, "EMPTY_MESSAGE", "消息内容不能为空")
    thread_id = (body.threadId or "").strip() or None
    context = body.context.model_dump(exclude_none=True)
    st = state_of(request)
    agent = QuantChatAgent(st.repo, st.bus)
    try:
        return await agent.chat(thread_id=thread_id, message=message, context=context)
    except ValueError as exc:
        raise ApiError(400, "INVALID_CHAT_REQUEST", str(exc)) from exc


@agent_router.post("/chat/stream")
async def post_agent_chat_stream(body: AgentChatRequest, request: Request) -> StreamingResponse:
    message = body.message.strip()
    if not message:
        raise ApiError(400, "EMPTY_MESSAGE", "消息内容不能为空")
    thread_id = (body.threadId or "").strip() or None
    context = body.context.model_dump(exclude_none=True)
    st = state_of(request)
    agent = QuantChatAgent(st.repo, st.bus)

    async def event_gen():
        async for evt_name, evt_data in agent.stream_chat(
            thread_id=thread_id,
            message=message,
            context=context,
            is_disconnected=request.is_disconnected,
        ):
            payload = json.dumps(evt_data, ensure_ascii=False, default=str)
            yield f"event: {evt_name}\ndata: {payload}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
