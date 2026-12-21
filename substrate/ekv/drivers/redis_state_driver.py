# SPDX-License-Identifier: Apache-2.0
"""Production RESP key-value state driver for FlockV OS."""

from __future__ import annotations

import functools
import os
from typing import Any, Callable, Optional, TypeVar
import redis.asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.state import AbstractStateDriver
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs

F = TypeVar("F", bound=Callable[..., Any])


def _handle_conn_error(func: F) -> F:
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await func(*args, **kwargs)
        except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
            raise DriverConnectionError(f"EKV connection failure: {exc}") from exc
        except Exception as exc:
            raise DriverError(f"EKV driver error: {exc}") from exc
    return wrapper  # type: ignore[return-value]


class RedisStateDriver(AbstractStateDriver):
    """Atomic in-memory EKV driver speaking the RESP wire protocol."""

    def __init__(self, url: Optional[str] = None) -> None:
        self.url = url or os.environ.get("FLOCK_STATE_URL")
        if not self.url:
            raise ValueError("FLOCK_STATE_URL is required for RedisStateDriver (via url argument or FLOCK_STATE_URL environment variable)")
        self._client: Optional[aioredis.Redis] = None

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
                raise DriverConnectionError(f"Failed to connect to EKV: {exc}") from exc
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ── Strings ────────────────────────────────────────────────────────
    @_handle_conn_error
    async def get(self, key: str) -> Optional[str]:
        client = await self._get_client()
        return await client.get(key)

    @_handle_conn_error
    async def getdel(self, key: str) -> Optional[str]:
        """Atomically get the value of key and delete the key."""
        client = await self._get_client()
        return await client.getdel(key)

    @_handle_conn_error
    async def set(
        self,
        key: str,
        value: str,
        *,
        ex: Optional[int] = None,
        nx: bool = False,
    ) -> bool:
        client = await self._get_client()
        result = await client.set(key, value, ex=ex, nx=nx)
        return bool(result)

    @_handle_conn_error
    async def del_key(self, key: str) -> bool:
        client = await self._get_client()
        return bool(await client.delete(key) > 0)

    delete = del_key

    @_handle_conn_error
    async def expire(self, key: str, seconds: int) -> bool:
        client = await self._get_client()
        return bool(await client.expire(key, seconds))

    @_handle_conn_error
    async def exists(self, key: str) -> bool:
        client = await self._get_client()
        return bool(await client.exists(key) > 0)

    @_handle_conn_error
    async def keys(self, pattern: str) -> list[str]:
        client = await self._get_client()
        res = await client.keys(pattern)
        return list(res) if res else []

    @_handle_conn_error
    async def incr(self, key: str, amount: int = 1) -> int:
        client = await self._get_client()
        return int(await client.incr(key, amount=amount))

    @_handle_conn_error
    async def decr(self, key: str, amount: int = 1) -> int:
        client = await self._get_client()
        return int(await client.decr(key, amount=amount))

    @_handle_conn_error
    async def decr_floor(self, key: str, floor: int = 0) -> int:
        client = await self._get_client()
        lua = (
            "local v = redis.call('DECR', KEYS[1]); "
            "if v <= tonumber(ARGV[1]) then "
            "redis.call('DEL', KEYS[1]); "
            "return tonumber(ARGV[1]); "
            "end; "
            "return v;"
        )
        return int(await client.eval(lua, 1, key, int(floor)))

    @_handle_conn_error
    async def ttl(self, key: str) -> int:
        client = await self._get_client()
        return int(await client.ttl(key))

    # ── Sets ───────────────────────────────────────────────────────────
    @_handle_conn_error
    async def sadd(self, key: str, *members: str) -> int:
        if not members:
            return 0
        client = await self._get_client()
        return int(await client.sadd(key, *members))

    @_handle_conn_error
    async def srem(self, key: str, *members: str) -> int:
        if not members:
            return 0
        client = await self._get_client()
        return int(await client.srem(key, *members))

    @_handle_conn_error
    async def smembers(self, key: str) -> set[str]:
        client = await self._get_client()
        res = await client.smembers(key)
        return set(res) if res else set()

    @_handle_conn_error
    async def sismember(self, key: str, member: str) -> bool:
        client = await self._get_client()
        return bool(await client.sismember(key, member))

    # ── Hashes ─────────────────────────────────────────────────────────
    @_handle_conn_error
    async def hget(self, key: str, field: str) -> Optional[str]:
        client = await self._get_client()
        return await client.hget(key, field)

    @_handle_conn_error
    async def hset(self, key: str, field: str, value: str) -> bool:
        client = await self._get_client()
        res = await client.hset(key, field, value)
        return bool(res > 0)

    @_handle_conn_error
    async def hgetall(self, key: str) -> dict[str, str]:
        client = await self._get_client()
        res = await client.hgetall(key)
        return dict(res) if res else {}

    @_handle_conn_error
    async def hdel(self, key: str, *fields: str) -> int:
        if not fields:
            return 0
        client = await self._get_client()
        return int(await client.hdel(key, *fields))

    # ── Lists ──────────────────────────────────────────────────────────
    @_handle_conn_error
    async def lpush(self, key: str, *values: str) -> int:
        if not values:
            return 0
        client = await self._get_client()
        return int(await client.lpush(key, *values))

    @_handle_conn_error
    async def rpush(self, key: str, *values: str) -> int:
        if not values:
            return 0
        client = await self._get_client()
        return int(await client.rpush(key, *values))

    @_handle_conn_error
    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        client = await self._get_client()
        res = await client.lrange(key, start, stop)
        return list(res) if res else []

    @_handle_conn_error
    async def ltrim(self, key: str, start: int, stop: int) -> bool:
        client = await self._get_client()
        return bool(await client.ltrim(key, start, stop))

    @_handle_conn_error
    async def llen(self, key: str) -> int:
        client = await self._get_client()
        return int(await client.llen(key))

    @_handle_conn_error
    async def lset(self, key: str, index: int, value: str) -> bool:
        client = await self._get_client()
        return bool(await client.lset(key, index, value))
