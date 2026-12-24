import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATA_DIR = Path(os.getenv("BOT_DATA_DIR", "data"))
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "bot.db"
LOG_DIR = DATA_DIR / "logs"

ALLOWED_MODES = ("paper",)
ALLOWED_MARKETS = ("spot", "futures")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
ALLOWED_STRATEGIES = ("s1_donchian", "s2a_squeeze_long", "s2b_exhaustion_short", "s2_both")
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


def default_watchlist() -> list[dict]:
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
    """生成写入订单表及图表过滤使用的标的标识。"""
    norm = normalize_symbol(symbol)
    if normalize_market(market) == "futures":
        return f"{norm.replace('/', '')} (永续)"
    return norm


def validate_watchlist(
    raw_list, fallback_symbol: str, fallback_market: str
) -> list[dict]:
    """校验并去重币种列表，同时确保当前活跃标的包含在内。"""
    if raw_list is None:
        source = default_watchlist()
    elif not isinstance(raw_list, list):
        raise ValueError("币种列表格式必须为数组")
    else:
        source = raw_list

    result: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in source:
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


def validate_s1_pool(raw_pool) -> list[str]:
    """校验并标准化策略一合约候选池。"""
    if raw_pool is None:
        return list(DEFAULT_S1_POOL)
    if isinstance(raw_pool, str):
        items = [part.strip() for part in re.split(r"[\s,，;；]+", raw_pool.strip()) if part.strip()]
    elif isinstance(raw_pool, list):
        items = raw_pool
    else:
        raise ValueError("策略一标的池格式须为数组或逗号分隔字符串")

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


@dataclass
class BotConfig:
    """机器人运行、双策略与风控配置。"""

    mode: str = "paper"
    symbol: str = "BTC/USDT"
    market: str = "spot"
    timeframe: str = "1h"
    watchlist: list[dict] = field(default_factory=default_watchlist)

    # 账户与风控参数
    paper_initial_usdt: float = 500.0
    leverage: int = 3
    risk_per_trade_pct: float = 2.0
    max_notional_equity_ratio: float = 0.8
    max_concurrent_positions: int = 3
    daily_max_loss_pct: float = 6.0
    max_drawdown_pct: float = 20.0
    fee_rate: float = 0.0005
    slippage_rate: float = 0.0008

    # 双策略开关与扫描池参数
    enable_s1_donchian: bool = True
    s1_enable_short: bool = True
    s1_min_quote_volume: float = 100_000_000.0
    enable_s2a_squeeze_long: bool = True
    enable_s2b_exhaustion_short: bool = True
    s2_min_quote_volume: float = 30_000_000.0
    include_watchlist_in_scan: bool = True
    s1_pool: list[str] = field(default_factory=lambda: list(DEFAULT_S1_POOL))
    poll_interval_sec: int = 30


def load_env_credentials() -> dict:
    """从环境变量读取币安 API 密钥与代理配置。"""
    api_key = os.getenv("BINANCE_API_KEY", "").strip()
    api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
    proxy = os.getenv("BINANCE_PROXY", "").strip()
    return {
        "api_key": api_key,
        "api_secret": api_secret,
        "proxy": proxy,
        "configured": bool(api_key and api_secret),
    }


def _to_int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是整数") from exc


def _to_float(value, name: str) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    if not math.isfinite(num):
        raise ValueError(f"{name} 数值无效")
    return num


def _to_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    return default


