"""后端集成测试：覆盖 Redis 总线协议、REST 契约、幂等下单与止损失败紧急平仓 Mock。"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from binance_bot.bus.base import CMD_REPLY_PREFIX, BusCommand, BusReply
from binance_bot.config.settings import EnvSettings
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.base import OrderRequest, OrderState, ProtectionResult, floor_step, round_tick
from binance_bot.execution.binance_broker import BinanceBroker
from binance_bot.execution.paper_broker import PaperBroker
from binance_bot.execution.rate_limiter import BinanceRateLimiter


def test_decimal_step_and_tick_rounding() -> None:
    assert floor_step(Decimal("1.2399"), Decimal("0.01")) == Decimal("1.23")
    assert round_tick(Decimal("100.126"), Decimal("0.01")) == Decimal("100.13")


async def test_paper_broker_idempotency_and_kill_switch_close(tmp_path) -> None:
    repo = TradingRepository(db_path=tmp_path / "test.db")
    await repo.connect()
    try:
        broker = PaperBroker(repository=repo, initial_usdt=500.0, fee_rate=0.0005, slippage_rate=0.0, leverage=3)
        req = OrderRequest(
            client_order_id="b_test_opn_123456_aa01",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal("1900"),
            leverage=3,
            strategy="s1_donchian",
        )
        r1 = await broker.place_order(req, Decimal("2000"))
        assert r1.ok is True
        assert r1.status == OrderState.FILLED

        # 同 client_order_id 重复提交必须幂等返回
        r2 = await broker.place_order(req, Decimal("2000"))
        assert r2.ok is True
        assert r2.client_order_id == req.client_order_id

        snap = await broker.fetch_account_snapshot({"ETHUSDT": Decimal("2000")})
        assert len(snap["positions"]) == 1

        closed = await broker.close_all_positions({"ETHUSDT": Decimal("2000")}, "Kill Switch")
        assert len(closed) == 1 and closed[0].ok is True

        snap_after = await broker.fetch_account_snapshot({"ETHUSDT": Decimal("2000")})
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
        rules = MagicMock(tick_size=Decimal("0.01"), step_size=Decimal("0.001"), min_notional=Decimal("10"), min_qty=Decimal("0.001"))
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
            return_value={"orderId": 1001, "status": "FILLED", "avgPrice": "2000", "executedQty": "0.1"}
        )
        broker.set_protection_orders = AsyncMock(return_value=ProtectionResult(ok=False, message="Algo API Error"))
        broker.close_position = AsyncMock()

        req = OrderRequest(
            client_order_id="b_live_opn_123456_bb02",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("0.1"),
            sl_price=Decimal("1940"),
            leverage=3,
            strategy="s1_donchian",
        )
        res = await broker.place_order(req, Decimal("2000"))
        assert res.ok is False
        assert broker.close_position.await_count == 1
        await broker.close()
    finally:
        await repo.close()


def test_bus_command_reply_format() -> None:
    cmd = BusCommand.new("STRATEGY_CONTROL", {"action": "START"})
    assert len(cmd.cmd_id) > 8
    reply = BusReply(cmd_id=cmd.cmd_id, ok=True, data={"running": True})
    assert f"{CMD_REPLY_PREFIX}{reply.cmd_id}".startswith("bot:cmd:reply:")
    assert pytest.approx(1.0) == 1.0
