# SPDX-License-Identifier: Apache-2.0
"""Production RESP Pub/Sub event bus driver for FlockV OS."""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any, AsyncIterator, Callable, Coroutine, Optional
import redis.asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.bus import AbstractBusDriver
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs


class RedisBusDriver(AbstractBusDriver):
    """Local loopback event bus driver speaking RESP Pub/Sub."""

    def __init__(self, url: Optional[str] = None) -> None:
        self.url = url or os.environ.get("FLOCK_BUS_URL") or os.environ.get("FLOCK_STATE_URL")
        if not self.url:
            raise ValueError("FLOCK_BUS_URL or FLOCK_STATE_URL is required for RedisBusDriver (via url argument or environment variable)")
        self._client: Optional[aioredis.Redis] = None
        self._subs: dict[str, asyncio.Task[None]] = {}
        self._channel_subs: dict[str, set[str]] = {}

    async def _get_client(self) -> aioredis.Redis:
        if self._client is None:
            conn_url, auth_kwargs = resolve_ekv_connection_kwargs(self.url)
            try:
                self._client = aioredis.from_url(
                    conn_url,
                    decode_responses=True,
                    socket_connect_timeout=3.0,
                    socket_timeout=3.0,
                    **auth_kwargs,
                )
            except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
                raise DriverConnectionError(f"Failed to connect to bus: {exc}") from exc
        return self._client

    async def close(self) -> None:
        for task in self._subs.values():
            task.cancel()
        self._subs.clear()
        self._channel_subs.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def publish(self, channel: str, message: str) -> int:
        try:
            client = await self._get_client()
            return await client.publish(channel, message)
        except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
            raise DriverConnectionError(f"Bus publish failed: {exc}") from exc
        except Exception as exc:
            raise DriverError(f"Bus publish internal error: {exc}") from exc

    async def subscribe(
        self,
        channel: str,
        callback: Callable[[str, str], Coroutine[Any, Any, None]],
    ) -> str:
        sub_id = str(uuid.uuid4())
        client = await self._get_client()
        pubsub = client.pubsub()

        # Support wildcard pattern subscription if '*' in channel
        if "*" in channel:
            await pubsub.psubscribe(channel)
        else:
            await pubsub.subscribe(channel)

        async def _listener() -> None:
            try:
                async for msg in pubsub.listen():
                    if msg and msg.get("type") in ("message", "pmessage"):
                        data = msg.get("data", "")
                        ch = msg.get("channel", channel)
                        await callback(ch, data)
            except asyncio.CancelledError:
                pass
            finally:
                if "*" in channel:
                    await pubsub.punsubscribe(channel)
                else:
                    await pubsub.unsubscribe(channel)
                await pubsub.aclose()

        task = asyncio.create_task(_listener())
        self._subs[sub_id] = task
        if channel not in self._channel_subs:
            self._channel_subs[channel] = set()
        self._channel_subs[channel].add(sub_id)
        return sub_id

    async def unsubscribe(self, subscription_id: str) -> bool:
        task = self._subs.pop(subscription_id, None)
        if task:
            task.cancel()
            for ch, sids in list(self._channel_subs.items()):
                sids.discard(subscription_id)
                if not sids:
                    self._channel_subs.pop(ch, None)
            return True
        if subscription_id in self._channel_subs:
            sids = self._channel_subs.pop(subscription_id)
            cancelled = False
            for sid in sids:
                t = self._subs.pop(sid, None)
                if t:
                    t.cancel()
                    cancelled = True
            return cancelled
        return False


    async def listen(self, channel: str) -> AsyncIterator[tuple[str, str]]:
        client = await self._get_client()
        pubsub = client.pubsub()
        if "*" in channel:
            await pubsub.psubscribe(channel)
        else:
            await pubsub.subscribe(channel)
        try:
            async for msg in pubsub.listen():
                if msg and msg.get("type") in ("message", "pmessage"):
                    yield msg.get("channel", channel), msg.get("data", "")
        finally:
            if "*" in channel:
                await pubsub.punsubscribe(channel)
            else:
                await pubsub.unsubscribe(channel)
            await pubsub.aclose()
