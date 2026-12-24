"""基于 redis.asyncio 的双进程通信总线实现（Pub/Sub + Snapshot + Stream）。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import RedisError, ResponseError

from binance_bot.bus.base import (
    CMD_GROUP,
    CMD_REPLY_PREFIX,
    CMD_STREAM,
    BusCommand,
    BusReply,
    CommandHandler,
)
from binance_bot.logging_setup import get_logger


class RedisBus:
    """生产级 Redis IPC 总线，连接 engine 与 gateway 两个独立进程。"""

    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._client: aioredis.Redis | None = None
        self._stopping = False
        self._logger = get_logger("bus.redis")

    def _require_client(self) -> aioredis.Redis:
        if self._client is None:
            raise RuntimeError("RedisBus 尚未连接，请先调用 connect()")
        return self._client

    async def connect(self) -> None:
        """建立 Redis 连接池并确保指令 Stream 消费组存在。"""
        self._stopping = False
        self._client = aioredis.from_url(
            self.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=5.0,
            socket_timeout=5.0,
            health_check_interval=15,
        )
        await self._client.ping()
        try:
            await self._client.xgroup_create(CMD_STREAM, CMD_GROUP, id="$", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._logger.info("redis_connected", url=self.redis_url)

    async def close(self) -> None:
        """优雅关闭 Redis 连接池。"""
        self._stopping = True
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._logger.info("redis_closed")

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        client = self._require_client()
        raw = json.dumps(payload, ensure_ascii=False)
        await client.publish(channel, raw)

    async def subscribe(
        self, channels: tuple[str, ...] | list[str]
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """订阅多个 Redis Pub/Sub 频道，断线自动指数退避重连。"""
        backoff = 1.0
        target = list(channels)
        while not self._stopping:
            pubsub = None
            try:
                client = self._require_client()
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                await pubsub.subscribe(*target)
                backoff = 1.0
                while not self._stopping:
                    msg = await pubsub.get_message(timeout=1.0)
                    if msg is None:
                        continue
                    channel = str(msg.get("channel") or "")
                    data_raw = msg.get("data")
                    if not isinstance(data_raw, str):
                        continue
                    try:
                        parsed = json.loads(data_raw)
                    except json.JSONDecodeError as exc:
                        self._logger.warning("redis_pubsub_json_error", channel=channel, error=str(exc))
                        continue
                    if isinstance(parsed, dict):
                        yield channel, parsed
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError) as exc:
                if self._stopping:
                    break
                self._logger.warning("redis_subscribe_retry", error=str(exc), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(*target)
                        await pubsub.aclose()
                    except (RedisError, OSError) as exc:
                        self._logger.debug("redis_pubsub_close_error", error=str(exc))

    async def set_snapshot(self, key: str, payload: dict[str, Any]) -> None:
        client = self._require_client()
        await client.set(key, json.dumps(payload, ensure_ascii=False))

    async def get_snapshot(self, key: str) -> dict[str, Any] | None:
        client = self._require_client()
        raw = await client.get(key)
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None

    async def set_hash_field(self, key: str, field_name: str, payload: dict[str, Any]) -> None:
        client = self._require_client()
        await client.hset(key, field_name, json.dumps(payload, ensure_ascii=False))

    async def get_all_hash(self, key: str) -> dict[str, dict[str, Any]]:
        client = self._require_client()
        mapping = await client.hgetall(key)
        out: dict[str, dict[str, Any]] = {}
        for k, v in mapping.items():
            try:
                parsed = json.loads(v)
                if isinstance(parsed, dict):
                    out[k] = parsed
            except json.JSONDecodeError as exc:
                self._logger.warning("redis_hash_json_error", key=key, field=k, error=str(exc))
        return out

    async def send_command(
        self, action: str, payload: dict[str, Any] | None = None, timeout: float = 5.0
    ) -> BusReply:
        """向 engine 发送控制指令并等待回执（先订阅再投递，杜绝竞态丢回执）。"""
        client = self._require_client()
        cmd = BusCommand.new(action=action, payload=payload)
        reply_key = f"{CMD_REPLY_PREFIX}{cmd.cmd_id}"
        pubsub = client.pubsub(ignore_subscribe_messages=True)

        try:
            await pubsub.subscribe(reply_key)
            await client.xadd(
                CMD_STREAM,
                {
                    "cmd_id": cmd.cmd_id,
                    "action": cmd.action,
                    "payload": json.dumps(cmd.payload, ensure_ascii=False),
                    "created_at_ms": str(cmd.created_at_ms),
                },
                maxlen=1000,
                approximate=True,
            )

            # 投递后先查一次键，覆盖极速回执在 subscribe 缓冲中的情况
            cached = await client.get(reply_key)
            if cached:
                return self._parse_reply(cmd.cmd_id, cached)

            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                remain = deadline - asyncio.get_running_loop().time()
                if remain <= 0:
                    raise TimeoutError(f"引擎处理指令超时 ({action}, timeout={timeout:.1f}s)")
                msg = await pubsub.get_message(timeout=min(remain, 0.5))
                if msg is not None and isinstance(msg.get("data"), str):
                    return self._parse_reply(cmd.cmd_id, msg["data"])
                polled = await client.get(reply_key)
                if polled:
                    return self._parse_reply(cmd.cmd_id, polled)
        finally:
            try:
                await pubsub.unsubscribe(reply_key)
                await pubsub.aclose()
            except (RedisError, OSError) as exc:
                self._logger.debug("redis_reply_pubsub_close_error", error=str(exc))

    @staticmethod
    def _parse_reply(cmd_id: str, raw: str) -> BusReply:
        parsed = json.loads(raw)
        return BusReply(
            cmd_id=str(parsed.get("cmd_id") or cmd_id),
            ok=bool(parsed.get("ok")),
            data=parsed.get("data") if isinstance(parsed.get("data"), dict) else {},
            error_code=str(parsed.get("error_code") or ""),
            error_message=str(parsed.get("error_message") or ""),
        )

    async def reply_command(self, reply: BusReply) -> None:
        client = self._require_client()
        reply_key = f"{CMD_REPLY_PREFIX}{reply.cmd_id}"
        encoded = json.dumps(asdict(reply), ensure_ascii=False)
        pipe = client.pipeline(transaction=True)
        pipe.setex(reply_key, 30, encoded)
        pipe.publish(reply_key, encoded)
        await pipe.execute()

    async def consume_commands(self, consumer_name: str, handler: CommandHandler) -> None:
        """持续消费 Redis Stream 指令并回执结果，异常时记录日志并退避重试。"""
        client = self._require_client()
        backoff = 1.0
        while not self._stopping:
            try:
                entries = await client.xreadgroup(
                    groupname=CMD_GROUP,
                    consumername=consumer_name,
                    streams={CMD_STREAM: ">"},
                    count=20,
                    block=1000,
                )
                backoff = 1.0
                if not entries:
                    continue
                for _stream_name, messages in entries:
                    for msg_id, fields in messages:
                        cmd_id = str(fields.get("cmd_id") or msg_id)
                        action = str(fields.get("action") or "")
                        raw_payload = str(fields.get("payload") or "{}")
                        created_ms = int(fields.get("created_at_ms") or 0)
                        try:
                            payload = json.loads(raw_payload)
                            if not isinstance(payload, dict):
                                payload = {}
                        except json.JSONDecodeError:
                            payload = {}

                        cmd = BusCommand(
                            cmd_id=cmd_id,
                            action=action,
                            payload=payload,
                            created_at_ms=created_ms,
                        )
                        try:
                            reply = await handler(cmd)
                        except Exception as exc:
                            self._logger.exception(
                                "engine_command_failed", action=action, cmd_id=cmd_id, error=str(exc)
                            )
                            reply = BusReply(
                                cmd_id=cmd_id,
                                ok=False,
                                error_code="COMMAND_FAILED",
                                error_message=str(exc),
                            )
                        await self.reply_command(reply)
                        await client.xack(CMD_STREAM, CMD_GROUP, msg_id)
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError) as exc:
                if self._stopping:
                    break
                self._logger.warning("redis_consume_retry", error=str(exc), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)
