# SPDX-License-Identifier: Apache-2.0
"""
Portal Driver Contract Interface for Flock OS.

Defines AbstractPortalDriver, the pure Python ABC for UI presentation shell,
real-time event broadcasting to active sessions, and modular view mounting.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class AbstractPortalDriver(ABC):
    """
    Abstract base class governing Portal UI presentation drivers.

    Provides real-time event broadcasting to connected web/WebSocket client sessions
    and dynamic registration of modular views and route panes.
    """

    @abstractmethod
    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> bool:
        """
        Push real-time event updates to active web browser sessions.

        Args:
            event_type: Category or topic of the broadcast event.
            payload: Event data dictionary.

        Returns:
            True if broadcast was dispatched successfully.
        """
        ...

    @abstractmethod
    async def register_view(self, view_id: str, title: str, route: str) -> bool:
        """
        Mount a modular UI view or dashboard route.

        Args:
            view_id: Unique identifier for the view pane.
            title: Human-readable display label.
            route: URL route or path mounting the view.

        Returns:
            True if registration succeeded.
        """
        ...
