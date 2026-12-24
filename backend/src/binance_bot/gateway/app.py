"""FastAPI 网关应用工厂与独立启动入口。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from binance_bot.bus import create_bus
from binance_bot.config.settings import MARKET_DIR, load_env_settings
from binance_bot.data.market_store import MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.gateway.backtest_worker import BacktestManager
from binance_bot.gateway.rest_routes import ApiError, router
from binance_bot.gateway.ws_hub import WebSocketHub
from binance_bot.logging_setup import get_logger, setup_logging


def create_app() -> FastAPI:
    setup_logging("gateway")
    logger = get_logger("gateway.app")
    env = load_env_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        repo = TradingRepository()
        bus = create_bus(env)
        rest = BinanceRestClient(env=env, rate_limiter=BinanceRateLimiter(), use_testnet=(env.run_mode == "TESTNET"))
        market_store = MarketDataStore(market_dir=MARKET_DIR)
        ws_hub = WebSocketHub(bus)
        bt_manager = BacktestManager(
            bus=bus,
            redis_url=env.redis_url if env.bus_backend == "redis" else "",
            rest=rest,
            store=market_store,
            repo=repo,
            max_workers=2,
        )

        app.state.repo = repo
        app.state.bus = bus
        app.state.rest = rest
        app.state.market_store = market_store
        app.state.ws_hub = ws_hub
        app.state.backtest_manager = bt_manager
        try:
            await repo.connect()
            await bus.connect()
            await ws_hub.start()
            logger.info("gateway_started", host=env.gateway_host, port=env.gateway_port, bus=env.bus_backend)
            yield
        finally:
            logger.info("gateway_shutting_down")
            bt_manager.shutdown()
            await ws_hub.stop()
            await rest.close()
            await bus.close()
            await repo.close()
            logger.info("gateway_stopped")

    app = FastAPI(title="Binance Futures Trading Gateway", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:4173",
            "http://localhost:4173",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ApiError)
    async def _api_error_handler(_req: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message, "detail": exc.detail},
        )

    @app.exception_handler(Exception)
    async def _generic_error_handler(_req: Request, exc: Exception) -> JSONResponse:
        logger.exception("gateway_unhandled_error", error=str(exc))
        return JSONResponse(
            status_code=500,
            content={"code": "INTERNAL_ERROR", "message": str(exc), "detail": {}},
        )

    app.include_router(router)

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await app.state.ws_hub.handle_client(ws)

    return app


def main() -> None:
    env = load_env_settings()
    uvicorn.run(
        "binance_bot.gateway.app:create_app",
        factory=True,
        host=env.gateway_host,
        port=env.gateway_port,
        reload=False,
    )


if __name__ == "__main__":
    main()
