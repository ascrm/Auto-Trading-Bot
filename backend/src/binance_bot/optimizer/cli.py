"""命令行优化入口：支持无前端环境下启动防过拟合 WFA 优化与一次性盲测解封。"""

from __future__ import annotations

import argparse
import asyncio
import json

from binance_bot.bus.memory_bus import InMemoryBus
from binance_bot.config.settings import MARKET_DIR, load_config, load_env_settings
from binance_bot.data.market_store import MarketDataStore
from binance_bot.data.repository import TradingRepository
from binance_bot.execution.binance_rest import BinanceRestClient
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.optimizer.orchestrator import OptimizerManager


async def _run_cli(args: argparse.Namespace) -> None:
    env = load_env_settings()
    cfg = load_config()
    repo = TradingRepository()
    bus = InMemoryBus()
    rest = BinanceRestClient(env=env, rate_limiter=BinanceRateLimiter(), use_testnet=False)
    store = MarketDataStore(market_dir=MARKET_DIR)
    mgr = OptimizerManager(bus=bus, rest=rest, store=store, repo=repo)
    await repo.connect()
    await bus.connect()
    cfg = await repo.ensure_bot_config_seeded(cfg)
    try:
        if args.cmd == "run":
            symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] if args.symbols else list(cfg.s1_pool[:8])
            res = await mgr.start_session(
                {
                    "strategy": args.strategy,
                    "symbols": symbols,
                    "timeframe": args.timeframe,
                    "lookbackMonths": args.months,
                    "maxRounds": args.rounds,
                    "trialsPerRound": args.trials,
                    "minOosTrades": args.min_trades,
                    "useAi": not args.no_ai,
                },
                cfg,
            )
            sid = res["sessionId"]
            print(f"已启动优化会话: {sid} (fingerprint={res['datasetFingerprint'][:12]}...)")
            task = mgr._tasks.get(sid)
            if task is not None:
                await task
            detail = await mgr.ledger.get_session_detail(sid)
            print(json.dumps({
                "sessionId": sid,
                "status": detail["status"] if detail else "UNKNOWN",
                "bestTrialId": detail["bestTrialId"] if detail else "",
                "bestScore": detail["bestScore"] if detail else None,
                "gateResult": detail["gateResult"] if detail else {},
            }, ensure_ascii=False, indent=2))
        elif args.cmd == "unseal":
            out = await mgr.unseal_holdout(args.session_id, cfg)
            print(json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        await mgr.shutdown()
        await rest.close()
        await bus.close()
        await repo.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Binance Bot AI 防过拟合回测优化 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="启动多轮 WFA + 参数高原 + AI 诊断优化")
    p_run.add_argument("--strategy", default="s1_donchian")
    p_run.add_argument("--symbols", default="")
    p_run.add_argument("--timeframe", default="1h")
    p_run.add_argument("--months", type=int, default=12)
    p_run.add_argument("--rounds", type=int, default=4)
    p_run.add_argument("--trials", type=int, default=20)
    p_run.add_argument("--min-trades", type=int, default=80)
    p_run.add_argument("--no-ai", action="store_true")

    p_unseal = sub.add_parser("unseal", help="一次性解封通过门禁会话的 Holdout 盲测锁箱")
    p_unseal.add_argument("session_id")

    args = parser.parse_args()
    asyncio.run(_run_cli(args))


if __name__ == "__main__":
    main()
