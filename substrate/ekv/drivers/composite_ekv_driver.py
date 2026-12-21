# SPDX-License-Identifier: Apache-2.0
"""Composite EKV Driver combining State and Bus functionality for FlockV OS."""

from __future__ import annotations

import os
from typing import Any, Optional

from substrate.ekv.drivers.redis_bus_driver import RedisBusDriver
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver


class CompositeEkvDriver:
    """Combines RedisStateDriver and RedisBusDriver into a single substrate driver."""

    def __init__(self, url: Optional[str] = None) -> None:
        endpoint = url or os.environ.get("FLOCK_STATE_URL")
        if not endpoint:
            raise ValueError("FLOCK_STATE_URL is required for CompositeEkvDriver (via url argument or FLOCK_STATE_URL environment variable)")
        self.state = RedisStateDriver(endpoint)
        self.bus = RedisBusDriver(endpoint)

    def __getattr__(self, name: str) -> Any:
        if hasattr(self.state, name):
            return getattr(self.state, name)
        if hasattr(self.bus, name):
            return getattr(self.bus, name)
        raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'")

    async def close(self) -> None:
        """Close state and bus client handles."""
        if hasattr(self.state, "close"):
            await self.state.close()
        if hasattr(self.bus, "close"):
            await self.bus.close()
