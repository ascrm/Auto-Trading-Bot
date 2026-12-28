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
from binance_bot.config.settings import mask_url_credentials
from binance_bot.logging_setup import get_logger


def _as_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class RedisBus:
    """生产级 Redis IPC 总线，连接 engine 与 gateway 两个独立进程。"""

    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._client: Any = None
        self._stopping = False
        self._reply_futures: dict[str, asyncio.Future[BusReply]] = {}
        self._reply_task: asyncio.Task[Any] | None = None
        self._reply_ready = asyncio.Event()
        self._logger = get_logger("bus.redis")

    def _require_client(self) -> Any:
        if self._client is None:
            raise RuntimeError("RedisBus 尚未连接，请先调用 connect()")
        return self._client

    async def _ensure_cmd_group(self, client: Any) -> None:
        try:
            await client.xgroup_create(CMD_STREAM, CMD_GROUP, id="$", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def connect(self) -> None:
        """建立 Redis 连接池并确保指令 Stream 消费组存在（含启动重试）。"""
        self._stopping = False
        masked = mask_url_credentials(self.redis_url)
        backoffs = (0.5, 1.0, 2.0, 4.0, 5.0)
        last_exc: Exception | None = None
        for attempt, delay in enumerate(backoffs, start=1):
            client = aioredis.from_url(
                self.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=5.0,
                socket_timeout=5.0,
                health_check_interval=15,
            )
            try:
                await client.ping()
                await self._ensure_cmd_group(client)
                self._client = client
                self._logger.info("redis_connected", url=masked)
                return
            except (RedisError, OSError) as exc:
                last_exc = exc
                await client.aclose()
                if attempt >= len(backoffs):
                    break
                self._logger.warning(
                    "redis_connect_retry", url=masked, attempt=attempt, delay=delay, error=str(exc)
                )
                await asyncio.sleep(delay)
        raise RuntimeError(f"连接 Redis 失败 ({masked}): {last_exc}")

    async def close(self) -> None:
        """优雅关闭 Redis 回复监听任务与连接池。"""
        self._stopping = True
        if self._reply_task is not None:
            self._reply_task.cancel()
            await asyncio.gather(self._reply_task, return_exceptions=True)
            self._reply_task = None
        for fut in list(self._reply_futures.values()):
            if not fut.done():
                fut.cancel()
        self._reply_futures.clear()
        self._reply_ready.clear()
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
                    channel = _as_text(msg.get("channel") or "")
                    data_raw = msg.get("data")
                    if not isinstance(data_raw, (str, bytes)):
                        continue
                    try:
                        parsed = json.loads(_as_text(data_raw))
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
        await client.set(key, json.dumps(payload, ensure_ascii=False), ex=3600)

    async def get_snapshot(self, key: str) -> dict[str, Any] | None:
        try:
            client = self._require_client()
            raw = await client.get(key)
        except (RedisError, OSError, RuntimeError) as exc:
            self._logger.warning("redis_get_snapshot_failed", key=key, error=str(exc))
            return None
        if not raw:
            return None
        try:
            parsed = json.loads(_as_text(raw))
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    async def set_hash_field(self, key: str, field_name: str, payload: dict[str, Any]) -> None:
        client = self._require_client()
        pipe = client.pipeline(transaction=False)
        pipe.hset(key, field_name, json.dumps(payload, ensure_ascii=False))
        pipe.expire(key, 3600)
        await pipe.execute()

    async def get_hash_field(self, key: str, field_name: str) -> dict[str, Any] | None:
        try:
            client = self._require_client()
            raw = await client.hget(key, field_name)
        except (RedisError, OSError, RuntimeError) as exc:
            self._logger.warning("redis_get_hash_field_failed", key=key, field=field_name, error=str(exc))
            return None
        if not raw:
            return None
        try:
            parsed = json.loads(_as_text(raw))
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    async def get_all_hash(self, key: str) -> dict[str, dict[str, Any]]:
        try:
            client = self._require_client()
            mapping = await client.hgetall(key)
        except (RedisError, OSError, RuntimeError) as exc:
            self._logger.warning("redis_get_all_hash_failed", key=key, error=str(exc))
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in mapping.items():
            key_str = _as_text(k)
            try:
                parsed = json.loads(_as_text(v))
                if isinstance(parsed, dict):
                    out[key_str] = parsed
            except json.JSONDecodeError as exc:
                self._logger.warning("redis_hash_json_error", key=key, field=key_str, error=str(exc))
        return out

    async def _ensure_reply_listener(self) -> None:
        if self._reply_task is not None and not self._reply_task.done():
            return
        self._reply_ready.clear()
        self._reply_task = asyncio.create_task(self._reply_listener_loop(), name="redis-reply-mux")
        try:
            await asyncio.wait_for(self._reply_ready.wait(), timeout=2.0)
        except TimeoutError:
            pass

    async def _reply_listener_loop(self) -> None:
        backoff = 0.5
        pattern = f"{CMD_REPLY_PREFIX}*"
        while not self._stopping:
            pubsub = None
            try:
                client = self._require_client()
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                await pubsub.psubscribe(pattern)
                self._reply_ready.set()
                backoff = 0.5
                while not self._stopping:
                    msg = await pubsub.get_message(timeout=1.0)
                    if msg is None or not isinstance(msg.get("data"), (str, bytes)):
                        continue
                    channel = _as_text(msg.get("channel") or "")
                    cmd_id = channel.removeprefix(CMD_REPLY_PREFIX)
                    fut = self._reply_futures.get(cmd_id)
                    if fut is not None and not fut.done():
                        fut.set_result(self._parse_reply(cmd_id, _as_text(msg["data"])))
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError, json.JSONDecodeError) as exc:
                if self._stopping:
                    break
                self._logger.warning("redis_reply_mux_retry", error=str(exc), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 5.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.punsubscribe(pattern)
                        await pubsub.aclose()
                    except (RedisError, OSError) as exc:
                        self._logger.debug("redis_reply_pubsub_close_error", error=str(exc))

    async def send_command(
        self, action: str, payload: dict[str, Any] | None = None, timeout: float = 5.0
    ) -> BusReply:
        """向 engine 发送控制指令并等待回执（复用单连接多路复用 PubSub + GET 兜底）。"""
        client = self._require_client()
        await self._ensure_reply_listener()
        cmd = BusCommand.new(action=action, payload=payload)
        cmd.expires_at_ms = cmd.created_at_ms + int(timeout * 1000) + 2000
        reply_key = f"{CMD_REPLY_PREFIX}{cmd.cmd_id}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[BusReply] = loop.create_future()
        self._reply_futures[cmd.cmd_id] = fut

        try:
            await client.xadd(
                CMD_STREAM,
                {
                    "cmd_id": cmd.cmd_id,
                    "action": cmd.action,
                    "payload": json.dumps(cmd.payload, ensure_ascii=False),
                    "created_at_ms": str(cmd.created_at_ms),
                    "expires_at_ms": str(cmd.expires_at_ms),
                },
                maxlen=1000,
                approximate=True,
            )

            deadline = loop.time() + timeout
            while True:
                remain = deadline - loop.time()
                if remain <= 0:
                    raise TimeoutError(f"引擎处理指令超时 ({action}, timeout={timeout:.1f}s)")
                try:
                    return await asyncio.wait_for(asyncio.shield(fut), timeout=min(remain, 0.5))
                except TimeoutError:
                    polled = await client.get(reply_key)
                    if polled:
                        return self._parse_reply(cmd.cmd_id, _as_text(polled))
        finally:
            self._reply_futures.pop(cmd.cmd_id, None)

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

    async def _process_stream_message(
        self, client: Any, msg_id: Any, fields: dict[Any, Any], handler: CommandHandler
    ) -> None:
        cmd_id = _as_text(fields.get("cmd_id") or msg_id)
        action = _as_text(fields.get("action") or "")
        raw_payload = _as_text(fields.get("payload") or "{}")
        created_ms = int(fields.get("created_at_ms") or 0)
        expires_ms = int(fields.get("expires_at_ms") or 0)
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
            expires_at_ms=expires_ms,
        )
        if cmd.is_expired():
            self._logger.warning("redis_command_expired_skipped", action=action, cmd_id=cmd_id)
            await self.reply_command(
                BusReply(
                    cmd_id=cmd_id,
                    ok=False,
                    error_code="COMMAND_EXPIRED",
                    error_message="指令已超时过期",
                )
            )
            await client.xack(CMD_STREAM, CMD_GROUP, msg_id)
            return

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

    async def _reclaim_stale_pel(self, client: Any, consumer_name: str, handler: CommandHandler) -> None:
        """启动时回收 PEL 中遗留的过期/未确认指令，防止阻塞消费组。"""
        try:
            claimed = await client.xautoclaim(
                CMD_STREAM, CMD_GROUP, consumer_name, min_idle_time=15_000, start_id="0-0", count=50
            )
        except (RedisError, OSError) as exc:
            self._logger.debug("redis_pel_reclaim_skipped", error=str(exc))
            return
        if not isinstance(claimed, (list, tuple)) or len(claimed) < 2:
            return
        messages = claimed[1]
        if not isinstance(messages, (list, tuple)):
            return
        for msg_item in messages:
            if not isinstance(msg_item, (list, tuple)) or len(msg_item) != 2:
                continue
            msg_id, fields = msg_item
            if isinstance(fields, dict):
                await self._process_stream_message(client, msg_id, fields, handler)

    async def consume_commands(self, consumer_name: str, handler: CommandHandler) -> None:
        """持续消费 Redis Stream 指令并回执结果，遇到 NOGROUP 自动重建消费组。"""
        client = self._require_client()
        await self._ensure_cmd_group(client)
        await self._reclaim_stale_pel(client, consumer_name, handler)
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
                if not entries or not isinstance(entries, (list, tuple)):
                    continue
                for stream_item in entries:
                    if not isinstance(stream_item, (list, tuple)) or len(stream_item) != 2:
                        continue
                    _, messages = stream_item
                    if not isinstance(messages, (list, tuple)):
                        continue
                    for msg_item in messages:
                        if not isinstance(msg_item, (list, tuple)) or len(msg_item) != 2:
                            continue
                        msg_id, fields = msg_item
                        if not isinstance(fields, dict):
                            continue
                        await self._process_stream_message(client, msg_id, fields, handler)
            except asyncio.CancelledError:
                raise
            except ResponseError as exc:
                if "NOGROUP" in str(exc):
                    self._logger.warning("redis_cmd_group_missing_recreating", error=str(exc))
                    await self._ensure_cmd_group(client)
                    continue
                self._logger.warning("redis_consume_response_error", error=str(exc), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)
            except (RedisError, OSError) as exc:
                if self._stopping:
                    break
                self._logger.warning("redis_consume_retry", error=str(exc), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)
