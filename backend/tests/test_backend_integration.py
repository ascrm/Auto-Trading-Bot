"""后端集成测试：覆盖 InMemoryBus/Redis 总线容错、REST 健康降级、实盘幂等/Algo 撤单与引擎并发锁。"""

from __future__ import annotations

import asyncio
import json
import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from redis.exceptions import RedisError

from binance_bot.bus.base import (
    CMD_REPLY_PREFIX,
    PUB_LOG,
    PUB_RISK,
    SNAP_ACCOUNT,
    SNAP_HEALTH,
    BusCommand,
    BusReply,
)
from binance_bot.bus.memory_bus import InMemoryBus
from binance_bot.bus.redis_bus import RedisBus
from binance_bot.config.schemas import (
    BacktestRunRequest,
    SettingsUpdateRequest,
    WatchlistGroupDTO,
    WatchlistItemDTO,
    WatchlistStateUpdateRequest,
    WatchlistSymbolRefDTO,
    WatchlistTagDTO,
)
from binance_bot.config.settings import (
    ALLOWED_TIMEFRAMES,
    DEFAULT_WATCHLIST_GROUP_ID,
    DEFAULT_WATCHLIST_GROUP_NAME,
    BotConfig,
    EnvSettings,
    flatten_watchlist_groups,
    load_env_settings,
    validate_watchlist,
    validate_watchlist_groups,
    validate_watchlist_tags,
)
from binance_bot.core.strategy import TradeSignal, evaluate_position_exit
from binance_bot.data.market_store import TIMEFRAME_MS, MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.engine import trading_engine as engine_mod
from binance_bot.engine.notifier import AlertNotifier
from binance_bot.engine.trading_engine import TradingEngine
from binance_bot.execution.base import (
    OrderRequest,
    OrderState,
    ProtectionResult,
    floor_step,
    round_tick,
)
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.paper_broker import PaperBroker
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.gateway import rest_routes as rest_mod
from binance_bot.gateway.rest_routes import (
    ApiError,
    get_health,
    get_watchlist,
    run_backtest,
    update_settings,
    update_watchlist,
)
from binance_bot.gateway.ws_hub import WebSocketHub, _ClientState


def test_decimal_step_and_tick_rounding() -> None:
    assert floor_step(Decimal("1.2399"), Decimal("0.01")) == Decimal("1.23")
    assert round_tick(Decimal("100.126"), Decimal("0.01")) == Decimal("100.13")


async def test_paper_broker_idempotency_and_kill_switch_close(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "test.db")
    await repo.connect()
    try:
        broker = PaperBroker(
            repository=repo,
            initial_usdt=500.0,
            fee_rate=0.0005,
            slippage_rate=0.0,
            leverage=3,
        )
        req = OrderRequest(
            client_order_id="b_test_opn_123456_aa01",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal(1900),
            leverage=3,
            strategy="s1_donchian",
        )
        r1 = await broker.place_order(req, Decimal(2000))
        assert r1.ok is True
        assert r1.status == OrderState.FILLED

        # 同 client_order_id 重复提交必须幂等返回
        r2 = await broker.place_order(req, Decimal(2000))
        assert r2.ok is True
        assert r2.client_order_id == req.client_order_id

        snap = await broker.fetch_account_snapshot({"ETHUSDT": Decimal(2000)})
        assert len(snap["positions"]) == 1

        closed = await broker.close_all_positions({"ETHUSDT": Decimal(2000)}, "Kill Switch")
        assert len(closed) == 1 and closed[0].ok is True

        snap_after = await broker.fetch_account_snapshot({"ETHUSDT": Decimal(2000)})
        assert len(snap_after["positions"]) == 0
    finally:
        await repo.close()


async def test_binance_broker_emergency_close_when_sl_fails(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "live_mock.db")
    await repo.connect()
    try:
        env = EnvSettings(
            run_mode="TESTNET",
            binance_testnet_api_key="test_key",
            binance_testnet_api_secret="test_secret",
        )
        rest = MagicMock()
        rules = MagicMock(
            tick_size=Decimal("0.01"),
            step_size=Decimal("0.001"),
            min_notional=Decimal(10),
            min_qty=Decimal("0.001"),
        )
        rest.get_symbol_rules = AsyncMock(return_value=rules)

        broker = BinanceBroker(
            env=env,
            mode="TESTNET",
            repository=repo,
            rest_client=rest,
            rate_limiter=BinanceRateLimiter(),
            leverage=3,
        )
        broker._ensure_isolated_and_leverage = AsyncMock()
        broker._signed_request = AsyncMock(
            return_value={
                "orderId": 1001,
                "status": "FILLED",
                "avgPrice": "2000",
                "executedQty": "0.1",
            }
        )
        broker.set_protection_orders = AsyncMock(
            return_value=ProtectionResult(ok=False, message="Algo API Error")
        )
        broker.close_position = AsyncMock()

        req = OrderRequest(
            client_order_id="b_live_opn_123456_bb02",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal(1940),
            leverage=3,
            strategy="s1_donchian",
        )
        res = await broker.place_order(req, Decimal(2000))
        assert res.ok is False
        assert broker.close_position.await_count == 1
        await broker.close()
    finally:
        await repo.close()


