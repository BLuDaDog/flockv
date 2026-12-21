# SPDX-License-Identifier: Apache-2.0
"""
HTTP Driver Contract Interface for Flock OS.

Defines AbstractHttpDriver, the pure Python ABC for isolated outbound egress HTTP
requests and credential secret management.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractHttpDriver(ABC):
    """
    Abstract base class governing HTTP egress drivers.

    Provides outbound network request handling with optional secret header injection
    and connection lifecycle management.
    """

    @abstractmethod
    async def request(
        self,
        url: str,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        body: Optional[str] = None,
        secret_ref: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Execute an outbound HTTP request.

        Args:
            url: Destination HTTP/HTTPS endpoint.
            method: HTTP method (e.g. 'GET', 'POST', 'PUT', 'DELETE').
            headers: Optional dictionary of HTTP request headers.
            body: Optional string or serialized JSON request payload.
            secret_ref: Optional identifier referencing an in-memory vaulted secret.

        Returns:
            Dictionary containing response details (e.g., status, headers, body, json).
        """
        ...

    @abstractmethod
    async def list_secrets(self) -> list[str]:
        """
        List identifiers of in-memory vaulted credential secrets.

        Returns:
            List of registered secret reference names.
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close client sessions and underlying connection pools."""
        ...
