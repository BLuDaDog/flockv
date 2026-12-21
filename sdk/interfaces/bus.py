# SPDX-License-Identifier: Apache-2.0
"""
Bus Driver Contract Interface for Flock OS.

Defines AbstractBusDriver, the pure Python ABC for Pub/Sub messaging and event
distribution across channels and patterns.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Coroutine
from typing import Any, Callable


class AbstractBusDriver(ABC):
    """
    Abstract base class governing publish/subscribe event bus drivers.

    Provides channel-based message distribution, subscription callback dispatch,
    and asynchronous stream iteration.
    """

    @abstractmethod
    async def publish(self, channel: str, message: str) -> int:
        """
        Publish a message payload to a channel.

        Args:
            channel: Target channel or topic name.
            message: String payload to broadcast.

        Returns:
            Number of subscribers that received the message.
        """
        ...

    @abstractmethod
    async def subscribe(
        self,
        channel: str,
        callback: Callable[[str, str], Coroutine[Any, Any, None]],
    ) -> str:
        """
        Subscribe to a channel or pattern with an asynchronous callback.

        Args:
            channel: Channel name or glob pattern (e.g., 'workflow:*').
            callback: Async callable invoked with (channel, message).

        Returns:
            A unique subscription identifier string.
        """
        ...

    @abstractmethod
    async def unsubscribe(self, subscription_id: str) -> bool:
        """
        Cancel an active subscription.

        Args:
            subscription_id: Identifier returned by subscribe().

        Returns:
            True if the subscription was cancelled, False if not found.
        """
        ...

    @abstractmethod
    async def listen(self, channel: str) -> AsyncIterator[tuple[str, str]]:
        """
        Asynchronously iterate over messages arriving on a channel or pattern.

        Args:
            channel: Channel name or glob pattern to listen to.

        Yields:
            Tuples of (channel, message_data).
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close the bus driver and cancel all active subscriptions."""
        ...
