"""进程内异步消息总线（InMemoryBus），用于零 Redis 调试与自动化集成测试。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from binance_bot.bus.base import (
    PUB_ACCOUNT,
    PUB_BACKTEST,
    PUB_OPTIMIZER,
    PUB_RISK,
    BusCommand,
    BusReply,
    CommandHandler,
)

_PRIORITY_CHANNELS = frozenset({PUB_RISK, PUB_ACCOUNT, PUB_BACKTEST, PUB_OPTIMIZER})


@dataclass(eq=False)
class _SubChannel:
    priority_queue: asyncio.Queue[tuple[str, dict[str, Any]]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=512)
    )
    market_queue: asyncio.Queue[tuple[str, dict[str, Any]]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=256)
    )
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)


class InMemoryBus:
    """基于 asyncio.Queue 的内存 BusAdapter 实现，高优风控/账户频道与高频行情隔离缓冲。"""

    def __init__(self) -> None:
        self._stopping = False
        self._subscribers: dict[str, set[_SubChannel]] = {}
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._hashes: dict[str, dict[str, dict[str, Any]]] = {}
        self._cmd_queue: asyncio.Queue[BusCommand] = asyncio.Queue()
        self._pending_replies: dict[str, asyncio.Future[BusReply]] = {}

    async def connect(self) -> None:
        self._stopping = False

    async def close(self) -> None:
        self._stopping = True
        for fut in list(self._pending_replies.values()):
            if not fut.done():
                fut.cancel()
        self._pending_replies.clear()

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        subs = list(self._subscribers.get(channel, ()))
        item = (channel, dict(payload))
        is_priority = channel in _PRIORITY_CHANNELS
        for sub in subs:
            q = sub.priority_queue if is_priority else sub.market_queue
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                pass
            sub.wakeup.set()

    async def subscribe(
        self, channels: tuple[str, ...] | list[str]
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        sub = _SubChannel()
        target = list(channels)
        for ch in target:
            self._subscribers.setdefault(ch, set()).add(sub)
        try:
            while not self._stopping:
                if not sub.priority_queue.empty():
                    channel, payload = sub.priority_queue.get_nowait()
                    yield channel, payload
                    continue
                if not sub.market_queue.empty():
                    channel, payload = sub.market_queue.get_nowait()
                    yield channel, payload
                    continue
                sub.wakeup.clear()
                if not sub.priority_queue.empty() or not sub.market_queue.empty():
                    continue
                try:
                    await asyncio.wait_for(sub.wakeup.wait(), timeout=0.5)
                except TimeoutError:
                    continue
        finally:
            for ch in target:
                subs = self._subscribers.get(ch)
                if subs:
                    subs.discard(sub)

    async def set_snapshot(self, key: str, payload: dict[str, Any]) -> None:
        self._snapshots[key] = dict(payload)

    async def get_snapshot(self, key: str) -> dict[str, Any] | None:
        data = self._snapshots.get(key)
        return dict(data) if data is not None else None

    async def set_hash_field(self, key: str, field_name: str, payload: dict[str, Any]) -> None:
        self._hashes.setdefault(key, {})[field_name] = dict(payload)

    async def get_hash_field(self, key: str, field_name: str) -> dict[str, Any] | None:
        data = self._hashes.get(key, {}).get(field_name)
        return dict(data) if data is not None else None

    async def get_all_hash(self, key: str) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._hashes.get(key, {}).items()}

    async def send_command(
        self, action: str, payload: dict[str, Any] | None = None, timeout: float = 5.0
    ) -> BusReply:
        cmd = BusCommand.new(action=action, payload=payload)
        cmd.expires_at_ms = cmd.created_at_ms + int(timeout * 1000) + 2000
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[BusReply] = loop.create_future()
        self._pending_replies[cmd.cmd_id] = fut
        await self._cmd_queue.put(cmd)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            raise TimeoutError(f"引擎处理指令超时 ({action}, timeout={timeout:.1f}s)") from None
        finally:
            self._pending_replies.pop(cmd.cmd_id, None)

    async def reply_command(self, reply: BusReply) -> None:
        fut = self._pending_replies.get(reply.cmd_id)
        if fut is not None and not fut.done():
            fut.set_result(reply)

    async def consume_commands(self, consumer_name: str, handler: CommandHandler) -> None:
        _ = consumer_name
        while not self._stopping:
            try:
                cmd = await asyncio.wait_for(self._cmd_queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            if cmd.is_expired():
                await self.reply_command(
                    BusReply(
                        cmd_id=cmd.cmd_id,
                        ok=False,
                        error_code="COMMAND_EXPIRED",
                        error_message="指令已超时过期",
                    )
                )
                continue
            try:
                reply = await handler(cmd)
            except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
                reply = BusReply(
                    cmd_id=cmd.cmd_id,
                    ok=False,
                    error_code="COMMAND_FAILED",
                    error_message=str(exc),
                )
            await self.reply_command(reply)
