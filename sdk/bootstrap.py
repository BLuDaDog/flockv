# SPDX-License-Identifier: Apache-2.0
"""
Dynamic Driver Bootstrapper & Resolver for Flock OS.

Resolves driver classes dynamically from configuration or environment
variables without requiring modifications to SDK code.
"""

from __future__ import annotations

import importlib
import os
from typing import Any, Optional, Type, TypeVar

from sdk.interfaces.bus import AbstractBusDriver
from sdk.interfaces.state import AbstractStateDriver

T = TypeVar("T")


def load_driver(
    driver_class_path: str,
    expected_interface: Optional[Type[T]] = None,
    **kwargs: Any,
) -> Any:
    """
    Dynamically imports and instantiates a substrate driver.

    Args:
        driver_class_path: Full Python dotpath (e.g. 'substrate.database.drivers.sqlite_driver.SqliteDriver').
        expected_interface: Optional abstract base class the driver must implement.
        **kwargs: Configuration arguments passed directly to the driver constructor.

    Returns:
        Instantiated driver conforming to expected_interface (if provided).

    Raises:
        TypeError: If the resolved driver does not implement expected_interface.
        ImportError: If the driver file or module cannot be resolved.
    """
    module_path, class_name = driver_class_path.rsplit(".", 1)
    module = importlib.import_module(module_path)
    driver_class = getattr(module, class_name)

    if expected_interface is not None and not issubclass(driver_class, expected_interface):
        raise TypeError(
            f"Driver '{driver_class_path}' violates contract: does not implement {expected_interface.__name__}"
        )

    return driver_class(**kwargs)


def _instantiate_driver(driver_path: str, url: Optional[str] = None) -> Any:
    """
    Dynamically loads and instantiates a driver class.
    Example driver_path: "sdk.drivers.nats_bus_driver.NatsBusDriver"
    """
    return load_driver(driver_path, url=url) if url else load_driver(driver_path)


def resolve_state_driver(url: Optional[str] = None) -> AbstractStateDriver:
    """Resolve state driver via FLOCK_STATE_DRIVER class path or fallback to Redis."""
    if os.environ.get("FLOCK_MOCK") == "1":
        from sdk.drivers.mock.memory_state_driver import MemoryStateDriver
        return MemoryStateDriver()

    driver_path = os.environ.get(
        "FLOCK_STATE_DRIVER",
        "sdk.drivers.redis_state_driver.RedisStateDriver",
    )
    return _instantiate_driver(driver_path, url=url)


def resolve_bus_driver(url: Optional[str] = None) -> AbstractBusDriver:
    """Resolve bus driver via FLOCK_BUS_DRIVER class path or fallback to Redis."""
    if os.environ.get("FLOCK_MOCK") == "1":
        from sdk.drivers.mock.memory_bus_driver import MemoryBusDriver
        return MemoryBusDriver()

    driver_path = os.environ.get(
        "FLOCK_BUS_DRIVER",
        "sdk.drivers.redis_bus_driver.RedisBusDriver",
    )
    return _instantiate_driver(driver_path, url=url)
