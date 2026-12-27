"""总线抽象协议、Redis 频道常量与指令/回执模型。"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

# Pub/Sub 实时广播频道（engine -> gateway）
PUB_KLINE = "bot:pub:kline"
PUB_TICKER = "bot:pub:ticker"
PUB_ACCOUNT = "bot:pub:account"
PUB_LOG = "bot:pub:log"
PUB_RISK = "bot:pub:risk"
PUB_BACKTEST = "bot:pub:backtest"
PUB_OPTIMIZER = "bot:pub:optimizer"

ALL_PUB_CHANNELS = (
    PUB_KLINE,
    PUB_TICKER,
    PUB_ACCOUNT,
    PUB_LOG,
    PUB_RISK,
    PUB_BACKTEST,
    PUB_OPTIMIZER,
)

# 最新快照键（engine 写入，gateway 只读）
SNAP_ACCOUNT = "bot:snap:account"
SNAP_HEALTH = "bot:snap:health"
SNAP_TICKERS = "bot:snap:tickers"
SNAP_DRIFT = "bot:snap:drift"

# 可靠控制指令流（gateway -> engine）
CMD_STREAM = "bot:cmd:stream"
CMD_GROUP = "engine_group"
CMD_REPLY_PREFIX = "bot:cmd:reply:"


@dataclass
class BusCommand:
    """网关投递给交易引擎的控制指令。"""

    cmd_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    expires_at_ms: int = 0

    @classmethod
    def new(cls, action: str, payload: dict[str, Any] | None = None, expires_at_ms: int = 0) -> BusCommand:
        return cls(
            cmd_id=uuid.uuid4().hex,
            action=action,
            payload=dict(payload or {}),
            created_at_ms=int(time.time() * 1000),
            expires_at_ms=expires_at_ms,
        )

    def is_expired(self, now_ms: int | None = None) -> bool:
        if self.expires_at_ms <= 0:
            return False
        cur = now_ms if now_ms is not None else int(time.time() * 1000)
        return cur > self.expires_at_ms


@dataclass
class BusReply:
    """交易引擎对控制指令的执行回执。"""

    cmd_id: str
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""


CommandHandler = Callable[[BusCommand], Awaitable[BusReply]]


class BusAdapter(Protocol):
    """进程间消息总线抽象协议。"""

    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def publish(self, channel: str, payload: dict[str, Any]) -> None: ...
    def subscribe(self, channels: tuple[str, ...] | list[str]) -> AsyncIterator[tuple[str, dict[str, Any]]]: ...
    async def set_snapshot(self, key: str, payload: dict[str, Any]) -> None: ...
    async def get_snapshot(self, key: str) -> dict[str, Any] | None: ...
    async def set_hash_field(self, key: str, field_name: str, payload: dict[str, Any]) -> None: ...
    async def get_hash_field(self, key: str, field_name: str) -> dict[str, Any] | None: ...
    async def get_all_hash(self, key: str) -> dict[str, dict[str, Any]]: ...
    async def send_command(
        self, action: str, payload: dict[str, Any] | None = None, timeout: float = 5.0
    ) -> BusReply: ...
    async def consume_commands(self, consumer_name: str, handler: CommandHandler) -> None: ...
    async def reply_command(self, reply: BusReply) -> None: ...
