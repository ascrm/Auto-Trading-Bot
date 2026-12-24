import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATA_DIR = Path(os.getenv("BOT_DATA_DIR", "data"))
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "bot.db"
LOG_DIR = DATA_DIR / "logs"

ALLOWED_MODES = ("paper", "demo", "live")
ALLOWED_MARKETS = ("spot", "futures")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
MAX_WATCHLIST_SIZE = 20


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


@dataclass
class BotConfig:
    """机器人运行与风控配置。"""

    mode: str = "paper"
    symbol: str = "BTC/USDT"
    market: str = "spot"
    timeframe: str = "15m"
    fast_period: int = 12
    slow_period: int = 26
    order_usdt: float = 100.0
    max_order_usdt: float = 200.0
    stop_loss_pct: float = 2.0
    take_profit_pct: float = 4.0
    daily_max_loss_usdt: float = 50.0
    poll_interval_sec: int = 15
    fee_rate: float = 0.001
    paper_initial_usdt: float = 1000.0
    watchlist: list[dict] = field(default_factory=default_watchlist)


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
    if num != num or num in (float("inf"), float("-inf")):
        raise ValueError(f"{name} 数值无效")
    return num


def validate_config(raw: dict) -> BotConfig:
    """校验并转换配置字典为 BotConfig 实例。"""
    if not isinstance(raw, dict):
        raise ValueError("配置格式必须为 JSON 对象")

    defaults = asdict(BotConfig())
    merged = {**defaults, **raw}

    mode = str(merged["mode"]).strip().lower()
    if mode not in ALLOWED_MODES:
        raise ValueError(f"运行模式不支持，仅支持: {', '.join(ALLOWED_MODES)}")

    symbol = normalize_symbol(merged["symbol"])
    market = normalize_market(merged.get("market", "spot"))
    watchlist = validate_watchlist(merged.get("watchlist"), symbol, market)

    timeframe = str(merged["timeframe"]).strip()
    if timeframe not in ALLOWED_TIMEFRAMES:
        raise ValueError(f"K线周期不支持，仅支持: {', '.join(ALLOWED_TIMEFRAMES)}")

    fast_period = _to_int(merged["fast_period"], "快线周期")
    slow_period = _to_int(merged["slow_period"], "慢线周期")
    if fast_period < 2 or slow_period > 200 or fast_period >= slow_period:
        raise ValueError("均线周期须满足 2 <= 快线 < 慢线 <= 200")

    order_usdt = _to_float(merged["order_usdt"], "单笔下单金额")
    max_order_usdt = _to_float(merged["max_order_usdt"], "风控单笔上限")
    if max_order_usdt < 10.0:
        raise ValueError("风控单笔上限不能低于 10 USDT")
    if order_usdt < 10.0 or order_usdt > max_order_usdt:
        raise ValueError("单笔下单金额须在 10 USDT 与风控单笔上限之间")

    stop_loss_pct = _to_float(merged["stop_loss_pct"], "止损比例")
    if stop_loss_pct < 0.0 or stop_loss_pct > 50.0:
        raise ValueError("止损比例须在 0% 到 50% 之间")

    take_profit_pct = _to_float(merged["take_profit_pct"], "止盈比例")
    if take_profit_pct < 0.0 or take_profit_pct > 200.0:
        raise ValueError("止盈比例须在 0% 到 200% 之间")

    daily_max_loss_usdt = _to_float(merged["daily_max_loss_usdt"], "当日最大亏损熔断")
    if daily_max_loss_usdt < 0.0:
        raise ValueError("当日最大亏损熔断不能为负数")

    poll_interval_sec = _to_int(merged["poll_interval_sec"], "轮询间隔")
    if poll_interval_sec < 5:
        raise ValueError("轮询间隔不能少于 5 秒")

    fee_rate = _to_float(merged["fee_rate"], "手续费率")
    if fee_rate < 0.0 or fee_rate > 0.05:
        raise ValueError("手续费率须在 0 到 0.05 之间")

    paper_initial_usdt = _to_float(merged["paper_initial_usdt"], "模拟盘初始资金")
    if paper_initial_usdt < 10.0:
        raise ValueError("模拟盘初始资金不能低于 10 USDT")

    return BotConfig(
        mode=mode,
        symbol=symbol,
        market=market,
        timeframe=timeframe,
        fast_period=fast_period,
        slow_period=slow_period,
        order_usdt=order_usdt,
        max_order_usdt=max_order_usdt,
        stop_loss_pct=stop_loss_pct,
        take_profit_pct=take_profit_pct,
        daily_max_loss_usdt=daily_max_loss_usdt,
        poll_interval_sec=poll_interval_sec,
        fee_rate=fee_rate,
        paper_initial_usdt=paper_initial_usdt,
        watchlist=watchlist,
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