async def test_binance_broker_idempotency_and_algo_only_cancel_all(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "live_meta.db")
    await repo.connect()
    try:
        env = EnvSettings(
            run_mode="TESTNET",
            binance_testnet_api_key="test_key",
            binance_testnet_api_secret="test_secret",
        )
        rest = MagicMock()
        rules = MagicMock(
            tick_size=Decimal("0.01"),
            step_size=Decimal("0.001"),
            min_notional=Decimal(10),
            min_qty=Decimal("0.001"),
        )
        rest.get_symbol_rules = AsyncMock(return_value=rules)

        broker = BinanceBroker(
            env=env,
            mode="TESTNET",
            repository=repo,
            rest_client=rest,
            rate_limiter=BinanceRateLimiter(),
            leverage=3,
        )
        broker._ensure_isolated_and_leverage = AsyncMock()
        broker._signed_request = AsyncMock(
            return_value={
                "orderId": 2002,
                "status": "FILLED",
                "avgPrice": "2000",
                "executedQty": "0.1",
            }
        )
        broker.set_protection_orders = AsyncMock(
            return_value=ProtectionResult(ok=True, stop_order_id="algo-sl-1")
        )

        req = OrderRequest(
            client_order_id="b_live_opn_123456_cc03",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal(1940),
            leverage=3,
            strategy="s1_donchian",
        )
        r1 = await broker.place_order(req, Decimal(2000))
        assert r1.ok is True
        assert broker._signed_request.await_count == 1

        positions = await repo.get_positions("TESTNET")
        assert "ETHUSDT" in positions and positions["ETHUSDT"]["stop_order_id"] == "algo-sl-1"

        total_fills, fills = await repo.query_records(tab="fills")
        assert total_fills == 1 and fills[0]["symbol"] == "ETHUSDT"

        # 幂等重提不得再次请求交易所
        r2 = await broker.place_order(req, Decimal(2000))
        assert r2.ok is True
        assert r2.order_id == "2002"
        assert broker._signed_request.await_count == 1

        # 无普通挂单但存在 Algo 条件单时，cancel_all_orders(None) 也必须覆盖该标的
        called_paths: list[tuple[str, str, dict | None]] = []

        async def _fake_signed(method: str, path: str, params=None, **_kwargs):
            called_paths.append((method, path, params))
            if path == "/fapi/v1/openOrders":
                return []
            if path == "/fapi/v1/openAlgoOrders":
                return [{"symbol": "SOLUSDT", "algoId": "999"}]
            return {}

        broker._signed_request = AsyncMock(side_effect=_fake_signed)
        canceled = await broker.cancel_all_orders(None)
        assert canceled == 1
        assert ("DELETE", "/fapi/v1/allOpenOrders", {"symbol": "SOLUSDT"}) in called_paths
        assert ("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": "SOLUSDT"}) in called_paths
        await broker.close()
    finally:
        await repo.close()


async def test_in_memory_bus_snapshot_pubsub_and_command_roundtrip() -> None:
    bus = InMemoryBus()
    await bus.connect()
    try:
        await bus.set_snapshot(SNAP_HEALTH, {"status": "OK", "lastEngineHeartbeatTs": 123})
        assert (await bus.get_snapshot(SNAP_HEALTH)) == {
            "status": "OK",
            "lastEngineHeartbeatTs": 123,
        }

        await bus.set_hash_field("tickers", "futures:BTCUSDT", {"last": 90000})
        assert (await bus.get_hash_field("tickers", "futures:BTCUSDT")) == {"last": 90000}
        assert (await bus.get_all_hash("tickers")) == {"futures:BTCUSDT": {"last": 90000}}

        received: list[tuple[str, dict]] = []

        async def _reader() -> None:
            async for ch, payload in bus.subscribe((PUB_LOG,)):
                received.append((ch, payload))
                break

        sub_task = asyncio.create_task(_reader())
        await asyncio.sleep(0.05)
        await bus.publish(PUB_LOG, {"message": "hello"})
        await asyncio.wait_for(sub_task, timeout=2.0)
        assert received == [(PUB_LOG, {"message": "hello"})]

        async def _handler(cmd: BusCommand) -> BusReply:
            return BusReply(cmd_id=cmd.cmd_id, ok=True, data={"echo": cmd.payload})

        consumer = asyncio.create_task(bus.consume_commands("test-c1", _handler))
        reply = await bus.send_command("STRATEGY_CONTROL", {"action": "START"}, timeout=2.0)
        assert reply.ok is True
        assert reply.data == {"echo": {"action": "START"}}
        assert f"{CMD_REPLY_PREFIX}{reply.cmd_id}".startswith("bot:cmd:reply:")
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    finally:
        await bus.close()


async def test_health_endpoint_resilience_under_bus_error() -> None:
    redis_bus = RedisBus("redis://127.0.0.1:6379/0")
    broken_client = AsyncMock()
    broken_client.get = AsyncMock(side_effect=RedisError("connection lost"))
    redis_bus._client = broken_client
    assert await redis_bus.get_snapshot(SNAP_HEALTH) is None

    fake_req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(bus=redis_bus)))
    health = await get_health(fake_req)
    assert health["status"] == "DISCONNECTED"
    assert health["engineAlive"] is False


