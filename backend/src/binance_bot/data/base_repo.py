"""SQLite 异步仓库基类与数值转换工具。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import aiosqlite

from binance_bot.config.settings import DB_PATH

NumericValue = Decimal | float | int | str


def _now_ms() -> int:
    return int(time.time() * 1000)


def _to_dec(val: NumericValue | None, default: str = "0") -> Decimal:
    if isinstance(val, Decimal):
        return val if val.is_finite() else Decimal(default)
    if val is None or val == "":
        return Decimal(default)
    try:
        dec = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)
    return dec if dec.is_finite() else Decimal(default)


def _to_float(val: NumericValue | None, places: int = 8) -> float:
    quant = Decimal(10) ** (-places)
    return float(_to_dec(val).quantize(quant, rounding=ROUND_HALF_UP))


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class BaseSQLiteRepository:
    """管理 SQLite WAL 连接、可重入写事务与并发写锁的仓库基类。"""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DB_PATH
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._tx_task: asyncio.Task[Any] | None = None
        self._tx_depth: int = 0

    async def _init_schema(self) -> None:
        raise NotImplementedError

    async def connect(self) -> None:
        """建立 SQLite 连接并初始化表结构与索引（幂等，可安全重复调用）。"""
        if self._conn is not None:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(self.db_path), isolation_level=None)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.execute("PRAGMA foreign_keys=OFF;")
        self._conn = conn
        try:
            await self._init_schema()
        except BaseException:
            self._conn = None
            await conn.close()
            raise

    @property
    def is_connected(self) -> bool:
        """返回当前 SQLite 连接是否已建立。"""
        return self._conn is not None

    async def close(self) -> None:
        """关闭数据库连接并重置事务上下文（幂等）。"""
        conn = self._conn
        self._conn = None
        self._tx_task = None
        self._tx_depth = 0
        if conn is not None:
            await conn.close()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("TradingRepository 尚未连接")
        return self._conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """可重入原子写事务上下文，确保多表落账与钱包状态一致提交或回滚。"""
        cur = asyncio.current_task()
        if self._tx_depth > 0 and cur is self._tx_task:
            self._tx_depth += 1
            try:
                yield
            finally:
                self._tx_depth -= 1
            return

        async with self._write_lock:
            conn = self._require_conn()
            self._tx_task = cur
            self._tx_depth = 1
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                try:
                    await conn.execute("ROLLBACK")
                except aiosqlite.Error:
                    pass
                raise
            else:
                await conn.execute("COMMIT")
            finally:
                self._tx_depth = 0
                self._tx_task = None

    @asynccontextmanager
    async def _write_scope(self) -> AsyncIterator[aiosqlite.Connection]:
        """参与当前任务的外层 transaction()，否则独立开启 BEGIN IMMEDIATE 短事务。"""
        cur = asyncio.current_task()
        if self._tx_depth > 0 and cur is self._tx_task:
            yield self._require_conn()
            return

        async with self._write_lock:
            conn = self._require_conn()
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                try:
                    await conn.execute("ROLLBACK")
                except aiosqlite.Error:
                    pass
                raise
            else:
                await conn.execute("COMMIT")
