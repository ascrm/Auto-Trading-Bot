"""基于 Parquet + DuckDB 的本地历史行情数据湖（跨进程文件锁 + 断档检测增量同步）。"""

from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import sys
import threading
import time
import uuid
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import aiohttp
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from binance_bot.config.settings import MARKET_DIR, normalize_market, to_binance_symbol

TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 7 * 86_400_000,
    "1M": 30 * 86_400_000,
}

_KLINE_COLS = ("ts", "open", "high", "low", "close", "volume")
_OI_COLS = ("ts", "value")
_RATIO_COLS = ("ts", "ratio")
_FUNDING_COLS = ("ts", "rate")

_KLINE_SCHEMA = pa.schema(
    [
        ("ts", pa.int64()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
    ]
)
_OI_SCHEMA = pa.schema([("ts", pa.int64()), ("value", pa.float64())])
_RATIO_SCHEMA = pa.schema([("ts", pa.int64()), ("ratio", pa.float64())])
_FUNDING_SCHEMA = pa.schema([("ts", pa.int64()), ("rate", pa.float64())])

_MONTH_STEM_RE = re.compile(r"^\d{4}-\d{2}$")
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}

_FIVE_MIN_MS = 300_000
_EIGHT_HOUR_MS = 8 * 3_600_000
_DERIV_RETENTION_MS = 30 * 86_400_000
_VISION_METRICS_BASE = "https://data.binance.vision/data/futures/um/daily/metrics"


def _parse_vision_ts_ms(raw: str) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        val = int(text)
        return val if val >= 1_000_000_000_000 else val * 1000
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text[:19], fmt).replace(tzinfo=UTC)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return None


def _parse_metrics_zip(raw_bytes: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析币安官方 daily metrics ZIP 包（兼容有表头与无表头历史格式）。"""
    oi_rows: list[dict[str, Any]] = []
    ratio_rows: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            return oi_rows, ratio_rows
        with zf.open(csv_names[0]) as fh:
            reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
            ts_idx, oi_idx, ratio_idx = 0, 3, -1
            for row in reader:
                if not row or len(row) < 4:
                    continue
                first = row[0].strip().lower()
                if first in ("create_time", "timestamp"):
                    cols = [c.strip().lower() for c in row]
                    ts_idx = cols.index(first)
                    if "sum_open_interest_value" in cols:
                        oi_idx = cols.index("sum_open_interest_value")
                    if "sum_taker_long_short_vol_ratio" in cols:
                        ratio_idx = cols.index("sum_taker_long_short_vol_ratio")
                    continue
                ts_ms = _parse_vision_ts_ms(row[ts_idx])
                if ts_ms is None:
                    continue
                try:
                    if 0 <= oi_idx < len(row) and row[oi_idx].strip():
                        oi_rows.append({"ts": ts_ms, "value": float(row[oi_idx])})
                except ValueError:
                    pass
                try:
                    r_col = ratio_idx if ratio_idx >= 0 else (len(row) - 1)
                    if 0 <= r_col < len(row) and row[r_col].strip():
                        ratio_rows.append({"ts": ts_ms, "ratio": float(row[r_col])})
                except ValueError:
                    pass
    return oi_rows, ratio_rows


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_interval(interval: str) -> str:
    """隔离 Windows NTFS 大小写不敏感目录名冲突（1m 与 1M）。"""
    text = str(interval or "").strip()
    if text == "1M":
        return "1month"
    return text


def _get_thread_lock(key: str) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _file_lock(lock_path: Path, timeout_sec: float = 15.0) -> Iterator[None]:
    """进程内线程锁 + OS 级跨进程文件锁，保护月度 Parquet 读写合并与原子替换。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _get_thread_lock(str(lock_path.resolve()))
    deadline = time.monotonic() + timeout_sec
    if not thread_lock.acquire(timeout=max(0.1, timeout_sec)):
        raise TimeoutError(f"等待行情文件线程锁超时: {lock_path}")
    try:
        with lock_path.open("a+b") as fh:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"\0")
                    fh.flush()
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待行情跨进程文件锁超时: {lock_path}") from exc
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待行情跨进程文件锁超时: {lock_path}") from exc
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
    finally:
        thread_lock.release()


def _month_key_utc(ts_ms: int) -> str:
    dt = datetime.fromtimestamp(max(0, int(ts_ms)) / 1000.0, tz=UTC)
    return f"{dt.year:04d}-{dt.month:02d}"