async def test_trading_engine_s2_concurrency_lock_and_scan_once_dto(tmp_path, monkeypatch) -> None:
    repo = TradingRepository(db_path=tmp_path / "eng.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        cfg = BotConfig(
            paper_initial_usdt=1000.0,
            leverage=3,
            max_concurrent_positions=1,
            enable_s1_donchian=False,
            enable_s2a_squeeze_long=True,
            enable_s2b_exhaustion_short=False,
            include_watchlist_in_scan=False,
            s2_min_quote_volume=1000.0,
        )
        env = EnvSettings(run_mode="PAPER")
        engine = TradingEngine(env=env, bus=bus, repository=repo, config=cfg)
        engine.risk_state = {
            "peak_equity": 1000.0,
            "daily_start_equity": 1000.0,
            "daily_utc_date": engine._utc_date_str(),
            "daily_loss_pct": 0.0,
            "drawdown_pct": 0.0,
            "daily_breaker_active": False,
            "system_halted": False,
            "halt_reason": "",
            "kill_switch_triggered": False,
        }

        now_ms = int(time.time() * 1000)
        base_ts = now_ms - 30 * 900_000
        fake_candles = [
            {
                "ts": base_ts + i * 900_000,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 5000.0,
            }
            for i in range(25)
        ]
        # 最后一根已收盘 K 线涨幅 3% 且突破前 12 根高点，触发 maybe_2a 预筛
        fake_candles[-1] = {
            "ts": base_ts + 25 * 900_000,
            "open": 100.0,
            "high": 103.5,
            "low": 99.8,
            "close": 103.0,
            "volume": 12000.0,
        }
        fake_oi = [{"ts": base_ts + i * 300_000, "value": 1000.0 + i * 50.0} for i in range(6)]
        fake_ratio = [{"ts": base_ts + i * 300_000, "ratio": 1.6} for i in range(5)]

        engine.rest.fetch_ohlcv = AsyncMock(return_value=fake_candles)
        engine.rest.fetch_open_interest_hist = AsyncMock(return_value=fake_oi)
        engine.rest.fetch_taker_ratio_hist = AsyncMock(return_value=fake_ratio)
        engine.rest.fetch_premium_index = AsyncMock(
            return_value=[{"funding_rate": 0.0001, "next_funding_ms": now_ms + 3600_000}]
        )

        def _fake_s2a(symbol: str, *_args, **_kwargs) -> TradeSignal:
            return TradeSignal(
                strategy="s2a_squeeze_long",
                action="OPEN_LONG",
                symbol=symbol,
                entry_price=103.0,
                stop_loss=99.0,
                atr=1.5,
                reason="test s2a",
                candle_ts=fake_candles[-1]["ts"],
                meta={},
            )

        monkeypatch.setattr(engine_mod, "evaluate_s2a_entry", _fake_s2a)

        all_tickers = [
            {"symbol": "AAAUSDT", "quote_volume": 50_000_000.0, "change_pct": 12.0},
            {"symbol": "BBBUSDT", "quote_volume": 40_000_000.0, "change_pct": 11.0},
        ]
        ticker_map = {t["symbol"]: t for t in all_tickers}
        await engine._scan_s2_pool(all_tickers, ticker_map, force=True)

        snap = await engine.broker.fetch_account_snapshot({}, force=True)
        assert len(snap["positions"]) == 1

        engine._scan_once = AsyncMock()
        reply = await engine._handle_command(
            BusCommand.new("STRATEGY_CONTROL", {"action": "SCAN_ONCE"})
        )
        assert reply.ok is True
        assert isinstance(reply.data, dict)
        for key in ("mode", "balance", "positions", "openOrders", "strategies", "killSwitchState"):
            assert key in reply.data
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


def test_watchlist_and_tags_validation_and_empty_allowed() -> None:
    with pytest.raises(ValueError, match="重复"):
        validate_watchlist_tags(
            [
                {"id": "t1", "name": "主流", "color": "blue", "order": 0},
                {"id": "t2", "name": "主流", "color": "green", "order": 1},
            ]
        )

    with pytest.raises(ValueError, match="1–12"):
        validate_watchlist_tags([{"name": "超过十二个字符的标签名称啊", "color": "blue"}])

    tags = validate_watchlist_tags(
        [
            {"id": "t_b", "name": "趋势", "color": "green", "order": 2},
            {"id": "t_a", "name": "主流", "color": "blue", "order": 0},
        ]
    )
    assert [t["id"] for t in tags] == ["t_a", "t_b"]
    assert [t["order"] for t in tags] == [0, 1]

    # 旧斜杠格式自动标准化为无斜杠，并自动剔除不存在的孤儿标签 ID
    items = validate_watchlist(
        [
            {
                "symbol": "BTC/USDT",
                "market": "spot",
                "label": "BTC",
                "tagIds": ["t_a", "orphan_id", "t_a"],
                "addedAtTs": 100,
            }
        ],
        valid_tag_ids={"t_a"},
    )
    assert len(items) == 1
    assert items[0]["symbol"] == "BTCUSDT"
    assert items[0]["tagIds"] == ["t_a"]

    # 显式传入空自选数组时必须保持为空，不得回填默认币
    assert validate_watchlist([], fallback_symbol="BTC/USDT", fallback_market="spot") == []
    cfg = BotConfig(watchlist=[], watchlist_tags=[])
    assert cfg.watchlist == []
    assert cfg.watchlist_tags == []


async def test_watchlist_rest_and_engine_sync(tmp_path, monkeypatch) -> None:
    cfg_path = tmp_path / "config.json"
    state = {"cfg": BotConfig()}

    async def _fake_load_cfg(_req=None) -> BotConfig:
        return state["cfg"]

    def _fake_save_config(cfg: BotConfig) -> None:
        state["cfg"] = cfg
        cfg_path.write_text(cfg.model_dump_json(), encoding="utf-8")

    monkeypatch.setattr(rest_mod, "_load_cfg", _fake_load_cfg)
    monkeypatch.setattr(rest_mod, "save_config", _fake_save_config)

    repo = TradingRepository(db_path=tmp_path / "wl_eng.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        engine = TradingEngine(
            env=EnvSettings(run_mode="PAPER"),
            bus=bus,
            repository=repo,
            config=BotConfig(),
        )
        engine.market_ws = MagicMock()
        consumer = asyncio.create_task(engine.bus.consume_commands("wl-c1", engine._handle_command))

        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(bus=bus)))
        body = WatchlistStateUpdateRequest(
            tags=[WatchlistTagDTO(id="tag_core", name="主流核心", color="blue", order=0)],
            items=[
                WatchlistItemDTO(
                    symbol="ETH/USDT",
                    market="futures",
                    label="ETH 永续",
                    tagIds=["tag_core"],
                    addedAtTs=1735000000000,
                )
            ],
        )
        saved = await update_watchlist(body, req)
        assert saved["engineSynced"] is True
        assert saved["items"][0]["symbol"] == "ETHUSDT"
        assert saved["tags"][0]["id"] == "tag_core"
        assert cfg_path.exists()

        fetched = await get_watchlist()
        assert fetched["items"][0]["symbol"] == "ETHUSDT"
        assert fetched["tags"][0]["name"] == "主流核心"
        assert engine.config.watchlist[0]["symbol"] == "ETHUSDT"
        assert engine.config.watchlist_tags[0]["id"] == "tag_core"
        engine.market_ws.update_watchlist.assert_called_once()

        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_backtest_run_rejects_symbol_not_in_watchlist(monkeypatch) -> None:
    cfg = BotConfig(
        watchlist=[
            {"symbol": "ETHUSDT", "market": "futures", "label": "ETH", "tagIds": [], "addedAtTs": 0}
        ],
        watchlist_tags=[],
    )

    async def _fake_load_cfg(_req=None) -> BotConfig:
        return cfg

    monkeypatch.setattr(rest_mod, "_load_cfg", _fake_load_cfg)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(backtest_manager=AsyncMock())))

    with pytest.raises(ApiError) as exc_info:
        await run_backtest(
            BacktestRunRequest(strategy="s1_donchian", symbol="PEPEUSDT", market="futures"),
            req,
        )
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "SYMBOL_NOT_IN_WATCHLIST"

    with pytest.raises(ApiError) as exc_info_mkt:
        await run_backtest(
            BacktestRunRequest(strategy="s1_donchian", symbol="ETHUSDT", market="spot"),
            req,
        )
    assert exc_info_mkt.value.status_code == 400
    assert exc_info_mkt.value.code == "SYMBOL_NOT_IN_WATCHLIST"


