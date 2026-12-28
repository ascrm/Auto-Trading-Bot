"""自选分组、配置审计与持仓元数据持久化 Mixin。"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import aiosqlite

from binance_bot.config.settings import (
    BotConfig,
    flatten_watchlist_groups,
    migrate_watchlist_to_groups,
    validate_config,
    validate_watchlist,
    validate_watchlist_groups,
    validate_watchlist_tags,
)
from binance_bot.data.base_repo import BaseSQLiteRepository, _now_ms


class ConfigWatchlistRepositoryMixin(BaseSQLiteRepository):
    """封装 watchlist_*、bot_settings、settings_audit_log 与 positions 表操作。"""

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

    @staticmethod
    def _strip_watchlist_fields(raw: dict[str, Any]) -> dict[str, Any]:
        return {
            k: v
            for k, v in raw.items()
            if k not in ("watchlist", "watchlist_tags", "watchlist_groups")
        }

    async def get_bot_config(self) -> dict[str, Any] | None:
        """从 bot_settings 表读取运行配置字典（不含自选表字段）。"""
        conn = self._require_conn()
        cur = await conn.execute("SELECT config_json FROM bot_settings WHERE id = 1")
        row = await cur.fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(str(row["config_json"]))
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    async def save_bot_config(self, cfg: BotConfig, *, source: str = "system") -> BotConfig:
        """原子写入 bot_settings（剥离自选冗余字段）并记录键级变更审计日志。"""
        stripped = self._strip_watchlist_fields(cfg.model_dump(mode="json"))
        now = _now_ms()
        async with self._write_scope() as conn:
            cur = await conn.execute("SELECT config_json FROM bot_settings WHERE id = 1")
            prev_row = await cur.fetchone()
            prev_map: dict[str, Any] = {}
            if prev_row is not None:
                try:
                    loaded = json.loads(str(prev_row["config_json"]))
                    if isinstance(loaded, dict):
                        prev_map = loaded
                except (TypeError, ValueError):
                    prev_map = {}

            diff: dict[str, dict[str, Any]] = {}
            all_keys = set(prev_map.keys()) | set(stripped.keys())
            for k in sorted(all_keys):
                if prev_map.get(k) != stripped.get(k):
                    diff[k] = {"old": prev_map.get(k), "new": stripped.get(k)}

            await conn.execute(
                """
                INSERT INTO bot_settings (id, config_json, updated_at_ms)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    config_json = excluded.config_json,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (json.dumps(stripped, ensure_ascii=False), now),
            )
            if diff:
                await conn.execute(
                    """
                    INSERT INTO settings_audit_log (source, diff_json, created_at_ms)
                    VALUES (?, ?, ?)
                    """,
                    (str(source or "system"), json.dumps(diff, ensure_ascii=False), now),
                )
        return cfg

    async def ensure_bot_config_seeded(self, fallback_cfg: BotConfig) -> BotConfig:
        """若 bot_settings 为空则用 fallback_cfg（如遗留 config.json）单次播种，并合并库内实时自选。"""
        stored = await self.get_bot_config()
        if stored is None:
            async with self._write_scope() as conn:
                cur = await conn.execute("SELECT config_json FROM bot_settings WHERE id = 1")
                row = await cur.fetchone()
                if row is None:
                    stripped = self._strip_watchlist_fields(fallback_cfg.model_dump(mode="json"))
                    now = _now_ms()
                    await conn.execute(
                        "INSERT INTO bot_settings (id, config_json, updated_at_ms) VALUES (1, ?, ?)",
                        (json.dumps(stripped, ensure_ascii=False), now),
                    )
                    stored = stripped
                else:
                    try:
                        parsed = json.loads(str(row["config_json"]))
                        stored = parsed if isinstance(parsed, dict) else {}
                    except (TypeError, ValueError):
                        stored = {}

        merged = dict(stored)
        wl = await self.get_watchlist_state()
        if wl is not None:
            merged["watchlist"] = wl["items"]
            merged["watchlist_tags"] = wl["tags"]
            merged["watchlist_groups"] = wl["groups"]
        else:
            merged["watchlist"] = fallback_cfg.watchlist
            merged["watchlist_tags"] = fallback_cfg.watchlist_tags
            merged["watchlist_groups"] = fallback_cfg.watchlist_groups
        return validate_config(merged)

    async def list_settings_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        """按时间倒序读取配置变更审计日志。"""
        conn = self._require_conn()
        eff = max(1, min(int(limit), 200))
        cur = await conn.execute(
            "SELECT id, source, diff_json, created_at_ms FROM settings_audit_log ORDER BY created_at_ms DESC, id DESC LIMIT ?",
            (eff,),
        )
        items: list[dict[str, Any]] = []
        for row in await cur.fetchall():
            try:
                diff = json.loads(str(row["diff_json"]))
            except (TypeError, ValueError):
                diff = {}
            items.append(
                {
                    "id": int(row["id"]),
                    "source": str(row["source"]),
                    "diff": diff,
                    "createdAtTs": int(row["created_at_ms"]),
                }
            )
        return items

    _POSITION_CORE_KEYS = (
        "symbol",
        "side",
        "strategy",
        "entry_price",
        "qty",
        "margin",
        "leverage",
        "stop_loss",
        "init_stop_loss",
        "take_profit",
        "stop_order_id",
        "take_profit_order_id",
        "peak_price",
        "trough_price",
        "entry_fee_share",
        "opened_at_ms",
        "partial_closed",
        "trailing_activated",
    )

    async def get_positions(self, mode: str) -> dict[str, dict[str, Any]]:
        """读取指定模式下全部结构化持仓元数据并无损还原 extra_json 字段。"""
        conn = self._require_conn()
        eff_mode = str(mode or "PAPER").upper()
        cur = await conn.execute(
            """
            SELECT symbol, side, strategy, entry_price, qty, margin, leverage,
                   stop_loss, init_stop_loss, take_profit, stop_order_id,
                   take_profit_order_id, peak_price, trough_price, entry_fee_share,
                   opened_at_ms, partial_closed, trailing_activated, extra_json
            FROM positions
            WHERE mode = ?
            """,
            (eff_mode,),
        )
        result: dict[str, dict[str, Any]] = {}
        for row in await cur.fetchall():
            sym = str(row["symbol"]).upper()
            try:
                extra = json.loads(str(row["extra_json"]))
                if not isinstance(extra, dict):
                    extra = {}
            except (TypeError, ValueError):
                extra = {}
            entry: dict[str, Any] = {
                **extra,
                "symbol": sym,
                "side": str(row["side"]).upper(),
                "strategy": str(row["strategy"] or ""),
                "entry_price": str(row["entry_price"]),
                "qty": str(row["qty"]),
                "margin": str(row["margin"]),
                "leverage": int(row["leverage"] or 3),
                "stop_loss": str(row["stop_loss"]),
                "init_stop_loss": str(row["init_stop_loss"]),
                "take_profit": str(row["take_profit"]),
                "stop_order_id": str(row["stop_order_id"] or ""),
                "take_profit_order_id": str(row["take_profit_order_id"] or ""),
                "peak_price": str(row["peak_price"]),
                "trough_price": str(row["trough_price"]),
                "entry_fee_share": str(row["entry_fee_share"]),
                "opened_at_ms": int(row["opened_at_ms"] or 0),
                "partial_closed": bool(row["partial_closed"]),
                "trailing_activated": bool(row["trailing_activated"]),
            }
            result[sym] = entry
        return result

    @classmethod
    def _position_row_params(cls, mode: str, symbol: str, pos: dict[str, Any], now_ms: int) -> tuple[Any, ...]:
        sym = str(symbol or pos.get("symbol") or "").upper()
        extra = {
            k: (str(v) if isinstance(v, Decimal) else v)
            for k, v in pos.items()
            if k not in cls._POSITION_CORE_KEYS
        }
        return (
            str(mode or "PAPER").upper(),
            sym,
            str(pos.get("side") or "LONG").upper(),
            str(pos.get("strategy") or ""),
            str(pos.get("entry_price") if pos.get("entry_price") is not None else "0"),
            str(pos.get("qty") if pos.get("qty") is not None else "0"),
            str(pos.get("margin") if pos.get("margin") is not None else "0"),
            int(pos.get("leverage") or 3),
            str(pos.get("stop_loss") if pos.get("stop_loss") is not None else "0"),
            str(pos.get("init_stop_loss") if pos.get("init_stop_loss") is not None else "0"),
            str(pos.get("take_profit") if pos.get("take_profit") is not None else "0"),
            str(pos.get("stop_order_id") or ""),
            str(pos.get("take_profit_order_id") or ""),
            str(pos.get("peak_price") if pos.get("peak_price") is not None else "0"),
            str(pos.get("trough_price") if pos.get("trough_price") is not None else "0"),
            str(pos.get("entry_fee_share") if pos.get("entry_fee_share") is not None else "0"),
            int(pos.get("opened_at_ms") or 0),
            1 if pos.get("partial_closed") else 0,
            1 if pos.get("trailing_activated") else 0,
            json.dumps(extra, ensure_ascii=False, default=str),
            now_ms,
        )

    _POSITION_UPSERT_SQL = """
        INSERT INTO positions (
            mode, symbol, side, strategy, entry_price, qty, margin, leverage,
            stop_loss, init_stop_loss, take_profit, stop_order_id,
            take_profit_order_id, peak_price, trough_price, entry_fee_share,
            opened_at_ms, partial_closed, trailing_activated, extra_json, updated_at_ms
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(mode, symbol) DO UPDATE SET
            side = excluded.side,
            strategy = excluded.strategy,
            entry_price = excluded.entry_price,
            qty = excluded.qty,
            margin = excluded.margin,
            leverage = excluded.leverage,
            stop_loss = excluded.stop_loss,
            init_stop_loss = excluded.init_stop_loss,
            take_profit = excluded.take_profit,
            stop_order_id = excluded.stop_order_id,
            take_profit_order_id = excluded.take_profit_order_id,
            peak_price = excluded.peak_price,
            trough_price = excluded.trough_price,
            entry_fee_share = excluded.entry_fee_share,
            opened_at_ms = excluded.opened_at_ms,
            partial_closed = excluded.partial_closed,
            trailing_activated = excluded.trailing_activated,
            extra_json = excluded.extra_json,
            updated_at_ms = excluded.updated_at_ms
    """

    async def upsert_position(self, mode: str, symbol: str, pos: dict[str, Any]) -> None:
        """按 (mode, symbol) 增量更新单条持仓元数据。"""
        now = _now_ms()
        async with self._write_scope() as conn:
            await conn.execute(self._POSITION_UPSERT_SQL, self._position_row_params(mode, symbol, pos, now))

    async def delete_position(self, mode: str, symbol: str) -> None:
        async with self._write_scope() as conn:
            await conn.execute(
                "DELETE FROM positions WHERE mode = ? AND symbol = ?",
                (str(mode or "PAPER").upper(), str(symbol).upper()),
            )

    async def clear_positions(self, mode: str) -> None:
        async with self._write_scope() as conn:
            await conn.execute("DELETE FROM positions WHERE mode = ?", (str(mode or "PAPER").upper(),))

    async def replace_positions(self, mode: str, positions_map: dict[str, dict[str, Any]]) -> None:
        """在原子作用域内同步指定模式的全部持仓行（清理已平仓标的并 upsert 活跃持仓）。"""
        eff_mode = str(mode or "PAPER").upper()
        now = _now_ms()
        keep_syms = [str(k).upper() for k in positions_map]
        async with self._write_scope() as conn:
            if not keep_syms:
                await conn.execute("DELETE FROM positions WHERE mode = ?", (eff_mode,))
            else:
                placeholders = ", ".join("?" for _ in keep_syms)
                await conn.execute(
                    f"DELETE FROM positions WHERE mode = ? AND symbol NOT IN ({placeholders})",
                    [eff_mode, *keep_syms],
                )
                rows = [
                    self._position_row_params(eff_mode, sym, pos, now)
                    for sym, pos in positions_map.items()
                    if isinstance(pos, dict)
                ]
                if rows:
                    await conn.executemany(self._POSITION_UPSERT_SQL, rows)
