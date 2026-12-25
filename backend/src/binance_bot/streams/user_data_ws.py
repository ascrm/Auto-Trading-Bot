"""币安 U 本位永续合约私有推送流（listenKey 每 30 分钟自动续期，适配 2026 私有端点）。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from binance_bot.config.settings import EnvSettings
from binance_bot.execution.binance_rest import FUTURES_REST_BASE, TESTNET_FUTURES_REST_BASE
from binance_bot.execution.rate_limiter import BinanceRateLimiter
from binance_bot.logging_setup import get_logger

PRIVATE_WS_MAINNET = "wss://fstream.binance.com/private/ws/"
PRIVATE_WS_TESTNET = "wss://stream.binancefuture.com/ws/"

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]
StatusCallback = Callable[[str], Awaitable[None]]


class BinanceUserDataWS:
    """监听 ORDER_TRADE_UPDATE、ALGO_UPDATE、ACCOUNT_UPDATE 与 listenKeyExpired。"""

    def __init__(
        self,
        *,
        env: EnvSettings,
        mode: str,
        on_event: EventCallback,
        on_status: StatusCallback,
        rate_limiter: BinanceRateLimiter | None = None,
    ) -> None:
        self.mode = mode.upper()
        self.use_testnet = self.mode == "TESTNET"
        self.api_key, _ = env.active_credentials(self.mode)
        self.proxy = env.effective_proxy or None
        self.rest_base = TESTNET_FUTURES_REST_BASE if self.use_testnet else FUTURES_REST_BASE
        self.ws_base = PRIVATE_WS_TESTNET if self.use_testnet else PRIVATE_WS_MAINNET
        self._rate_limiter = rate_limiter
        self._on_event = on_event
        self._on_status = on_status
        self._listen_key: str = ""
        self._session: aiohttp.ClientSession | None = None
        self._active_ws: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task[Any] | None = None
        self._keepalive_task: asyncio.Task[Any] | None = None
        self._renew_reset_event = asyncio.Event()
        self._stopping = False
        self._logger = get_logger("streams.user_data_ws")

    async def _create_listen_key(self) -> str:
        assert self._session is not None
        if self._rate_limiter is not None:
            await self._rate_limiter.acquire(weight=1, priority="high")
        headers = {"X-MBX-APIKEY": self.api_key}
        async with self._session.post(
            f"{self.rest_base}/fapi/v1/listenKey", headers=headers, proxy=self.proxy
        ) as resp:
            if self._rate_limiter is not None:
                self._rate_limiter.update_from_headers(resp.headers)
            if resp.status >= 400:
                text = await resp.text()
                raise RuntimeError(f"创建 listenKey 失败 HTTP {resp.status}: {text[:200]}")
            data = await resp.json()
            self._renew_reset_event.set()
            return str(data["listenKey"])

    async def _keepalive_listen_key(self) -> None:
        if not self._listen_key or self._session is None:
            return
        if self._rate_limiter is not None:
            await self._rate_limiter.acquire(weight=1, priority="high")
        headers = {"X-MBX-APIKEY": self.api_key}
        async with self._session.put(
            f"{self.rest_base}/fapi/v1/listenKey",
            headers=headers,
            params={"listenKey": self._listen_key},
            proxy=self.proxy,
        ) as resp:
            if self._rate_limiter is not None:
                self._rate_limiter.update_from_headers(resp.headers)
            if resp.status >= 400:
                text = await resp.text()
                raise RuntimeError(f"续期 listenKey 失败 HTTP {resp.status}: {text[:200]}")

    async def _delete_listen_key(self) -> None:
        if not self._listen_key or self._session is None or self._session.closed:
            return
        headers = {"X-MBX-APIKEY": self.api_key}
        try:
            async with self._session.delete(
                f"{self.rest_base}/fapi/v1/listenKey",
                headers=headers,
                params={"listenKey": self._listen_key},
                proxy=self.proxy,
            ) as resp:
                await resp.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            self._logger.debug("delete_listen_key_error", error=str(exc))

    async def start(self) -> None:
        if self._task or not self.api_key:
            return
        self._stopping = False
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(sock_connect=15, sock_read=None))
        self._task = asyncio.create_task(self._run_loop(), name="ws-user-data")
        self._keepalive_task = asyncio.create_task(self._keepalive_loop(), name="ws-listen-key-keepalive")

    async def stop(self) -> None:
        self._stopping = True
        for t in (self._keepalive_task, self._task):
            if t is not None:
                t.cancel()
        tasks = [t for t in (self._keepalive_task, self._task) if t is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._keepalive_task = None
        self._task = None
        await self._delete_listen_key()
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _keepalive_loop(self) -> None:
        while not self._stopping:
            self._renew_reset_event.clear()
            try:
                await asyncio.wait_for(self._renew_reset_event.wait(), timeout=30 * 60)
                continue
            except TimeoutError:
                pass
            if self._stopping:
                break
            try:
                await self._keepalive_listen_key()
                self._logger.info("listen_key_renewed")
            except (aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
                self._logger.warning("listen_key_renew_failed_reconnecting", error=str(exc))
                if self._active_ws is not None and not self._active_ws.closed:
                    await self._active_ws.close()

    async def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                await self._on_status("connecting")
                self._listen_key = await self._create_listen_key()
                url = f"{self.ws_base}{self._listen_key}"
                assert self._session is not None
                async with self._session.ws_connect(url, proxy=self.proxy, heartbeat=20.0, autoping=True) as ws:
                    self._active_ws = ws
                    backoff = 1.0
                    await self._on_status("connected")
                    self._logger.info("user_data_ws_connected", mode=self.mode)
                    try:
                        async for msg in ws:
                            if self._stopping:
                                break
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    data = json.loads(msg.data)
                                except json.JSONDecodeError as exc:
                                    self._logger.warning("user_data_ws_json_error", error=str(exc))
                                    continue
                                if not isinstance(data, dict):
                                    continue
                                if data.get("e") == "listenKeyExpired":
                                    self._logger.warning("listen_key_expired_reconnecting")
                                    break
                                await self._on_event(data)
                            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                                break
                            elif msg.type == aiohttp.WSMsgType.ERROR:
                                raise RuntimeError(f"私有流异常: {ws.exception()}")
                    finally:
                        self._active_ws = None
            except asyncio.CancelledError:
                break
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
                self._logger.warning("user_data_ws_error", error=str(exc), backoff=backoff)
                await self._on_status("disconnected")
            if self._stopping:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 15.0)
        await self._on_status("idle")