def _list_relevant_parquet_files(base_dir: Path, start_ms: int, end_ms: int) -> list[str]:
    if not base_dir.exists():
        return []
    start_ym = _month_key_utc(start_ms)
    end_ym = _month_key_utc(end_ms)
    files: list[str] = []
    for path in sorted(base_dir.glob("*.parquet")):
        stem = path.stem
        if not _MONTH_STEM_RE.match(stem) or (start_ym <= stem <= end_ym):
            files.append(path.as_posix())
    return files


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ordered = sorted((int(a), int(b)) for a, b in ranges if int(b) >= int(a))
    if not ordered:
        return []
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _find_missing_ranges(
    existing_ts: list[int],
    start_ms: int,
    end_ms: int,
    step_ms: int,
    *,
    gap_multiplier: float = 2.5,
    refresh_tail: bool = False,
) -> list[tuple[int, int]]:
    """检测 [start_ms, end_ms] 内的头部缺口、中间断档与尾部缺口。"""
    s_ms = int(start_ms)
    e_ms = int(end_ms)
    if e_ms <= s_ms:
        return []
    if not existing_ts:
        return [(s_ms, e_ms)]

    gaps: list[tuple[int, int]] = []
    if existing_ts[0] > s_ms + int(step_ms * 1.5):
        gaps.append((s_ms, existing_ts[0] - 1))

    max_step = max(int(step_ms * gap_multiplier), step_ms + 1)
    mid_gaps: list[tuple[int, int]] = []
    for t1, t2 in pairwise(existing_ts):
        if t2 - t1 > max_step:
            gap_item = (t1 + 1, t2 - 1)
            if mid_gaps and gap_item[0] <= mid_gaps[-1][1] + 50 * step_ms:
                mid_gaps[-1] = (mid_gaps[-1][0], gap_item[1])
            else:
                mid_gaps.append(gap_item)
    if len(mid_gaps) > 4:
        mid_gaps = [(mid_gaps[0][0], mid_gaps[-1][1])]
    gaps.extend(mid_gaps)

    if refresh_tail:
        gaps.append((max(s_ms, existing_ts[-1]), e_ms))
    elif e_ms - existing_ts[-1] > int(step_ms * 1.5):
        gaps.append((existing_ts[-1] + 1, e_ms))

    return _merge_ranges(gaps)


