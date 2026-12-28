"""Pydantic v2 配置模型、环境变量加载与原子持久化工具。"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[4]


def _resolve_env_path() -> Path:
    explicit = os.getenv("BOT_ENV_PATH")
    if explicit:
        return Path(explicit)
    if os.getenv("BOT_DATA_DIR"):
        return Path(os.environ["BOT_DATA_DIR"]) / ".env"
    return PROJECT_ROOT / ".env"


ENV_PATH = _resolve_env_path()
DATA_DIR = Path(os.getenv("BOT_DATA_DIR") or (PROJECT_ROOT / "data"))
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "trading.db"
MARKET_DIR = DATA_DIR / "market"
LOG_DIR = DATA_DIR / "logs"
STRATEGY_PROFILES_DIR = DATA_DIR / "strategy_profiles"
OPT_ARTIFACTS_DIR = DATA_DIR / "opt_artifacts"

UI_EDITABLE_ENV_KEYS = (
    "RUN_MODE",
    "BINANCE_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "BINANCE_TESTNET_API_KEY",
    "BINANCE_TESTNET_API_SECRET",
    "NOTIFY_WEBHOOK_URL",
    "OPT_LLM_BASE_URL",
    "OPT_LLM_API_KEY",
    "OPT_LLM_MODEL",
    "OPT_LLM_TIMEOUT_SEC",
)

ALLOWED_MODES = ("PAPER", "TESTNET", "LIVE")
ALLOWED_MARKETS = ("spot", "futures")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d", "1w", "1M")
ALLOWED_STRATEGIES = (
    "s1_donchian",
    "s2a_squeeze_long",
    "s2b_exhaustion_short",
    "s2_both",
    "s2_oi_funding",
)
MAX_WATCHLIST_SIZE = 100
MAX_WATCHLIST_TAGS = 30
MAX_WATCHLIST_GROUPS = 20
MAX_S1_POOL_SIZE = 40
DEFAULT_WATCHLIST_GROUP_ID = "default_futures"
DEFAULT_WATCHLIST_GROUP_NAME = "合约"
ALLOWED_TAG_COLORS = ("blue", "green", "yellow", "red", "purple", "cyan", "slate")

DEFAULT_S1_POOL = (
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "SUIUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "AAVEUSDT",
    "ADAUSDT",
    "LTCUSDT",
    "NEARUSDT",
    "ARBUSDT",
    "OPUSDT",
    "APTUSDT",
)


def default_watchlist() -> list[dict[str, Any]]:
    """返回默认关注的币种列表副本。"""
    return [
        {"symbol": "BTCUSDT", "market": "spot", "label": "BTC 现货", "tagIds": [], "addedAtTs": 0},
        {"symbol": "ETHUSDT", "market": "futures", "label": "ETH 永续", "tagIds": [], "addedAtTs": 0},
        {"symbol": "SOLUSDT", "market": "futures", "label": "SOL 永续", "tagIds": [], "addedAtTs": 0},
        {"symbol": "ANTUSDT", "market": "futures", "label": "Anthropic", "tagIds": [], "addedAtTs": 0},
    ]


def default_watchlist_groups() -> list[dict[str, Any]]:
    """返回默认分组驱动的自选列表副本。"""
    return [
        {
            "id": DEFAULT_WATCHLIST_GROUP_ID,
            "name": DEFAULT_WATCHLIST_GROUP_NAME,
            "isDefault": True,
            "items": [
                {"symbol": "BTCUSDT", "market": "spot"},
                {"symbol": "ETHUSDT", "market": "futures"},
                {"symbol": "SOLUSDT", "market": "futures"},
                {"symbol": "ANTUSDT", "market": "futures"},
            ],
        }
    ]


def validate_watchlist_groups(raw_groups: Any) -> list[dict[str, Any]]:
    """校验并规范化自选分组列表，确保内置默认「合约」分组始终存在且不可删除。"""
    if raw_groups is None:
        return default_watchlist_groups()
    if not isinstance(raw_groups, list):
        raise TypeError("自选分组格式必须为数组")
    if len(raw_groups) > MAX_WATCHLIST_GROUPS:
        raise ValueError(f"最多支持创建 {MAX_WATCHLIST_GROUPS} 个分组")

    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    default_found = False

    for item in raw_groups:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise TypeError("分组项格式必须为对象")

        raw_id = str(item.get("id") or "").strip()[:48]
        is_default = not default_found and (
            raw_id == DEFAULT_WATCHLIST_GROUP_ID or bool(item.get("isDefault"))
        )
        if is_default:
            default_found = True
            group_id = DEFAULT_WATCHLIST_GROUP_ID
            name = DEFAULT_WATCHLIST_GROUP_NAME
        else:
            name = str(item.get("name") or "").strip()
            if not name or len(name) > 12:
                raise ValueError("分组名称长度须为 1–12 个字符")
            group_id = raw_id if raw_id and raw_id != DEFAULT_WATCHLIST_GROUP_ID else f"grp_{uuid.uuid4().hex[:8]}"
            while group_id in seen_ids:
                group_id = f"grp_{uuid.uuid4().hex[:8]}"

        name_key = name.casefold()
        if name_key in seen_names:
            raise ValueError(f"分组名称重复：{name}")
        seen_names.add(name_key)
        seen_ids.add(group_id)

        raw_items = item.get("items") or []
        if not isinstance(raw_items, list):
            raise TypeError("分组币种列表格式必须为数组")

        group_items: list[dict[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for ref in raw_items:
            if isinstance(ref, BaseModel):
                ref = ref.model_dump()
            if not isinstance(ref, dict):
                raise TypeError("分组币种项格式必须为对象")
            sym = to_binance_symbol(ref.get("symbol", ""))
            mkt = normalize_market(ref.get("market", "futures"))
            pair = (sym, mkt)
            if pair in seen_pairs:
                continue
            if len(group_items) >= MAX_WATCHLIST_SIZE:
                raise ValueError(f"单个分组最多支持 {MAX_WATCHLIST_SIZE} 个标的")
            seen_pairs.add(pair)
            group_items.append({"symbol": sym, "market": mkt})

        result.append(
            {
                "id": group_id,
                "name": name,
                "isDefault": is_default,
                "items": group_items,
            }
        )

    if not default_found:
        if DEFAULT_WATCHLIST_GROUP_NAME.casefold() in seen_names:
            raise ValueError(f"分组名称不能与默认分组「{DEFAULT_WATCHLIST_GROUP_NAME}」重复")
        if len(result) >= MAX_WATCHLIST_GROUPS:
            raise ValueError(f"最多支持创建 {MAX_WATCHLIST_GROUPS} 个分组")
        result.insert(
            0,
            {
                "id": DEFAULT_WATCHLIST_GROUP_ID,
                "name": DEFAULT_WATCHLIST_GROUP_NAME,
                "isDefault": True,
                "items": [],
            },
        )
    return result


def flatten_watchlist_groups(
    groups: list[dict[str, Any]],
    existing_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按分组顺序展平去重自选币种，保留已有条目元数据并兼容行情订阅与回测白名单。"""
    meta_map: dict[tuple[str, str], dict[str, Any]] = {}
    if existing_items:
        for item in existing_items:
            if not isinstance(item, dict):
                continue
            try:
                sym = to_binance_symbol(item.get("symbol", ""))
                mkt = normalize_market(item.get("market", "futures"))
            except ValueError:
                continue
            meta_map[(sym, mkt)] = item

    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        for ref in group.get("items") or []:
            sym = to_binance_symbol(ref.get("symbol", ""))
            mkt = normalize_market(ref.get("market", "futures"))
            pair = (sym, mkt)
            if pair in seen:
                continue
            seen.add(pair)
            prev = meta_map.get(pair) or {}
            raw_tag_ids = prev.get("tagIds")
            tag_ids = [str(t) for t in raw_tag_ids if str(t).strip()] if isinstance(raw_tag_ids, list) else []
            try:
                added_at = int(prev.get("addedAtTs") or 0)
            except (TypeError, ValueError):
                added_at = 0
            result.append(
                {
                    "symbol": sym,
                    "market": mkt,
                    "label": str(prev.get("label") or "").strip()[:24],
                    "tagIds": tag_ids,
                    "addedAtTs": added_at,
                }
            )
    return result


