"""Pydantic v2 配置模型、环境变量加载与原子持久化工具。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DATA_DIR = Path(os.getenv("BOT_DATA_DIR") or (PROJECT_ROOT / "data"))
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "trading.db"
MARKET_DIR = DATA_DIR / "market"
LOG_DIR = DATA_DIR / "logs"

ALLOWED_MODES = ("PAPER", "TESTNET", "LIVE")
ALLOWED_MARKETS = ("spot", "futures")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
ALLOWED_STRATEGIES = (
    "s1_donchian",
    "s2a_squeeze_long",
    "s2b_exhaustion_short",
    "s2_both",
    "s2_oi_funding",
)
MAX_WATCHLIST_SIZE = 20
MAX_S1_POOL_SIZE = 40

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


def default_watchlist() -> list[dict[str, str]]:
    """返回默认关注的币种列表副本。"""
    return [
        {"symbol": "BTC/USDT", "market": "spot", "label": "BTC"},
        {"symbol": "ANT/USDT", "market": "futures", "label": "Anthropic"},
    ]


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


def symbol_key(symbol: str, market: str) -> str:
    """生成区分市场类型的唯一标的键。"""
    return f"{normalize_market(market)}:{normalize_symbol(symbol)}"


def format_display_symbol(symbol: str, market: str) -> str:
    """生成界面展示用的交易对名称。"""
    norm = normalize_symbol(symbol)
    if normalize_market(market) == "futures":
        return norm.replace("/", "")
    return norm


def order_symbol_label(symbol: str, market: str) -> str:
    """生成订单与日志使用的标的标识。"""
    norm = normalize_symbol(symbol)
    if normalize_market(market) == "futures":
        return f"{norm.replace('/', '')} (永续)"
    return norm


def mask_secret(secret: str) -> str:
    """对敏感密钥做脱敏掩码处理。"""
    raw = str(secret or "").strip()
    if not raw:
        return ""
    if len(raw) <= 7:
        return "****"
    return f"{raw[:3]}****{raw[-4:]}"


def is_masked_secret(value: str | None) -> bool:
    """判断传入字符串是否为掩码占位符。"""
    if value is None:
        return False
    return "****" in str(value)


def validate_watchlist(
    raw_list: Any, fallback_symbol: str, fallback_market: str
) -> list[dict[str, str]]:
    """校验并去重币种列表，确保当前活跃标的包含在内。"""
    if raw_list is None:
        source = default_watchlist()
    elif not isinstance(raw_list, list):
        raise ValueError("币种列表格式必须为数组")
    else:
        source = raw_list

    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in source:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise ValueError("币种列表项格式必须为对象")
        sym = normalize_symbol(item.get("symbol", ""))
        mkt = normalize_market(item.get("market", "spot"))
        label = str(item.get("label") or "").strip()[:24]
        pair = (sym, mkt)
        if pair in seen:
            continue
        if len(result) >= MAX_WATCHLIST_SIZE:
            raise ValueError(f"币种列表最多支持 {MAX_WATCHLIST_SIZE} 个标的")
        seen.add(pair)
        result.append({"symbol": sym, "market": mkt, "label": label})

    fb_sym = normalize_symbol(fallback_symbol)
    fb_mkt = normalize_market(fallback_market)
    if (fb_sym, fb_mkt) not in seen:
        if len(result) >= MAX_WATCHLIST_SIZE:
            raise ValueError(f"币种列表最多支持 {MAX_WATCHLIST_SIZE} 个标的")
        result.append({"symbol": fb_sym, "market": fb_mkt, "label": ""})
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
        raise ValueError("策略一标的池格式须为数组或分隔字符串")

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
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    run_mode: Literal["PAPER", "TESTNET", "LIVE"] = "PAPER"
    redis_url: str = "redis://127.0.0.1:6379/0"
    http_proxy: str = ""
    https_proxy: str = ""
    binance_proxy: str = ""
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_testnet_api_key: str = ""
    binance_testnet_api_secret: str = ""
    notify_webhook_url: str = ""
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 8000

    @field_validator("run_mode", mode="before")
    @classmethod
    def _upper_mode(cls, val: Any) -> str:
        text = str(val or "PAPER").strip().upper()
        if text not in ALLOWED_MODES:
            return "PAPER"
        return text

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


class WatchlistItem(BaseModel):
    """自选关注标的条目。"""

    model_config = ConfigDict(extra="ignore")

    symbol: str
    market: Literal["spot", "futures"] = "spot"
    label: str = ""


class BotConfig(BaseModel):
    """机器人运行、双策略、风控护栏与通知配置。"""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["PAPER", "TESTNET", "LIVE"] = "PAPER"
    symbol: str = "BTC/USDT"
    market: Literal["spot", "futures"] = "spot"
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    watchlist: list[dict[str, str]] = Field(default_factory=default_watchlist)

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

    def model_post_init(self, __context: Any) -> None:
        self.watchlist = validate_watchlist(self.watchlist, self.symbol, self.market)


def load_env_settings() -> EnvSettings:
    """加载环境变量与根目录 .env 文件。"""
    return EnvSettings()


def validate_config(raw: dict[str, Any]) -> BotConfig:
    """校验字典并构建 BotConfig（自动忽略历史废弃字段）。"""
    if not isinstance(raw, dict):
        raise ValueError("配置格式必须为 JSON 对象")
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
    tmp_path = config_path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(cfg.model_dump(mode="json"), f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, config_path)


def update_env_file(updates: dict[str, str], env_path: Path | None = None) -> None:
    """原子更新根目录 .env 中的指定键，保留未改动行。"""
    target = env_path or (PROJECT_ROOT / ".env")
    existing_lines: list[str] = []
    if target.exists():
        existing_lines = target.read_text(encoding="utf-8").splitlines()

    remaining = {k: v for k, v in updates.items()}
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

    tmp_path = target.with_suffix(".env.tmp")
    tmp_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, target)