async def test_fetch_market_symbols_merges_and_sorts_by_volume() -> None:
    rest = BinanceRestClient(env=EnvSettings(run_mode="PAPER"))
    rest._futures_meta = {
        "ETHUSDT": {"baseAsset": "ETH", "quoteAsset": "USDT"},
        "SOLUSDT": {"baseAsset": "SOL", "quoteAsset": "USDT"},
    }
    rest._spot_meta = {
        "BTCUSDT": {"baseAsset": "BTC", "quoteAsset": "USDT"},
    }
    rest._spot_meta_updated_at = time.monotonic()
    rest.fetch_exchange_info_rules = AsyncMock(return_value={})
    rest.fetch_all_futures_tickers = AsyncMock(
        return_value=[
            {"symbol": "ETHUSDT", "last": 3300.0, "change_pct": 2.5, "quote_volume": 8_000_000_000.0},
            {"symbol": "SOLUSDT", "last": 210.0, "change_pct": -1.2, "quote_volume": 3_000_000_000.0},
            {"symbol": "DELISTEDUSDT", "last": 1.0, "change_pct": 0.0, "quote_volume": 99_000_000_000.0},
        ]
    )
    rest.fetch_all_spot_tickers = AsyncMock(
        return_value=[
            {"symbol": "BTCUSDT", "last": 94000.0, "change_pct": 1.4, "quote_volume": 12_000_000_000.0},
            {"symbol": "BTCUPUSDT", "last": 10.0, "change_pct": 5.0, "quote_volume": 500_000_000.0},
        ]
    )

    symbols = await rest.fetch_market_symbols("all")
    assert [(s["market"], s["symbol"]) for s in symbols] == [
        ("spot", "BTCUSDT"),
        ("futures", "ETHUSDT"),
        ("futures", "SOLUSDT"),
    ]
    await rest.close()


def test_timeframes_1w_1m_and_windows_dir_isolation(tmp_path) -> None:
    assert "1w" in ALLOWED_TIMEFRAMES and "1M" in ALLOWED_TIMEFRAMES
    assert TIMEFRAME_MS["1w"] == 7 * 86_400_000
    assert TIMEFRAME_MS["1M"] == 30 * 86_400_000

    store = MarketDataStore(market_dir=tmp_path)
    dir_1m = store._dir("klines_futures", "ETHUSDT", "1m")
    dir_1m_month = store._dir("klines_futures", "ETHUSDT", "1M")
    assert dir_1m.name == "1m"
    assert dir_1m_month.name == "1month"
    assert dir_1m != dir_1m_month


def test_watchlist_groups_validation_default_protected_and_migration() -> None:
    # 省略默认分组时必须自动补回内置「合约」分组，禁止删除默认分组
    groups = validate_watchlist_groups(
        [
            {
                "id": "grp_trend",
                "name": "趋势突破",
                "items": [
                    {"symbol": "ETH/USDT", "market": "futures"},
                    {"symbol": "ETHUSDT", "market": "futures"},
                    {"symbol": "SOLUSDT", "market": "futures"},
                ],
            }
        ]
    )
    assert groups[0]["id"] == DEFAULT_WATCHLIST_GROUP_ID
    assert groups[0]["name"] == DEFAULT_WATCHLIST_GROUP_NAME
    assert groups[0]["isDefault"] is True
    assert len(groups[1]["items"]) == 2

    with pytest.raises(ValueError, match="重复"):
        validate_watchlist_groups(
            [
                {"id": "grp_a", "name": "观察池", "items": []},
                {"id": "grp_b", "name": "观察池", "items": []},
            ]
        )

    # 显式传入空自选数组时，迁移后的默认分组也必须保持为空
    empty_cfg = BotConfig(watchlist=[], watchlist_tags=[])
    assert empty_cfg.watchlist == []
    assert empty_cfg.watchlist_groups == [
        {
            "id": DEFAULT_WATCHLIST_GROUP_ID,
            "name": DEFAULT_WATCHLIST_GROUP_NAME,
            "isDefault": True,
            "items": [],
        }
    ]

    flat = flatten_watchlist_groups(
        [
            {
                "id": DEFAULT_WATCHLIST_GROUP_ID,
                "name": DEFAULT_WATCHLIST_GROUP_NAME,
                "isDefault": True,
                "items": [{"symbol": "ETHUSDT", "market": "futures"}],
            },
            {
                "id": "grp_trend",
                "name": "趋势突破",
                "isDefault": False,
                "items": [
                    {"symbol": "ETHUSDT", "market": "futures"},
                    {"symbol": "ANTUSDT", "market": "futures"},
                ],
            },
        ]
    )
    assert [(i["symbol"], i["market"]) for i in flat] == [
        ("ETHUSDT", "futures"),
        ("ANTUSDT", "futures"),
    ]