def validate_config(raw: dict) -> BotConfig:
    """校验并转换配置字典为 BotConfig 实例，自动忽略历史废弃字段。"""
    if not isinstance(raw, dict):
        raise ValueError("配置格式必须为 JSON 对象")

    defaults = asdict(BotConfig())
    filtered = {k: v for k, v in raw.items() if k in defaults}
    merged = {**defaults, **filtered}

    mode = str(merged["mode"]).strip().lower()
    if mode not in ALLOWED_MODES:
        mode = "paper"

    symbol = normalize_symbol(merged["symbol"])
    market = normalize_market(merged.get("market", "spot"))
    watchlist = validate_watchlist(merged.get("watchlist"), symbol, market)

    timeframe = str(merged["timeframe"]).strip()
    if timeframe not in ALLOWED_TIMEFRAMES:
        raise ValueError(f"K线周期不支持，仅支持: {', '.join(ALLOWED_TIMEFRAMES)}")

    paper_initial_usdt = _to_float(merged["paper_initial_usdt"], "模拟盘初始资金")
    if paper_initial_usdt < 10.0:
        raise ValueError("模拟盘初始资金不能低于 10 USDT")

    leverage = _to_int(merged["leverage"], "杠杆倍数")
    if leverage < 1 or leverage > 10:
        raise ValueError("杠杆倍数须在 1 到 10 之间")

    risk_per_trade_pct = _to_float(merged["risk_per_trade_pct"], "单笔风险比例")
    if risk_per_trade_pct < 0.2 or risk_per_trade_pct > 10.0:
        raise ValueError("单笔风险比例须在 0.2% 到 10% 之间")

    max_notional_equity_ratio = _to_float(
        merged["max_notional_equity_ratio"], "单仓名义上限倍数"
    )
    if max_notional_equity_ratio < 0.1 or max_notional_equity_ratio > 3.0:
        raise ValueError("单仓名义上限倍数须在 0.1 到 3.0 之间")

    max_concurrent_positions = _to_int(
        merged["max_concurrent_positions"], "最大并发持仓数"
    )
    if max_concurrent_positions < 1 or max_concurrent_positions > 10:
        raise ValueError("最大并发持仓数须在 1 到 10 之间")

    daily_max_loss_pct = _to_float(merged["daily_max_loss_pct"], "单日亏损熔断")
    if daily_max_loss_pct < 1.0 or daily_max_loss_pct > 30.0:
        raise ValueError("单日亏损熔断须在 1% 到 30% 之间")

    max_drawdown_pct = _to_float(merged["max_drawdown_pct"], "峰值最大回撤熔断")
    if max_drawdown_pct < 5.0 or max_drawdown_pct > 60.0:
        raise ValueError("峰值最大回撤熔断须在 5% 到 60% 之间")

    fee_rate = _to_float(merged["fee_rate"], "手续费率")
    if fee_rate < 0.0 or fee_rate > 0.02:
        raise ValueError("手续费率须在 0 到 0.02 之间")

    slippage_rate = _to_float(merged["slippage_rate"], "滑点率")
    if slippage_rate < 0.0 or slippage_rate > 0.02:
        raise ValueError("滑点率须在 0 到 0.02 之间")

    s1_min_quote_volume = _to_float(merged["s1_min_quote_volume"], "策略一最小24h成交额")
    if s1_min_quote_volume < 0.0:
        raise ValueError("策略一最小24h成交额不能为负数")

    s2_min_quote_volume = _to_float(merged["s2_min_quote_volume"], "策略二最小24h成交额")
    if s2_min_quote_volume < 0.0:
        raise ValueError("策略二最小24h成交额不能为负数")

    poll_interval_sec = _to_int(merged["poll_interval_sec"], "检查间隔")
    if poll_interval_sec < 10:
        raise ValueError("检查间隔不能少于 10 秒")

    s1_pool = validate_s1_pool(merged.get("s1_pool"))

    return BotConfig(
        mode=mode,
        symbol=symbol,
        market=market,
        timeframe=timeframe,
        watchlist=watchlist,
        paper_initial_usdt=paper_initial_usdt,
        leverage=leverage,
        risk_per_trade_pct=risk_per_trade_pct,
        max_notional_equity_ratio=max_notional_equity_ratio,
        max_concurrent_positions=max_concurrent_positions,
        daily_max_loss_pct=daily_max_loss_pct,
        max_drawdown_pct=max_drawdown_pct,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        enable_s1_donchian=_to_bool(merged.get("enable_s1_donchian"), True),
        s1_enable_short=_to_bool(merged.get("s1_enable_short"), True),
        s1_min_quote_volume=s1_min_quote_volume,
        enable_s2a_squeeze_long=_to_bool(merged.get("enable_s2a_squeeze_long"), True),
        enable_s2b_exhaustion_short=_to_bool(merged.get("enable_s2b_exhaustion_short"), True),
        s2_min_quote_volume=s2_min_quote_volume,
        include_watchlist_in_scan=_to_bool(merged.get("include_watchlist_in_scan"), True),
        s1_pool=s1_pool,
        poll_interval_sec=poll_interval_sec,
    )


def load_config() -> BotConfig:
    """加载配置文件，若不存在则写入默认配置。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        cfg = BotConfig()
        save_config(cfg)
        return cfg

    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    return validate_config(raw)


def save_config(cfg: BotConfig) -> None:
    """以原子替换方式保存配置到 JSON 文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(asdict(cfg), f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, CONFIG_PATH)
