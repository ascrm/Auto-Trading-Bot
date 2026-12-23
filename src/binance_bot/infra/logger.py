import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from binance_bot.config import LOG_DIR


def setup_logging(log_dir: Path = LOG_DIR) -> logging.Logger:
    """配置控制台与按大小轮转的文件日志，避免重复添加处理器。"""
    logger = logging.getLogger("binance_bot")
    if logger.handlers:
        return logger

    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_dir / "bot.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def get_logger(name: str = "binance_bot") -> logging.Logger:
    """获取项目命名空间下的日志记录器。"""
    if name == "binance_bot" or name.startswith("binance_bot."):
        return logging.getLogger(name)
    return logging.getLogger(f"binance_bot.{name}")
