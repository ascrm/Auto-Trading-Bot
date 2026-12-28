"""AI 量化对话线程与消息持久化 Mixin。"""

from __future__ import annotations

import json
from typing import Any

from binance_bot.data.base_repo import BaseSQLiteRepository, _now_ms


class ChatRepositoryMixin(BaseSQLiteRepository):
    """封装 agent_chat_threads 与 agent_chat_messages 表操作。"""

    async def create_chat_thread(
        self,
        *,
        thread_id: str,
        title: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now_ms()
        ctx = context or {}
        async with self._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO agent_chat_threads (thread_id, title, context_json, created_at_ms, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                (thread_id, title[:60], json.dumps(ctx, ensure_ascii=False), now, now),
            )
        return {
            "threadId": thread_id,
            "title": title[:60],
            "context": ctx,
            "createdAtTs": now,
            "updatedAtTs": now,
        }

    async def list_chat_threads(self, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._require_conn()
        eff = max(1, min(int(limit), 100))
        cur = await conn.execute(
            """
            SELECT thread_id, title, context_json, created_at_ms, updated_at_ms
            FROM agent_chat_threads
            ORDER BY updated_at_ms DESC
            LIMIT ?
            """,
            (eff,),
        )
        items: list[dict[str, Any]] = []
        for r in await cur.fetchall():
            try:
                ctx = json.loads(str(r["context_json"]))
            except (TypeError, ValueError):
                ctx = {}
            items.append(
                {
                    "threadId": str(r["thread_id"]),
                    "title": str(r["title"]),
                    "context": ctx if isinstance(ctx, dict) else {},
                    "createdAtTs": int(r["created_at_ms"]),
                    "updatedAtTs": int(r["updated_at_ms"]),
                }
            )
        return items

    async def get_chat_thread(self, thread_id: str) -> dict[str, Any] | None:
        conn = self._require_conn()
        cur = await conn.execute(
            """
            SELECT thread_id, title, context_json, created_at_ms, updated_at_ms
            FROM agent_chat_threads
            WHERE thread_id = ?
            """,
            (thread_id,),
        )
        r = await cur.fetchone()
        if r is None:
            return None
        try:
            ctx = json.loads(str(r["context_json"]))
        except (TypeError, ValueError):
            ctx = {}
        return {
            "threadId": str(r["thread_id"]),
            "title": str(r["title"]),
            "context": ctx if isinstance(ctx, dict) else {},
            "createdAtTs": int(r["created_at_ms"]),
            "updatedAtTs": int(r["updated_at_ms"]),
        }

    async def touch_chat_thread(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        now = _now_ms()
        sets = ["updated_at_ms = ?"]
        params: list[Any] = [now]
        if title is not None:
            sets.append("title = ?")
            params.append(title[:60])
        if context is not None:
            sets.append("context_json = ?")
            params.append(json.dumps(context, ensure_ascii=False))
        params.append(thread_id)
        async with self._write_scope() as conn:
            await conn.execute(
                f"UPDATE agent_chat_threads SET {', '.join(sets)} WHERE thread_id = ?",
                params,
            )

    async def delete_chat_thread(self, thread_id: str) -> bool:
        async with self._write_scope() as conn:
            await conn.execute("DELETE FROM agent_chat_messages WHERE thread_id = ?", (thread_id,))
            cur = await conn.execute("DELETE FROM agent_chat_threads WHERE thread_id = ?", (thread_id,))
            return int(cur.rowcount or 0) > 0

    async def add_chat_message(
        self,
        *,
        thread_id: str,
        role: str,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
        model: str = "",
    ) -> dict[str, Any]:
        now = _now_ms()
        tc = tool_calls or []
        meta = dict(metadata or {})
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO agent_chat_messages (thread_id, role, content, tool_calls_json, metadata_json, model, created_at_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    role,
                    content,
                    json.dumps(tc, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    model,
                    now,
                ),
            )
            msg_id = int(cur.lastrowid or 0)
        return {
            "id": msg_id,
            "threadId": thread_id,
            "role": role,
            "content": content,
            "toolCalls": tc,
            "metadata": meta,
            "model": model,
            "createdAtTs": now,
        }

    async def list_chat_messages(self, thread_id: str, limit: int = 80) -> list[dict[str, Any]]:
        conn = self._require_conn()
        eff = max(1, min(int(limit), 200))
        cur = await conn.execute(
            """
            SELECT id, thread_id, role, content, tool_calls_json, metadata_json, model, created_at_ms
            FROM agent_chat_messages
            WHERE thread_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (thread_id, eff),
        )
        rows = list(await cur.fetchall())
        rows.reverse()
        items: list[dict[str, Any]] = []
        for r in rows:
            try:
                tc = json.loads(str(r["tool_calls_json"]))
            except (TypeError, ValueError):
                tc = []
            try:
                meta = json.loads(str(r["metadata_json"]))
            except (TypeError, ValueError):
                meta = {}
            items.append(
                {
                    "id": int(r["id"]),
                    "threadId": str(r["thread_id"]),
                    "role": str(r["role"]),
                    "content": str(r["content"]),
                    "toolCalls": tc if isinstance(tc, list) else [],
                    "metadata": meta if isinstance(meta, dict) else {},
                    "model": str(r["model"]),
                    "createdAtTs": int(r["created_at_ms"]),
                }
            )
        return items

    async def link_session_to_chat_thread(
        self,
        thread_id: str,
        session_id: str,
        *,
        append_card: bool = True,
        card_type: str = "session_launched",
        summary: str = "",
    ) -> dict[str, Any]:
        thread = await self.get_chat_thread(thread_id)
        if thread is None:
            raise ValueError(f"未找到对话线程: {thread_id}")
        ctx = dict(thread.get("context") or {})
        linked = [
            str(x)
            for x in (ctx.get("linkedSessionIds") or [])
            if str(x).strip() and str(x) != session_id
        ]
        linked.insert(0, session_id)
        ctx["activeSessionId"] = session_id
        ctx["linkedSessionIds"] = linked[:30]
        await self.touch_chat_thread(thread_id, context=ctx)
        card_msg: dict[str, Any] | None = None
        if append_card:
            card_msg = await self.add_chat_message(
                thread_id=thread_id,
                role="system_card",
                content=summary or f"已关联优化会话 {session_id}",
                metadata={"cardType": card_type, "sessionId": session_id},
            )
        updated = await self.get_chat_thread(thread_id)
        return {"thread": updated, "cardMessage": card_msg}
