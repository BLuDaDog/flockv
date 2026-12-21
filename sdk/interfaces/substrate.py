# SPDX-License-Identifier: Apache-2.0
"""
Base Substrate Driver Contract Interface for Flock OS.

Defines AbstractSubstrateDriver, the universal ABC that all Flock OS substrate
drivers implement for lifecycle connectivity, graceful termination, and
progressive two-tier hierarchical introspection.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractSubstrateDriver(ABC):
    """
    Common base contract interface for all Flock OS substrate drivers.

    Enforces lifecycle management (connect/close) and progressive
    hierarchical introspection across the substrate mesh.
    """

    @abstractmethod
    async def connect(self) -> None:
        """Initialize connections, pools, sockets, or underlying substrate handles."""
        pass

    @abstractmethod
    async def close(self) -> None:
        """Cleanly close connections, background tasks, and release all resources."""
        pass

    @abstractmethod
    async def introspect(self, target: Optional[str] = None) -> dict[str, Any]:
        """
        Two-tier progressive hierarchical introspection.

        target=None returns exposed actions, managed domain objects, and metadata.
        target="<object>" returns detailed structural schema, column data types, or active status details.
        """
        pass