def migrate_watchlist_to_groups(
    items: list[dict[str, Any]], tags: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """将旧版扁平自选与多对多标签无损迁移为分组驱动结构。"""
    default_items = [{"symbol": w["symbol"], "market": w["market"]} for w in items]
    migrated: list[dict[str, Any]] = [
        {
            "id": DEFAULT_WATCHLIST_GROUP_ID,
            "name": DEFAULT_WATCHLIST_GROUP_NAME,
            "isDefault": True,
            "items": default_items,
        }
    ]
    for tag in tags:
        tid = str(tag.get("id") or "")
        tag_name = str(tag.get("name") or "").strip()
        if not tid or not tag_name or tag_name.casefold() == DEFAULT_WATCHLIST_GROUP_NAME.casefold():
            continue
        if len(migrated) >= MAX_WATCHLIST_GROUPS:
            break
        group_items = [
            {"symbol": w["symbol"], "market": w["market"]}
            for w in items
            if tid in (w.get("tagIds") or [])
        ]
        migrated.append(
            {
                "id": tid,
                "name": tag_name,
                "isDefault": False,
                "items": group_items,
            }
        )
    return validate_watchlist_groups(migrated)


def validate_watchlist_tags(raw_tags: Any) -> list[dict[str, Any]]:
    """校验、去重并重排多对多自选分类标签。"""
    if raw_tags is None:
        return []
    if not isinstance(raw_tags, list):
        raise TypeError("自选标签列表格式必须为数组")
    if len(raw_tags) > MAX_WATCHLIST_TAGS:
        raise ValueError(f"最多支持创建 {MAX_WATCHLIST_TAGS} 个标签")

    normalized: list[tuple[int, int, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()

    for idx, item in enumerate(raw_tags):
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise TypeError("标签项格式必须为对象")

        name = str(item.get("name") or "").strip()
        if not name or len(name) > 12:
            raise ValueError("标签名称长度须为 1–12 个字符")
        name_key = name.casefold()
        if name_key in seen_names:
            raise ValueError(f"标签名称重复：{name}")
        seen_names.add(name_key)

        color = str(item.get("color") or "blue").strip().lower()
        if color not in ALLOWED_TAG_COLORS:
            raise ValueError(f"不支持的标签配色：{color}")

        raw_id = str(item.get("id") or "").strip()[:48]
        tag_id = raw_id if raw_id else f"tag_{uuid.uuid4().hex[:8]}"
        while tag_id in seen_ids:
            tag_id = f"tag_{uuid.uuid4().hex[:8]}"
        seen_ids.add(tag_id)

        raw_order = item.get("order")
        try:
            order_val = idx if raw_order is None or isinstance(raw_order, bool) else int(raw_order)
        except (TypeError, ValueError):
            order_val = idx

        normalized.append(
            (order_val, idx, {"id": tag_id, "name": name, "color": color, "order": order_val})
        )

    normalized.sort(key=lambda tup: (tup[0], tup[1]))
    result: list[dict[str, Any]] = []
    for new_order, (_, _, tag) in enumerate(normalized):
        tag["order"] = new_order
        result.append(tag)
    return result


def normalize_symbol(raw: str) -> str:
    """将交易对统一标准化为 BASE/USDT 格式。"""
    s = str(raw or "").strip().upper()
    if "/" not in s and s.endswith("USDT") and len(s) > 4:
        s = f"{s[:-4]}/USDT"
    parts = s.split("/")
    if len(parts) != 2 or not parts[0] or not parts[0].isalnum() or parts[1] != "USDT":
        raise ValueError("交易对格式须为 BASE/USDT 或 BASEUSDT，例如 BTC/USDT、ANTUSDT")
    return f"{parts[0]}/USDT"


def normalize_market(raw: str) -> str:
    """校验并标准化市场类型。"""
    market = str(raw or "spot").strip().lower()
    if market not in ALLOWED_MARKETS:
        raise ValueError(f"市场类型不支持，仅支持: {', '.join(ALLOWED_MARKETS)}")
    return market


def to_binance_symbol(symbol: str) -> str:
    """转换为币安接口使用的无斜杠交易对格式。"""
    return normalize_symbol(symbol).replace("/", "")


def mask_secret(secret: str) -> str:
    """对敏感密钥做脱敏掩码处理。"""
    raw = str(secret or "").strip()
    if not raw:
        return ""
    if len(raw) <= 7:
        return "****"
    return f"{raw[:3]}****{raw[-4:]}"


def mask_url_credentials(url: str) -> str:
    """对 URL 中的 user:pass@ 凭据做脱敏掩码。"""
    raw = str(url or "").strip()
    if not raw or "@" not in raw:
        return raw
    try:
        parsed = urlsplit(raw)
        if not parsed.username and not parsed.password:
            return raw
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        netloc = f"***@{host}{port_part}"
        return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    except ValueError:
        return re.sub(r"://[^/@\s]+@", "://***@", raw)


def is_masked_secret(value: str | None) -> bool:
    """判断传入字符串是否为掩码占位符。"""
    if value is None:
        return False
    return "****" in str(value)


def validate_watchlist(
    raw_list: Any,
    fallback_symbol: str | None = None,
    fallback_market: str | None = None,
    *,
    valid_tag_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """校验并去重币种列表；显式传入列表（含空数组）时不再回填默认币种。"""
    _ = (fallback_symbol, fallback_market)
    if raw_list is None:
        source = default_watchlist()
    elif not isinstance(raw_list, list):
        raise TypeError("币种列表格式必须为数组")
    else:
        source = raw_list

    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in source:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise TypeError("币种列表项格式必须为对象")
        sym = to_binance_symbol(item.get("symbol", ""))
        mkt = normalize_market(item.get("market", "futures"))
        label = str(item.get("label") or "").strip()[:24]
        try:
            added_at = int(item.get("addedAtTs") or 0)
        except (TypeError, ValueError):
            added_at = 0

        raw_tag_ids = item.get("tagIds") or []
        if not isinstance(raw_tag_ids, list):
            raise TypeError("tagIds 格式必须为数组")
        tag_ids: list[str] = []
        seen_tags: set[str] = set()
        for tid in raw_tag_ids:
            t_str = str(tid or "").strip()
            if not t_str or t_str in seen_tags:
                continue
            if valid_tag_ids is not None and t_str not in valid_tag_ids:
                continue
            seen_tags.add(t_str)
            tag_ids.append(t_str)

        pair = (sym, mkt)
        if pair in seen:
            continue
        if len(result) >= MAX_WATCHLIST_SIZE:
            raise ValueError(f"币种列表最多支持 {MAX_WATCHLIST_SIZE} 个标的")
        seen.add(pair)
        result.append(
            {
                "symbol": sym,
                "market": mkt,
                "label": label,
                "tagIds": tag_ids,
                "addedAtTs": added_at,
            }
        )
    return result


def validate_s1_pool(raw_pool: Any) -> list[str]:
    """校验并标准化策略一合约候选池（支持中英文逗号、分号、空格与换行）。"""
    if raw_pool is None:
        return list(DEFAULT_S1_POOL)
    if isinstance(raw_pool, str):
        items = [part.strip() for part in re.split(r"[\s,，;；]+", raw_pool.strip()) if part.strip()]
    elif isinstance(raw_pool, list):
        items = raw_pool
    else:
        raise TypeError("策略一标的池格式须为数组或分隔字符串")

    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        raw_sym = to_binance_symbol(str(item))
        if raw_sym in seen:
            continue
        if len(result) >= MAX_S1_POOL_SIZE:
            raise ValueError(f"策略一标的池最多支持 {MAX_S1_POOL_SIZE} 个合约")
        seen.add(raw_sym)
        result.append(raw_sym)
    return result or list(DEFAULT_S1_POOL)


class EnvSettings(BaseSettings):
    """环境变量配置（仅从系统环境与根目录 .env 加载）。"""

    model_config = SettingsConfigDict(
        env_file=ENV_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    run_mode: Literal["PAPER", "TESTNET", "LIVE"] = "PAPER"
    bus_backend: Literal["redis", "memory"] = "redis"
    redis_url: str = "redis://127.0.0.1:6379/0"
    http_proxy: str = ""
    https_proxy: str = ""
    binance_proxy: str = ""
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_testnet_api_key: str = ""
    binance_testnet_api_secret: str = ""
    notify_webhook_url: str = ""
    opt_llm_base_url: str = ""
    opt_llm_api_key: str = ""
    opt_llm_model: str = "deepseek-chat"
    opt_llm_timeout_sec: int = Field(default=90, ge=10, le=300)
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 8000

    @field_validator("run_mode", mode="before")
    @classmethod
    def _upper_mode(cls, val: Any) -> str:
        text = str(val or "PAPER").strip().upper()
        if text not in ALLOWED_MODES:
            return "PAPER"
        return text

    @field_validator("bus_backend", mode="before")
    @classmethod
    def _lower_bus_backend(cls, val: Any) -> str:
        text = str(val or "redis").strip().lower()
        return text if text in ("redis", "memory") else "redis"

    @property
    def effective_proxy(self) -> str:
        return (self.https_proxy or self.http_proxy or self.binance_proxy or "").strip()

    def active_credentials(self, mode: str | None = None) -> tuple[str, str]:
        eff = str(mode or self.run_mode).upper()
        if eff == "TESTNET":
            return self.binance_testnet_api_key.strip(), self.binance_testnet_api_secret.strip()
        if eff == "LIVE":
            return self.binance_api_key.strip(), self.binance_api_secret.strip()
        return "", ""


class WatchlistTag(BaseModel):
    """自选多对多分类标签。"""

    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str
    color: Literal["blue", "green", "yellow", "red", "purple", "cyan", "slate"] = "blue"
    order: int = 0


class WatchlistItem(BaseModel):
    """自选关注标的条目。"""

    model_config = ConfigDict(extra="ignore")

    symbol: str
    market: Literal["spot", "futures"] = "futures"
    label: str = ""
    tagIds: list[str] = Field(default_factory=list)
    addedAtTs: int = 0


class BotConfig(BaseModel):
    """机器人运行、双策略、风控护栏与通知配置。"""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["PAPER", "TESTNET", "LIVE"] = "PAPER"
    symbol: str = "BTC/USDT"
    market: Literal["spot", "futures"] = "spot"
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d", "1w", "1M"] = "1h"
    watchlist: list[dict[str, Any]] = Field(default_factory=default_watchlist)
    watchlist_tags: list[dict[str, Any]] = Field(default_factory=list)
    watchlist_groups: list[dict[str, Any]] | None = None

    # 账户与风控参数
    paper_initial_usdt: float = Field(default=500.0, ge=10.0)
    leverage: int = Field(default=3, ge=1, le=10)
    risk_per_trade_pct: float = Field(default=2.0, ge=0.2, le=10.0)
    max_notional_equity_ratio: float = Field(default=0.8, ge=0.1, le=3.0)
    max_concurrent_positions: int = Field(default=3, ge=1, le=10)
    daily_max_loss_pct: float = Field(default=6.0, ge=1.0, le=30.0)
    max_drawdown_pct: float = Field(default=20.0, ge=5.0, le=60.0)
    max_single_order_usdt: float = Field(default=500.0, ge=10.0)
    fat_finger_confirm_usdt: float = Field(default=200.0, ge=0.0)
    fee_rate: float = Field(default=0.0005, ge=0.0, le=0.02)
    slippage_rate: float = Field(default=0.0008, ge=0.0, le=0.02)

    # 双策略开关与扫描池参数
    enable_s1_donchian: bool = True
    s1_enable_short: bool = True
    s1_min_quote_volume: float = Field(default=100_000_000.0, ge=0.0)
    enable_s2a_squeeze_long: bool = True
    enable_s2b_exhaustion_short: bool = True
    s2_min_quote_volume: float = Field(default=30_000_000.0, ge=0.0)
    include_watchlist_in_scan: bool = True
    s1_pool: list[str] = Field(default_factory=lambda: list(DEFAULT_S1_POOL))
    active_s1_profile_id: str | None = None
    poll_interval_sec: int = Field(default=30, ge=10)

    # 告警与通知偏好
    notify_on_fill: bool = True
    notify_on_stop_loss: bool = True
    notify_on_disconnect: bool = True
    notify_on_error: bool = True
    notify_sound: bool = False

    @field_validator("mode", mode="before")
    @classmethod
    def _norm_mode(cls, val: Any) -> str:
        text = str(val or "PAPER").strip().upper()
        if text not in ALLOWED_MODES:
            return "PAPER"
        return text

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_symbol(cls, val: Any) -> str:
        return normalize_symbol(str(val or "BTC/USDT"))

    @field_validator("market", mode="before")
    @classmethod
    def _norm_market(cls, val: Any) -> str:
        return normalize_market(str(val or "spot"))

    @field_validator("timeframe", mode="before")
    @classmethod
    def _norm_tf(cls, val: Any) -> str:
        tf = str(val or "1h").strip()
        if tf not in ALLOWED_TIMEFRAMES:
            raise ValueError(f"K线周期不支持，仅支持: {', '.join(ALLOWED_TIMEFRAMES)}")
        return tf

    @field_validator("s1_pool", mode="before")
    @classmethod
    def _norm_s1_pool(cls, val: Any) -> list[str]:
        return validate_s1_pool(val)

    def model_post_init(self, context: Any, /) -> None:
        _ = context
        self.watchlist_tags = validate_watchlist_tags(self.watchlist_tags)
        if self.watchlist_groups is not None:
            self.watchlist_groups = validate_watchlist_groups(self.watchlist_groups)
            self.watchlist = flatten_watchlist_groups(self.watchlist_groups, existing_items=self.watchlist)
        else:
            valid_ids = {t["id"] for t in self.watchlist_tags}
            self.watchlist = validate_watchlist(self.watchlist, valid_tag_ids=valid_ids)
            self.watchlist_groups = migrate_watchlist_to_groups(self.watchlist, self.watchlist_tags)


def validate_http_url(url: str, label: str = "URL") -> str:
    """校验 URL 仅允许合法的 http:// 或 https:// 协议，空串直接透传。"""
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{label} 必须为合法的 http:// 或 https:// 地址")
    return text


def load_env_settings(env_path: Path | None = None) -> EnvSettings:
    """加载环境变量与 .env 文件；严格遵循 os.environ > .env > 默认值 优先级。"""
    target = env_path or ENV_PATH
    return EnvSettings(_env_file=target if target.exists() else None)


def validate_config(raw: dict[str, Any]) -> BotConfig:
    """校验字典并构建 BotConfig（自动忽略历史废弃字段）。"""
    if not isinstance(raw, dict):
        raise TypeError("配置格式必须为 JSON 对象")
    return BotConfig.model_validate(raw)


def load_config(config_path: Path = CONFIG_PATH) -> BotConfig:
    """读取配置文件；不存在时写入默认配置。"""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        cfg = BotConfig()
        save_config(cfg, config_path)
        return cfg
    with config_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    return validate_config(raw)


def save_config(cfg: BotConfig, config_path: Path = CONFIG_PATH) -> None:
    """以临时文件 + os.replace 原子方式写入 JSON 配置文件。"""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_name(f"{config_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(cfg.model_dump(mode="json"), f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, config_path)


def update_env_file(updates: dict[str, str], env_path: Path | None = None) -> None:
    """原子更新根目录 .env 中的指定键，保留未改动行并同步当前进程环境。"""
    target = env_path or ENV_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_lines: list[str] = []
    if target.exists():
        existing_lines = target.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, target)

    if env_path is None:
        for key, val in updates.items():
            if val:
                os.environ[key] = val
            else:
                os.environ.pop(key, None)
