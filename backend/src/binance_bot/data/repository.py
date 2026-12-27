"""基于 aiosqlite (WAL) 的异步交易账本、回测历史与状态持久化仓库。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import aiosqlite

from binance_bot.config.settings import (
    DB_PATH,
    flatten_watchlist_groups,
    migrate_watchlist_to_groups,
    validate_watchlist,
    validate_watchlist_groups,
    validate_watchlist_tags,
)

NumericValue = Decimal | float | int | str

_MODE_TABLES = ("orders", "fills", "closed_pnl", "funding_fees", "transfers")
_ALLOWED_RECORD_TABS = ("fills", "closed_pnl", "funding", "transfers")
_S2_STRATEGY_ALIASES = (
    "s2_oi_funding",
    "s2_both",
    "s2a_squeeze_long",
    "s2b_exhaustion_short",
)
_LONG_FILL_SIDES = ("LONG", "OPEN_LONG", "CLOSE_LONG", "PARTIAL_LONG", "BUY")
_SHORT_FILL_SIDES = ("SHORT", "OPEN_SHORT", "CLOSE_SHORT", "PARTIAL_SHORT", "SELL")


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


class TradingRepository:
    """异步 SQLite WAL 交易账本，支持可重入原子事务、mode 隔离与 Decimal 精确汇总。"""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DB_PATH
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._tx_task: asyncio.Task[Any] | None = None
        self._tx_depth: int = 0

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

    async def _init_schema(self) -> None:
        conn = self._require_conn()
        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv_state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_order_id TEXT NOT NULL UNIQUE,
                exchange_order_id TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                price REAL NOT NULL DEFAULT 0,
                quantity REAL NOT NULL DEFAULT 0,
                filled_qty REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                reduce_only INTEGER NOT NULL DEFAULT 0,
                strategy TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'PAPER',
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER,
                client_order_id TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                quote_amount REAL NOT NULL,
                role TEXT NOT NULL DEFAULT 'TAKER',
                fee REAL NOT NULL DEFAULT 0,
                fee_asset TEXT NOT NULL DEFAULT 'USDT',
                strategy TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'PAPER',
                ts_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS closed_pnl (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT '',
                open_ts_ms INTEGER NOT NULL,
                close_ts_ms INTEGER NOT NULL,
                hold_sec INTEGER NOT NULL DEFAULT 0,
                entry_price REAL NOT NULL,
                exit_price REAL NOT NULL,
                quantity REAL NOT NULL,
                gross_pnl REAL NOT NULL,
                fee_total REAL NOT NULL,
                net_pnl REAL NOT NULL,
                return_pct REAL NOT NULL,
                close_reason TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'PAPER'
            );

            CREATE TABLE IF NOT EXISTS funding_fees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                notional REAL NOT NULL,
                funding_rate REAL NOT NULL,
                amount REAL NOT NULL,
                mode TEXT NOT NULL DEFAULT 'PAPER',
                ts_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transfer_type TEXT NOT NULL,
                asset TEXT NOT NULL DEFAULT 'USDT',
                amount REAL NOT NULL,
                balance_after REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'COMPLETED',
                note TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'PAPER',
                ts_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS equity_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mode TEXT NOT NULL DEFAULT 'PAPER',
                wallet_balance REAL NOT NULL,
                available_balance REAL NOT NULL,
                used_margin REAL NOT NULL,
                unrealized_pnl REAL NOT NULL,
                total_equity REAL NOT NULL,
                drawdown_pct REAL NOT NULL DEFAULT 0,
                position_count INTEGER NOT NULL DEFAULT 0,
                ts_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'engine',
                symbol TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}',
                ts_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS backtest_runs (
                run_id TEXT PRIMARY KEY,
                strategy TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                config_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                created_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchlist_groups (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchlist_group_items (
                group_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL DEFAULT 'futures',
                sort_order INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (group_id, symbol, market)
            );

            CREATE TABLE IF NOT EXISTS watchlist_items (
                symbol TEXT NOT NULL,
                market TEXT NOT NULL DEFAULT 'futures',
                label TEXT NOT NULL DEFAULT '',
                tag_ids_json TEXT NOT NULL DEFAULT '[]',
                added_at_ts INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at_ms INTEGER NOT NULL,
                PRIMARY KEY (symbol, market)
            );

            CREATE TABLE IF NOT EXISTS watchlist_tags (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                color TEXT NOT NULL DEFAULT 'blue',
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_sessions (
                session_id TEXT PRIMARY KEY,
                strategy TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                symbols_json TEXT NOT NULL,
                status TEXT NOT NULL,
                config_json TEXT NOT NULL,
                dataset_fingerprint TEXT NOT NULL,
                dev_start_ms INTEGER NOT NULL,
                dev_end_ms INTEGER NOT NULL,
                holdout_end_ms INTEGER NOT NULL,
                current_round INTEGER NOT NULL DEFAULT 0,
                max_rounds INTEGER NOT NULL DEFAULT 4,
                best_trial_id TEXT NOT NULL DEFAULT '',
                best_score REAL,
                gate_result_json TEXT NOT NULL DEFAULT '{}',
                promoted_profile_id TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_rounds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                round_index INTEGER NOT NULL,
                search_space_json TEXT NOT NULL,
                best_trial_id TEXT NOT NULL DEFAULT '',
                best_score REAL,
                oos_return_pct REAL,
                oos_max_dd_pct REAL,
                plateau_score REAL,
                summary TEXT NOT NULL DEFAULT '',
                created_at_ms INTEGER NOT NULL,
                UNIQUE(session_id, round_index)
            );

            CREATE TABLE IF NOT EXISTS opt_trials (
                trial_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                round_index INTEGER NOT NULL,
                trial_kind TEXT NOT NULL,
                parent_trial_id TEXT NOT NULL DEFAULT '',
                params_json TEXT NOT NULL,
                is_metrics_json TEXT NOT NULL,
                oos_metrics_json TEXT NOT NULL,
                cost_json TEXT NOT NULL,
                stress_json TEXT NOT NULL,
                regime_json TEXT NOT NULL,
                symbol_json TEXT NOT NULL,
                neighborhood_json TEXT NOT NULL DEFAULT '{}',
                equity_curve_json TEXT NOT NULL DEFAULT '[]',
                single_score REAL,
                plateau_score REAL,
                composite_score REAL,
                passed_hard_gate INTEGER NOT NULL DEFAULT 0,
                reject_reasons_json TEXT NOT NULL DEFAULT '[]',
                created_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_wfa_folds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trial_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                fold_index INTEGER NOT NULL,
                is_start_ms INTEGER NOT NULL,
                is_end_ms INTEGER NOT NULL,
                oos_start_ms INTEGER NOT NULL,
                oos_end_ms INTEGER NOT NULL,
                is_return_pct REAL NOT NULL,
                oos_return_pct REAL NOT NULL,
                oos_max_dd_pct REAL NOT NULL,
                oos_trades INTEGER NOT NULL,
                oos_profit_factor REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_trades (
                trade_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                trial_id TEXT NOT NULL,
                split TEXT NOT NULL,
                fold_index INTEGER NOT NULL DEFAULT 0,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                regime TEXT NOT NULL,
                entry_ts INTEGER NOT NULL,
                exit_ts INTEGER NOT NULL,
                hold_hours REAL NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL NOT NULL,
                qty REAL NOT NULL,
                notional REAL NOT NULL,
                fee_usdt REAL NOT NULL,
                slippage_usdt REAL NOT NULL,
                funding_usdt REAL NOT NULL,
                gross_pnl REAL NOT NULL,
                net_pnl REAL NOT NULL,
                r_multiple REAL NOT NULL,
                entry_atr_pct REAL NOT NULL,
                entry_adx REAL NOT NULL,
                stretch_atr REAL NOT NULL,
                entry_reason TEXT NOT NULL,
                exit_reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_ai_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                round_index INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                status TEXT NOT NULL,
                prompt_summary_json TEXT NOT NULL,
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                raw_response TEXT NOT NULL,
                parsed_decision_json TEXT NOT NULL DEFAULT '{}',
                validation_errors_json TEXT NOT NULL DEFAULT '[]',
                created_at_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opt_holdout_audits (
                dataset_fingerprint TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                strategy TEXT NOT NULL,
                symbols_json TEXT NOT NULL,
                dev_end_ms INTEGER NOT NULL,
                holdout_end_ms INTEGER NOT NULL,
                status TEXT NOT NULL,
                candidate_trial_id TEXT NOT NULL DEFAULT '',
                candidate_params_json TEXT NOT NULL DEFAULT '{}',
                holdout_metrics_json TEXT NOT NULL DEFAULT '{}',
                holdout_stress_json TEXT NOT NULL DEFAULT '{}',
                holdout_equity_json TEXT NOT NULL DEFAULT '[]',
                passed INTEGER NOT NULL DEFAULT 0,
                reject_reasons_json TEXT NOT NULL DEFAULT '[]',
                created_at_ms INTEGER NOT NULL,
                unsealed_at_ms INTEGER
            );
            """
        )

        # 兼容旧库：在创建依赖 mode 的复合索引前先补齐缺失列
        for table in _MODE_TABLES:
            cur = await conn.execute(f"PRAGMA table_info({table})")
            rows = await cur.fetchall()
            cols = {str(r["name"]) for r in rows}
            if "mode" not in cols:
                await conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN mode TEXT NOT NULL DEFAULT 'PAPER'"
                )

        await conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_orders_mode_ts
                ON orders (mode, created_at_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_orders_symbol_ts
                ON orders (symbol, created_at_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_fills_mode_ts
                ON fills (mode, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_fills_symbol_ts
                ON fills (symbol, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_closed_pnl_mode_ts
                ON closed_pnl (mode, close_ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_closed_pnl_symbol_ts
                ON closed_pnl (symbol, close_ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_closed_pnl_strategy_ts
                ON closed_pnl (strategy, close_ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_funding_mode_ts
                ON funding_fees (mode, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_funding_symbol_ts
                ON funding_fees (symbol, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_transfers_mode_ts
                ON transfers (mode, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_equity_mode_ts
                ON equity_snapshots (mode, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_logs_ts
                ON logs (ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_logs_level_ts
                ON logs (level, ts_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_backtest_created
                ON backtest_runs (created_at_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_watchlist_groups_order
                ON watchlist_groups (sort_order ASC);
            CREATE INDEX IF NOT EXISTS idx_watchlist_group_items_group_order
                ON watchlist_group_items (group_id, sort_order ASC);
            CREATE INDEX IF NOT EXISTS idx_watchlist_items_order
                ON watchlist_items (sort_order ASC);
            CREATE INDEX IF NOT EXISTS idx_watchlist_tags_order
                ON watchlist_tags (sort_order ASC);
            CREATE INDEX IF NOT EXISTS idx_opt_sessions_created
                ON opt_sessions (created_at_ms DESC);
            CREATE INDEX IF NOT EXISTS idx_opt_rounds_session
                ON opt_rounds (session_id, round_index);
            CREATE INDEX IF NOT EXISTS idx_opt_trials_session_round
                ON opt_trials (session_id, round_index);
            CREATE INDEX IF NOT EXISTS idx_opt_wfa_folds_trial
                ON opt_wfa_folds (trial_id, fold_index);
            CREATE INDEX IF NOT EXISTS idx_opt_trades_trial_split_pnl
                ON opt_trades (trial_id, split, net_pnl);
            CREATE INDEX IF NOT EXISTS idx_opt_trades_session_split
                ON opt_trades (session_id, split);
            CREATE INDEX IF NOT EXISTS idx_opt_ai_decisions_session
                ON opt_ai_decisions (session_id, round_index, attempt);
            CREATE INDEX IF NOT EXISTS idx_opt_holdout_strategy
                ON opt_holdout_audits (strategy, status);
            """
        )

    async def get_state(self, key: str, default: Any = None) -> Any:
        """读取持久化键值状态；不存在或 JSON 损坏时返回 default。"""
        conn = self._require_conn()
        cur = await conn.execute("SELECT value_json FROM kv_state WHERE key = ?", (key,))
        row = await cur.fetchone()
        if row is None:
            return default
        try:
            return json.loads(str(row["value_json"]))
        except (TypeError, ValueError):
            return default

    async def set_state(self, key: str, value: Any) -> None:
        """写入或覆盖持久化键值状态。"""
        payload = json.dumps(value, ensure_ascii=False, default=str)
        now = _now_ms()
        async with self._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO kv_state (key, value_json, updated_at_ms)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (key, payload, now),
            )

    async def create_order(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: str,
        order_type: str,
        price: NumericValue,
        quantity: NumericValue,
        status: str,
        exchange_order_id: str = "",
        filled_qty: NumericValue = 0,
        reduce_only: bool = False,
        strategy: str = "",
        reason: str = "",
        mode: str = "PAPER",
        ts_ms: int | None = None,
    ) -> int:
        """新增订单记录并返回自增主键 ID。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO orders (
                    client_order_id, exchange_order_id, symbol, side, order_type,
                    price, quantity, filled_qty, status, reduce_only,
                    strategy, reason, mode, created_at_ms, updated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(client_order_id),
                    str(exchange_order_id or ""),
                    str(symbol).upper(),
                    str(side).upper(),
                    str(order_type).upper(),
                    _to_float(price, 8),
                    _to_float(quantity, 8),
                    _to_float(filled_qty, 8),
                    str(status).upper(),
                    1 if reduce_only else 0,
                    str(strategy or ""),
                    str(reason or ""),
                    str(mode or "PAPER").upper(),
                    ts,
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def upsert_order(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: str,
        order_type: str,
        price: NumericValue,
        quantity: NumericValue,
        status: str,
        exchange_order_id: str = "",
        filled_qty: NumericValue = 0,
        reduce_only: bool = False,
        strategy: str = "",
        reason: str = "",
        mode: str = "PAPER",
        ts_ms: int | None = None,
    ) -> int:
        """按 client_order_id 幂等写入或更新订单，保留非空元数据。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            await conn.execute(
                """
                INSERT INTO orders (
                    client_order_id, exchange_order_id, symbol, side, order_type,
                    price, quantity, filled_qty, status, reduce_only,
                    strategy, reason, mode, created_at_ms, updated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(client_order_id) DO UPDATE SET
                    exchange_order_id = CASE
                        WHEN excluded.exchange_order_id != '' THEN excluded.exchange_order_id
                        ELSE orders.exchange_order_id
                    END,
                    symbol = excluded.symbol,
                    side = excluded.side,
                    order_type = excluded.order_type,
                    price = excluded.price,
                    quantity = excluded.quantity,
                    filled_qty = excluded.filled_qty,
                    status = excluded.status,
                    reduce_only = excluded.reduce_only,
                    strategy = CASE
                        WHEN excluded.strategy != '' THEN excluded.strategy
                        ELSE orders.strategy
                    END,
                    reason = CASE
                        WHEN excluded.reason != '' THEN excluded.reason
                        ELSE orders.reason
                    END,
                    mode = excluded.mode,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (
                    str(client_order_id),
                    str(exchange_order_id or ""),
                    str(symbol).upper(),
                    str(side).upper(),
                    str(order_type).upper(),
                    _to_float(price, 8),
                    _to_float(quantity, 8),
                    _to_float(filled_qty, 8),
                    str(status).upper(),
                    1 if reduce_only else 0,
                    str(strategy or ""),
                    str(reason or ""),
                    str(mode or "PAPER").upper(),
                    ts,
                    ts,
                ),
            )
            cur = await conn.execute(
                "SELECT id FROM orders WHERE client_order_id = ?",
                (str(client_order_id),),
            )
            row = await cur.fetchone()
            return int(row["id"]) if row is not None else 0

    async def update_order_status(
        self,
        client_order_id: str,
        *,
        status: str,
        exchange_order_id: str | None = None,
        price: NumericValue | None = None,
        filled_qty: NumericValue | None = None,
        reason: str | None = None,
        ts_ms: int | None = None,
    ) -> None:
        """按 client_order_id 更新订单状态与可选成交字段。"""
        sets = ["status = ?", "updated_at_ms = ?"]
        params: list[Any] = [str(status).upper(), int(ts_ms) if ts_ms is not None else _now_ms()]
        if exchange_order_id is not None:
            sets.append("exchange_order_id = ?")
            params.append(str(exchange_order_id))
        if price is not None:
            sets.append("price = ?")
            params.append(_to_float(price, 8))
        if filled_qty is not None:
            sets.append("filled_qty = ?")
            params.append(_to_float(filled_qty, 8))
        if reason is not None:
            sets.append("reason = ?")
            params.append(str(reason))
        params.append(str(client_order_id))
        async with self._write_scope() as conn:
            await conn.execute(
                f"UPDATE orders SET {', '.join(sets)} WHERE client_order_id = ?",
                params,
            )

    async def get_order_by_client_id(self, client_order_id: str) -> dict[str, Any] | None:
        """按幂等单号查询单条订单记录。"""
        conn = self._require_conn()
        cur = await conn.execute(
            """
            SELECT
                id, client_order_id, exchange_order_id, symbol, side, order_type,
                price, quantity, filled_qty, status, reduce_only,
                strategy, reason, mode, created_at_ms, updated_at_ms
            FROM orders
            WHERE client_order_id = ?
            """,
            (str(client_order_id),),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        data = dict(row)
        data["reduce_only"] = bool(data.get("reduce_only"))
        return data

    async def add_fill(
        self,
        *,
        order_id: int | None,
        client_order_id: str,
        symbol: str,
        side: str,
        price: NumericValue,
        quantity: NumericValue,
        quote_amount: NumericValue,
        fee: NumericValue = 0,
        role: str = "TAKER",
        fee_asset: str = "USDT",
        strategy: str = "",
        mode: str = "PAPER",
        ts_ms: int | None = None,
    ) -> int:
        """记录一条成交明细。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO fills (
                    order_id, client_order_id, symbol, side, price, quantity,
                    quote_amount, role, fee, fee_asset, strategy, mode, ts_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    str(client_order_id or ""),
                    str(symbol).upper(),
                    str(side).upper(),
                    _to_float(price, 8),
                    _to_float(quantity, 8),
                    _to_float(quote_amount, 6),
                    str(role or "TAKER").upper(),
                    _to_float(fee, 8),
                    str(fee_asset or "USDT").upper(),
                    str(strategy or ""),
                    str(mode or "PAPER").upper(),
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def add_closed_pnl(
        self,
        *,
        symbol: str,
        side: str,
        strategy: str,
        open_ts_ms: int,
        close_ts_ms: int,
        entry_price: NumericValue,
        exit_price: NumericValue,
        quantity: NumericValue,
        gross_pnl: NumericValue,
        fee_total: NumericValue,
        net_pnl: NumericValue,
        return_pct: NumericValue,
        close_reason: str = "",
        mode: str = "PAPER",
    ) -> int:
        """记录一条已平仓盈亏流水。"""
        open_ts = int(open_ts_ms)
        close_ts = int(close_ts_ms)
        hold_sec = max(0, (close_ts - open_ts) // 1000)
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO closed_pnl (
                    symbol, side, strategy, open_ts_ms, close_ts_ms, hold_sec,
                    entry_price, exit_price, quantity, gross_pnl, fee_total,
                    net_pnl, return_pct, close_reason, mode
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(symbol).upper(),
                    str(side).upper(),
                    str(strategy or ""),
                    open_ts,
                    close_ts,
                    hold_sec,
                    _to_float(entry_price, 8),
                    _to_float(exit_price, 8),
                    _to_float(quantity, 8),
                    _to_float(gross_pnl, 6),
                    _to_float(fee_total, 6),
                    _to_float(net_pnl, 6),
                    _to_float(return_pct, 4),
                    str(close_reason or ""),
                    str(mode or "PAPER").upper(),
                ),
            )
            return int(cur.lastrowid or 0)

    async def add_funding_fee(
        self,
        *,
        symbol: str,
        side: str,
        notional: NumericValue,
        funding_rate: NumericValue,
        amount: NumericValue,
        mode: str = "PAPER",
        ts_ms: int | None = None,
    ) -> int:
        """记录一条资金费率结算流水。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO funding_fees (
                    symbol, side, notional, funding_rate, amount, mode, ts_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(symbol).upper(),
                    str(side).upper(),
                    _to_float(notional, 6),
                    _to_float(funding_rate, 8),
                    _to_float(amount, 6),
                    str(mode or "PAPER").upper(),
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def add_transfer(
        self,
        *,
        transfer_type: str,
        amount: NumericValue,
        balance_after: NumericValue,
        asset: str = "USDT",
        status: str = "COMPLETED",
        note: str = "",
        mode: str = "PAPER",
        ts_ms: int | None = None,
    ) -> int:
        """记录一条资金划转或模拟盘初始入金流水。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO transfers (
                    transfer_type, asset, amount, balance_after, status, note, mode, ts_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(transfer_type).upper(),
                    str(asset or "USDT").upper(),
                    _to_float(amount, 6),
                    _to_float(balance_after, 6),
                    str(status or "COMPLETED").upper(),
                    str(note or ""),
                    str(mode or "PAPER").upper(),
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def add_equity_snapshot(
        self,
        *,
        mode: str,
        wallet_balance: NumericValue,
        available_balance: NumericValue,
        used_margin: NumericValue,
        unrealized_pnl: NumericValue,
        total_equity: NumericValue,
        drawdown_pct: NumericValue = 0,
        position_count: int = 0,
        ts_ms: int | None = None,
    ) -> int:
        """写入一条账户净值与回撤快照。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO equity_snapshots (
                    mode, wallet_balance, available_balance, used_margin,
                    unrealized_pnl, total_equity, drawdown_pct, position_count, ts_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(mode or "PAPER").upper(),
                    _to_float(wallet_balance, 6),
                    _to_float(available_balance, 6),
                    _to_float(used_margin, 6),
                    _to_float(unrealized_pnl, 6),
                    _to_float(total_equity, 6),
                    _to_float(drawdown_pct, 4),
                    int(position_count),
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def add_log(
        self,
        *,
        level: str,
        message: str,
        category: str = "engine",
        symbol: str = "",
        context: dict[str, Any] | None = None,
        ts_ms: int | None = None,
    ) -> int:
        """写入一条结构化策略或风控日志。"""
        ts = int(ts_ms) if ts_ms is not None else _now_ms()
        ctx_json = json.dumps(context or {}, ensure_ascii=False, default=str)
        async with self._write_scope() as conn:
            cur = await conn.execute(
                """
                INSERT INTO logs (level, category, symbol, message, context_json, ts_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(level).upper(),
                    str(category or "engine"),
                    str(symbol or "").upper(),
                    str(message),
                    ctx_json,
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    async def save_backtest_run(
        self,
        *,
        run_id: str,
        strategy: str,
        symbol: str,
        market: str,
        timeframe: str,
        config: dict[str, Any],
        metrics: dict[str, Any],
        result: dict[str, Any],
        created_at_ms: int | None = None,
    ) -> None:
        """保存回测摘要与完整复盘结果。"""
        ts = int(created_at_ms) if created_at_ms is not None else _now_ms()
        async with self._write_scope() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO backtest_runs (
                    run_id, strategy, symbol, market, timeframe,
                    config_json, metrics_json, result_json, created_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(run_id),
                    str(strategy),
                    str(symbol).upper(),
                    str(market).lower(),
                    str(timeframe),
                    json.dumps(config, ensure_ascii=False, default=str),
                    json.dumps(metrics, ensure_ascii=False, default=str),
                    json.dumps(result, ensure_ascii=False, default=str),
                    ts,
                ),
            )

    async def list_backtest_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """按时间倒序返回回测摘要列表（省略大体积 result_json）。"""
        conn = self._require_conn()
        eff_limit = max(1, min(int(limit), 200))
        cur = await conn.execute(
            """
            SELECT
                run_id, strategy, symbol, market, timeframe,
                config_json, metrics_json, created_at_ms
            FROM backtest_runs
            ORDER BY created_at_ms DESC
            LIMIT ?
            """,
            (eff_limit,),
        )
        rows = await cur.fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                cfg_obj = json.loads(str(row["config_json"]))
            except (TypeError, ValueError):
                cfg_obj = {}
            try:
                metrics_obj = json.loads(str(row["metrics_json"]))
            except (TypeError, ValueError):
                metrics_obj = {}
            items.append(
                {
                    "runId": str(row["run_id"]),
                    "strategy": str(row["strategy"]),
                    "symbol": str(row["symbol"]),
                    "market": str(row["market"]),
                    "timeframe": str(row["timeframe"]),
                    "config": cfg_obj,
                    "metrics": metrics_obj,
                    "createdAtTs": int(row["created_at_ms"]),
                }
            )
        return items

    async def get_backtest_run(self, run_id: str) -> dict[str, Any] | None:
        """按 run_id 读取完整回测复盘结果。"""
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT result_json FROM backtest_runs WHERE run_id = ?",
            (str(run_id),),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(str(row["result_json"]))
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    async def get_records_summary(
        self,
        total_equity: NumericValue = 0.0,
        available_balance: NumericValue = 0.0,
        mode: str | None = None,
    ) -> dict[str, float]:
        """汇总指定模式下的盈亏、手续费与资金费率（内部使用 Decimal 累加避免尾差）。"""
        conn = self._require_conn()
        now_ms = _now_ms()
        now_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC)
        today_start_ms = int(
            datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=UTC).timestamp() * 1000
        )
        start_7d_ms = now_ms - 7 * 86_400_000
        start_30d_ms = now_ms - 30 * 86_400_000

        mode_filter = str(mode).strip().upper() if mode else ""
        if mode_filter:
            pnl_cur = await conn.execute(
                "SELECT close_ts_ms, net_pnl FROM closed_pnl WHERE mode = ?",
                (mode_filter,),
            )
            fee_cur = await conn.execute(
                "SELECT fee FROM fills WHERE mode = ?",
                (mode_filter,),
            )
            fund_cur = await conn.execute(
                "SELECT amount FROM funding_fees WHERE mode = ?",
                (mode_filter,),
            )
        else:
            pnl_cur = await conn.execute("SELECT close_ts_ms, net_pnl FROM closed_pnl")
            fee_cur = await conn.execute("SELECT fee FROM fills")
            fund_cur = await conn.execute("SELECT amount FROM funding_fees")

        today_pnl = Decimal(0)
        pnl_7d = Decimal(0)
        pnl_30d = Decimal(0)
        for row in await pnl_cur.fetchall():
            close_ts = int(row["close_ts_ms"] or 0)
            net_val = _to_dec(row["net_pnl"])
            if close_ts >= today_start_ms:
                today_pnl += net_val
            if close_ts >= start_7d_ms:
                pnl_7d += net_val
            if close_ts >= start_30d_ms:
                pnl_30d += net_val

        total_fees = Decimal(0)
        for row in await fee_cur.fetchall():
            total_fees += _to_dec(row["fee"])

        total_funding = Decimal(0)
        for row in await fund_cur.fetchall():
            total_funding += _to_dec(row["amount"])

        return {
            "totalEquity": _to_float(total_equity, 4),
            "availableBalance": _to_float(available_balance, 4),
            "todayPnl": _to_float(today_pnl, 4),
            "pnl7d": _to_float(pnl_7d, 4),
            "pnl30d": _to_float(pnl_30d, 4),
            "totalFees": _to_float(total_fees, 4),
            "totalFundingFees": _to_float(total_funding, 4),
        }

    async def query_records(
        self,
        *,
        tab: str = "fills",
        symbol: str | None = None,
        side: str | None = None,
        strategy: str | None = None,
        start_ts: int | None = None,
        end_ts: int | None = None,
        keyword: str | None = None,
        mode: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[int, list[dict[str, Any]]]:
        """按页签、mode、币种、方向、策略、时间范围与关键字分页查询账本。"""
        if tab not in _ALLOWED_RECORD_TABS:
            raise ValueError(f"不支持的账本页签: {tab}")

        if tab == "fills":
            table = "fills"
            cols = (
                "id, order_id, client_order_id, symbol, side, price, quantity, "
                "quote_amount, role, fee, fee_asset, strategy, ts_ms"
            )
            ts_col = "ts_ms"
            search_cols = ("symbol", "client_order_id", "strategy")
        elif tab == "closed_pnl":
            table = "closed_pnl"
            cols = (
                "id, symbol, side, strategy, open_ts_ms, close_ts_ms, hold_sec, "
                "entry_price, exit_price, quantity, gross_pnl, fee_total, "
                "net_pnl, return_pct, close_reason"
            )
            ts_col = "close_ts_ms"
            search_cols = ("symbol", "close_reason", "strategy")
        elif tab == "funding":
            table = "funding_fees"
            cols = "id, symbol, side, notional, funding_rate, amount, ts_ms"
            ts_col = "ts_ms"
            search_cols = ("symbol", "side")
        else:
            table = "transfers"
            cols = "id, transfer_type, asset, amount, balance_after, status, note, ts_ms"
            ts_col = "ts_ms"
            search_cols = ("transfer_type", "note", "asset")

        clauses: list[str] = []
        params: list[Any] = []

        if mode:
            mode_val = str(mode).strip().upper()
            if mode_val:
                clauses.append("mode = ?")
                params.append(mode_val)

        if symbol and tab != "transfers":
            sym_val = str(symbol).strip().replace("/", "").upper()
            if sym_val and sym_val != "ALL":
                clauses.append("symbol = ?")
                params.append(sym_val)

        if side and tab != "transfers":
            side_val = str(side).strip().upper()
            if side_val and side_val != "ALL":
                if tab == "fills":
                    if side_val == "LONG":
                        placeholders = ", ".join("?" for _ in _LONG_FILL_SIDES)
                        clauses.append(f"UPPER(side) IN ({placeholders})")
                        params.extend(_LONG_FILL_SIDES)
                    elif side_val == "SHORT":
                        placeholders = ", ".join("?" for _ in _SHORT_FILL_SIDES)
                        clauses.append(f"UPPER(side) IN ({placeholders})")
                        params.extend(_SHORT_FILL_SIDES)
                    else:
                        clauses.append("UPPER(side) = ?")
                        params.append(side_val)
                elif tab == "closed_pnl":
                    if side_val in _LONG_FILL_SIDES:
                        clauses.append("UPPER(side) = 'LONG'")
                    elif side_val in _SHORT_FILL_SIDES:
                        clauses.append("UPPER(side) = 'SHORT'")
                    else:
                        clauses.append("UPPER(side) = ?")
                        params.append(side_val)
                else:
                    clauses.append("UPPER(side) = ?")
                    params.append(side_val)

        if strategy and tab in ("fills", "closed_pnl"):
            strat_val = str(strategy).strip()
            if strat_val and strat_val.upper() != "ALL":
                if strat_val == "s2_oi_funding":
                    placeholders = ", ".join("?" for _ in _S2_STRATEGY_ALIASES)
                    clauses.append(f"strategy IN ({placeholders})")
                    params.extend(_S2_STRATEGY_ALIASES)
                else:
                    clauses.append("strategy = ?")
                    params.append(strat_val)

        if start_ts is not None:
            clauses.append(f"{ts_col} >= ?")
            params.append(int(start_ts))
        if end_ts is not None:
            clauses.append(f"{ts_col} <= ?")
            params.append(int(end_ts))

        if keyword:
            kw = str(keyword).strip()
            if kw:
                pattern = f"%{_escape_like(kw.lower())}%"
                or_parts = [f"LOWER({col}) LIKE ? ESCAPE '\\'" for col in search_cols]
                clauses.append(f"({' OR '.join(or_parts)})")
                params.extend(pattern for _ in search_cols)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        eff_page = max(1, int(page))
        eff_size = max(1, min(int(page_size), 500))
        offset = (eff_page - 1) * eff_size

        conn = self._require_conn()
        cnt_cur = await conn.execute(f"SELECT COUNT(*) AS cnt FROM {table} {where_sql}", params)
        cnt_row = await cnt_cur.fetchone()
        total = int(cnt_row["cnt"]) if cnt_row is not None else 0

        list_cur = await conn.execute(
            f"SELECT {cols} FROM {table} {where_sql} ORDER BY {ts_col} DESC, id DESC LIMIT ? OFFSET ?",
            [*params, eff_size, offset],
        )
        rows = await list_cur.fetchall()
        return total, [dict(r) for r in rows]

    async def reset_paper_ledger(self, initial_usdt: NumericValue) -> None:
        """仅清空 PAPER 模式的账本与快照并注入初始资金，严禁影响 TESTNET/LIVE 数据。"""
        amount = _to_float(initial_usdt, 6)
        now = _now_ms()
        async with self._write_scope() as conn:
            for table in (*_MODE_TABLES, "equity_snapshots"):
                await conn.execute(f"DELETE FROM {table} WHERE mode = 'PAPER'")
            await conn.execute(
                """
                INSERT INTO transfers (
                    transfer_type, asset, amount, balance_after, status, note, mode, ts_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("INITIAL", "USDT", amount, amount, "COMPLETED", "模拟盘重置初始资金", "PAPER", now),
            )

    async def prune_old_records(self, keep_days: int = 30) -> dict[str, int]:
        """清理超期日志与净值快照，并将 7 天前的净值快照按小时降采样。"""
        now = _now_ms()
        cutoff_ms = now - max(1, int(keep_days)) * 86_400_000
        downsample_cutoff_ms = now - 7 * 86_400_000
        async with self._write_scope() as conn:
            log_cur = await conn.execute("DELETE FROM logs WHERE ts_ms < ?", (cutoff_ms,))
            logs_deleted = max(0, int(log_cur.rowcount or 0))

            eq_old_cur = await conn.execute(
                "DELETE FROM equity_snapshots WHERE ts_ms < ?",
                (cutoff_ms,),
            )
            eq_deleted = max(0, int(eq_old_cur.rowcount or 0))

            eq_ds_cur = await conn.execute(
                """
                DELETE FROM equity_snapshots
                WHERE ts_ms < ?
                  AND id NOT IN (
                      SELECT MAX(id)
                      FROM equity_snapshots
                      WHERE ts_ms < ?
                      GROUP BY mode, ts_ms / 3600000
                  )
                """,
                (downsample_cutoff_ms, downsample_cutoff_ms),
            )
            eq_deleted += max(0, int(eq_ds_cur.rowcount or 0))

        return {"logs_deleted": logs_deleted, "equity_deleted": eq_deleted}

    async def _read_watchlist_state(
        self, conn: aiosqlite.Connection
    ) -> dict[str, list[dict[str, Any]]] | None:
        groups_cur = await conn.execute(
            """
            SELECT id, name, is_default, sort_order
            FROM watchlist_groups
            ORDER BY sort_order ASC, id ASC
            """
        )
        group_rows = await groups_cur.fetchall()
        # 内置默认「合约」分组始终存在，表空即可精确判定为尚未初始化/迁移
        if not group_rows:
            return None

        gi_cur = await conn.execute(
            """
            SELECT group_id, symbol, market, sort_order
            FROM watchlist_group_items
            ORDER BY group_id ASC, sort_order ASC
            """
        )
        group_items_map: dict[str, list[dict[str, str]]] = {}
        for row in await gi_cur.fetchall():
            gid = str(row["group_id"])
            group_items_map.setdefault(gid, []).append(
                {
                    "symbol": str(row["symbol"]),
                    "market": str(row["market"]),
                }
            )

        groups = [
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "isDefault": bool(row["is_default"]),
                "items": group_items_map.get(str(row["id"]), []),
            }
            for row in group_rows
        ]

        tags_cur = await conn.execute(
            """
            SELECT id, name, color, sort_order
            FROM watchlist_tags
            ORDER BY sort_order ASC, id ASC
            """
        )
        tags = [
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "color": str(row["color"]),
                "order": int(row["sort_order"]),
            }
            for row in await tags_cur.fetchall()
        ]

        items_cur = await conn.execute(
            """
            SELECT symbol, market, label, tag_ids_json, added_at_ts, sort_order
            FROM watchlist_items
            ORDER BY sort_order ASC, symbol ASC
            """
        )
        raw_items: list[dict[str, Any]] = []
        for row in await items_cur.fetchall():
            try:
                parsed_tags = json.loads(str(row["tag_ids_json"]))
            except (TypeError, ValueError):
                parsed_tags = []
            tag_ids = [str(t) for t in parsed_tags if str(t).strip()] if isinstance(parsed_tags, list) else []
            raw_items.append(
                {
                    "symbol": str(row["symbol"]),
                    "market": str(row["market"]),
                    "label": str(row["label"]),
                    "tagIds": tag_ids,
                    "addedAtTs": int(row["added_at_ts"]),
                }
            )

        items = flatten_watchlist_groups(groups, existing_items=raw_items)
        return {"items": items, "tags": tags, "groups": groups}

    async def _write_watchlist_rows(
        self,
        conn: aiosqlite.Connection,
        *,
        items: list[dict[str, Any]],
        tags: list[dict[str, Any]],
        groups: list[dict[str, Any]],
    ) -> None:
        now = _now_ms()
        await conn.execute("DELETE FROM watchlist_group_items")
        await conn.execute("DELETE FROM watchlist_groups")
        await conn.execute("DELETE FROM watchlist_items")
        await conn.execute("DELETE FROM watchlist_tags")

        if groups:
            await conn.executemany(
                """
                INSERT INTO watchlist_groups (id, name, is_default, sort_order, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(group["id"]),
                        str(group["name"]),
                        1 if group.get("isDefault") else 0,
                        idx,
                        now,
                    )
                    for idx, group in enumerate(groups)
                ],
            )
            group_item_rows = [
                (
                    str(group["id"]),
                    str(ref["symbol"]),
                    str(ref["market"]),
                    item_idx,
                )
                for group in groups
                for item_idx, ref in enumerate(group.get("items") or [])
            ]
            if group_item_rows:
                await conn.executemany(
                    """
                    INSERT INTO watchlist_group_items (group_id, symbol, market, sort_order)
                    VALUES (?, ?, ?, ?)
                    """,
                    group_item_rows,
                )

        if items:
            await conn.executemany(
                """
                INSERT INTO watchlist_items (
                    symbol, market, label, tag_ids_json, added_at_ts, sort_order, updated_at_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(item["symbol"]),
                        str(item["market"]),
                        str(item.get("label") or ""),
                        json.dumps(item.get("tagIds") or [], ensure_ascii=False),
                        int(item.get("addedAtTs") or 0),
                        idx,
                        now,
                    )
                    for idx, item in enumerate(items)
                ],
            )

        if tags:
            await conn.executemany(
                """
                INSERT INTO watchlist_tags (id, name, color, sort_order, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(tag["id"]),
                        str(tag["name"]),
                        str(tag.get("color") or "blue"),
                        idx,
                        now,
                    )
                    for idx, tag in enumerate(tags)
                ],
            )

    async def get_watchlist_state(self) -> dict[str, list[dict[str, Any]]] | None:
        """从数据库读取自选分组、分组内币种与元数据；未初始化时返回 None。"""
        return await self._read_watchlist_state(self._require_conn())

    async def save_watchlist_state(
        self,
        *,
        items: list[dict[str, Any]],
        tags: list[dict[str, Any]],
        groups: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        """校验并在单个原子事务中全量替换自选分组、分组下币种、元数据与标签。"""
        norm_tags = validate_watchlist_tags(tags)
        norm_groups = validate_watchlist_groups(groups)
        norm_items = flatten_watchlist_groups(norm_groups, existing_items=items)
        async with self._write_scope() as conn:
            await self._write_watchlist_rows(
                conn,
                items=norm_items,
                tags=norm_tags,
                groups=norm_groups,
            )
        return {"items": norm_items, "tags": norm_tags, "groups": norm_groups}

    async def ensure_watchlist_seeded(
        self,
        *,
        fallback_items: list[dict[str, Any]] | None = None,
        fallback_tags: list[dict[str, Any]] | None = None,
        fallback_groups: list[dict[str, Any]] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """若自选表为空，则在写锁内将配置数据迁移落库（双检避免多进程重复初始化）。"""
        existing = await self.get_watchlist_state()
        if existing is not None:
            return existing

        async with self._write_scope() as conn:
            existing = await self._read_watchlist_state(conn)
            if existing is not None:
                return existing

            norm_tags = validate_watchlist_tags(fallback_tags or [])
            if fallback_groups is not None:
                norm_groups = validate_watchlist_groups(fallback_groups)
                norm_items = flatten_watchlist_groups(
                    norm_groups, existing_items=fallback_items or []
                )
            else:
                valid_tag_ids = {t["id"] for t in norm_tags}
                norm_items = validate_watchlist(fallback_items, valid_tag_ids=valid_tag_ids)
                norm_groups = migrate_watchlist_to_groups(norm_items, norm_tags)

            await self._write_watchlist_rows(
                conn,
                items=norm_items,
                tags=norm_tags,
                groups=norm_groups,
            )
            return {"items": norm_items, "tags": norm_tags, "groups": norm_groups}