class MarketDataStore:
    """按 dataset/symbol/interval/YYYY-MM.parquet 分区管理的本地行情数据湖。"""

    def __init__(self, market_dir: Path | str | None = None) -> None:
        self.market_dir = Path(market_dir) if market_dir is not None else MARKET_DIR
        self.market_dir.mkdir(parents=True, exist_ok=True)

    def _dir(self, dataset: str, symbol: str, interval: str | None = None) -> Path:
        sym = to_binance_symbol(symbol)
        if interval:
            return self.market_dir / dataset / sym / _safe_interval(interval)
        return self.market_dir / dataset / sym

    def _write_monthly_parquet(
        self,
        base_dir: Path,
        rows: list[dict[str, Any]],
        schema: pa.Schema,
        fields: tuple[str, ...],
    ) -> None:
        if not rows:
            return
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            ym = _month_key_utc(int(row["ts"]))
            buckets[ym].append(row)

        base_dir.mkdir(parents=True, exist_ok=True)
        for ym, month_rows in sorted(buckets.items()):
            target = base_dir / f"{ym}.parquet"
            lock_path = base_dir / f".{ym}.lock"
            with _file_lock(lock_path):
                merged: dict[int, dict[str, Any]] = {}
                if target.exists():
                    existing_table = pq.read_table(target)
                    existing_dict = existing_table.to_pydict()
                    ts_col = existing_dict.get("ts") or []
                    for i, raw_ts in enumerate(ts_col):
                        ts_val = int(raw_ts)
                        merged[ts_val] = {
                            col: (ts_val if col == "ts" else float(existing_dict[col][i]))
                            for col in fields
                        }
                for row in month_rows:
                    ts_val = int(row["ts"])
                    merged[ts_val] = {
                        col: (ts_val if col == "ts" else float(row[col]))
                        for col in fields
                    }

                sorted_ts = sorted(merged)
                pydict = {col: [merged[t][col] for t in sorted_ts] for col in fields}
                table = pa.Table.from_pydict(pydict, schema=schema)
                tmp_path = target.with_name(
                    f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
                )
                try:
                    pq.write_table(table, tmp_path, compression="snappy")
                    for attempt in range(12):
                        try:
                            os.replace(tmp_path, target)
                            break
                        except PermissionError:
                            if attempt >= 11:
                                raise
                            time.sleep(min(0.5, 0.05 * (attempt + 1)))
                finally:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass

    def _query_parquet(
        self,
        base_dir: Path,
        columns: tuple[str, ...],
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        files = _list_relevant_parquet_files(base_dir, start_ms, end_ms)
        if not files:
            return []
        col_sql = ", ".join(columns)
        con = duckdb.connect(":memory:")
        try:
            rows = con.execute(
                f"SELECT {col_sql} FROM read_parquet(?) WHERE ts >= ? AND ts <= ? ORDER BY ts ASC",
                [files, int(start_ms), int(end_ms)],
            ).fetchall()
        finally:
            con.close()

        dedup: dict[int, dict[str, Any]] = {}
        for row in rows:
            ts_val = int(row[0])
            dedup[ts_val] = {
                col: (ts_val if col == "ts" else float(val))
                for col, val in zip(columns, row, strict=True)
            }
        return [dedup[t] for t in sorted(dedup)]

    def load_klines(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        market: str = "futures",
    ) -> list[dict[str, Any]]:
        """从本地 Parquet 数据湖同步读取指定区间 K 线（供回测子进程与异步包装调用）。"""
        dataset = f"klines_{normalize_market(market)}"
        base_dir = self._dir(dataset, symbol, timeframe)
        return self._query_parquet(base_dir, _KLINE_COLS, start_ms, end_ms)

    def load_derivatives(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """读取指定区间的 5m 持仓量、5m 主动买卖比与资金费率历史。"""
        oi_hist = self._query_parquet(
            self._dir("open_interest_5m", symbol), _OI_COLS, start_ms, end_ms
        )
        ratio_hist = self._query_parquet(
            self._dir("taker_ratio_5m", symbol), _RATIO_COLS, start_ms, end_ms
        )
        fund_hist = self._query_parquet(
            self._dir("funding_rate", symbol), _FUNDING_COLS, start_ms, end_ms
        )
        return oi_hist, ratio_hist, fund_hist

    def load_funding_rates(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        """仅读取资金费率历史（供 S1 策略优化跳过无关 5m OI/TakerRatio 扫描）。"""
        return self._query_parquet(
            self._dir("funding_rate", symbol), _FUNDING_COLS, start_ms, end_ms
        )

    async def sync_funding_rates(
        self,
        rest: Any,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        """仅增量补齐资金费率序列（跳过 5m metrics ZIP 归档与 OI/主动买卖比 REST 翻页）。"""
        sym = to_binance_symbol(symbol)
        s_ms = int(start_ms)
        e_ms = int(end_ms)
        if e_ms <= s_ms:
            return []
        existing = await asyncio.to_thread(self.load_funding_rates, sym, s_ms, e_ms)
        fund_ts = [int(r["ts"]) for r in existing]
        await self._sync_funding_series(
            rest,
            sym,
            self._dir("funding_rate", sym),
            fund_ts,
            s_ms,
            e_ms,
            _now_ms(),
        )
        return await asyncio.to_thread(self.load_funding_rates, sym, s_ms, e_ms)

    async def sync_klines(
        self,
        rest: Any,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        market: str = "futures",
    ) -> list[dict[str, Any]]:
        """增量检测并补齐缺失区间（含中间断档）后返回完整 K 线列表。"""
        if timeframe not in TIMEFRAME_MS:
            raise ValueError(f"不支持的周期: {timeframe}")
        sym = to_binance_symbol(symbol)
        mkt = normalize_market(market)
        s_ms = int(start_ms)
        e_ms = int(end_ms)
        if e_ms <= s_ms:
            return []

        step_ms = TIMEFRAME_MS[timeframe]
        base_dir = self._dir(f"klines_{mkt}", sym, timeframe)
        existing = await asyncio.to_thread(self.load_klines, sym, timeframe, s_ms, e_ms, mkt)
        existing_ts = [int(bar["ts"]) for bar in existing]
        gaps = _find_missing_ranges(
            existing_ts,
            s_ms,
            e_ms,
            step_ms,
            gap_multiplier=2.0,
            refresh_tail=(e_ms >= _now_ms() - step_ms),
        )
        for g_start, g_end in gaps:
            fetched = await rest.fetch_ohlcv_range(
                sym, timeframe, g_start, g_end, market=mkt, step_ms=step_ms
            )
            if fetched:
                await asyncio.to_thread(
                    self._write_monthly_parquet, base_dir, fetched, _KLINE_SCHEMA, _KLINE_COLS
                )
        return await asyncio.to_thread(self.load_klines, sym, timeframe, s_ms, e_ms, mkt)

    async def _sync_backward_5m_series(
        self,
        base_dir: Path,
        existing_ts: list[int],
        start_ms: int,
        end_ms: int,
        fetch_page: Any,
        schema: pa.Schema,
        fields: tuple[str, ...],
        now_ms: int,
    ) -> None:
        if end_ms <= start_ms:
            return
        gaps = _find_missing_ranges(
            existing_ts,
            start_ms,
            end_ms,
            _FIVE_MIN_MS,
            gap_multiplier=3.0,
            refresh_tail=(end_ms >= now_ms - _FIVE_MIN_MS),
        )
        for g_start, g_end in gaps:
            collected: dict[int, dict[str, Any]] = {}
            end_cursor = g_end
            for _ in range(30):
                if end_cursor <= g_start:
                    break
                batch = await fetch_page(start_time=g_start, end_time=end_cursor)
                if not batch:
                    break
                for item in batch:
                    collected[int(item["ts"])] = item
                first_ts = min(int(item["ts"]) for item in batch)
                if first_ts >= end_cursor or len(batch) < 500:
                    break
                end_cursor = first_ts - 1
                await asyncio.sleep(0.03)
            if collected:
                rows = [collected[t] for t in sorted(collected)]
                await asyncio.to_thread(self._write_monthly_parquet, base_dir, rows, schema, fields)

    async def _sync_funding_series(
        self,
        rest: Any,
        symbol: str,
        base_dir: Path,
        existing_ts: list[int],
        start_ms: int,
        end_ms: int,
        now_ms: int,
    ) -> None:
        if end_ms <= start_ms:
            return
        gaps = _find_missing_ranges(
            existing_ts,
            start_ms,
            end_ms,
            _EIGHT_HOUR_MS,
            gap_multiplier=2.5,
            refresh_tail=(end_ms >= now_ms - _EIGHT_HOUR_MS),
        )
        for g_start, g_end in gaps:
            collected: dict[int, dict[str, Any]] = {}
            cursor = g_start
            for _ in range(20):
                if cursor > g_end:
                    break
                batch = await rest.fetch_funding_rate_hist(
                    symbol, limit=1000, start_time=cursor, end_time=g_end
                )
                if not batch:
                    break
                for item in batch:
                    collected[int(item["ts"])] = item
                next_cursor = max(int(item["ts"]) for item in batch) + 1
                if next_cursor <= cursor or len(batch) < 1000:
                    break
                cursor = next_cursor
                await asyncio.sleep(0.03)
            if collected:
                rows = [collected[t] for t in sorted(collected)]
                await asyncio.to_thread(
                    self._write_monthly_parquet, base_dir, rows, _FUNDING_SCHEMA, _FUNDING_COLS
                )

    async def sync_binance_vision_metrics(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
        *,
        proxy: str | None = None,
        max_days: int = 180,
    ) -> tuple[int, int]:
        """从 data.binance.vision 并发拉取每日 5m metrics 归档并入湖（突破 REST 30 天限制）。"""
        sym = to_binance_symbol(symbol)
        s_ms = int(start_ms)
        yesterday_end = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(seconds=1)
        e_ms = min(int(end_ms), int(yesterday_end.timestamp() * 1000))
        if e_ms <= s_ms:
            return 0, 0

        start_day = datetime.fromtimestamp(s_ms / 1000.0, tz=UTC).date()
        end_day = datetime.fromtimestamp(e_ms / 1000.0, tz=UTC).date()
        if (end_day - start_day).days + 1 > max_days:
            start_day = end_day - timedelta(days=max_days - 1)

        oi_existing, ratio_existing, _ = await asyncio.to_thread(self.load_derivatives, sym, s_ms, e_ms)
        covered_oi_days = {
            datetime.fromtimestamp(int(r["ts"]) / 1000.0, tz=UTC).date() for r in oi_existing
        }
        covered_ratio_days = {
            datetime.fromtimestamp(int(r["ts"]) / 1000.0, tz=UTC).date() for r in ratio_existing
        }
        missing_days = [
            start_day + timedelta(days=offset)
            for offset in range((end_day - start_day).days + 1)
            if (start_day + timedelta(days=offset)) not in covered_oi_days
            or (start_day + timedelta(days=offset)) not in covered_ratio_days
        ]
        if not missing_days:
            return 0, 0

        sem = asyncio.Semaphore(6)
        oi_collected: list[dict[str, Any]] = []
        ratio_collected: list[dict[str, Any]] = []
        timeout = aiohttp.ClientTimeout(total=25, sock_connect=10, sock_read=20)

        async def _download_day(session: aiohttp.ClientSession, day_str: str) -> None:
            url = f"{_VISION_METRICS_BASE}/{sym}/{sym}-metrics-{day_str}.zip"
            async with sem:
                try:
                    async with session.get(url, proxy=proxy or None) as resp:
                        if resp.status != 200:
                            return
                        raw = await resp.read()
                except (aiohttp.ClientError, TimeoutError, OSError):
                    return
            try:
                oi_rows, ratio_rows = await asyncio.to_thread(_parse_metrics_zip, raw)
            except (zipfile.BadZipFile, OSError, ValueError) as exc:
                self._logger.warning("vision_metrics_zip_skipped", symbol=sym, day=day_str, error=str(exc))
                return
            if oi_rows:
                oi_collected.extend(oi_rows)
            if ratio_rows:
                ratio_collected.extend(ratio_rows)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            await asyncio.gather(*[_download_day(session, d.isoformat()) for d in missing_days])

        if oi_collected:
            await asyncio.to_thread(
                self._write_monthly_parquet,
                self._dir("open_interest_5m", sym),
                oi_collected,
                _OI_SCHEMA,
                _OI_COLS,
            )
        if ratio_collected:
            await asyncio.to_thread(
                self._write_monthly_parquet,
                self._dir("taker_ratio_5m", sym),
                ratio_collected,
                _RATIO_SCHEMA,
                _RATIO_COLS,
            )
        return len(oi_collected), len(ratio_collected)

    async def sync_derivatives(
        self,
        rest: Any,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """分别校验并增量补齐 OI、主动买卖比与资金费率三类衍生品历史序列。"""
        sym = to_binance_symbol(symbol)
        s_ms = int(start_ms)
        e_ms = int(end_ms)
        if e_ms <= s_ms:
            return [], [], []

        now_ms = _now_ms()
        archive_cutoff = now_ms - _DERIV_RETENTION_MS
        if s_ms < archive_cutoff:
            await self.sync_binance_vision_metrics(
                sym,
                s_ms,
                min(e_ms, archive_cutoff + 86_400_000),
                proxy=getattr(rest, "proxy", None),
            )

        oi_existing, ratio_existing, fund_existing = await asyncio.to_thread(
            self.load_derivatives, sym, s_ms, e_ms
        )
        deriv_min_start = max(s_ms, archive_cutoff)
        oi_ts = [int(r["ts"]) for r in oi_existing if int(r["ts"]) >= deriv_min_start]
        ratio_ts = [int(r["ts"]) for r in ratio_existing if int(r["ts"]) >= deriv_min_start]
        fund_ts = [int(r["ts"]) for r in fund_existing]

        async def _fetch_oi_page(*, start_time: int, end_time: int) -> list[dict[str, Any]]:
            return await rest.fetch_open_interest_hist(
                sym, period="5m", limit=500, start_time=start_time, end_time=end_time
            )

        async def _fetch_ratio_page(*, start_time: int, end_time: int) -> list[dict[str, Any]]:
            return await rest.fetch_taker_ratio_hist(
                sym, period="5m", limit=500, start_time=start_time, end_time=end_time
            )

        await self._sync_backward_5m_series(
            self._dir("open_interest_5m", sym),
            oi_ts,
            deriv_min_start,
            e_ms,
            _fetch_oi_page,
            _OI_SCHEMA,
            _OI_COLS,
            now_ms,
        )
        await self._sync_backward_5m_series(
            self._dir("taker_ratio_5m", sym),
            ratio_ts,
            deriv_min_start,
            e_ms,
            _fetch_ratio_page,
            _RATIO_SCHEMA,
            _RATIO_COLS,
            now_ms,
        )
        await self._sync_funding_series(
            rest,
            sym,
            self._dir("funding_rate", sym),
            fund_ts,
            s_ms,
            e_ms,
            now_ms,
        )
        return await asyncio.to_thread(self.load_derivatives, sym, s_ms, e_ms)
