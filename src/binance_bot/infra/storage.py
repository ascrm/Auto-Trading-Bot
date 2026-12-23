import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from binance_bot.config import DB_PATH


class Storage:
    """线程安全的 SQLite 持久化层，管理订单、日志、资产快照与状态键值。"""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS orders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        side TEXT NOT NULL,
                        price REAL NOT NULL,
                        amount REAL NOT NULL,
                        cost REAL NOT NULL,
                        fee REAL NOT NULL,
                        pnl REAL,
                        reason TEXT NOT NULL,
                        exchange_order_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'filled'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        level TEXT NOT NULL,
                        message TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS equity_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        usdt_balance REAL NOT NULL,
                        base_balance REAL NOT NULL,
                        price REAL NOT NULL,
                        total_equity REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS kv_state (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                conn.commit()

    @staticmethod
    def now_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def add_order(
        self,
        mode: str,
        symbol: str,
        side: str,
        price: float,
        amount: float,
        cost: float,
        fee: float,
        pnl: float | None,
        reason: str,
        exchange_order_id: str = "",
        status: str = "filled",
    ) -> dict:
        created_at = self.now_str()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO orders (
                        created_at, mode, symbol, side, price, amount, cost, fee,
                        pnl, reason, exchange_order_id, status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        created_at,
                        mode,
                        symbol,
                        side,
                        float(price),
                        float(amount),
                        float(cost),
                        float(fee),
                        None if pnl is None else float(pnl),
                        reason,
                        exchange_order_id or "",
                        status,
                    ),
                )
                order_id = cur.lastrowid
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM orders WHERE id = ?", (order_id,)
                ).fetchone()
                return dict(row)

    def get_orders(self, mode: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            with self._connect() as conn:
                if mode:
                    rows = conn.execute(
                        "SELECT * FROM orders WHERE mode = ? ORDER BY id DESC LIMIT ?",
                        (mode, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM orders ORDER BY id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                return [dict(r) for r in rows]

    def get_today_realized_pnl(self, mode: str) -> float:
        today_prefix = datetime.now().strftime("%Y-%m-%d") + "%"
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT COALESCE(SUM(pnl), 0.0) AS total_pnl
                    FROM orders
                    WHERE mode = ? AND status = 'filled' AND pnl IS NOT NULL AND created_at LIKE ?
                    """,
                    (mode, today_prefix),
                ).fetchone()
                return float(row["total_pnl"]) if row else 0.0

    def add_log(self, level: str, message: str) -> None:
        created_at = self.now_str()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO logs (created_at, level, message) VALUES (?, ?, ?)",
                    (created_at, level.upper(), message),
                )
                conn.commit()

    def get_logs(self, limit: int = 80) -> list[dict]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM logs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]

    def add_equity_snapshot(
        self,
        mode: str,
        symbol: str,
        usdt_balance: float,
        base_balance: float,
        price: float,
        total_equity: float,
    ) -> None:
        created_at = self.now_str()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO equity_snapshots (
                        created_at, mode, symbol, usdt_balance, base_balance, price, total_equity
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        created_at,
                        mode,
                        symbol,
                        float(usdt_balance),
                        float(base_balance),
                        float(price),
                        float(total_equity),
                    ),
                )
                conn.commit()

    def get_equity_snapshots(self, mode: str, limit: int = 120) -> list[dict]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM equity_snapshots
                    WHERE mode = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (mode, limit),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]

    def get_state(self, key: str, default=None):
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT value FROM kv_state WHERE key = ?", (key,)
                ).fetchone()
                if not row:
                    return default
                return json.loads(row["value"])

    def set_state(self, key: str, value) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO kv_state (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, payload),
                )
                conn.commit()

    def reset_paper_account(self, initial_usdt: float) -> dict:
        wallet = {"usdt": float(initial_usdt), "positions": {}}
        payload = json.dumps(wallet, ensure_ascii=False)
        created_at = self.now_str()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO kv_state (key, value)
                    VALUES ('paper_wallet', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (payload,),
                )
                conn.execute("DELETE FROM orders WHERE mode = 'paper'")
                conn.execute("DELETE FROM equity_snapshots WHERE mode = 'paper'")
                conn.execute(
                    "INSERT INTO logs (created_at, level, message) VALUES (?, ?, ?)",
                    (created_at, "INFO", f"已重置本地模拟账户，初始资金 {initial_usdt:.2f} USDT"),
                )
                conn.commit()
        return wallet
