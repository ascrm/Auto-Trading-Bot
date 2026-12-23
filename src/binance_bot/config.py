import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

DATA_DIR = Path(os.getenv("BOT_DATA_DIR", "data"))
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "bot.db"
LOG_DIR = DATA_DIR / "logs"

ALLOWED_MODES = ("paper", "demo", "live")
ALLOWED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")


@dataclass
class BotConfig:
    """机器人运行与风控配置。"""

    mode: str = "paper"
    symbol: str = "BTC/USDT"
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

    symbol = str(merged["symbol"]).strip().upper()
    parts = symbol.split("/")
    if len(parts) != 2 or not parts[0] or parts[1] != "USDT":
        raise ValueError("交易对格式须为 BASE/USDT，例如 BTC/USDT")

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
    """保存配置到 JSON 文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        json.dump(asdict(cfg), f, ensure_ascii=False, indent=2)
