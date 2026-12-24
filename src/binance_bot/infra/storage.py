import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from binance_bot.config import DB_PATH


class Storage:
    """线程安全的 SQLite 持久化层，复用长连接管理订单、日志、资产快照与状态键值。"""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
                self._conn.execute(
                    """
                    -- 订单成交记录表
                    CREATE TABLE IF NOT EXISTS orders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, -- 主键自增ID
                        created_at TEXT NOT NULL, -- 成交时间 (YYYY-MM-DD HH:MM:SS)
                        mode TEXT NOT NULL, -- 运行模式: paper / demo / live
                        symbol TEXT NOT NULL, -- 标的标识 (如 BTC/USDT 或 ANTUSDT (永续))
                        side TEXT NOT NULL, -- 交易方向: BUY / SELL
                        price REAL NOT NULL, -- 成交均价 (USDT)
                        amount REAL NOT NULL, -- 成交数量 (基础币种)
                        cost REAL NOT NULL, -- 成交总额 (USDT)
                        fee REAL NOT NULL, -- 手续费折合 (USDT)
                        pnl REAL, -- 已实现盈亏 (USDT，买入为 NULL)
                        reason TEXT NOT NULL, -- 下单触发原因
                        exchange_order_id TEXT NOT NULL DEFAULT '', -- 交易所订单ID，模拟盘为 PAPER
                        status TEXT NOT NULL DEFAULT 'filled' -- 订单状态
                    )
                    """
                )
                self._conn.execute(
                    """
                    -- 系统运行日志表
                    CREATE TABLE IF NOT EXISTS logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, -- 主键自增ID
                        created_at TEXT NOT NULL, -- 日志时间 (YYYY-MM-DD HH:MM:SS)
                        level TEXT NOT NULL, -- 日志级别: INFO / TRADE / WARN / ERROR
                        message TEXT NOT NULL -- 日志内容
                    )
                    """
                )
                self._conn.execute(
                    """
                    -- 账户净值快照表
                    CREATE TABLE IF NOT EXISTS equity_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, -- 主键自增ID
                        created_at TEXT NOT NULL, -- 快照时间 (YYYY-MM-DD HH:MM:SS)
                        mode TEXT NOT NULL, -- 运行模式: paper / demo / live
                        symbol TEXT NOT NULL, -- 快照关联的标的标识
                        usdt_balance REAL NOT NULL, -- 可用 USDT 余额
                        base_balance REAL NOT NULL, -- 可用基础币种持仓数量
                        price REAL NOT NULL, -- 快照时标的市价 (USDT)
                        total_equity REAL NOT NULL -- 账户总权益估值 (USDT)
                    )
                    """
                )
                self._conn.execute(
                    """
                    -- 键值状态存储表 (模拟盘钱包、持仓成本元数据等)
                    CREATE TABLE IF NOT EXISTS kv_state (
                        key TEXT PRIMARY KEY, -- 状态键名
                        value TEXT NOT NULL -- JSON 序列化的状态值
                    )
                    """
                )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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
            with self._conn:
                cur = self._conn.execute(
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
                row = self._conn.execute(
                    "SELECT * FROM orders WHERE id = ?", (order_id,)
                ).fetchone()
                return dict(row)

    def get_orders(self, mode: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if mode:
                rows = self._conn.execute(
                    "SELECT * FROM orders WHERE mode = ? ORDER BY id DESC LIMIT ?",
                    (mode, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM orders ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_today_realized_pnl(self, mode: str) -> float:
        today_prefix = datetime.now().strftime("%Y-%m-%d") + "%"
        with self._lock:
            row = self._conn.execute(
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
            with self._conn:
                self._conn.execute(
                    "INSERT INTO logs (created_at, level, message) VALUES (?, ?, ?)",
                    (created_at, level.upper(), message),
                )

    def get_logs(self, limit: int = 80) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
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
            with self._conn:
                self._conn.execute(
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

    def get_equity_snapshots(self, mode: str, limit: int = 120) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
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
            row = self._conn.execute(
                "SELECT value FROM kv_state WHERE key = ?", (key,)
            ).fetchone()
            if not row:
                return default
            return json.loads(row["value"])

    def set_state(self, key: str, value) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO kv_state (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, payload),
                )

    def reset_paper_account(self, initial_usdt: float) -> dict:
        wallet = {"usdt": float(initial_usdt), "positions": {}}
        payload = json.dumps(wallet, ensure_ascii=False)
        created_at = self.now_str()
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO kv_state (key, value)
                    VALUES ('paper_wallet', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (payload,),
                )
                self._conn.execute("DELETE FROM orders WHERE mode = 'paper'")
                self._conn.execute("DELETE FROM equity_snapshots WHERE mode = 'paper'")
                self._conn.execute(
                    "INSERT INTO logs (created_at, level, message) VALUES (?, ?, ?)",
                    (created_at, "INFO", f"已重置本地模拟账户，初始资金 {initial_usdt:.2f} USDT"),
                )
        return wallet