async def test_watchlist_groups_rest_put_and_engine_sync(tmp_path, monkeypatch) -> None:
    cfg_path = tmp_path / "config.json"
    state = {"cfg": BotConfig()}

    async def _fake_load_cfg(_req=None) -> BotConfig:
        return state["cfg"]

    def _fake_save_config(cfg: BotConfig) -> None:
        state["cfg"] = cfg
        cfg_path.write_text(cfg.model_dump_json(), encoding="utf-8")

    monkeypatch.setattr(rest_mod, "_load_cfg", _fake_load_cfg)
    monkeypatch.setattr(rest_mod, "save_config", _fake_save_config)

    repo = TradingRepository(db_path=tmp_path / "wl_grp.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        engine = TradingEngine(
            env=EnvSettings(run_mode="PAPER"),
            bus=bus,
            repository=repo,
            config=BotConfig(),
        )
        engine.market_ws = MagicMock()
        consumer = asyncio.create_task(engine.bus.consume_commands("grp-c1", engine._handle_command))

        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(bus=bus)))
        body = WatchlistStateUpdateRequest(
            groups=[
                WatchlistGroupDTO(
                    id=DEFAULT_WATCHLIST_GROUP_ID,
                    name=DEFAULT_WATCHLIST_GROUP_NAME,
                    isDefault=True,
                    items=[WatchlistSymbolRefDTO(symbol="ETH/USDT", market="futures")],
                ),
                WatchlistGroupDTO(
                    id="grp_trend",
                    name="趋势突破",
                    isDefault=False,
                    items=[
                        WatchlistSymbolRefDTO(symbol="ETHUSDT", market="futures"),
                        WatchlistSymbolRefDTO(symbol="SOLUSDT", market="futures"),
                    ],
                ),
            ]
        )
        saved = await update_watchlist(body, req)
        assert saved["engineSynced"] is True
        assert [g["id"] for g in saved["groups"]] == [DEFAULT_WATCHLIST_GROUP_ID, "grp_trend"]
        assert [(i["symbol"], i["market"]) for i in saved["items"]] == [
            ("ETHUSDT", "futures"),
            ("SOLUSDT", "futures"),
        ]

        fetched = await get_watchlist()
        assert len(fetched["groups"]) == 2
        assert engine.config.watchlist_groups is not None
        assert [g["name"] for g in engine.config.watchlist_groups] == [
            DEFAULT_WATCHLIST_GROUP_NAME,
            "趋势突破",
        ]
        assert [(i["symbol"], i["market"]) for i in engine.config.watchlist] == [
            ("ETHUSDT", "futures"),
            ("SOLUSDT", "futures"),
        ]
        engine.market_ws.update_watchlist.assert_called_once()

        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_binance_broker_market_result_and_ack_poll(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "ack_poll.db")
    await repo.connect()
    try:
        env = EnvSettings(
            run_mode="TESTNET",
            binance_testnet_api_key="test_key",
            binance_testnet_api_secret="test_secret",
        )
        rest = MagicMock()
        rest.get_symbol_rules = AsyncMock(
            return_value=MagicMock(
                tick_size=Decimal("0.01"),
                step_size=Decimal("0.001"),
                min_notional=Decimal(10),
                min_qty=Decimal("0.001"),
            )
        )
        broker = BinanceBroker(
            env=env,
            mode="TESTNET",
            repository=repo,
            rest_client=rest,
            rate_limiter=BinanceRateLimiter(),
            leverage=3,
        )
        broker._ensure_isolated_and_leverage = AsyncMock()
        captured_params: list[dict] = []

        async def _fake_signed(_method: str, path: str, params=None, **_kwargs):
            if path == "/fapi/v1/order":
                captured_params.append(dict(params or {}))
                return {"orderId": 3003, "status": "NEW", "executedQty": "0"}
            return {}

        broker._signed_request = AsyncMock(side_effect=_fake_signed)
        broker.fetch_order_by_client_id = AsyncMock(
            return_value={"orderId": 3003, "status": "FILLED", "avgPrice": "2000", "executedQty": "0.1"}
        )
        broker.set_protection_orders = AsyncMock(
            return_value=ProtectionResult(ok=True, stop_order_id="algo-ack-sl")
        )
        req = OrderRequest(
            client_order_id="b_live_ack_123456_dd04",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal(1940),
            leverage=3,
            strategy="s1_donchian",
        )
        res = await broker.place_order(req, Decimal(2000))
        assert captured_params[0].get("newOrderRespType") == "RESULT"
        assert res.ok is True and res.status == OrderState.FILLED
        broker.set_protection_orders.assert_awaited_once()
        await broker.close()
    finally:
        await repo.close()


