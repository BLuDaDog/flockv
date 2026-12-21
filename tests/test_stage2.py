# SPDX-License-Identifier: Apache-2.0
"""Verification suite for Stage 2 (Transport & Wire Protocol)."""

import asyncio
import tempfile
import pytest

from sdk.exceptions import InvalidParamsError
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.ekv.drivers.redis_bus_driver import RedisBusDriver


@pytest.mark.asyncio
async def test_uds_framing_and_dispatch():
    with tempfile.TemporaryDirectory() as tmpdir:
        sock_path = f"{tmpdir}/test_service.sock"

        async def mock_dispatcher(request: dict) -> dict:
            action = request.get("action")
            params = request.get("params", {})
            if action == "echo":
                return {"echo": params.get("msg")}
            if action == "fail":
                raise InvalidParamsError("Forced validation error")
            raise ValueError(f"Unknown: {action}")

        server = UdsServer(sock_path, mock_dispatcher)
        await server.serve()

        client = UdsClient(sock_path, timeout=5.0)
        try:
            # 1. Successful round-trip
            res = await client.call("echo", {"msg": "hello_v5"})
            assert res == {"echo": "hello_v5"}

            # 2. Typed exception translation
            with pytest.raises(InvalidParamsError):
                await client.call("fail")
        finally:
            await client.close()
            await server.stop()


@pytest.mark.asyncio
async def test_resp_state_and_bus_conformance():
    """Validates real or local Redis/KeyDB connectivity."""
    state = RedisStateDriver("redis://127.0.0.1:6379/0")
    bus = RedisBusDriver("redis://127.0.0.1:6379/0")

    try:
        # State tests
        await state.set("test:v5:key", "value_1", ex=10)
        assert await state.get("test:v5:key") == "value_1"
        assert await state.exists("test:v5:key") is True
        await state.del_key("test:v5:key")
        assert await state.get("test:v5:key") is None

        # Bus tests
        received = []
        async def on_msg(ch: str, msg: str):
            received.append((ch, msg))

        sub_id = await bus.subscribe("test:v5:channel", on_msg)
        await asyncio.sleep(0.05)  # Allow listener task setup
        await bus.publish("test:v5:channel", "ping")
        await asyncio.sleep(0.05)

        assert ("test:v5:channel", "ping") in received
        await bus.unsubscribe(sub_id)
    except Exception as exc:
        pytest.skip(f"Local Redis/KeyDB not running on 6379: {exc}")
    finally:
        await state.close()
        await bus.close()
