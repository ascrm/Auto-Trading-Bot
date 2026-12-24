"""独立交易引擎守护进程入口：python -m binance_bot.engine.runner"""

from __future__ import annotations

import asyncio
import signal
import sys

from binance_bot.bus.redis_bus import RedisBus
from binance_bot.config.settings import load_config, load_env_settings
from binance_bot.data.repository import TradingRepository
from binance_bot.engine.trading_engine import TradingEngine
from binance_bot.logging_setup import get_logger, setup_logging


async def _run() -> None:
    setup_logging("engine")
    logger = get_logger("engine.runner")
    env = load_env_settings()
    cfg = load_config()
    bus = RedisBus(env.redis_url)
    repo = TradingRepository()
    engine = TradingEngine(env=env, bus=bus, repository=repo, config=cfg)

    loop = asyncio.get_running_loop()

    def _handle_signal() -> None:
        logger.info("engine_signal_received")
        engine.request_stop()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            signal.signal(sig, lambda _s, _f: _handle_signal())

    await engine.run_forever()


def main() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