async def test_manual_order_blocked_under_kill_switch(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "risk_guard.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        engine = TradingEngine(env=EnvSettings(run_mode="PAPER"), bus=bus, repository=repo, config=BotConfig())
        engine.risk_state = {"system_halted": True, "daily_breaker_active": False}
        engine.mark_prices["ETHUSDT"] = {"mark_price": 2000.0, "funding_rate": 0.0, "next_funding_ms": 0}
        reply = await engine._handle_command(
            BusCommand.new(
                "PLACE_ORDER",
                {
                    "clientOrderId": "b_man_halt_123456_01",
                    "symbol": "ETHUSDT",
                    "market": "futures",
                    "side": "LONG",
                    "type": "MARKET",
                    "quantity": 0.1,
                },
            )
        )
        assert reply.ok is False
        assert reply.error_code == "RISK_HALTED"
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_paper_reduce_only_idempotency_side_tp_and_limit_inplace(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "paper_edge.db")
    await repo.connect()
    try:
        broker = PaperBroker(repository=repo, initial_usdt=1000.0, fee_rate=0.0005, slippage_rate=0.0, leverage=3)
        lim = OrderRequest(
            client_order_id="b_lim_open_123456_01",
            symbol="ETHUSDT",
            side="LONG",
            order_type="LIMIT",
            quantity=Decimal("0.2"),
            price=Decimal(1900),
            tp_price=Decimal(2200),
            leverage=3,
            strategy="manual",
        )
        r_lim = await broker.place_order(lim, Decimal(2000))
        assert r_lim.ok is True and r_lim.status == OrderState.OPEN
        snap_open = await broker.fetch_account_snapshot({"ETHUSDT": Decimal(2000)})
        assert snap_open["available_balance"] < Decimal(1000)

        filled = await broker.check_pending_orders({"ETHUSDT": Decimal(1890)})
        assert len(filled) == 1 and filled[0].ok is True
        od_row = await repo.get_order_by_client_id("b_lim_open_123456_01")
        assert od_row is not None and od_row["status"] == "FILLED"
        assert await repo.get_order_by_client_id("b_lim_open_123456_01f") is None

        # 方向不匹配必须拒绝平仓
        bad_close = await broker.close_position("ETHUSDT", Decimal(2000), side="SHORT")
        assert bad_close.ok is False

        # takeProfit 触发检测
        snap_pos = await broker.fetch_account_snapshot({"ETHUSDT": Decimal(2210)})
        dec = evaluate_position_exit(snap_pos["raw_positions"]["ETHUSDT"], 2210.0, int(time.time() * 1000))
        assert dec.action == "CLOSE_ALL"

        # reduce_only 保留 client_order_id 幂等
        cls_req = OrderRequest(
            client_order_id="b_cls_idem_123456_01",
            symbol="ETHUSDT",
            side="SELL",
            order_type="MARKET",
            quantity=Decimal("0.2"),
            reduce_only=True,
            strategy="manual",
        )
        c1 = await broker.place_order(cls_req, Decimal(2050))
        c2 = await broker.place_order(cls_req, Decimal(2050))
        assert c1.ok is True and c2.ok is True and c1.client_order_id == c2.client_order_id
    finally:
        await repo.close()


async def test_expired_command_and_rate_limiter_and_repo_mode_filter(tmp_path) -> None:
    bus = InMemoryBus()
    await bus.connect()
    called = False

    async def _handler(cmd: BusCommand) -> BusReply:
        nonlocal called
        called = True
        return BusReply(cmd.cmd_id, True)

    consumer = asyncio.create_task(bus.consume_commands("exp-c1", _handler))
    try:
        expired = BusCommand.new("PING", {}, expires_at_ms=int(time.time() * 1000) - 1000)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[BusReply] = loop.create_future()
        bus._pending_replies[expired.cmd_id] = fut
        await bus._cmd_queue.put(expired)
        reply = await asyncio.wait_for(fut, timeout=2.0)
        assert reply.ok is False and reply.error_code == "COMMAND_EXPIRED"
        assert called is False
    finally:
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await bus.close()

    limiter = BinanceRateLimiter(weight_limit_per_min=2400)
    limiter.update_from_headers({"X-MBX-USED-WEIGHT-1M": "1800"})
    assert limiter.used_weight == 1800
    limiter.update_from_headers({"X-MBX-USED-WEIGHT-1M": "40"})
    assert limiter.used_weight == 40
    limiter.record_ban(30.0)
    with pytest.raises(RuntimeError, match="418"):
        await limiter.acquire(weight=1, priority="normal")

    repo = TradingRepository(db_path=tmp_path / "mode_filter.db")
    await repo.connect()
    try:
        await repo.add_fill(
            order_id=None, client_order_id="p1", symbol="ETHUSDT", side="CLOSE_LONG",
            price=2000.0, quantity=0.1, quote_amount=200.0, fee=0.1, mode="PAPER",
        )
        await repo.add_fill(
            order_id=None, client_order_id="l1", symbol="ETHUSDT", side="OPEN_LONG",
            price=2000.0, quantity=0.1, quote_amount=200.0, fee=0.1, mode="LIVE",
        )
        total_long, rows_long = await repo.query_records(tab="fills", side="LONG")
        assert total_long == 2 and {r["client_order_id"] for r in rows_long} == {"p1", "l1"}
        await repo.reset_paper_ledger(500.0)
        total_after, rows_after = await repo.query_records(tab="fills")
        assert total_after == 1 and rows_after[0]["client_order_id"] == "l1"
    finally:
        await repo.close()


def test_notifier_override_and_telegram_payload() -> None:
    notifier = AlertNotifier(webhook_url="https://oapi.dingtalk.com/robot/send?access_token=abc")
    feishu_payload = notifier._build_payload("T", "M", target_url="https://open.feishu.cn/open-apis/bot/v2/hook/x")
    assert feishu_payload == {"msg_type": "text", "content": {"text": "[T] M"}}
    tg_payload = notifier._build_payload("T", "M", target_url="https://api.telegram.org/bot123/sendMessage?chat_id=999")
    assert tg_payload == {"text": "[T] M", "chat_id": "999"}


async def test_settings_config_mode_live_blocked_without_confirm_and_empty_pos(monkeypatch) -> None:
    cfg = BotConfig(mode="PAPER")
    env = EnvSettings(run_mode="PAPER", binance_api_key="", binance_api_secret="")
    bus = InMemoryBus()
    await bus.connect()
    await bus.set_snapshot(SNAP_ACCOUNT, {"mode": "PAPER", "positions": [{"symbol": "ETHUSDT"}]})

    async def _fake_load_cfg(_req=None) -> BotConfig:
        return cfg

    async def _fake_load_env() -> EnvSettings:
        return env

    monkeypatch.setattr(rest_mod, "_load_cfg", _fake_load_cfg)
    monkeypatch.setattr(rest_mod, "_load_env", _fake_load_env)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(bus=bus, repo=None)))

    with pytest.raises(ApiError) as exc_info:
        await update_settings(SettingsUpdateRequest(config={"mode": "LIVE"}), req)
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "LIVE_CONFIRM_REQUIRED"

    with pytest.raises(ApiError) as exc_key:
        await update_settings(
            SettingsUpdateRequest(config={"mode": "LIVE"}, confirmLiveText="LIVE"), req
        )
    assert exc_key.value.status_code == 400
    assert exc_key.value.code == "LIVE_CREDENTIALS_REQUIRED"

    env_with_key = EnvSettings(run_mode="PAPER", binance_api_key="k", binance_api_secret="s")

    async def _fake_load_env_key() -> EnvSettings:
        return env_with_key

    monkeypatch.setattr(rest_mod, "_load_env", _fake_load_env_key)
    with pytest.raises(ApiError) as exc_pos:
        await update_settings(
            SettingsUpdateRequest(config={"mode": "LIVE"}, confirmLiveText="LIVE"), req
        )
    assert exc_pos.value.status_code == 400
    assert exc_pos.value.code == "OPEN_POSITIONS_EXIST"
    await bus.close()


