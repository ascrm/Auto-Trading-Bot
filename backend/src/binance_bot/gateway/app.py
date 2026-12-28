"""FastAPI 网关应用工厂与独立启动入口。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from binance_bot.bus import create_bus
from binance_bot.config.settings import MARKET_DIR, load_config, load_env_settings
from binance_bot.data.market_store import MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.engine.trading_engine import TradingEngine
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.gateway.backtest_worker import BacktestManager
from binance_bot.gateway.rest_routes import ApiError, router
from binance_bot.gateway.ws_hub import WebSocketHub
from binance_bot.logging_setup import get_logger, setup_logging
from binance_bot.optimizer.orchestrator import OptimizerManager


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
        opt_manager = OptimizerManager(
            bus=bus,
            rest=rest,
            store=market_store,
            repo=repo,
        )
        engine: TradingEngine | None = None
        if env.bus_backend == "memory":
            engine = TradingEngine(env=env, bus=bus, repository=repo, config=load_config())

        app.state.repo = repo
        app.state.bus = bus
        app.state.rest = rest
        app.state.market_store = market_store
        app.state.ws_hub = ws_hub
        app.state.backtest_manager = bt_manager
        app.state.optimizer_manager = opt_manager
        app.state.engine = engine
        try:
            await repo.connect()
            boot_cfg = await repo.ensure_bot_config_seeded(await asyncio.to_thread(load_config))
            await repo.ensure_watchlist_seeded(
                fallback_items=boot_cfg.watchlist,
                fallback_tags=boot_cfg.watchlist_tags,
                fallback_groups=boot_cfg.watchlist_groups,
            )
            await bus.connect()
            if engine is not None:
                engine.config = boot_cfg
                await engine.start()
            await ws_hub.start()
            if env.gateway_host not in ("127.0.0.1", "localhost", "::1"):
                logger.critical(
                    "gateway_non_loopback_bind_warning",
                    host=env.gateway_host,
                    port=env.gateway_port,
                    message="网关未绑定在回环地址，且当前 API 无鉴权机制，存在局域网/公网暴露实盘接口风险！",
                )
            logger.info("gateway_started", host=env.gateway_host, port=env.gateway_port, bus=env.bus_backend)
            yield
        finally:
            logger.info("gateway_shutting_down")
            await opt_manager.shutdown()
            await bt_manager.shutdown()
            await ws_hub.stop()
            if engine is not None:
                await engine.shutdown(close_shared=False)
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

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_req: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        summary = "请求参数校验失败"
        if errors:
            first = errors[0]
            loc_parts = [
                str(part)
                for part in (first.get("loc") or ())
                if str(part) not in ("body", "query")
            ]
            field = ".".join(loc_parts)
            msg = str(first.get("msg") or "字段校验失败")
            summary = f"请求参数校验失败 ({field}): {msg}" if field else f"请求参数校验失败: {msg}"
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION_ERROR",
                "message": summary,
                "detail": {"errors": errors},
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": f"HTTP_{exc.status_code}",
                "message": str(exc.detail or "请求错误"),
                "detail": {},
            },
        )

    @app.exception_handler(Exception)
    async def _generic_error_handler(_req: Request, exc: Exception) -> JSONResponse:
        logger.exception("gateway_unhandled_error", error=str(exc))
        return JSONResponse(
            status_code=500,
            content={"code": "INTERNAL_ERROR", "message": "服务器内部错误", "detail": {}},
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
