"""进程间 IPC 总线契约、Redis/内存实现与工厂函数。"""

from binance_bot.bus.base import (
    CMD_GROUP,
    CMD_REPLY_PREFIX,
    CMD_STREAM,
    PUB_ACCOUNT,
    PUB_BACKTEST,
    PUB_KLINE,
    PUB_LOG,
    PUB_RISK,
    PUB_TICKER,
    SNAP_ACCOUNT,
    SNAP_HEALTH,
    SNAP_TICKERS,
    BusAdapter,
    BusCommand,
    BusReply,
)
from binance_bot.bus.memory_bus import InMemoryBus
from binance_bot.bus.redis_bus import RedisBus
from binance_bot.config.settings import EnvSettings


def create_bus(env: EnvSettings) -> BusAdapter:
    """按环境变量 BUS_BACKEND 构建消息总线（默认 Redis）。"""
    if env.bus_backend == "memory":
        return InMemoryBus()
    return RedisBus(env.redis_url)


__all__ = [
    "CMD_GROUP",
    "CMD_REPLY_PREFIX",
    "CMD_STREAM",
    "PUB_ACCOUNT",
    "PUB_BACKTEST",
    "PUB_KLINE",
    "PUB_LOG",
    "PUB_RISK",
    "PUB_TICKER",
    "SNAP_ACCOUNT",
    "SNAP_HEALTH",
    "SNAP_TICKERS",
    "BusAdapter",
    "BusCommand",
    "BusReply",
    "InMemoryBus",
    "RedisBus",
    "create_bus",
]