async def test_zero_equity_single_cached_glitch_does_not_trigger_kill_switch(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "zero_eq.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        env = EnvSettings(run_mode="TESTNET", binance_testnet_api_key="k", binance_testnet_api_secret="s")
        engine = TradingEngine(env=env, bus=bus, repository=repo, config=BotConfig(mode="TESTNET"))
        engine.risk_state = {
            "peak_equity": 1000.0,
            "daily_start_equity": 1000.0,
            "daily_utc_date": engine._utc_date_str(),
            "daily_loss_pct": 0.0,
            "drawdown_pct": 0.0,
            "daily_breaker_active": False,
            "system_halted": False,
            "halt_reason": "",
            "kill_switch_triggered": False,
        }
        assert isinstance(engine.broker, BinanceBroker)
        glitch_snap = {
            "wallet_balance": Decimal(0),
            "available_balance": Decimal(0),
            "used_margin": Decimal(0),
            "unrealized_pnl": Decimal(0),
            "total_equity": Decimal(0),
            "positions": [{"symbol": "ETHUSDT", "side": "LONG", "qty": 0.1}],
            "raw_positions": {"ETHUSDT": {"symbol": "ETHUSDT", "side": "LONG", "qty": 0.1, "mark_price": 2000.0, "entry_price": 2000.0}},
            "open_orders": [],
        }
        healthy_snap = {**glitch_snap, "total_equity": Decimal(1000), "wallet_balance": Decimal(1000)}
        calls: list[bool] = []

        async def _fake_snap(_prices, *, force: bool = False):
            calls.append(force)
            return glitch_snap if not force else healthy_snap

        engine.broker.fetch_account_snapshot = AsyncMock(side_effect=_fake_snap)
        engine.broker.close_all_positions = AsyncMock()
        await engine._monitor_once()
        assert calls == [False, True]
        assert not engine.risk_state.get("system_halted")
        engine.broker.close_all_positions.assert_not_awaited()
        await engine.broker.close()
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_binance_limit_fill_and_partial_market_fill_attach_full_protection(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "partial_prot.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        env = EnvSettings(run_mode="TESTNET", binance_testnet_api_key="k", binance_testnet_api_secret="s")
        engine = TradingEngine(env=env, bus=bus, repository=repo, config=BotConfig(mode="TESTNET"))
        assert isinstance(engine.broker, BinanceBroker)
        engine.broker.set_protection_orders = AsyncMock(
            return_value=ProtectionResult(ok=True, stop_order_id="sl-full", take_profit_order_id="tp-full")
        )
        await repo.create_order(
            client_order_id="lim_cid_001",
            symbol="ETHUSDT",
            side="LONG",
            order_type="LIMIT",
            price=Decimal(2000),
            signal_price=Decimal(2000),
            quantity=Decimal("1.0"),
            sl_price=Decimal(1900),
            tp_price=Decimal(2200),
            status="OPEN",
            strategy="s1_donchian",
            mode="TESTNET",
        )
        await engine._handle_order_trade_update(
            {
                "s": "ETHUSDT",
                "c": "lim_cid_001",
                "x": "TRADE",
                "X": "PARTIALLY_FILLED",
                "S": "BUY",
                "ot": "LIMIT",
                "R": False,
                "i": "501",
                "t": "9001",
                "L": "2000",
                "l": "0.4",
                "z": "0.4",
                "q": "1.0",
                "n": "0.4",
                "N": "USDT",
                "rp": "0",
                "T": int(time.time() * 1000),
            }
        )
        await engine._handle_order_trade_update(
            {
                "s": "ETHUSDT",
                "c": "lim_cid_001",
                "x": "TRADE",
                "X": "FILLED",
                "S": "BUY",
                "ot": "LIMIT",
                "R": False,
                "i": "501",
                "t": "9002",
                "L": "2002",
                "l": "0.6",
                "z": "1.0",
                "q": "1.0",
                "n": "0.6",
                "N": "USDT",
                "rp": "0",
                "T": int(time.time() * 1000),
            }
        )
        assert engine.broker.set_protection_orders.await_count == 2
        last_args = engine.broker.set_protection_orders.await_args_list[-1].args
        assert last_args[2] == Decimal("1.0")
        assert last_args[3] == Decimal(1900)
        assert last_args[4] == Decimal(2200)
        pos_db = await repo.get_positions("TESTNET")
        assert Decimal(pos_db["ETHUSDT"]["qty"]) == Decimal("1.0")
        assert pos_db["ETHUSDT"]["stop_order_id"] == "sl-full"
        await engine.broker.close()
        await engine.rest.close()
    finally:
        await bus.close()
        await repo.close()


async def test_binance_protection_retry_rechecks_open_algo_before_emergency_close(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "algo_recheck.db")
    await repo.connect()
    try:
        env = EnvSettings(run_mode="TESTNET", binance_testnet_api_key="k", binance_testnet_api_secret="s")
        rest = MagicMock()
        rest.get_symbol_rules = AsyncMock(
            return_value=MagicMock(
                tick_size=Decimal("0.01"),
                step_size=Decimal("0.001"),
                min_notional=Decimal(10),
                min_qty=Decimal("0.001"),
            )
        )
        broker = BinanceBroker(
            env=env,
            mode="TESTNET",
            repository=repo,
            rest_client=rest,
            rate_limiter=BinanceRateLimiter(),
            leverage=3,
        )
        submitted_cids: list[str] = []

        async def _fake_signed(_method: str, path: str, params=None, **_kwargs):
            if path == "/fapi/v1/algoOrder":
                submitted_cids.append(str((params or {}).get("clientAlgoId") or ""))
                raise TimeoutError("read timeout")
            return {}

        broker._signed_request = AsyncMock(side_effect=_fake_signed)

        async def _fake_open_algos(_sym=None):
            return [{"clientAlgoId": submitted_cids[0], "algoId": "ALGO_OK_1"}]

        broker.get_open_algo_orders = AsyncMock(side_effect=_fake_open_algos)
        prot = await broker.set_protection_orders("ETHUSDT", "LONG", Decimal("0.2"), Decimal(1900))
        assert prot.ok is True
        assert prot.stop_order_id == "ALGO_OK_1"
        await broker.close()
    finally:
        await repo.close()


def test_ws_hub_never_drops_risk_alert_when_market_queue_full() -> None:
    hub = WebSocketHub(InMemoryBus())
    state = _ClientState(ws=MagicMock())
    for i in range(256):
        hub._enqueue_client(state, f'{{"type":"TICKER_UPDATE","i":{i}}}', droppable=True)
    alert_raw = json.dumps({"type": "RISK_ALERT", "data": {"code": "KILL_SWITCH", "level": "CRITICAL"}})
    hub._enqueue_client(state, alert_raw, droppable=False)
    assert state.market_queue.full()
    assert state.priority_queue.qsize() == 1
    assert state.priority_queue.get_nowait() == alert_raw
    assert PUB_RISK != PUB_LOG


async def test_reinit_runtime_rescopes_drift_monitor_and_leverage(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "reinit.db")
    await repo.connect()
    bus = InMemoryBus()
    await bus.connect()
    try:
        env = EnvSettings(run_mode="PAPER", binance_testnet_api_key="tk", binance_testnet_api_secret="ts")
        engine = TradingEngine(env=env, bus=bus, repository=repo, config=BotConfig(mode="PAPER", leverage=3))
        engine._load_persisted_state = AsyncMock()
        engine._sync_watchlist_from_repo = AsyncMock()
        engine._load_active_s1_profile = AsyncMock()
        engine.market_ws = None
        engine.user_data_ws = None
        new_cfg = BotConfig(mode="TESTNET", leverage=5)
        new_env = EnvSettings(run_mode="TESTNET", binance_testnet_api_key="tk", binance_testnet_api_secret="ts")
        engine._build_broker = MagicMock(
            return_value=BinanceBroker(
                env=new_env,
                mode="TESTNET",
                repository=repo,
                rest_client=engine.rest,
                rate_limiter=engine.rate_limiter,
                leverage=5,
            )
        )
        assert isinstance(engine._build_broker.return_value, BinanceBroker)
        engine._build_broker.return_value.initialize_account = AsyncMock()
        engine._build_broker.return_value._margin_ready.add("ETHUSDT")
        engine._build_broker.return_value.update_leverage(7)
        assert engine._build_broker.return_value.leverage == 7
        assert not engine._build_broker.return_value._margin_ready

        await engine._reinit_runtime(new_cfg, new_env)
        assert engine.drift_monitor is not None
        assert engine.drift_monitor.mode == "TESTNET"
        await engine.shutdown()
    finally:
        await bus.close()
        await repo.close()


async def test_env_precedence_and_paper_reduce_only_guards(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("RUN_MODE=PAPER\n", encoding="utf-8")
    monkeypatch.setenv("RUN_MODE", "TESTNET")
    loaded = load_env_settings(env_path=env_file)
    assert loaded.run_mode == "TESTNET"

    repo = TradingRepository(db_path=tmp_path / "ro_guard.db")
    await repo.connect()
    try:
        broker = PaperBroker(repository=repo, initial_usdt=1000.0, fee_rate=0.0005, slippage_rate=0.0, leverage=3)
        open_res = await broker.place_order(
            OrderRequest(
                client_order_id="ro_open_0001",
                symbol="ETHUSDT",
                side="LONG",
                order_type="MARKET",
                quantity=Decimal("0.2"),
                leverage=3,
            ),
            Decimal(2000),
        )
        assert open_res.ok is True
        bad_dir = await broker.place_order(
            OrderRequest(
                client_order_id="ro_bad_dir_01",
                symbol="ETHUSDT",
                side="BUY",
                order_type="LIMIT",
                quantity=Decimal("0.1"),
                price=Decimal(2500),
                reduce_only=True,
            ),
            Decimal(2000),
        )
        assert bad_dir.ok is False
        lim_ro = await broker.place_order(
            OrderRequest(
                client_order_id="ro_lim_ok_01",
                symbol="ETHUSDT",
                side="SELL",
                order_type="LIMIT",
                quantity=Decimal("0.1"),
                price=Decimal(2500),
                reduce_only=True,
            ),
            Decimal(2000),
        )
        assert lim_ro.ok is True and lim_ro.status == OrderState.OPEN
        snap = await broker.fetch_account_snapshot({"ETHUSDT": Decimal(2000)})
        assert Decimal(str(snap["raw_positions"]["ETHUSDT"]["qty"])) == Decimal("0.2")

        # 触发限价挂单在 max_positions 已满时不得成交新开仓
        open_lim = await broker.place_order(
            OrderRequest(
                client_order_id="open_lim_cap_01",
                symbol="SOLUSDT",
                side="LONG",
                order_type="LIMIT",
                quantity=Decimal("1.0"),
                price=Decimal(150),
                leverage=3,
            ),
            Decimal(160),
        )
        assert open_lim.ok is True and open_lim.status == OrderState.OPEN
        filled_blocked = await broker.check_pending_orders(
            {"SOLUSDT": Decimal(140), "ETHUSDT": Decimal(2000)},
            can_open=True,
            max_positions=1,
        )
        assert filled_blocked == []
    finally:
        await repo.close()
